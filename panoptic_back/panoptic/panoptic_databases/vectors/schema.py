"""The tables of vectors.db (`TABLES`) and how the file is opened or created."""
import sqlite3

from panoptic.panoptic_databases.sqlite import CREATE, READ_ONLY, READ_WRITE, FileVersionError, UserVersion, open_conn, table_file

# The versions 1 and 2 were those of older formats, which this code does not open.
LAYOUT_VERSION = 3

# Large: a vector is 2 to 5 KB, and whole types are read at once.
PAGE_SIZE = 65536

# The only definition of the tables.
TABLES = {
    'sequence': """\
-- One row: the number of the last write.
CREATE TABLE IF NOT EXISTS sequence (id INTEGER NOT NULL) STRICT;
INSERT INTO sequence SELECT 0 WHERE NOT EXISTS (SELECT 1 FROM sequence)""",
    'vector_types': """\
-- Where the vectors come from. AUTOINCREMENT: an id is never handed out twice.
CREATE TABLE IF NOT EXISTS vector_types (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,               -- given by the caller
  params TEXT NOT NULL,               -- JSON object
  dim INTEGER,                        -- floats in a vector. NULL: no vector was ever written
  vector_count INTEGER NOT NULL DEFAULT 0,  -- its rows in vectors, written with them
  sequence INTEGER NOT NULL,          -- the last write of the type or of its vectors
  replaced INTEGER NOT NULL           -- the last write that replaced or removed one of its vectors
) STRICT""",
    'vectors': """\
-- Not WITHOUT ROWID: the key index stays small, and is read without the vectors. A row whose
-- type is gone is left by a deleted type: `Writer.clean` removes it.
CREATE TABLE IF NOT EXISTS vectors (
  type_id    INTEGER NOT NULL,        -- → vector_types.id
  content_id INTEGER NOT NULL,        -- given by the caller
  data BLOB NOT NULL,                 -- float32, little-endian
  PRIMARY KEY (type_id, content_id)
) STRICT""",
    'maps': """\
-- Maps and trees. AUTOINCREMENT: an id is never handed out twice.
CREATE TABLE IF NOT EXISTS maps (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  kind TEXT NOT NULL,                 -- given by the caller
  name TEXT NOT NULL,
  info TEXT NOT NULL,                 -- JSON object
  type_id INTEGER,                    -- the vector type it was computed from. NULL: none
  read_at INTEGER,                    -- the sequence before its vectors were read. NULL: no type
  CHECK ((type_id IS NULL) = (read_at IS NULL))
) STRICT""",
    'map_arrays': """\
CREATE TABLE IF NOT EXISTS map_arrays (
  map_id INTEGER NOT NULL,            -- → maps.id
  name TEXT NOT NULL,
  type TEXT NOT NULL,                 -- int32 or float32
  length INTEGER NOT NULL,            -- how many numbers
  PRIMARY KEY (map_id, name)
) STRICT""",
    'map_parts': """\
-- The numbers of an array, cut into parts: SQLite refuses a value over 1 GB.
CREATE TABLE IF NOT EXISTS map_parts (
  map_id INTEGER NOT NULL,            -- → maps.id
  name TEXT NOT NULL,                 -- → map_arrays.name
  part INTEGER NOT NULL,              -- from 0
  data BLOB NOT NULL,                 -- little-endian
  PRIMARY KEY (map_id, name, part)
) STRICT""",
}


def _refuse(path, version: int, has_objects: bool) -> FileVersionError:
    if not has_objects:
        return FileVersionError(f"{path}: it is empty and was opened without create")
    return FileVersionError(f"{path}: its format is not the one of this code (version {LAYOUT_VERSION}), "
                            "and is not upgraded here")


# There is no upgrade step: a file of another version is refused.
VECTORS_FILE = table_file('vectors.db', UserVersion(LAYOUT_VERSION, _refuse), TABLES, page_size=PAGE_SIZE)


def open_vectors_db(path, *, create: bool = True, readonly: bool = False, check: bool = False,
                    check_same_thread: bool = False) -> sqlite3.Connection:
    """Open vectors.db, creating it when it is new.

    - `create=False`: never makes a file.
    - `readonly=True`: the connection cannot write.
    - `check=True`: runs `quick_check` first, a full read of the file.

    Raises `FileVersionError` for a file of another version, `DamagedFileError` for a file that lacks
    a table, or that `check` finds corrupt. A file that SQLite cannot read at all raises `sqlite3.DatabaseError`."""
    mode = READ_ONLY if readonly else CREATE if create else READ_WRITE
    return open_conn(VECTORS_FILE, path, mode, check=check, check_same_thread=check_same_thread)
