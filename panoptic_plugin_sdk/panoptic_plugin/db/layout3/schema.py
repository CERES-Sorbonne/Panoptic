# Copied from panoptic_back/panoptic/core/databases/layout3/schema.py by tools/sync_layout3.py.
# Do not edit: change the backend module, then run the tool.
"""data.db layout 6 (module name kept from layout 3): schema, settings, open / create / refuse, transactions.

The source of truth is opti/01-sqlite-layout.md: §1 (platform requirements), §3 (file
settings, connection settings, tables). `DDL` below is the SQL block of §3 copied verbatim.

Connections use `isolation_level=None`: Python's sqlite3 then never opens or commits a
transaction by itself, and every transaction is explicit (`write_transaction`,
`read_transaction`).
"""
import json
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from . import table_ids

LAYOUT_VERSION = 6
# Layout 5 is layout 6 under the old names (images, files, instance_images, image_values…):
# opened files of version 5 are renamed in place (`upgrade_5_to_6`).
PREVIOUS_LAYOUT_VERSION = 5
MIN_SQLITE_VERSION = (3, 37, 0)

# Set once, when the file is created. `page_size` must come before the first table and before
# WAL mode (a WAL file cannot change its page size). `user_version` is set last, inside the
# creating transaction (see `_create`).
FILE_PRAGMAS = (
    "PRAGMA page_size = 8192",
    "PRAGMA journal_mode = WAL",
)

# Set by every connection: SQLite does not store them. `busy_timeout` comes first so that the
# rest of the open already waits for a lock instead of failing.
CONNECTION_PRAGMAS = (
    "PRAGMA busy_timeout = 5000",
    "PRAGMA synchronous = NORMAL",
    "PRAGMA mmap_size = 1073741824",
    "PRAGMA temp_store = MEMORY",
    # 64 MiB of page cache (the default is 2 MiB): large writes (a folder delete, a tag list
    # undo) touch the table and its indexes in scattered order and re-read evicted pages
    "PRAGMA cache_size = -65536",
)

