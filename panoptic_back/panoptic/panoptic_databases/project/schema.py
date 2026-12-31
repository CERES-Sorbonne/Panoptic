"""The tables of project.db (`TABLES`) and how the file is opened or created."""
import secrets
import sqlite3
from dataclasses import replace

from panoptic.panoptic_databases.project.writer import check_project
from panoptic.panoptic_databases.sqlite import CREATE, READ_ONLY, READ_WRITE, FileVersionError, UserVersion, open_conn, table_file

# The versions 1 to 3 were those of an older format, which this code does not open.
LAYOUT_VERSION = 4

# The only definition of the tables.
TABLES = {
    'project': """\
-- One row, made with the file (`create_project_db`).
CREATE TABLE IF NOT EXISTS project (
  id   TEXT NOT NULL,                 -- random, never changed
  name TEXT NOT NULL,                 -- not blank
  description TEXT NOT NULL           -- can be ''
) STRICT""",
    'settings': """\
CREATE TABLE IF NOT EXISTS settings (
  owner TEXT NOT NULL,                -- given by the caller
  key   TEXT NOT NULL,
  value TEXT NOT NULL,                -- JSON
  PRIMARY KEY (owner, key)
) STRICT""",
    'tabs': """\
CREATE TABLE IF NOT EXISTS tabs (
  number INTEGER PRIMARY KEY,         -- the order they were made
  id TEXT NOT NULL UNIQUE,            -- given by the caller
  user_id TEXT NOT NULL,              -- given by the caller
  state TEXT NOT NULL                 -- JSON
) STRICT;
CREATE INDEX IF NOT EXISTS tabs_user ON tabs(user_id)""",
    'selections': """\
-- Apart from the tabs: a selection can be large, and is not written again with the state.
CREATE TABLE IF NOT EXISTS selections (
  tab_id TEXT PRIMARY KEY NOT NULL,   -- → tabs.id
  selection TEXT NOT NULL             -- JSON
) STRICT""",
    'source_access': """\
-- How to reach a source. The secrets are in clear.
CREATE TABLE IF NOT EXISTS source_access (
  source_id INTEGER PRIMARY KEY,      -- given by the caller
  host     TEXT NOT NULL,             -- the server these credentials were given for
  auth     TEXT,                      -- JSON object, secret. NULL: none
  headers  TEXT,                      -- JSON object, secret. NULL: none
  settings TEXT                       -- JSON object, not secret. NULL: none
) STRICT""",
    'scans': """\
-- AUTOINCREMENT: an id is never handed out twice.
CREATE TABLE IF NOT EXISTS scans (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id INTEGER NOT NULL,         -- given by the caller
  started_at  INTEGER NOT NULL,       -- unix ms
  finished_at INTEGER,                -- unix ms. NULL: running, or interrupted
  result TEXT,                        -- JSON object. NULL: not finished, or failed
  error  TEXT                         -- why it failed. NULL: it did not
) STRICT;
CREATE INDEX IF NOT EXISTS scans_source ON scans(source_id)""",
    'missing_files': """\
-- The files missing now. One found again has no row.
CREATE TABLE IF NOT EXISTS missing_files (
  source_id INTEGER NOT NULL,         -- given by the caller
  file_id   INTEGER NOT NULL,         -- given by the caller
  PRIMARY KEY (source_id, file_id)
) STRICT, WITHOUT ROWID""",
}


def _refuse(path, version: int, has_objects: bool) -> FileVersionError:
    if not has_objects:
        return FileVersionError(f"{path}: it is empty and was opened without create")
    return FileVersionError(f"{path}: its format is not the one of this code (version {LAYOUT_VERSION}), "
                            "and is not upgraded here")


def _file(tables: dict[str, str]):
    # There is no upgrade step: a file of another version is refused.
    return table_file('project.db', UserVersion(LAYOUT_VERSION, _refuse), tables,
                      # a removed secret is overwritten, not only forgotten
                      connection_pragmas=("PRAGMA secure_delete = ON",))


PROJECT_FILE = _file(TABLES)


def create_project_db(path, name: str, description: str = '', *, check_same_thread: bool = False) -> sqlite3.Connection:
    """Make a new project.db, whole or not at all, and open it.

    Raises `WriteError` for an invalid name or description, `FileExistsError` for a file that is already a project."""
    check_project(name, description)
    project_id = secrets.token_hex(16)

    def create(conn):
        # a temporary table carries the values into the script that makes the tables, in its transaction
        conn.execute("CREATE TEMP TABLE new_project (id, name, description)")
        conn.execute("INSERT INTO new_project VALUES (?, ?, ?)", (project_id, name, description))
        tables.create(conn)
        conn.execute("DROP TABLE new_project")

    insert = ("INSERT INTO project SELECT * FROM temp.new_project "
              "WHERE NOT EXISTS (SELECT 1 FROM project)")   # another connection may have made the file meanwhile
    tables = _file({**TABLES, 'project': f"{TABLES['project']};\n{insert}"})
    conn = open_conn(replace(tables, create=create), path, CREATE, check_same_thread=check_same_thread)
    if conn.execute("SELECT id FROM project").fetchone() != (project_id,):
        conn.close()
        raise FileExistsError(f"{path}: it is already a project")
    return conn


def open_project_db(path, *, readonly: bool = False, check: bool = False,
                    check_same_thread: bool = False) -> sqlite3.Connection:
    """Open project.db. It never makes a file: see `create_project_db`.

    - `readonly=True`: the connection cannot write.
    - `check=True`: runs `quick_check` first, a full read of the file.

    Raises `FileVersionError` for a file of another version, `DamagedFileError` for a file that lacks
    a table, or that `check` finds corrupt. A file that SQLite cannot read at all raises `sqlite3.DatabaseError`."""
    return open_conn(PROJECT_FILE, path, READ_ONLY if readonly else READ_WRITE, check=check,
                     check_same_thread=check_same_thread)
