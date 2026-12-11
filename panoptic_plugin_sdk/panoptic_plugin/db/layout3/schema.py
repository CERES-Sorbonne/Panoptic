# Copied from panoptic_back/panoptic/core/databases/layout3/schema.py by tools/sync_layout3.py.
# Do not edit: change the backend module, then run the tool.
"""data.db layout 5 (module name kept from layout 3): schema, settings, open / create / refuse, transactions.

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

LAYOUT_VERSION = 5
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
)

# 01 §3, "Tables", verbatim.
DDL = """\
-- Identity: image (content), file (location), instance (sample). Note 03.
-- AUTOINCREMENT on every table whose ids other rows or the engine refer to: an id is never
-- reused, so it can be the engine slot (note 05 §2) and an undo can re-insert a row with its
-- old id.

CREATE TABLE images (
  id   INTEGER PRIMARY KEY AUTOINCREMENT,
  hash BLOB NOT NULL UNIQUE,          -- first byte names the hash algorithm, then the digest
  size INTEGER NOT NULL,              -- bytes
  sequence INTEGER NOT NULL
) STRICT;
CREATE INDEX images_seq ON images(sequence);

CREATE TABLE files (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  folder_id INTEGER NOT NULL,         -- → folders.id
  image_id  INTEGER NOT NULL,         -- → images.id
  name  TEXT NOT NULL,
  size  INTEGER NOT NULL,             -- size and mtime as of the last hash
  mtime INTEGER NOT NULL,             -- unix ms
  created_at INTEGER NOT NULL,        -- unix ms, when a scan added it
  status INTEGER NOT NULL,            -- 0 present, 1 missing. The file is also missing when
                                      -- any parent folder is
  status_scan_id INTEGER,             -- → scans.id, the scan or failed read that set the status
  added_scan_id  INTEGER,             -- → scans.id, the scan that found it as new
  sequence INTEGER NOT NULL
) STRICT;
CREATE UNIQUE INDEX files_location ON files(folder_id, name);   -- the rescan join
CREATE INDEX files_image   ON files(image_id);
CREATE INDEX files_added   ON files(added_scan_id);              -- the report's new list
CREATE  INDEX files_missing ON files(folder_id) WHERE status = 1; -- the report's missing list
CREATE INDEX files_seq     ON files(sequence);

CREATE TABLE instances (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT NOT NULL UNIQUE,           -- the user's id, one key space per project
  sequence INTEGER NOT NULL           -- also stamped when its image list changes
) STRICT;
CREATE INDEX instances_seq ON instances(sequence);

-- The images of an instance, in the order the UI shows them. Owned by the instance: written
-- whole with it and synced through its `sequence` (§3 notes), so no sequence of its own.
-- No rows: the instance was never resolved to a picture.
CREATE TABLE instance_images (
  instance_id INTEGER NOT NULL,       -- → instances.id
  position    INTEGER NOT NULL,       -- 0, 1, 2… with no gap: the official order
  image_id    INTEGER NOT NULL,       -- → images.id, the truth
  file_id     INTEGER,                -- → files.id, a location hint for this image. NULL: no file
  PRIMARY KEY (instance_id, position)
) STRICT, WITHOUT ROWID;
CREATE UNIQUE INDEX instance_images_image ON instance_images(image_id, instance_id);
                                      -- re-pointing on a content change; an image once per instance
CREATE INDEX instance_images_file ON instance_images(file_id) WHERE file_id IS NOT NULL;
                                      -- re-pointing when a file goes

-- Subimages: rectangles of an image, each an entity with its own id (§3 notes). They take the
-- image properties: their values are in subimage_values / subimage_tag_values. Written through
-- commits, logged, undoable. A project with no subimage has empty subimage tables.
CREATE TABLE subimages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  image_id INTEGER NOT NULL,          -- → images.id, the parent image. Never changes
  x0 INTEGER NOT NULL, y0 INTEGER NOT NULL, -- 0..10000, 1/10000 of the EXIF-rotated frame (§3 notes)
  x1 INTEGER NOT NULL, y1 INTEGER NOT NULL,
  sequence INTEGER NOT NULL
) STRICT;
CREATE INDEX subimages_image ON subimages(image_id);         -- an image's subimages: overlays, purge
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
  status INTEGER NOT NULL,            -- 0 present, 1 missing. Its subfolders and files are missing too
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