# 01 §3, "Tables", verbatim.
DDL = """\
-- Identity: file (content), path (location), instance (sample). Note 03.
-- AUTOINCREMENT on every table whose ids other rows or the engine refer to: an id is never
-- reused, so it can be the engine slot (note 05 §2) and an undo can re-insert a row with its
-- old id.

CREATE TABLE files (
  id   INTEGER PRIMARY KEY AUTOINCREMENT,
  kind INTEGER NOT NULL,              -- 1 image. Other content types are appended later
  hash BLOB NOT NULL UNIQUE,          -- first byte names the hash algorithm, then the digest
  size INTEGER NOT NULL,              -- bytes
  sequence INTEGER NOT NULL
) STRICT;
CREATE INDEX files_seq ON files(sequence);

CREATE TABLE file_paths (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  folder_id INTEGER NOT NULL,         -- → folders.id
  file_id  INTEGER NOT NULL,         -- → files.id
  name  TEXT NOT NULL,
  size  INTEGER NOT NULL,             -- size and mtime as of the last hash
  mtime INTEGER NOT NULL,             -- unix ms
  created_at INTEGER NOT NULL,        -- unix ms, when a scan added it
  status INTEGER NOT NULL,            -- 0 present, 1 missing. The path is also missing when
                                      -- any parent folder is
  status_scan_id INTEGER,             -- → scans.id, the scan or failed read that set the status
  added_scan_id  INTEGER,             -- → scans.id, the scan that found it as new
  sequence INTEGER NOT NULL
) STRICT;
CREATE UNIQUE INDEX file_paths_location ON file_paths(folder_id, name);   -- the rescan join
CREATE INDEX file_paths_file ON file_paths(file_id);
CREATE INDEX file_paths_added   ON file_paths(added_scan_id);              -- the report's new list
CREATE  INDEX file_paths_missing ON file_paths(folder_id) WHERE status = 1; -- the report's missing list
CREATE INDEX file_paths_seq     ON file_paths(sequence);

CREATE TABLE instances (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT NOT NULL UNIQUE,           -- the user's id, one key space per project
  sequence INTEGER NOT NULL           -- also stamped when its file list changes
) STRICT;
CREATE INDEX instances_seq ON instances(sequence);

-- The files of an instance, in the order the UI shows them. Owned by the instance: written
-- whole with it and synced through its `sequence` (§3 notes), so no sequence of its own.
-- No rows: the instance was never resolved to a picture.
CREATE TABLE instance_files (
  instance_id INTEGER NOT NULL,       -- → instances.id
  position    INTEGER NOT NULL,       -- 0, 1, 2… with no gap: the official order
  file_id    INTEGER NOT NULL,       -- → files.id, the truth
  path_id     INTEGER,                -- → file_paths.id, a location hint for this file. NULL: no path
  PRIMARY KEY (instance_id, position)
) STRICT, WITHOUT ROWID;
CREATE UNIQUE INDEX instance_files_file ON instance_files(file_id, instance_id);
                                      -- re-pointing on a content change; a file once per instance
CREATE INDEX instance_files_path ON instance_files(path_id) WHERE path_id IS NOT NULL;
                                      -- re-pointing when a path goes

-- Subimages: rectangles of an image file, each an entity with its own id (§3 notes). They take the
-- file properties: their values are in subimage_values / subimage_tag_values. Written through
-- commits, logged, undoable. A project with no subimage has empty subimage tables.
CREATE TABLE subimages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  file_id INTEGER NOT NULL,          -- → files.id, the parent file (kind image). Never changes
  x0 INTEGER NOT NULL, y0 INTEGER NOT NULL, -- 0..10000, 1/10000 of the EXIF-rotated frame (§3 notes)
  x1 INTEGER NOT NULL, y1 INTEGER NOT NULL,
  sequence INTEGER NOT NULL
) STRICT;
CREATE INDEX subimages_file ON subimages(file_id);         -- a file's subimages: overlays, purge
CREATE INDEX subimages_seq   ON subimages(sequence);

-- Locations. A folder stores a name and a parent, not a path: a move or relink is one row.
CREATE TABLE file_sources (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dtype TEXT NOT NULL, name TEXT,
  root_url TEXT NOT NULL,             -- folder paths are relative to it: a relink is one write
  excludes TEXT,                      -- JSON list of relative paths removed from the project
  metadata TEXT,                      -- JSON, read once at open
  sequence INTEGER NOT NULL
) STRICT;

CREATE TABLE folders (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id INTEGER NOT NULL,         -- → file_sources.id
  parent INTEGER,                     -- → folders.id. NULL: the source's root folder
  name TEXT NOT NULL,                 -- '' for the root. Path = root_url + names down from the root
  status INTEGER NOT NULL,            -- 0 present, 1 missing. Its subfolders and paths are missing too
  status_scan_id INTEGER,             -- → scans.id
  sequence INTEGER NOT NULL
) STRICT;
CREATE UNIQUE INDEX folders_location ON folders(parent, name);
CREATE UNIQUE INDEX folders_root ON folders(source_id) WHERE parent IS NULL;  -- one root per source
CREATE INDEX folders_seq ON folders(sequence);

-- Scan results (note 04). Observed state: sequenced, not in entity_log, never tombstoned.
-- Small: a reader re-reads both whole when one has a row newer than its sequence.
CREATE TABLE scans (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id INTEGER NOT NULL,         -- → file_sources.id
  folder_id INTEGER,                  -- → folders.id, the scope. NULL: the whole source
  mode INTEGER NOT NULL,              -- 0 rescan folders, 1 rescan files, 2 failed read
  started_at INTEGER NOT NULL,        -- unix ms
  finished_at INTEGER,                -- unix ms. NULL: running or interrupted
  new_count INTEGER, missing_count INTEGER, changed_count INTEGER, back_count INTEGER,
  sequence INTEGER NOT NULL
) STRICT;

-- Changed paths (same location, new hash) waiting for a choice. Rebuilt for its scope by each
-- rescan of files (mode 1), which writes a `scans` row in the same transaction. No AUTOINCREMENT:
-- nothing refers to a pending change by id across rebuilds.
CREATE TABLE pending_changes (
  id INTEGER PRIMARY KEY,
  scan_id INTEGER NOT NULL,           -- → scans.id
  path_id INTEGER NOT NULL,           -- → file_paths.id, already pointing to the new file
  old_file_id INTEGER NOT NULL,      -- → files.id, the file before the change
  decision INTEGER,                   -- NULL open, 0 values follow, 1 new picture
  sequence INTEGER NOT NULL
) STRICT;

-- Schema: small tables, results of entity_log like the values. No `operation` column
-- (deletions go to `tombstones`) and no `commit_id` (the last commit of a row is in entity_log).
CREATE TABLE property_groups (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, sequence INTEGER NOT NULL
) STRICT;

CREATE TABLE properties (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dtype TEXT,                         -- the property type (§4)
  mode TEXT,                          -- 'file' (files and subimages) or 'instance'
  name TEXT, access TEXT,
  tag_list_id INTEGER,                -- → tag_lists.id, for tag, multi_tags, weighted_multi_tags
  system_key TEXT,                    -- set for a system property (width, height, EXIF, sets…)
  property_group_id INTEGER,          -- → property_groups.id
  sequence INTEGER NOT NULL
) STRICT;

CREATE TABLE tag_lists (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, sequence INTEGER NOT NULL
) STRICT;

CREATE TABLE tags (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  list_id INTEGER,                    -- → tag_lists.id
  parents TEXT,                       -- JSON array of tag ids
  value TEXT, color INTEGER, sequence INTEGER NOT NULL,
  born INTEGER NOT NULL DEFAULT 0     -- sequence it was created or last came back at (a
                                      -- rename keeps it): its cells are re-sent from there
) STRICT;
-- Dead tags whose hidden rows `vacuum` removed: their rows come back from the log when they do.
CREATE TABLE vacuumed_tags (tag_id INTEGER PRIMARY KEY) STRICT;
-- What the resolver leaves out after an undo or redo (§3 notes, replay order): a folder, file
-- or instance image alive by its own log that hangs on a folder, source or image not shown,
-- and a tag parent link cut by the cycle rule. One row per link, so that the row is resolved
-- again when its owner changes. Not logged: the log and the rules give it back.
CREATE TABLE hidden_links (
  owner_table INTEGER NOT NULL,       -- 12 folder, 13 source, 14 image, 22 tag (the cut parent)
  owner_id    INTEGER NOT NULL,
  table_id    INTEGER NOT NULL,       -- 10 instance, 11 file, 12 folder, 22 tag
  id          INTEGER NOT NULL,
  PRIMARY KEY (owner_table, owner_id, table_id, id)
) STRICT, WITHOUT ROWID;
CREATE INDEX hidden_links_row ON hidden_links(table_id, id);

-- History (§7, and §6 for the entity_log options) and the sequence counter.
-- Row 0 is the baseline (§7 rule 11): inserted when data.db is created, with source
-- 'baseline', active 1, redoable 0, undoable 0, author NULL. The three set properties and
-- their tag lists (§3 notes, sets) are created in the same transaction, logged under commit 0.
CREATE TABLE commits (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  group_id INTEGER,                   -- commits undone and redone as one
  source TEXT NOT NULL,               -- who wrote it: ui, import, scan, review, relink, plugin:<name>, or baseline
  timestamp INTEGER NOT NULL,         -- unix ms, UTC
  active INTEGER NOT NULL,            -- 0 once undone
  redoable INTEGER NOT NULL,          -- 1 while an undone commit can be redone; a new commit clears it
  undoable INTEGER NOT NULL,          -- 1; 0 for the baseline and while compaction folds it (§7
                                      -- rule 11); 2 for an open plugin commit (§7 rule 10)
  author TEXT                         -- the user
) STRICT;
CREATE INDEX commits_undo ON commits(author, id) WHERE active = 1 AND undoable = 1;  -- undo's pick
CREATE INDEX commits_redo ON commits(author, id) WHERE active = 0 AND redoable = 1;  -- redo, redo clear

-- One row per entity a commit touched. The entity is (table_id, k1, k2, k3): the table ids
-- and key order of the tombstones (§3, table ids). WITHOUT ROWID: the key is stored once.
CREATE TABLE entity_log (
  table_id  INTEGER NOT NULL,         -- §3, table ids
  k1        INTEGER NOT NULL,
  k2        INTEGER NOT NULL DEFAULT 0,   -- 0: not part of this key (ids start at 1)
  k3        INTEGER NOT NULL DEFAULT 0,   -- tag_id for the tag tables (4, 5, 7), else 0
  commit_id INTEGER NOT NULL,         -- → commits.id
  op        INTEGER NOT NULL,         -- 1 create, 2 update, 3 delete
  value     ANY,                      -- value tables (1, 2, 6): the value as in *_values.
                                      -- tag tables (4, 5, 7): the weight, NULL for multi_tags.
                                      -- NULL for a delete and for every other table
  changes   TEXT,                     -- other entities: JSON object of the fields set.
                                      -- NULL for values, tags and deletes
  PRIMARY KEY (table_id, k1, k2, k3, commit_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX entity_log_commit ON entity_log(commit_id);              -- a commit's rows: undo
CREATE INDEX entity_log_tag    ON entity_log(k3) WHERE k3 > 0;        -- a tag's rows: tag undelete
CREATE INDEX entity_log_hash   ON entity_log(json_extract(changes, '$.hash'))
  WHERE table_id = 14;                                                 -- a purged file by hash: revive

CREATE TABLE sequence (id INTEGER NOT NULL) STRICT;   -- one row: the last sequence handed out (§7)
INSERT INTO sequence (id) VALUES (0);

CREATE TABLE baseline (               -- one row: how far commit 0 reaches (§7 rule 11)
  horizon INTEGER NOT NULL,           -- the last commit folded into commit 0
  pending INTEGER                     -- the horizon of a compaction under way, else NULL
) STRICT;
INSERT INTO baseline (horizon, pending) VALUES (0, NULL);

-- User values, live rows only, on files, instances and subimages (no user path values,
-- note 03 §6). Property first in the key: one column = one contiguous range of one B-tree.
-- A 'file' property has its file cells in file_* and its subimage cells in subimage_*.
CREATE TABLE file_values (
  property_id INTEGER NOT NULL,       -- → properties.id
  file_id    INTEGER NOT NULL,       -- → files.id
  value       ANY NOT NULL,           -- native INTEGER | REAL | TEXT (§4)
  sequence    INTEGER NOT NULL,
  PRIMARY KEY (property_id, file_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX file_values_seq ON file_values(sequence);

CREATE TABLE instance_values (
  property_id INTEGER NOT NULL,
  instance_id INTEGER NOT NULL,       -- → instances.id
  value       ANY NOT NULL,
  sequence    INTEGER NOT NULL,
  PRIMARY KEY (property_id, instance_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX instance_values_seq ON instance_values(sequence);

CREATE TABLE subimage_values (
  property_id INTEGER NOT NULL,       -- → properties.id, a 'file' property
  subimage_id INTEGER NOT NULL,       -- → subimages.id
  value       ANY NOT NULL,
  sequence    INTEGER NOT NULL,
  PRIMARY KEY (property_id, subimage_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX subimage_values_seq ON subimage_values(sequence);

-- multi_tags, weighted_multi_tags and sets: one row per (entity, tag), property first. A `tag`
-- cell holds one tag: it is a plain value (the tag id) in the value tables above (§4).
-- The `tag_id` index serves tag deletes and set members (§3 notes, sets).
CREATE TABLE file_tag_values (
  property_id INTEGER NOT NULL,
  file_id    INTEGER NOT NULL,       -- → files.id
  tag_id      INTEGER NOT NULL,       -- → tags.id
  sequence    INTEGER NOT NULL,
  weight      REAL,                   -- 0..1 for weighted_multi_tags, NULL for multi_tags
  PRIMARY KEY (property_id, file_id, tag_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX file_tag_values_tag ON file_tag_values(tag_id);
CREATE INDEX file_tag_values_seq ON file_tag_values(sequence);

CREATE TABLE instance_tag_values (
  property_id INTEGER NOT NULL,
  instance_id INTEGER NOT NULL,
  tag_id      INTEGER NOT NULL,
  sequence    INTEGER NOT NULL,
  weight      REAL,
  PRIMARY KEY (property_id, instance_id, tag_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX instance_tag_values_tag ON instance_tag_values(tag_id);
CREATE INDEX instance_tag_values_seq ON instance_tag_values(sequence);

CREATE TABLE subimage_tag_values (
  property_id INTEGER NOT NULL,
  subimage_id INTEGER NOT NULL,
  tag_id      INTEGER NOT NULL,
  sequence    INTEGER NOT NULL,
  weight      REAL,
  PRIMARY KEY (property_id, subimage_id, tag_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX subimage_tag_values_tag ON subimage_tag_values(tag_id);
CREATE INDEX subimage_tag_values_seq ON subimage_tag_values(sequence);

-- Deletions, for delta sync only. `table_id` names the source table and k1..k3 hold its key
-- (ids and key order in §3, table ids). A key can appear more than once (deleted, set again,
-- deleted again), so no primary key. Deleted at project open and below the store's
-- sequence (§2).
CREATE TABLE tombstones (
  table_id INTEGER NOT NULL, k1 INTEGER NOT NULL,
  k2 INTEGER NOT NULL DEFAULT 0, k3 INTEGER NOT NULL DEFAULT 0,   -- 0: not part of the key
  sequence INTEGER NOT NULL
) STRICT;
CREATE INDEX tombstones_seq ON tombstones(sequence);
"""

