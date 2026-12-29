"""The tables of project.db (`TABLES`) and how the file is opened or created."""
import sqlite3

from panoptic_db.sqlite import CREATE, READ_ONLY, READ_WRITE, UserVersion, open_conn, table_file

# The versions 1 to 3 were those of an older format, which this code does not open.
LAYOUT_VERSION = 4

# The only definition of the tables.
TABLES = {
    'project': """\
-- One row, made with the file.
CREATE TABLE IF NOT EXISTS project (
  id   TEXT NOT NULL,                 -- random, never changed
  name TEXT,
  description TEXT
) STRICT;
INSERT INTO project (id) SELECT lower(hex(randomblob(16))) WHERE NOT EXISTS (SELECT 1 FROM project)""",
    'flags': """\
-- Work still to do. A row: the flag is on.
CREATE TABLE IF NOT EXISTS flags (name TEXT PRIMARY KEY NOT NULL) STRICT, WITHOUT ROWID""",
    'tabs': """\
CREATE TABLE IF NOT EXISTS tabs (
  id TEXT PRIMARY KEY NOT NULL,       -- chosen by the interface
  user_id TEXT NOT NULL,              -- → users.id of panoptic.db
  state TEXT NOT NULL,                -- JSON
  selection TEXT                      -- JSON. NULL: none
) STRICT;
CREATE INDEX IF NOT EXISTS tabs_user ON tabs(user_id)""",
    'settings': """\
CREATE TABLE IF NOT EXISTS settings (
  owner TEXT NOT NULL,                -- a user id, 'plugin.<name>' or 'system'
  key   TEXT NOT NULL,
  value TEXT NOT NULL,                -- JSON
  PRIMARY KEY (owner, key)
) STRICT""",
    'source_access': """\
-- How to reach a source that needs it. The secrets are in clear.
CREATE TABLE IF NOT EXISTS source_access (
  source_id INTEGER PRIMARY KEY,      -- → file_sources.id of data.db
  host     TEXT NOT NULL,             -- the server these credentials were given for
  auth     TEXT,                      -- JSON object: type, token, or username and password. NULL: none
  headers  TEXT,                      -- JSON object: extra headers, which can hold a key too
  settings TEXT                       -- JSON object: what is not secret: delay, SSL check, proxy...
) STRICT""",
    'scans': """\
CREATE TABLE IF NOT EXISTS scans (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id INTEGER NOT NULL,         -- → file_sources.id of data.db
  started_at  INTEGER NOT NULL,       -- unix ms
  finished_at INTEGER,                -- unix ms. NULL: running, or interrupted
  error TEXT,                         -- why the scan failed. NULL: it did not
  -- files. NULL: not known
  found    INTEGER,                   -- new ones to import
  imported INTEGER,
  failed   INTEGER,
  missing  INTEGER,                   -- in data.db, no longer on the disk
  skipped  INTEGER,                   -- left out: deleted in Panoptic
  unread_folders INTEGER
) STRICT;
CREATE INDEX IF NOT EXISTS scans_source ON scans(source_id)""",
}

# There is no upgrade step: a file of another version is refused.
PROJECT_FILE = table_file('project.db', UserVersion(LAYOUT_VERSION), TABLES)


def open_project_db(path, *, create: bool = True, readonly: bool = False, check: bool = False,
                    check_same_thread: bool = False) -> sqlite3.Connection:
    """Open project.db, creating it when it is new.

    - `create=False`: never makes a file.
    - `readonly=True`: the connection cannot write.
    - `check=True`: runs `quick_check` first, a full read of the file.

    Raises `FileVersionError` for a file of another version, `DamagedFileError` for a file that is
    corrupt or lacks a table."""
    mode = READ_ONLY if readonly else CREATE if create else READ_WRITE
    return open_conn(PROJECT_FILE, path, mode, check=check, check_same_thread=check_same_thread)
