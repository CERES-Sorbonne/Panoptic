"""Scan bookkeeping in project.db (opti/02-storage.md §3, note 04).

data.db holds the current facts about files (`file_paths.status`, `size`, `mtime`,
`folders.status`); the history of the scans that found them is app state and lives here.
Ids of data.db rows (`source_id`, `folder_id`, `path_id`, `old_file_id`) are plain integers:
there is no foreign key across files.

The functions take a cursor inside a transaction the caller opens (`ProjectDB` opens one
per call) or, for reads, a connection.
"""
import json
import sqlite3
import time

SCANS_SQL = """
CREATE TABLE IF NOT EXISTS scans (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id INTEGER NOT NULL,         -- data.db file_sources.id
  folder_id INTEGER,                  -- data.db folders.id, the scope. NULL: the whole source
  mode INTEGER NOT NULL,              -- 0 rescan folders, 1 rescan files, 2 failed read
  started_at INTEGER NOT NULL,        -- unix ms
  finished_at INTEGER,                -- unix ms. NULL: running or interrupted
  new_count INTEGER, missing_count INTEGER, changed_count INTEGER, back_count INTEGER
) STRICT;
"""

# Changed paths (same location, new hash) waiting for a choice. Rebuilt for its scope by each
# rescan of files (mode 1).
PENDING_CHANGES_SQL = """
CREATE TABLE IF NOT EXISTS pending_changes (
  id INTEGER PRIMARY KEY,
  scan_id INTEGER NOT NULL,           -- scans.id
  path_id INTEGER NOT NULL,           -- data.db file_paths.id, already pointing to the new file
  old_file_id INTEGER NOT NULL,       -- data.db files.id, the file before the change
  decision INTEGER                    -- NULL open, 0 values follow, 1 new picture
) STRICT;
CREATE INDEX IF NOT EXISTS pending_changes_path ON pending_changes(path_id);
"""

# The scans that last set a path's status and that found it as new.
PATH_SCANS_SQL = """
CREATE TABLE IF NOT EXISTS path_scans (
  path_id INTEGER PRIMARY KEY,        -- data.db file_paths.id
  added_scan_id INTEGER,              -- scans.id, the scan that found it as new
  status_scan_id INTEGER              -- scans.id, the scan or failed read that set its status
) STRICT;
CREATE INDEX IF NOT EXISTS path_scans_added ON path_scans(added_scan_id);
"""

FOLDER_SCANS_SQL = """
CREATE TABLE IF NOT EXISTS folder_scans (
  folder_id INTEGER PRIMARY KEY,      -- data.db folders.id
  status_scan_id INTEGER              -- scans.id, the scan that set its status
) STRICT;
"""

TABLES = {
    'scans': SCANS_SQL,
    'pending_changes': PENDING_CHANGES_SQL,
    'path_scans': PATH_SCANS_SQL,
    'folder_scans': FOLDER_SCANS_SQL,
}

SCAN_COLUMNS = ('id', 'source_id', 'folder_id', 'mode', 'started_at', 'finished_at',
                'new_count', 'missing_count', 'changed_count', 'back_count')
PENDING_CHANGE_COLUMNS = ('id', 'scan_id', 'path_id', 'old_file_id', 'decision')
_PATH_FIELDS = ('added_scan_id', 'status_scan_id')


def create_tables(conn: sqlite3.Connection) -> None:
    for sql in TABLES.values():
        conn.executescript(sql)


def _now_ms() -> int:
    return int(time.time() * 1000)


# --- writes --------------------------------------------------------------------------------------

def start_scan(cur, source_id: int, mode: int, folder_id: int | None = None,
               started_at: int | None = None) -> int:
    """Insert a `scans` row and return its id."""
    return cur.execute(
        "INSERT INTO scans (source_id, folder_id, mode, started_at) VALUES (?, ?, ?, ?) RETURNING id",
        (source_id, folder_id, mode, started_at if started_at is not None else _now_ms())
    ).fetchone()[0]