# 01 §3 (comment above `commits`): row 0 is the baseline, inserted when the file is created.
BASELINE_COMMIT_SQL = (
    "INSERT INTO commits (id, group_id, source, timestamp, active, redoable, undoable, author) "
    "VALUES (0, NULL, 'baseline', ?, 1, 0, 0, NULL)"
)


# The set system properties created with the file (01 §3 notes, sets): system_key -> the
# property's name and its tag list's name.
SET_PROPERTY_NAMES = {
    table_ids.SYSTEM_KEY_INSTANCE_SETS: 'Instance sets',
    table_ids.SYSTEM_KEY_FILE_SETS: 'Image sets',
    table_ids.SYSTEM_KEY_SUBIMAGE_SETS: 'Subimage sets',
}


def create_set_properties(conn: sqlite3.Connection) -> dict[str, int]:
    """Create the three set tag lists and set properties under commit 0 (01 §3 notes, sets),
    with AUTOINCREMENT ids. Used only by the deferred v2 migration / layout 3 upgrade (step 7:
    new files use `create_system_rows`, fixed ids).

    Runs inside the creating transaction, after the baseline commit row. Takes one sequence
    (01 §7 writer rule 1) and stamps every row with it; logs each row as `op` 1 under commit 0
    with `changes` = every column but `id` and `sequence` (01 §3, history), in the field order
    of `table_ids.TABLES`, as the writer logs schema entities. Ids come from AUTOINCREMENT.
    Written directly, not through `Writer`: the writer needs an opened file and makes a commit
    of its own. Returns system_key -> property id.
    """
    seq = conn.execute("UPDATE sequence SET id = id + 1 RETURNING id").fetchall()[0][0]
    out = {}
    for system_key, name in SET_PROPERTY_NAMES.items():
        mode = table_ids.SET_SYSTEM_KEYS[system_key][0]
        list_id = conn.execute("INSERT INTO tag_lists (name, sequence) VALUES (?, ?) RETURNING id",
                               (name, seq)).fetchall()[0][0]
        _log_create(conn, table_ids.TAG_LISTS, list_id, {'name': name})
        prop = {'dtype': table_ids.DTYPE_MULTI_TAGS, 'mode': mode, 'name': name, 'access': 'write',
                'tag_list_id': list_id, 'system_key': system_key, 'property_group_id': None}
        pid = conn.execute(
            "INSERT INTO properties (dtype, mode, name, access, tag_list_id, system_key, "
            "property_group_id, sequence) VALUES (?, ?, ?, ?, ?, ?, ?, ?) RETURNING id",
            (*prop.values(), seq)).fetchall()[0][0]
        _log_create(conn, table_ids.PROPERTIES, pid, prop)
        out[system_key] = pid
    return out


