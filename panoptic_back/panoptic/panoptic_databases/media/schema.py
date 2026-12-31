"""The tables of media.db (`TABLES`) and how the file is opened or created."""
import sqlite3

from panoptic.panoptic_databases.sqlite import CREATE, READ_ONLY, READ_WRITE, FileVersionError, UserVersion, open_conn, table_file

# The versions 1 to 4 were those of an older format, which this code does not open.
LAYOUT_VERSION = 5

PAGE_SIZE = 8192

# Contents in one row of `colors`. Reading every color is then reading a few large rows.
COLOR_BLOCK = 4096


def _small(size: int, what: str) -> str:
    return f"""\
-- {what}. One table per size: reading one never goes through the others.
CREATE TABLE IF NOT EXISTS small_{size} (
  content_id INTEGER PRIMARY KEY,
  data BLOB NOT NULL
) STRICT"""


# The only definition of the tables.
TABLES = {
    'small_16': _small(16, "16 x 16 px, RGB, not encoded: 768 bytes"),
    'small_64': _small(64, "WebP, 64 px at most on each side"),
    'small_256': _small(256, "JPEG, 256 px at most on each side"),
    'colors': f"""\
-- The mean colors, by blocks of {COLOR_BLOCK} contents. A content has a color when it has small images.
CREATE TABLE IF NOT EXISTS colors (
  block INTEGER PRIMARY KEY,          -- content_id / {COLOR_BLOCK}
  data BLOB NOT NULL                  -- 4 bytes per content: R, G, B, then 255, or 0 when it has none
) STRICT""",
    'large_types': """\
-- A size of large image. AUTOINCREMENT: an id is never handed out twice.
CREATE TABLE IF NOT EXISTS large_types (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  name   TEXT NOT NULL UNIQUE,
  format TEXT NOT NULL,               -- 'jpeg', 'png' or 'webp'
  max_width  INTEGER,                 -- px. NULL: no maximum
  max_height INTEGER,
  at_import   INTEGER NOT NULL,       -- 0 or 1, for the application
  image_count INTEGER NOT NULL DEFAULT 0  -- its rows in large_images, written with them
) STRICT""",
    'large_images': """\
-- The encoded image of a content for a type. Not WITHOUT ROWID: the key index stays small, and is
-- read without the images. A row whose type is gone is left by a deleted type: `Writer.clean` removes it.
CREATE TABLE IF NOT EXISTS large_images (
  type_id    INTEGER NOT NULL,        -- → large_types.id
  content_id INTEGER NOT NULL,
  data BLOB NOT NULL,
  PRIMARY KEY (type_id, content_id)
) STRICT""",
}


def _refuse(path, version: int, has_objects: bool) -> FileVersionError:
    if not has_objects:
        return FileVersionError(f"{path}: it is empty and was opened without create")
    return FileVersionError(f"{path}: its format is not the one of this code (version {LAYOUT_VERSION}), "
                            "and is not upgraded here")


# There is no upgrade step: a file of another version is refused.
MEDIA_FILE = table_file('media.db', UserVersion(LAYOUT_VERSION, _refuse), TABLES, page_size=PAGE_SIZE)


def open_media_db(path, *, create: bool = True, readonly: bool = False, check: bool = False,
                  check_same_thread: bool = False) -> sqlite3.Connection:
    """Open media.db, creating it when it is new.

    - `create=False`: never makes a file.
    - `readonly=True`: the connection cannot write.
    - `check=True`: runs `quick_check` first, a full read of the file.

    Raises `FileVersionError` for a file of another version, `DamagedFileError` for a file that lacks
    a table, or that `check` finds corrupt. A file that SQLite cannot read at all raises `sqlite3.DatabaseError`."""
    mode = READ_ONLY if readonly else CREATE if create else READ_WRITE
    return open_conn(MEDIA_FILE, path, mode, check=check, check_same_thread=check_same_thread)