def finish_scan(cur, scan_id: int, finished_at: int | None = None, new_count=None,
                missing_count=None, changed_count=None, back_count=None) -> None:
    cur.execute(
        "UPDATE scans SET finished_at = ?, new_count = ?, missing_count = ?, changed_count = ?, "
        "back_count = ? WHERE id = ?",
        (finished_at if finished_at is not None else _now_ms(), new_count, missing_count,
         changed_count, back_count, scan_id))


def replace_pending_changes(cur, scan_id: int, scope_path_ids, changes) -> None:
    """Rebuild `pending_changes` for the paths of a rescan's scope: `changes` is a list of
    `(path_id, old_file_id)`, open (no decision yet)."""
    cur.execute("DELETE FROM pending_changes WHERE path_id IN (SELECT value FROM json_each(?))",
                (json.dumps(list(scope_path_ids)),))
    cur.executemany("INSERT INTO pending_changes (scan_id, path_id, old_file_id, decision) "
                    "VALUES (?, ?, ?, NULL)", [(scan_id, p, f) for p, f in changes])


def decide_pending_change(cur, change_id: int, decision: int | None) -> None:
    cur.execute("UPDATE pending_changes SET decision = ? WHERE id = ?", (decision, change_id))


def set_path_scans(cur, paths: dict) -> None:
    """`paths` maps a path id to the fields to set (`added_scan_id`, `status_scan_id`); a field
    left out keeps its value."""
    for path_id, fields in paths.items():
        unknown = set(fields) - set(_PATH_FIELDS)
        if unknown:
            raise ValueError(f"path_scans: unknown fields {sorted(unknown)}")
        cur.execute("INSERT OR IGNORE INTO path_scans (path_id) VALUES (?)", (path_id,))
        for name, value in fields.items():
            cur.execute(f"UPDATE path_scans SET {name} = ? WHERE path_id = ?", (value, path_id))


def set_folder_scans(cur, folders: dict) -> None:
    """`folders` maps a folder id to the scan that set its status."""
    cur.executemany(
        "INSERT INTO folder_scans (folder_id, status_scan_id) VALUES (?, ?) "
        "ON CONFLICT (folder_id) DO UPDATE SET status_scan_id = excluded.status_scan_id",
        list(folders.items()))


# --- reads ---------------------------------------------------------------------------------------

def _dicts(columns, rows) -> list[dict]:
    return [dict(zip(columns, r)) for r in rows]


def scans(conn) -> list[dict]:
    return _dicts(SCAN_COLUMNS, conn.execute(
        f"SELECT {', '.join(SCAN_COLUMNS)} FROM scans ORDER BY id").fetchall())


def pending_changes(conn, open_only: bool = False) -> list[dict]:
    where = " WHERE decision IS NULL" if open_only else ""
    return _dicts(PENDING_CHANGE_COLUMNS, conn.execute(
        f"SELECT {', '.join(PENDING_CHANGE_COLUMNS)} FROM pending_changes{where} ORDER BY id").fetchall())


def pending_old_file_ids(conn) -> set[int]:
    """The old files of every pending change, decided or not: compaction keeps them."""
    return {r[0] for r in conn.execute("SELECT old_file_id FROM pending_changes")}


def path_scans(conn) -> dict[int, dict]:
    return {r[0]: {'added_scan_id': r[1], 'status_scan_id': r[2]} for r in conn.execute(
        "SELECT path_id, added_scan_id, status_scan_id FROM path_scans")}


def paths_added_by(conn, scan_id: int) -> list[int]:
    return [r[0] for r in conn.execute(
        "SELECT path_id FROM path_scans WHERE added_scan_id = ? ORDER BY path_id", (scan_id,))]


def folder_scans(conn) -> dict[int, int | None]:
    return dict(conn.execute("SELECT folder_id, status_scan_id FROM folder_scans").fetchall())