def create_system_rows(conn: sqlite3.Connection) -> list[int]:
    """Insert the system tag lists and properties missing from the file at their fixed ids
    (`table_ids.SYSTEM_PROPERTY_ROWS`, 01 §3 notes, reserved system ids), under commit 0.

    Runs inside the caller's transaction. One sequence for all the rows (rule 1), each logged
    as `op` 1 under commit 0 like the writer logs schema entities. Then `sqlite_sequence` of
    both tables is raised to RESERVED_MAX_ID, so AUTOINCREMENT hands out user ids above it.
    A reserved id held by another row raises `LayoutError` (a file made before the
    reservation). Returns the property ids inserted.
    """
    have_lists = {r[0]: r[1] for r in conn.execute(
        "SELECT id, name FROM tag_lists WHERE id <= ?", (table_ids.RESERVED_MAX_ID,))}
    have_props = {r[0]: r[1] for r in conn.execute(
        "SELECT id, system_key FROM properties WHERE id <= ?", (table_ids.RESERVED_MAX_ID,))}
    known = {p.id: p.system_key for p in table_ids.SYSTEM_PROPERTY_ROWS}
    stray = [pid for pid, key in have_props.items() if known.get(pid) != key]
    stray_lists = [lid for lid in have_lists if lid not in table_ids.SYSTEM_TAG_LISTS]
    if stray or stray_lists:
        raise LayoutError(
            f"reserved system ids are taken by other rows (properties {stray}, tag lists "
            f"{stray_lists}): a data.db made before the id reservation; migration to layout 5 "
            "not available yet")
    lists = [(i, n) for i, n in table_ids.SYSTEM_TAG_LISTS.items() if i not in have_lists]
    props = [p for p in table_ids.SYSTEM_PROPERTY_ROWS if p.id not in have_props]
    if lists or props:
        seq = conn.execute("UPDATE sequence SET id = id + 1 RETURNING id").fetchall()[0][0]
        for list_id, name in lists:
            conn.execute("INSERT INTO tag_lists (id, name, sequence) VALUES (?, ?, ?)",
                         (list_id, name, seq))
            _log_create(conn, table_ids.TAG_LISTS, list_id, {'name': name})
        for p in props:
            fields = {'dtype': p.dtype, 'mode': p.mode, 'name': p.name, 'access': p.access,
                      'tag_list_id': p.tag_list_id, 'system_key': p.system_key,
                      'property_group_id': None}
            conn.execute(
                "INSERT INTO properties (id, dtype, mode, name, access, tag_list_id, system_key, "
                "property_group_id, sequence) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (p.id, *fields.values(), seq))
            _log_create(conn, table_ids.PROPERTIES, p.id, fields)
    for table in ('properties', 'tag_lists'):   # sqlite_sequence has no unique key on name
        if conn.execute("UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = ?",
                        (table_ids.RESERVED_MAX_ID, table)).rowcount == 0:
            conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)",
                         (table, table_ids.RESERVED_MAX_ID))
    return [p.id for p in props]


