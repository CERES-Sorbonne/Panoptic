"""The tables of vectors.db (`TABLES`) and how the file is opened or created."""
import sqlite3

from panoptic_db.sqlite import CREATE, READ_ONLY, READ_WRITE, UserVersion, open_conn, table_file

# The version 1 was that of an older format, which this code does not open.
LAYOUT_VERSION = 2

# Large: a vector is 2 to 5 KB, and whole types are read at once.
PAGE_SIZE = 65536

# The only definition of the tables.
TABLES = {
    'sequence': """\
-- One row: the number of the last write, trees excepted.
CREATE TABLE IF NOT EXISTS sequence (id INTEGER NOT NULL) STRICT;
INSERT INTO sequence SELECT 0 WHERE NOT EXISTS (SELECT 1 FROM sequence)""",
    'vector_types': """\
-- Who computes the vectors, and how. AUTOINCREMENT: an id is never handed out twice.
CREATE TABLE IF NOT EXISTS vector_types (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,               -- the plugin
  params TEXT NOT NULL,               -- JSON object
  dim INTEGER,                        -- floats in a vector. NULL: no vector was ever written
  vector_count INTEGER NOT NULL DEFAULT 0,  -- its rows in vectors, written with them
  sequence INTEGER NOT NULL,          -- the last write of the type or of its vectors
  replaced INTEGER NOT NULL           -- the last write that replaced or removed one of its vectors
) STRICT""",
    'vectors': """\
-- Not WITHOUT ROWID: the key index stays small, and is read without the vectors.
CREATE TABLE IF NOT EXISTS vectors (
  type_id    INTEGER NOT NULL,        -- → vector_types.id
  content_id INTEGER NOT NULL,        -- → contents.id of data.db
  data BLOB NOT NULL,                 -- float32, little-endian
  PRIMARY KEY (type_id, content_id)
) STRICT""",
    'maps': """\
CREATE TABLE IF NOT EXISTS maps (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,               -- the plugin
  name   TEXT NOT NULL,
  level  TEXT NOT NULL,               -- 'content' or 'instance': what its points are
  sequence INTEGER NOT NULL
) STRICT""",
    'map_points': """\
CREATE TABLE IF NOT EXISTS map_points (
  map_id INTEGER NOT NULL,            -- → maps.id
  row_id INTEGER NOT NULL,            -- → contents.id or instances.id of data.db, by maps.level
  x REAL NOT NULL, y REAL NOT NULL,
  PRIMARY KEY (map_id, row_id)
) STRICT, WITHOUT ROWID""",
    'trees': """\
-- A cache: a tree can be missing at any time. The highest id is the newest.
CREATE TABLE IF NOT EXISTS trees (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  type_id INTEGER NOT NULL,           -- → vector_types.id
  key  TEXT NOT NULL UNIQUE,          -- chosen by the caller
  data BLOB NOT NULL
) STRICT""",
}

# There is no upgrade step: a file of another version is refused.
VECTORS_FILE = table_file('vectors.db', UserVersion(LAYOUT_VERSION), TABLES, page_size=PAGE_SIZE)


def open_vectors_db(path, *, create: bool = True, readonly: bool = False, check: bool = False,
                    check_same_thread: bool = False) -> sqlite3.Connection:
    """Open vectors.db, creating it when it is new.

    - `create=False`: never makes a file.
    - `readonly=True`: the connection cannot write.
    - `check=True`: runs `quick_check` first, a full read of the file.

    Raises `FileVersionError` for a file of another version, `DamagedFileError` for a file that is
    corrupt or lacks a table."""
    mode = READ_ONLY if readonly else CREATE if create else READ_WRITE
    return open_conn(VECTORS_FILE, path, mode, check=check, check_same_thread=check_same_thread)
