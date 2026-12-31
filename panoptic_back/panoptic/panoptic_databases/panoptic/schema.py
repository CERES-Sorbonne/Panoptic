"""The tables of panoptic.db (`TABLES`) and how the file is opened or created."""
import sqlite3

from panoptic.panoptic_databases.sqlite import CREATE, READ_ONLY, READ_WRITE, FileVersionError, UserVersion, open_conn, table_file

# The versions 1 to 3 were those of an older format, which this code does not open.
LAYOUT_VERSION = 4

# The only definition of the tables. `number` is the order the rows were added.
TABLES = {
    'users': """\
CREATE TABLE IF NOT EXISTS users (
  number INTEGER PRIMARY KEY,
  id   TEXT NOT NULL UNIQUE,          -- given by the caller, never changed
  name TEXT NOT NULL UNIQUE,          -- not blank
  description TEXT NOT NULL           -- can be ''
) STRICT""",
    'passwords': """\
-- Apart from the users: reading them never reads a hash. No row: no password.
CREATE TABLE IF NOT EXISTS passwords (
  user_id TEXT PRIMARY KEY NOT NULL,  -- → users.id
  hash TEXT NOT NULL                  -- made by the caller
) STRICT""",
    'projects': """\
CREATE TABLE IF NOT EXISTS projects (
  number INTEGER PRIMARY KEY,
  id     TEXT NOT NULL UNIQUE,        -- given by the caller, never changed
  folder TEXT NOT NULL UNIQUE,
  name   TEXT NOT NULL,               -- not blank
  excluded_plugins TEXT NOT NULL      -- JSON list of names, installed or not
) STRICT""",
    'plugins': """\
CREATE TABLE IF NOT EXISTS plugins (
  number INTEGER PRIMARY KEY,
  name     TEXT NOT NULL UNIQUE,      -- never changed
  folder   TEXT NOT NULL,             -- where it is installed
  kind     TEXT NOT NULL,             -- what `location` is, for the caller
  location TEXT NOT NULL              -- where it came from
) STRICT""",
    'settings': """\
CREATE TABLE IF NOT EXISTS settings (
  owner TEXT NOT NULL,                -- given by the caller, such as a users.id
  key   TEXT NOT NULL,
  value TEXT NOT NULL,                -- JSON
  PRIMARY KEY (owner, key)
) STRICT""",
}


def _refuse(path, version: int, has_objects: bool) -> FileVersionError:
    if not has_objects:
        return FileVersionError(f"{path}: it is empty and was opened without create")
    return FileVersionError(f"{path}: its format is not the one of this code (version {LAYOUT_VERSION}), "
                            "and is not upgraded here")


# There is no upgrade step: a file of another version is refused.
PANOPTIC_FILE = table_file('panoptic.db', UserVersion(LAYOUT_VERSION, _refuse), TABLES,
                           # a removed password hash is overwritten, not only forgotten
                           connection_pragmas=("PRAGMA secure_delete = ON",))


def open_panoptic_db(path, *, create: bool = True, readonly: bool = False, check: bool = False,
                     check_same_thread: bool = False) -> sqlite3.Connection:
    """Open panoptic.db, creating it when it is new. Its folder must exist.

    - `create=False`: never makes a file.
    - `readonly=True`: the connection cannot write.
    - `check=True`: runs `quick_check` first, a full read of the file.

    Raises `FileVersionError` for a file of another version, `DamagedFileError` for a file that lacks
    a table, or that `check` finds corrupt. A file that SQLite cannot read at all raises `sqlite3.DatabaseError`."""
    mode = READ_ONLY if readonly else CREATE if create else READ_WRITE
    return open_conn(PANOPTIC_FILE, path, mode, check=check, check_same_thread=check_same_thread)