def ensure_system_rows(conn: sqlite3.Connection) -> list[int]:
    """At project open: add the system rows a newer version defines and the file lacks
    (`create_system_rows`), in one transaction. Nothing is written when none is missing."""
    want = len(table_ids.SYSTEM_PROPERTY_ROWS) + len(table_ids.SYSTEM_TAG_LISTS)
    ids_p = [p.id for p in table_ids.SYSTEM_PROPERTY_ROWS]
    ids_l = list(table_ids.SYSTEM_TAG_LISTS)
    have = conn.execute(
        "SELECT (SELECT count(*) FROM properties WHERE id IN (SELECT value FROM json_each(?))) + "
        "(SELECT count(*) FROM tag_lists WHERE id IN (SELECT value FROM json_each(?))) + "
        "(SELECT count(*) FROM sqlite_sequence WHERE name IN ('properties', 'tag_lists') AND seq >= ?)",
        (json.dumps(ids_p), json.dumps(ids_l), table_ids.RESERVED_MAX_ID)).fetchone()[0]
    if have == want + 2:
        return []
    conn.execute("BEGIN IMMEDIATE")
    try:
        added = create_system_rows(conn)
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    return added


def _log_create(conn: sqlite3.Connection, table_id: int, row_id: int, fields: dict) -> None:
    changes = {f: fields[f] for f in table_ids.TABLES[table_id].fields}
    conn.execute(
        "INSERT INTO entity_log (table_id, k1, k2, k3, commit_id, op, value, changes) "
        "VALUES (?, ?, 0, 0, 0, ?, NULL, ?)",
        (table_id, row_id, table_ids.OP_CREATE,
         json.dumps(changes, separators=(',', ':'), ensure_ascii=False)))


class LayoutError(Exception):
    """data.db cannot be opened as this layout (LAYOUT_VERSION)."""