-- Changed files (same location, new hash) waiting for a choice. Rebuilt for its scope by each
-- rescan of files, which writes a `scans` row in the same transaction. No AUTOINCREMENT:
-- nothing refers to a pending change by id across rebuilds.
CREATE TABLE pending_changes (
  id INTEGER PRIMARY KEY,
  scan_id INTEGER NOT NULL,           -- → scans.id
  file_id INTEGER NOT NULL,           -- → files.id, already pointing to the new image
  old_image_id INTEGER NOT NULL,      -- → images.id, the image before the change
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
  mode TEXT,                          -- 'image' (images and subimages) or 'instance'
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
  value TEXT, color INTEGER, sequence INTEGER NOT NULL
) STRICT;

-- History (§7, and §6 for the entity_log options) and the sequence counter.
-- Row 0 is the baseline (§7 rule 11): inserted when the file is created, with source
-- 'baseline', active 1, redoable 0, undoable 0, author NULL. The three set properties and
-- their tag lists (§3 notes, sets) are created in the same transaction, logged under commit 0.
CREATE TABLE commits (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  group_id INTEGER,                   -- commits undone and redone as one
  source TEXT NOT NULL,               -- who wrote it: ui, import, scan, review, relink, plugin:<name>, or baseline
  timestamp INTEGER NOT NULL,         -- unix ms, UTC
  active INTEGER NOT NULL,            -- 0 once undone
  redoable INTEGER NOT NULL,          -- 1 while an undone commit can be redone; a new commit clears it
  undoable INTEGER NOT NULL,          -- 0 for the baseline and while compaction folds it (§7 rule 11)
  author TEXT                         -- the user
) STRICT;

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

CREATE TABLE sequence (id INTEGER NOT NULL) STRICT;   -- one row: the last sequence handed out (§7)
INSERT INTO sequence (id) VALUES (0);

CREATE TABLE baseline (               -- one row: how far commit 0 reaches (§7 rule 11)
  horizon INTEGER NOT NULL,           -- the last commit folded into commit 0
  pending INTEGER                     -- the horizon of a compaction under way, else NULL
) STRICT;
INSERT INTO baseline (horizon, pending) VALUES (0, NULL);

-- User values, live rows only, on images, instances and subimages (no user file values,
-- note 03 §6). Property first in the key: one column = one contiguous range of one B-tree.
-- An 'image' property has its image cells in image_* and its subimage cells in subimage_*.
CREATE TABLE image_values (
  property_id INTEGER NOT NULL,       -- → properties.id
  image_id    INTEGER NOT NULL,       -- → images.id
  value       ANY NOT NULL,           -- native INTEGER | REAL | TEXT (§4)
  sequence    INTEGER NOT NULL,
  PRIMARY KEY (property_id, image_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX image_values_seq ON image_values(sequence);

CREATE TABLE instance_values (
  property_id INTEGER NOT NULL,
  instance_id INTEGER NOT NULL,       -- → instances.id
  value       ANY NOT NULL,
  sequence    INTEGER NOT NULL,
  PRIMARY KEY (property_id, instance_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX instance_values_seq ON instance_values(sequence);

CREATE TABLE subimage_values (
  property_id INTEGER NOT NULL,       -- → properties.id, an 'image' property
  subimage_id INTEGER NOT NULL,       -- → subimages.id
  value       ANY NOT NULL,
  sequence    INTEGER NOT NULL,
  PRIMARY KEY (property_id, subimage_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX subimage_values_seq ON subimage_values(sequence);

-- multi_tags, weighted_multi_tags and sets: one row per (entity, tag), property first. A `tag`
-- cell holds one tag: it is a plain value (the tag id) in the value tables above (§4).
-- The `tag_id` index serves tag deletes and set members (§3 notes, sets).
CREATE TABLE image_tag_values (
  property_id INTEGER NOT NULL,
  image_id    INTEGER NOT NULL,       -- → images.id
  tag_id      INTEGER NOT NULL,       -- → tags.id
  sequence    INTEGER NOT NULL,
  weight      REAL,                   -- 0..1 for weighted_multi_tags, NULL for multi_tags
  PRIMARY KEY (property_id, image_id, tag_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX image_tag_values_tag ON image_tag_values(tag_id);
CREATE INDEX image_tag_values_seq ON image_tag_values(sequence);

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
    table_ids.SYSTEM_KEY_IMAGE_SETS: 'Image sets',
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
        if version != LAYOUT_VERSION:
            raise LayoutVersionError(path, version, has_tables)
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