class SQLiteVersionError(LayoutError):
    """The SQLite library is older than 01 §1 allows."""

    def __init__(self, found: str):
        self.found = found
        need = '.'.join(map(str, MIN_SQLITE_VERSION))
        super().__init__(
            f"SQLite {found} is too old for data.db layout {LAYOUT_VERSION}: "
            f"SQLite {need} or later is needed (STRICT tables). Upgrade Python or its SQLite library."
        )


class LayoutVersionError(LayoutError):
    """The file is not of layout `LAYOUT_VERSION`.

    `found` is its `user_version`. `has_tables` tells a v2 data.db (`user_version` 0 with
    tables, among them `_version`) from an empty file opened with `create=False` or read-only.
    """

    def __init__(self, path, found: int, has_tables: bool):
        self.path = Path(path)
        self.found = found
        self.has_tables = has_tables
        if found == 0 and has_tables:
            why = "it has tables but no layout version (an older data.db format, to convert)"
        elif found == 0:
            why = "it is empty and was opened without create"
        else:
            why = f"its layout version is {found}"
        super().__init__(f"{self.path} is not a data.db of layout {LAYOUT_VERSION}: {why}")


def check_sqlite_version(conn: sqlite3.Connection) -> None:
    """Refuse a SQLite library older than 3.37 (01 §1), from `sqlite_version()`."""
    _check_version_text(conn.execute("SELECT sqlite_version()").fetchone()[0])


def _check_version_text(found: str) -> None:
    if _version_tuple(found) < MIN_SQLITE_VERSION:
        raise SQLiteVersionError(found)


def _version_tuple(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split('.')[:3])


def open_data_db(path, *, create: bool = True, readonly: bool = False,
                 check_same_thread: bool = False, sets: bool = True) -> sqlite3.Connection:
    """Open data.db as layout `LAYOUT_VERSION`, creating it when it is new.

    - `user_version` = `LAYOUT_VERSION`: opened.
    - `user_version` 0 and no schema object: a new file, created when `create` is true and the
      connection is not read-only.
    - `user_version` 5 (the same layout under its old names): renamed in place to 6 first
      (`upgrade_5_to_6`), unless the connection is read-only.
    - anything else: `LayoutVersionError` (a v2 file has `user_version` 0 and tables).

    `create=False` never makes a file: a missing file raises `sqlite3.OperationalError`.
    A read-only connection opens the file with `mode=ro`.
    A new file gets the system rows at their fixed ids (`create_system_rows`). `sets=False`
    leaves them out: only the deferred v2 migration uses it (`create_set_properties`).
    """
    path = Path(path)
    # The library Python is linked to, checked before connecting so that a refusal leaves no
    # empty file behind; check_sqlite_version below asks the connection itself.
    _check_version_text(sqlite3.sqlite_version)
    mode = 'ro' if readonly else ('rwc' if create else 'rw')
    conn = sqlite3.connect(f"{path.absolute().as_uri()}?mode={mode}", uri=True,
                           isolation_level=None, check_same_thread=check_same_thread)
    try:
        check_sqlite_version(conn)
        for pragma in CONNECTION_PRAGMAS:
            conn.execute(pragma)
        version, has_tables = _layout_state(conn)
        if version == 0 and not has_tables and create and not readonly:
            _create(conn, sets=sets)
            version, has_tables = _layout_state(conn)
        if version == PREVIOUS_LAYOUT_VERSION and not readonly:
            upgrade_5_to_6(conn)
            version, has_tables = _layout_state(conn)
        if version != LAYOUT_VERSION:
            raise LayoutVersionError(path, version, has_tables)
        if not readonly:
            add_tag_vacuum(conn)
            add_missing(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def _layout_state(conn: sqlite3.Connection) -> tuple[int, bool]:
    # One statement, so one snapshot: two separate reads could see a concurrent creator's
    # tables and not its user_version.
    version, objects = conn.execute(
        "SELECT (SELECT user_version FROM pragma_user_version), "
        "(SELECT count(*) FROM sqlite_master)").fetchone()
    return version, objects > 0


def _create(conn: sqlite3.Connection, sets: bool = True) -> None:
    """Create the layout in a new file, in one transaction.

    `user_version` is written last, in the same transaction as the tables: a crash leaves
    an empty file, never a half-made one. A second process creating the same file at the same
    time waits on `BEGIN IMMEDIATE`, then finds the file made and leaves it alone.
    """
    for pragma in FILE_PRAGMAS:
        _execute_retrying(conn, pragma)
    conn.execute("BEGIN IMMEDIATE")
    try:
        version, has_tables = _layout_state(conn)
        if version == 0 and not has_tables:
            # Not executescript: Python's executescript commits the open transaction first,
            # even with isolation_level=None (checked on Python 3.13).
            for statement in ddl_statements():
                conn.execute(statement)
            conn.execute(BASELINE_COMMIT_SQL, (now_ms(),))
            if sets:
                create_system_rows(conn)
            conn.execute(f"PRAGMA user_version = {LAYOUT_VERSION}")
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _execute_retrying(conn: sqlite3.Connection, sql: str, timeout: float = 5.0) -> None:
    """Run a statement that SQLite answers with "database is locked" without calling the busy
    handler: switching to WAL needs an exclusive lock, and fails at once while another
    connection opens the same new file. Retried for up to `timeout` seconds (busy_timeout)."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            conn.execute(sql)
            return
        except sqlite3.OperationalError as e:
            if 'locked' not in str(e) or time.monotonic() > deadline:
                raise
            time.sleep(0.005)


def ddl_statements(script: str = DDL) -> list[str]:
    """Split an SQL script into statements (comments may hold `;`: SQLite's own tokenizer,
    `sqlite3.complete_statement`, decides where a statement ends)."""
    statements, pending = [], ''
    for line in script.splitlines(keepends=True):
        pending += line
        if sqlite3.complete_statement(pending):
            statements.append(pending.strip())
            pending = ''
    if pending.strip() and not _only_comments(pending):
        raise ValueError(f"incomplete SQL statement: {pending.strip()[:80]}")
    return statements


def _only_comments(text: str) -> bool:
    return all(not line.strip() or line.strip().startswith('--') for line in text.splitlines())


def now_ms() -> int:
    """Unix ms, UTC (`commits.timestamp`, D11)."""
    return time.time_ns() // 1_000_000


@contextmanager
def write_transaction(conn: sqlite3.Connection):
    """One write: `BEGIN IMMEDIATE`, take one sequence, commit on exit (01 §7 writer rule 1).

    Yields `(cursor, seq)`; every row the write inserts or updates is stamped with `seq`.
    An exception rolls the whole write back, sequence included.
    """
    if conn.in_transaction:
        raise RuntimeError("write_transaction: a transaction is already open on this connection")
    cur = conn.cursor()
    cur.execute("BEGIN IMMEDIATE")
    try:
        # fetchall: the RETURNING statement is stepped to its end before anything else runs.
        seq = cur.execute("UPDATE sequence SET id = id + 1 RETURNING id").fetchall()[0][0]
        yield cur, seq
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")
    finally:
        cur.close()


@contextmanager
def read_transaction(conn: sqlite3.Connection):
    """One snapshot (01 §7 reader rule 1): `BEGIN`, then a first read that fixes the snapshot.

    Yields `(cursor, seq)`, `seq` being `sequence.id` in that snapshot: everything read through
    the transaction reflects the file exactly at `seq`, whatever other connections commit.
    """
    if conn.in_transaction:
        raise RuntimeError("read_transaction: a transaction is already open on this connection")
    cur = conn.cursor()
    cur.execute("BEGIN")
    try:
        # In WAL mode a deferred transaction takes its snapshot at its first read, not at BEGIN.
        seq = cur.execute("SELECT id FROM sequence").fetchall()[0][0]
        yield cur, seq
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        cur.close()


# --- user_version 5 -> 6: the rename of opti/sql-changes.md §6 step 1 ----------------------------

# (old table, new table, [(old column, new column), …]) in the order they run: `files` frees its
# name before `images` takes it; within a table, a column frees its name before another takes it.
_RENAMES_5_TO_6 = (
    ('files', 'file_paths', [('image_id', 'file_id')]),
    ('instance_images', 'instance_files', [('file_id', 'path_id'), ('image_id', 'file_id')]),
    ('subimages', 'subimages', [('image_id', 'file_id')]),
    ('pending_changes', 'pending_changes', [('file_id', 'path_id'), ('old_image_id', 'old_file_id')]),
    ('image_values', 'file_values', [('image_id', 'file_id')]),
    ('image_tag_values', 'file_tag_values', [('image_id', 'file_id')]),
)
# Logged field renames in `entity_log.changes`, per table id.
_LOG_FIELD_RENAMES_5_TO_6 = {
    table_ids.INSTANCES: {'images': 'files'},
    table_ids.FILE_PATHS: {'image_id': 'file_id'},
}


def upgrade_5_to_6(conn: sqlite3.Connection) -> None:
    """Rename a layout 5 data.db to the names of layout 6 in place, in one transaction.

    Tables and columns by ALTER TABLE RENAME, indexes dropped and made again under their new
    names, `images` rebuilt as `files` with `kind` = 1 (a STRICT table cannot take a NOT NULL
    column without a default, and the new file has none), its ids and AUTOINCREMENT counter
    kept. Stored names: `properties.mode` 'image' → 'file', `system_key` 'image_sets' →
    'file_sets'. The log is rewritten to the new field names: instance `images` → `files`,
    path `image_id` → `file_id`, file purges get `kind`: 1 first, property rows the new mode
    and system key. Nothing else changes: ids, sequences, table ids and tombstones stay.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == PREVIOUS_LAYOUT_VERSION:
            _rename_5_to_6(conn)
            conn.execute(f"PRAGMA user_version = {LAYOUT_VERSION}")
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def add_tag_vacuum(conn: sqlite3.Connection) -> None:
    """Give a layout 6 file made before them `tags.born` and `vacuumed_tags` (01 §3, hidden
    rows), in place; a file that has them is left as it is."""
    if any(r[1] == 'born' for r in conn.execute("PRAGMA table_info(tags)")):
        return
    own = not conn.in_transaction
    if own:
        conn.execute("BEGIN IMMEDIATE")
    try:
        if not any(r[1] == 'born' for r in conn.execute("PRAGMA table_info(tags)")):
            conn.execute("ALTER TABLE tags ADD COLUMN born INTEGER NOT NULL DEFAULT 0")
            conn.execute("CREATE TABLE IF NOT EXISTS vacuumed_tags (tag_id INTEGER PRIMARY KEY) STRICT")
        if own:
            conn.execute("COMMIT")
    except BaseException:
        if own and conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _missing(conn: sqlite3.Connection) -> list[str]:
    """The `CREATE TABLE` and `CREATE INDEX` statements of the DDL whose table or index the file
    lacks, in DDL order (a table before its indexes)."""
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'index')")}
    out = []
    for statement in ddl_statements():
        bare = ' '.join(line for line in statement.splitlines() if not line.lstrip().startswith('--'))
        words = bare.split()
        kind = next((w for w in ('TABLE', 'INDEX') if w in words[:3]), None)
        if kind is not None and words[words.index(kind) + 1] not in have:
            out.append(statement)
    return out


def _create_missing(conn: sqlite3.Connection) -> None:
    for statement in _missing(conn):
        conn.execute(statement)


def add_missing(conn: sqlite3.Connection) -> None:
    """Give a layout 6 file made before them the tables and indexes the DDL added since
    (`hidden_links`, `commits_undo`, `commits_redo`, `entity_log_hash`), in place; nothing is
    written when none is missing."""
    if not _missing(conn):
        return
    own = not conn.in_transaction
    if own:
        conn.execute("BEGIN IMMEDIATE")
    try:
        _create_missing(conn)
        if own:
            conn.execute("COMMIT")
    except BaseException:
        if own and conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _rename_5_to_6(conn: sqlite3.Connection) -> None:
    tables = [old for old, _new, _cols in _RENAMES_5_TO_6] + ['images']
    for (name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL AND tbl_name IN "
            "(SELECT value FROM json_each(?))", (json.dumps(tables),)).fetchall():
        conn.execute(f"DROP INDEX {name}")
    for old, new, columns in _RENAMES_5_TO_6:
        if old != new:
            conn.execute(f"ALTER TABLE {old} RENAME TO {new}")
        for a, b in columns:
            conn.execute(f"ALTER TABLE {new} RENAME COLUMN {a} TO {b}")
    row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'images'").fetchone()
    conn.execute("ALTER TABLE images RENAME TO images_v5")
    statements = ddl_statements()
    conn.execute(next(s for s in statements if s.lstrip().startswith('CREATE TABLE files (')
                      or '\nCREATE TABLE files (' in s))
    conn.execute("INSERT INTO files (id, kind, hash, size, sequence) "
                 f"SELECT id, {table_ids.KIND_IMAGE}, hash, size, sequence FROM images_v5")
    conn.execute("DROP TABLE images_v5")   # and its sqlite_sequence row
    if row is not None:   # the INSERT above made a row from the ids alive; purged ids count too
        conn.execute("DELETE FROM sqlite_sequence WHERE name = 'files'")
        conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('files', ?)", (row[0],))
    add_tag_vacuum(conn)
    _create_missing(conn)
    conn.execute("UPDATE properties SET mode = ? WHERE mode = ?",
                 (table_ids.MODE_FILE, table_ids.MODE_IMAGE_V5))
    conn.execute("UPDATE properties SET system_key = ? WHERE system_key = ?",
                 (table_ids.SYSTEM_KEY_FILE_SETS, table_ids.SYSTEM_KEY_IMAGE_SETS_V5))
    _rewrite_log_5_to_6(conn)


def _rewrite_log_5_to_6(conn: sqlite3.Connection) -> None:
    ids = (table_ids.INSTANCES, table_ids.FILE_PATHS, table_ids.FILES, table_ids.PROPERTIES)
    rows = conn.execute(
        "SELECT table_id, k1, k2, k3, commit_id, changes FROM entity_log WHERE changes IS NOT NULL "
        f"AND table_id IN {ids}").fetchall()
    updates = []
    for table_id, k1, k2, k3, commit_id, text in rows:
        changes = json.loads(text)
        if table_id == table_ids.FILES:
            new = {'kind': table_ids.KIND_IMAGE, **changes} if 'kind' not in changes else changes
        elif table_id == table_ids.PROPERTIES:
            new = dict(changes)
            if new.get('mode') == table_ids.MODE_IMAGE_V5:
                new['mode'] = table_ids.MODE_FILE
            if new.get('system_key') == table_ids.SYSTEM_KEY_IMAGE_SETS_V5:
                new['system_key'] = table_ids.SYSTEM_KEY_FILE_SETS
        else:
            names = _LOG_FIELD_RENAMES_5_TO_6[table_id]
            new = {names.get(k, k): v for k, v in changes.items()}
        if new != changes or list(new) != list(changes):
            updates.append((json.dumps(new, separators=(',', ':'), ensure_ascii=False),
                            table_id, k1, k2, k3, commit_id))
    conn.executemany("UPDATE entity_log SET changes = ? WHERE table_id = ? AND k1 = ? AND k2 = ? "
                     "AND k3 = ? AND commit_id = ?", updates)
