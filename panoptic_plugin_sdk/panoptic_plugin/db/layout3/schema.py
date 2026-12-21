# Copied from panoptic_back/panoptic/core/databases/layout3/schema.py by tools/sync_layout3.py.
# Do not edit: change the backend module, then run the tool.
"""data.db schema (layout 8): settings, open / create / refuse, transactions.

The source of truth is opti/datadb/layout.md: §1 (platform requirements), §3 (file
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
from .schema_v7 import DDL_V7

LAYOUT_VERSION = 8
# Layout 6 has subimages (their own tables) where layout 7 has subcontents: opened files of
# version 6 are upgraded in place (`upgrade_6_to_7`).
LAYOUT_V6 = 6
# Layout 7: its DDL is frozen in `schema_v7.DDL_V7`. Opened files of version 7 get the
# `deleted` column and its partial indexes in place (`upgrade_7_to_8`).
LAYOUT_V7 = 7
# Layout 5 is layout 6 under the old names (images, files, instance_images, image_values…):
# opened files of version 5 are renamed in place (`upgrade_5_to_6`), then upgraded to 7.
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
# rest of the open already waits for a lock instead of failing. 30 s: the longest writes (undo
# or redo of a large import) hold the lock for several seconds, and a user edit sent meanwhile
# must wait for them, not fail.
CONNECTION_PRAGMAS = (
    "PRAGMA busy_timeout = 30000",
    "PRAGMA synchronous = NORMAL",
    "PRAGMA mmap_size = 1073741824",
    "PRAGMA temp_store = MEMORY",
    # 64 MiB of page cache (the default is 2 MiB): large writes (a folder delete, a tag list
    # undo) touch the table and its indexes in scattered order and re-read evicted pages
    "PRAGMA cache_size = -65536",
    # macOS: fsync does not flush the drive cache; without this a power cut right after a
    # checkpoint can lose pages already moved out of the WAL
    "PRAGMA checkpoint_fullfsync = ON",
    # after a large import the -wal file is truncated back to 64 MiB, not kept at its peak
    "PRAGMA journal_size_limit = 67108864",
)

# layout §3, "Tables", verbatim.
DDL = """\
-- Identity: content (a picture, by hash), file (a content at a place on disk), instance (a
-- sample). README.md, terms.
-- AUTOINCREMENT on every table whose ids other rows or the engine refer to: a reservation
-- never hands an id out twice (an erased id is free only for a create that names it, §7
-- rule 4), so it can be the engine slot (note 05 §2) and an undo can re-insert a row with its
-- old id.

CREATE TABLE contents (
  id   INTEGER PRIMARY KEY AUTOINCREMENT,
  kind INTEGER NOT NULL,              -- 1 image. Other content types are appended later
  hash BLOB UNIQUE,                   -- first byte names the hash algorithm, then the digest.
                                      -- NULL for a subcontent (it has a content_zones row).
                                      -- Held by its row, alive or dead; NULL: see files.name
                                      -- (the picture then gets a new id). No row before the
                                      -- commit that creates the content (§7 rule 4)
  size INTEGER NOT NULL,              -- bytes; 0 for a subcontent
  sequence INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0  -- 0 alive, 1 dead (§3 notes, dead rows)
) STRICT;
CREATE INDEX contents_seq ON contents(sequence);
CREATE INDEX contents_dead ON contents(deleted) WHERE deleted = 1;   -- live counts (reader.live_count)
-- The register of subcontents: a content that is a zone of another content (a face, an object,
-- a crop), §3 notes. Its identity, as a hash is a content's: written once by the commit that
-- creates the subcontent, never changed, kept while the subcontent is deleted or its creation
-- undone, removed only by an erase. Not logged and not a result table: whether the subcontent
-- is alive is its `contents` row. No sequence: a reader reads it with its `contents` row.
CREATE TABLE content_zones (
  content_id INTEGER PRIMARY KEY,     -- → contents.id, the subcontent
  parent_id  INTEGER NOT NULL,        -- → contents.id, a content or another subcontent
  label      TEXT,                    -- what the zone is: 'face', 'object', 'text'…; NULL: none
  x0 INTEGER NOT NULL, y0 INTEGER NOT NULL, -- bounding box, 0..10000 of the root content's
  x1 INTEGER NOT NULL, y1 INTEGER NOT NULL, -- EXIF-rotated frame (§3 notes, coordinates)
  polygon    TEXT                     -- JSON [x, y, x, y, …] in the same units, inside the box;
                                      -- NULL: the zone is the box
) STRICT;
CREATE INDEX content_zones_parent ON content_zones(parent_id);   -- a content's subcontents

CREATE TABLE files (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  folder_id INTEGER NOT NULL,         -- → folders.id
  content_id INTEGER NOT NULL,        -- → contents.id
  name  TEXT,                        -- NULL only in a dead row backfilled from a pre-8 history
                                      -- whose key a later row took (ensure_dead_rows)
  size  INTEGER NOT NULL,             -- size and mtime as of the last hash
  mtime INTEGER NOT NULL,             -- unix ms
  created_at INTEGER NOT NULL,        -- unix ms, when a scan added it
  status INTEGER NOT NULL,            -- 0 present, 1 missing. The file is also missing when
                                      -- any parent folder is
  sequence INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0  -- 0 alive, 1 dead (§3 notes, dead rows)
) STRICT;
CREATE UNIQUE INDEX files_location ON files(folder_id, name);   -- the rescan join; dead rows hold their key
CREATE INDEX files_content ON files(content_id) WHERE deleted = 0;
CREATE INDEX files_missing ON files(folder_id) WHERE status = 1 AND deleted = 0; -- the report's missing list
CREATE INDEX files_seq     ON files(sequence);
CREATE INDEX files_dead ON files(deleted) WHERE deleted = 1;

CREATE TABLE instances (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT,                           -- the user's id, one key space per project (instances_key);
                                      -- NULL: see files.name
  sequence INTEGER NOT NULL,          -- also stamped when its content list changes
  deleted INTEGER NOT NULL DEFAULT 0  -- 0 alive, 1 dead (§3 notes, dead rows)
) STRICT;
CREATE UNIQUE INDEX instances_key ON instances(key);
CREATE INDEX instances_seq ON instances(sequence);
CREATE INDEX instances_dead ON instances(deleted) WHERE deleted = 1;

-- The contents of an instance, in the order the UI shows them. Owned by the instance: written
-- whole with it and synced through its `sequence` (§3 notes), so no sequence of its own.
-- No rows: the instance holds no content.
CREATE TABLE instance_files (
  instance_id INTEGER NOT NULL,       -- → instances.id
  position    INTEGER NOT NULL,       -- 0, 1, 2… with no gap: the official order
  content_id  INTEGER NOT NULL,       -- → contents.id, the truth
  file_id     INTEGER,                -- → files.id, a location hint for this content. NULL: no file
  PRIMARY KEY (instance_id, position)
) STRICT, WITHOUT ROWID;
CREATE UNIQUE INDEX instance_files_content ON instance_files(content_id, instance_id);
                                      -- a content's instances; a content once per instance
CREATE INDEX instance_files_file ON instance_files(file_id) WHERE file_id IS NOT NULL;
                                      -- the instances that hint at a file

-- Locations. A folder stores a name and a parent, not a path: a move or relink is one row.
CREATE TABLE file_sources (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dtype TEXT NOT NULL, name TEXT,
  root_url TEXT NOT NULL,             -- folder paths are relative to it: a relink is one write
  metadata TEXT,                      -- JSON, read once at open
  sequence INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0  -- 0 alive, 1 dead (§3 notes, dead rows)
) STRICT;

CREATE TABLE folders (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id INTEGER,                  -- → file_sources.id. NULL: see files.name (a root)
  parent INTEGER,                     -- → folders.id. NULL: the source's root folder
  name TEXT,                          -- '' for the root, NULL: see files.name. Path = root_url + names
                                      -- down from the root
  status INTEGER NOT NULL,            -- 0 present, 1 missing. Its subfolders and files are missing too
  sequence INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0  -- 0 alive, 1 dead (§3 notes, dead rows)
) STRICT;
CREATE UNIQUE INDEX folders_location ON folders(parent, name);
CREATE UNIQUE INDEX folders_root ON folders(source_id) WHERE parent IS NULL;  -- one root per source
CREATE INDEX folders_seq ON folders(sequence);

-- Schema: small tables, results of entity_log like the values. No `operation` column
-- (a deletion is a dead row) and no `commit_id` (the last commit of a row is in entity_log).
CREATE TABLE property_groups (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, sequence INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0  -- 0 alive, 1 dead (§3 notes, dead rows)
) STRICT;

CREATE TABLE properties (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dtype TEXT,                         -- the property type (§4)
  mode TEXT,                          -- 'file' (contents and subcontents) or 'instance'
  name TEXT, access TEXT,
  tag_list_id INTEGER,                -- → tag_lists.id, for tag, multi_tags, weighted_multi_tags
  system_key TEXT,                    -- set for a system property (width, height, EXIF…)
  property_group_id INTEGER,          -- → property_groups.id
  sequence INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0  -- 0 alive, 1 dead (§3 notes, dead rows)
) STRICT;

CREATE TABLE tag_lists (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, sequence INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0  -- 0 alive, 1 dead (§3 notes, dead rows)
) STRICT;

CREATE TABLE tags (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  list_id INTEGER,                    -- → tag_lists.id
  parents TEXT,                       -- JSON array of tag ids
  value TEXT, color INTEGER, sequence INTEGER NOT NULL,
  born INTEGER NOT NULL DEFAULT 0,    -- sequence it was created or last came back at (a
                                      -- rename keeps it): its cells are re-sent from there
  deleted INTEGER NOT NULL DEFAULT 0  -- 0 alive, 1 dead (§3 notes, dead rows)
) STRICT;
CREATE INDEX tags_list ON tags(list_id) WHERE deleted = 0;   -- a list's tags: list delete, tag tree
CREATE INDEX tags_seq ON tags(sequence);   -- the delta's dead tags: a project may hold many tags
CREATE INDEX tags_dead ON tags(deleted) WHERE deleted = 1;
-- Dead tags whose hidden rows `vacuum` removed: their rows come back from the log when they do.
CREATE TABLE vacuumed_tags (tag_id INTEGER PRIMARY KEY) STRICT;
-- What the resolver leaves out after an undo or redo (§3 notes, replay order): a folder, file
-- or instance content alive by its own log that hangs on a folder, source or content not shown,
-- and a tag parent link cut by the cycle rule. One row per link, so that the row is resolved
-- again when its owner changes. Not logged: the log and the rules give it back.
CREATE TABLE hidden_links (
  owner_table INTEGER NOT NULL,       -- 12 folder, 13 source, 14 content, 22 tag (the cut parent)
  owner_id    INTEGER NOT NULL,
  table_id    INTEGER NOT NULL,       -- 10 instance, 11 file, 12 folder, 22 tag
  id          INTEGER NOT NULL,
  PRIMARY KEY (owner_table, owner_id, table_id, id)
) STRICT, WITHOUT ROWID;
CREATE INDEX hidden_links_row ON hidden_links(table_id, id);

-- History (§7, and §6 for the entity_log options) and the sequence counter.
-- Row 0 is the baseline (§7 rule 11): inserted when data.db is created, with source
-- 'baseline', active 1, redoable 0, undoable 0, author NULL.
CREATE TABLE commits (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  group_id INTEGER,                   -- commits undone and redone as one
  source TEXT NOT NULL,               -- who wrote it: ui, import, scan, review, relink, plugin:<name>, or baseline
  timestamp INTEGER NOT NULL,         -- unix ms, UTC
  active INTEGER NOT NULL,            -- 0 once undone
  redoable INTEGER NOT NULL,          -- 1 while an undone commit can be redone; a new commit clears it
  undoable INTEGER NOT NULL,          -- 1; 0 for the baseline and while compaction folds it (§7
                                      -- rule 11)
  author TEXT                         -- the user
) STRICT;
CREATE INDEX commits_undo ON commits(author, id) WHERE active = 1 AND undoable = 1;  -- undo's pick
CREATE INDEX commits_redo ON commits(author, id) WHERE active = 0 AND redoable = 1;  -- redo, redo clear

-- One row per entity a commit touched. The entity is (table_id, k1, k2, k3): the table ids
-- and key order of the readers' delete tuples (§3, table ids). WITHOUT ROWID: the key is stored once.
CREATE TABLE entity_log (
  table_id  INTEGER NOT NULL,         -- §3, table ids
  k1        INTEGER NOT NULL,
  k2        INTEGER NOT NULL DEFAULT 0,   -- 0: not part of this key (ids start at 1)
  k3        INTEGER NOT NULL DEFAULT 0,   -- tag_id for the tag tables (4, 5), else 0
  commit_id INTEGER NOT NULL,         -- → commits.id
  op        INTEGER NOT NULL,         -- 1 create, 2 update, 3 delete
  value     ANY,                      -- value tables (1, 2): the value as in *_values.
                                      -- tag tables (4, 5): the weight, NULL for multi_tags.
                                      -- NULL for a delete and for every other table
  changes   TEXT,                     -- other entities: JSON object of the fields set.
                                      -- NULL for values, tags and deletes
  PRIMARY KEY (table_id, k1, k2, k3, commit_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX entity_log_commit ON entity_log(commit_id);              -- a commit's rows: undo
CREATE INDEX entity_log_tag    ON entity_log(k3) WHERE k3 > 0;        -- a tag's rows: tag undelete
CREATE INDEX entity_log_update ON entity_log(table_id, k1) WHERE op = 2; -- updates: keys a renamed row holds

CREATE TABLE sequence (id INTEGER NOT NULL) STRICT;   -- one row: the last sequence handed out (§7)
INSERT INTO sequence (id) VALUES (0);
CREATE TRIGGER sequence_one_row BEFORE INSERT ON sequence WHEN (SELECT count(*) FROM sequence) > 0
BEGIN SELECT RAISE(ABORT, 'sequence holds one row'); END;

CREATE TABLE baseline (               -- one row: how far commit 0 reaches (§7 rule 11)
  horizon INTEGER NOT NULL,           -- the last commit folded into commit 0
  pending INTEGER                     -- the horizon of a compaction under way, else NULL
) STRICT;
INSERT INTO baseline (horizon, pending) VALUES (0, NULL);
CREATE TRIGGER baseline_one_row BEFORE INSERT ON baseline WHEN (SELECT count(*) FROM baseline) > 0
BEGIN SELECT RAISE(ABORT, 'baseline holds one row'); END;

-- User values on contents (subcontents included) and instances; files take no user values.
-- Property first in the key: one column = one contiguous range of one B-tree.
CREATE TABLE content_values (
  property_id INTEGER NOT NULL,       -- → properties.id
  content_id  INTEGER NOT NULL,       -- → contents.id
  value       ANY NOT NULL,           -- native INTEGER | REAL | TEXT (§4)
  sequence    INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0, -- 0 alive, 1 dead (§3 notes, dead rows)
  PRIMARY KEY (property_id, content_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX content_values_seq ON content_values(sequence) WHERE deleted = 0;
CREATE INDEX content_values_dead ON content_values(sequence) WHERE deleted = 1;

CREATE TABLE instance_values (
  property_id INTEGER NOT NULL,
  instance_id INTEGER NOT NULL,       -- → instances.id
  value       ANY NOT NULL,
  sequence    INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0, -- 0 alive, 1 dead (§3 notes, dead rows)
  PRIMARY KEY (property_id, instance_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX instance_values_seq ON instance_values(sequence) WHERE deleted = 0;
CREATE INDEX instance_values_dead ON instance_values(sequence) WHERE deleted = 1;

-- multi_tags and weighted_multi_tags: one row per (entity, tag), property first. A `tag`
-- cell holds one tag: it is a plain value (the tag id) in the value tables above (§4).
-- The `tag_id` index serves tag deletes and tag members (§3 notes, members of a tag).
CREATE TABLE content_tag_values (
  property_id INTEGER NOT NULL,
  content_id  INTEGER NOT NULL,       -- → contents.id
  tag_id      INTEGER NOT NULL,       -- → tags.id
  sequence    INTEGER NOT NULL,
  weight      REAL,                   -- 0..1 for weighted_multi_tags, NULL for multi_tags
  deleted INTEGER NOT NULL DEFAULT 0, -- 0 alive, 1 dead (§3 notes, dead rows)
  PRIMARY KEY (property_id, content_id, tag_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX content_tag_values_tag ON content_tag_values(tag_id) WHERE deleted = 0;
CREATE INDEX content_tag_values_seq ON content_tag_values(sequence) WHERE deleted = 0;
CREATE INDEX content_tag_values_dead ON content_tag_values(sequence) WHERE deleted = 1;

CREATE TABLE instance_tag_values (
  property_id INTEGER NOT NULL,
  instance_id INTEGER NOT NULL,
  tag_id      INTEGER NOT NULL,
  sequence    INTEGER NOT NULL,
  weight      REAL,
  deleted INTEGER NOT NULL DEFAULT 0, -- 0 alive, 1 dead (§3 notes, dead rows)
  PRIMARY KEY (property_id, instance_id, tag_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX instance_tag_values_tag ON instance_tag_values(tag_id) WHERE deleted = 0;
CREATE INDEX instance_tag_values_seq ON instance_tag_values(sequence) WHERE deleted = 0;
CREATE INDEX instance_tag_values_dead ON instance_tag_values(sequence) WHERE deleted = 1;

"""

# layout §3 (comment above `commits`): row 0 is the baseline, inserted when the file is created.
BASELINE_COMMIT_SQL = (
    "INSERT INTO commits (id, group_id, source, timestamp, active, redoable, undoable, author) "
    "VALUES (0, NULL, 'baseline', ?, 1, 0, 0, NULL)"
)


def create_system_rows(conn: sqlite3.Connection) -> list[int]:
    """Insert the system tag lists and properties missing from the file at their fixed ids
    (`table_ids.SYSTEM_PROPERTY_ROWS`, layout §3 notes, reserved system ids), under commit 0.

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
    retired = table_ids.RETIRED_SYSTEM_IDS   # an old file's set rows: left alone
    stray = [pid for pid, key in have_props.items() if pid not in retired and known.get(pid) != key]
    stray_lists = [lid for lid in have_lists
                   if lid not in retired and lid not in table_ids.SYSTEM_TAG_LISTS]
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
    """The SQLite library is older than layout §1 allows."""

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


class DamagedFileError(Exception):
    """data.db fails SQLite's `quick_check`, or lacks a table or index it must have."""

    def __init__(self, path, why: str):
        self.path, self.why = Path(path), why
        super().__init__(f"{self.path} is damaged: {why}")


# What a layout 8 file made before them may lack; open adds them. Any other missing object
# means the file is damaged: open refuses it instead of making the object empty.
ADDED_TO_LAYOUT_8 = frozenset({'sequence_one_row', 'baseline_one_row', 'entity_log_update'})


def check_sqlite_version(conn: sqlite3.Connection) -> None:
    """Refuse a SQLite library older than 3.37 (layout §1), from `sqlite_version()`."""
    _check_version_text(conn.execute("SELECT sqlite_version()").fetchone()[0])


def _check_version_text(found: str) -> None:
    if _version_tuple(found) < MIN_SQLITE_VERSION:
        raise SQLiteVersionError(found)


def _version_tuple(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split('.')[:3])


def open_data_db(path, *, create: bool = True, readonly: bool = False, upgrade: bool = True,
                 check: bool = False, check_same_thread: bool = False,
                 system_rows: bool = True) -> sqlite3.Connection:
    """Open data.db as layout `LAYOUT_VERSION`, creating it when it is new.

    - `user_version` = `LAYOUT_VERSION`: opened.
    - `user_version` 0 and no schema object: a new file, created when `create` is true and the
      connection is not read-only.
    - `user_version` 5 (layout 6 under its old names): renamed in place to 6 first
      (`upgrade_5_to_6`), unless the connection is read-only; then as 6.
    - `user_version` 6 (subimages): brought to the current names and tables of layout 6, then
      upgraded in place to 7 (`upgrade_6_to_7`), unless the connection is read-only; then as 7.
    - `user_version` 7: upgraded in place to 8 (`upgrade_7_to_8`), unless the connection is
      read-only.
    - anything else: `LayoutVersionError` (a v2 file has `user_version` 0 and tables).

    `create=False` never makes a file: a missing file raises `sqlite3.OperationalError`.
    A read-only connection opens the file with `mode=ro`.
    `upgrade=False` writes nothing at open, as a read-only connection does (no creation, no
    upgrade, no added table), on a connection that can still write: for a reader that cannot
    open the file with `mode=ro`. It refuses any file not at `LAYOUT_VERSION`.
    `check=True` runs `PRAGMA quick_check` first (a full read of the file: once, when the
    project opens) and raises `DamagedFileError` when it fails.
    A file already at layout 8 that lacks a table, index or trigger other than `ADDED_TO_LAYOUT_8` raises
    `DamagedFileError`: open never makes a lost table again, empty.
    A new file gets the system rows at their fixed ids (`create_system_rows`). `system_rows=False`
    leaves them out: only the deferred v2 migration uses it.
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
        if check:
            problems = [r[0] for r in conn.execute("PRAGMA quick_check(5)")]
            if problems != ['ok']:
                raise DamagedFileError(path, '; '.join(problems))
        version, has_tables = _layout_state(conn)
        found = version
        frozen = readonly or not upgrade
        if version == 0 and not has_tables and create and not frozen:
            _create(conn, system_rows=system_rows)
            version, has_tables = _layout_state(conn)
        if version == PREVIOUS_LAYOUT_VERSION and not frozen:
            upgrade_5_to_6(conn)
            version, has_tables = _layout_state(conn)
        if version == LAYOUT_V6 and not frozen:
            rename_contents_files(conn)   # first: the steps below use the new names
            add_tag_vacuum(conn)
            add_content_ids(conn)
            upgrade_6_to_7(conn)
            version, has_tables = _layout_state(conn)
        if version == LAYOUT_V7 and not frozen:
            add_missing_v7(conn)
            drop_scan_state(conn)
            upgrade_7_to_8(conn)
            version, has_tables = _layout_state(conn)
        if version != LAYOUT_VERSION:
            raise LayoutVersionError(path, version, has_tables)
        # an upgraded file gets what its upgrade left out from add_missing below
        lost = [_object_name(st) for st in _missing(conn)] if found == LAYOUT_VERSION else []
        lost = [name for name in lost if name not in ADDED_TO_LAYOUT_8]
        if lost:
            raise DamagedFileError(path, f"missing {', '.join(lost)}")
        if not frozen:
            add_missing(conn)
            drop_scan_state(conn)
            drop_source_excludes(conn)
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


def _create(conn: sqlite3.Connection, system_rows: bool = True) -> None:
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
            if system_rows:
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
    """Unix ms, UTC (`commits.timestamp`)."""
    return time.time_ns() // 1_000_000


@contextmanager
def write_transaction(conn: sqlite3.Connection):
    """One write: `BEGIN IMMEDIATE`, take one sequence, commit on exit (layout §7 writer rule 1).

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
    """One snapshot (layout §7 reader rule 1): `BEGIN`, then a first read that fixes the snapshot.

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


# --- user_version 5 -> 6: images become contents, paths become files ----------------------------

# (old table, new table, [(old column, new column), …]). No new name is an old name of another
# table or column of the same step: `files` keeps its name (its rows were already the files), and
# `images` becomes `contents` (rebuilt, `_rename_5_to_6`).
_RENAMES_5_TO_6 = (
    ('files', 'files', [('image_id', 'content_id')]),
    ('instance_images', 'instance_files', [('image_id', 'content_id')]),
    ('subimages', 'subimages', [('image_id', 'content_id')]),
    ('pending_changes', 'pending_changes', [('old_image_id', 'old_content_id')]),
    ('image_values', 'content_values', [('image_id', 'content_id')]),
    ('image_tag_values', 'content_tag_values', [('image_id', 'content_id')]),
)
# Logged field renames in `entity_log.changes`, per table id.
_LOG_FIELD_RENAMES_5_TO_6 = {
    table_ids.INSTANCES: {'images': 'contents'},
    table_ids.FILES: {'image_id': 'content_id'},
}


def upgrade_5_to_6(conn: sqlite3.Connection) -> None:
    """Rename a layout 5 data.db to the names of layout 6 in place, in one transaction.

    Tables and columns by ALTER TABLE RENAME, indexes dropped and made again under their new
    names, `images` rebuilt as `contents` with `kind` = 1 (a STRICT table cannot take a NOT NULL
    column without a default, and the new file has none), its ids and AUTOINCREMENT counter
    kept. Stored names: `properties.mode` 'image' → 'file', `system_key` 'image_sets' →
    'file_sets'. The log is rewritten to the new field names: instance `images` → `contents`,
    file `image_id` → `content_id`, content deletes get `kind`: 1 first, property rows the new
    mode and system key. Nothing else changes: ids, sequences, table ids and tombstones stay.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        version = conn.execute("PRAGMA user_version").fetchone()[0]
        if version == PREVIOUS_LAYOUT_VERSION:
            _rename_5_to_6(conn)
            conn.execute(f"PRAGMA user_version = {LAYOUT_V6}")
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def add_tag_vacuum(conn: sqlite3.Connection) -> None:
    """Give a layout 6 file made before them `tags.born` and `vacuumed_tags` (layout §3, hidden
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


def add_content_ids(conn: sqlite3.Connection) -> None:
    """Give a layout 6 file made before it the content register (`content_ids`) and the
    creation rows of its contents (`log_contents`), in place, and drop the old hash index of the
    log. A file that has the register is left as it is. Runs after `rename_contents_files`."""
    def has_register():
        return conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'content_ids'").fetchone()
    if has_register():
        return
    own = not conn.in_transaction
    if own:
        conn.execute("BEGIN IMMEDIATE")
    try:
        if not has_register():
            log_contents(conn)
            conn.execute("DROP INDEX IF EXISTS entity_log_hash")
        if own:
            conn.execute("COMMIT")
    except BaseException:
        if own and conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def log_contents(conn: sqlite3.Connection) -> None:
    """Make every content a logged entity, in the caller's transaction. In a layout 6 file
    made before contents were logged, a content has log rows only for a delete (op 3) or a
    return (op 1), never for its creation.

    - `content_ids` gets every hash: the alive contents, then the hashes of the log (the newest
      id of a hash first: the one a scan brought back).
    - Every content id without a commit-0 row gets one: op 1 with its `kind`, `hash` (hex) and
      `size`, from its `contents` row, else from its newest log row. Commit 0 comes first in the
      fold, so a content alive at the upgrade stays alive, a deleted one stays deleted, and undoing its
      delete brings it back as before.
    """
    for statement in ddl_statements(DDL_V7):
        if 'CREATE TABLE content_ids' in statement:
            conn.execute(statement.replace('CREATE TABLE', 'CREATE TABLE IF NOT EXISTS', 1))
    contents = table_ids.CONTENTS
    conn.execute("INSERT OR IGNORE INTO content_ids (hash, id) SELECT hash, id FROM contents")
    logged = {}   # id -> newest logged state
    for k1, changes in conn.execute(
            "SELECT k1, changes FROM entity_log WHERE table_id = ? AND changes IS NOT NULL "
            "ORDER BY k1, commit_id", (contents,)):
        logged[k1] = json.loads(changes)
    conn.executemany("INSERT OR IGNORE INTO content_ids (hash, id) VALUES (?, ?)",
                     [(bytes.fromhex(s['hash']), i) for i, s in sorted(logged.items(), reverse=True)])
    with_baseline = {r[0] for r in conn.execute(
        "SELECT k1 FROM entity_log WHERE table_id = ? AND commit_id = 0", (contents,))}
    states = {i: {'kind': s.get('kind', table_ids.KIND_IMAGE), 'hash': s['hash'], 'size': s.get('size') or 0}
              for i, s in logged.items()}
    states.update((i, {'kind': kind, 'hash': bytes(h).hex(), 'size': size})
                  for i, kind, h, size in conn.execute("SELECT id, kind, hash, size FROM contents"))
    conn.executemany(
        "INSERT INTO entity_log (table_id, k1, k2, k3, commit_id, op, value, changes) "
        "VALUES (?, ?, 0, 0, 0, 1, NULL, ?)",
        [(contents, i, json.dumps(s, separators=(',', ':'))) for i, s in sorted(states.items())
         if i not in with_baseline])


def _missing(conn: sqlite3.Connection, script: str = DDL) -> list[str]:
    """The `CREATE TABLE`, `CREATE INDEX` and `CREATE TRIGGER` statements of `script` whose
    object the file lacks, in DDL order (a table before its indexes and triggers)."""
    have = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table', 'index', 'trigger')")}
    out = []
    for statement in ddl_statements(script):
        bare = ' '.join(line for line in statement.splitlines() if not line.lstrip().startswith('--'))
        words = bare.split()
        kind = next((w for w in ('TABLE', 'INDEX', 'TRIGGER') if w in words[:3]), None)
        if kind is not None and words[words.index(kind) + 1] not in have:
            out.append(statement)
    return out


def _object_name(statement: str) -> str:
    """The name a `CREATE TABLE`, `CREATE INDEX` or `CREATE TRIGGER` statement makes."""
    bare = ' '.join(line for line in statement.splitlines() if not line.lstrip().startswith('--'))
    words = bare.split()
    kind = next(w for w in ('TABLE', 'INDEX', 'TRIGGER') if w in words[:3])
    return words[words.index(kind) + 1].split('(')[0]


def _create_missing(conn: sqlite3.Connection, script: str = DDL, indexes_only: bool = False) -> None:
    """Run `_missing` on `script`; with `indexes_only`, only the indexes of the tables the file has."""
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    for statement in _missing(conn, script):
        if not indexes_only or _index_table(statement) in tables:
            conn.execute(statement)


def _index_table(statement: str) -> str | None:
    """The table of a `CREATE INDEX` statement, None for another statement."""
    bare = ' '.join(line for line in statement.splitlines() if not line.lstrip().startswith('--'))
    words = bare.split()
    if 'INDEX' not in words[:3]:
        return None
    return words[words.index('ON') + 1].split('(')[0]


def add_missing(conn: sqlite3.Connection, script: str = DDL) -> None:
    """Give a layout 6 file made before them the tables and indexes the DDL added since
    (`hidden_links`, `commits_undo`, `commits_redo`, `tags_list`, the one-row triggers of
    `sequence` and `baseline`), in place; nothing is
    written when none is missing."""
    if not _missing(conn, script):
        return
    own = not conn.in_transaction
    if own:
        conn.execute("BEGIN IMMEDIATE")
    try:
        _create_missing(conn, script)
        if own:
            conn.execute("COMMIT")
    except BaseException:
        if own and conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def add_missing_v7(conn: sqlite3.Connection) -> None:
    """`add_missing` with the layout 7 DDL, for a layout 7 file."""
    add_missing(conn, DDL_V7)


# Scan bookkeeping that project.db holds (02 §3); a layout 6 file made before loses it at open.
_SCAN_INDEXES = ('file_paths_added',)   # its name before `rename_contents_files`
_SCAN_TABLES = ('pending_changes', 'scans')
_SCAN_COLUMNS = (('files', 'status_scan_id'), ('files', 'added_scan_id'),
                 ('folders', 'status_scan_id'))


def _scan_state(conn: sqlite3.Connection) -> list[str]:
    """The statements that drop the scan bookkeeping the file still has, indexes first."""
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'index')")}
    out = [f"DROP INDEX {name}" for name in _SCAN_INDEXES if name in have]
    out += [f"DROP TABLE {name}" for name in _SCAN_TABLES if name in have]
    for table, column in _SCAN_COLUMNS:
        if any(r[1] == column for r in conn.execute(f"PRAGMA table_info({table})")):
            out.append(f"ALTER TABLE {table} DROP COLUMN {column}")
    return out


def drop_scan_state(conn: sqlite3.Connection) -> None:
    """Drop from a layout 6 file made before the move the scan tables (`scans`,
    `pending_changes`), the scan-id columns of `files` and `folders` and their index, in
    place; nothing is written when the file has none."""
    if not _scan_state(conn):
        return
    own = not conn.in_transaction
    if own:
        conn.execute("BEGIN IMMEDIATE")
    try:
        for statement in _scan_state(conn):
            conn.execute(statement)
        if own:
            conn.execute("COMMIT")
    except BaseException:
        if own and conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def drop_source_excludes(conn: sqlite3.Connection) -> None:
    """Drop `file_sources.excludes` from a file that has it, and the field from the file
    sources' log rows, in place; nothing is written when the column is gone."""
    if not any(r[1] == 'excludes' for r in conn.execute("PRAGMA table_info(file_sources)")):
        return
    own = not conn.in_transaction
    if own:
        conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("ALTER TABLE file_sources DROP COLUMN excludes")
        conn.execute("UPDATE entity_log SET changes = json_remove(changes, '$.excludes') "
                     "WHERE table_id = ? AND changes IS NOT NULL "
                     "AND json_type(changes, '$.excludes') IS NOT NULL", (table_ids.FILE_SOURCES,))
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
    statements = ddl_statements(DDL_V7)
    conn.execute(next(s for s in statements if s.lstrip().startswith('CREATE TABLE contents (')
                      or '\nCREATE TABLE contents (' in s))
    conn.execute("INSERT INTO contents (id, kind, hash, size, sequence) "
                 f"SELECT id, {table_ids.KIND_IMAGE}, hash, size, sequence FROM images_v5")
    conn.execute("DROP TABLE images_v5")   # and its sqlite_sequence row
    if row is not None:   # the INSERT above made a row from the ids alive; deleted ids count too
        conn.execute("DELETE FROM sqlite_sequence WHERE name = 'contents'")
        conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('contents', ?)", (row[0],))
    add_tag_vacuum(conn)
    _create_missing(conn, DDL_V7)
    conn.execute("UPDATE properties SET mode = ? WHERE mode = ?",
                 (table_ids.MODE_FILE, table_ids.MODE_IMAGE_V5))
    conn.execute("UPDATE properties SET system_key = ? WHERE system_key = ?",
                 (table_ids.SYSTEM_KEY_FILE_SETS_V6, table_ids.SYSTEM_KEY_IMAGE_SETS_V5))
    _rewrite_log_5_to_6(conn)
    log_contents(conn)   # `_create_missing` made the register: fill it, and log the contents
    conn.execute("DROP INDEX IF EXISTS entity_log_hash")


def _rewrite_log_5_to_6(conn: sqlite3.Connection) -> None:
    ids = (table_ids.INSTANCES, table_ids.FILES, table_ids.CONTENTS, table_ids.PROPERTIES)
    rows = conn.execute(
        "SELECT table_id, k1, k2, k3, commit_id, changes FROM entity_log WHERE changes IS NOT NULL "
        f"AND table_id IN {ids}").fetchall()
    updates = []
    for table_id, k1, k2, k3, commit_id, text in rows:
        changes = json.loads(text)
        if table_id == table_ids.CONTENTS:
            new = {'kind': table_ids.KIND_IMAGE, **changes} if 'kind' not in changes else changes
        elif table_id == table_ids.PROPERTIES:
            new = dict(changes)
            if new.get('mode') == table_ids.MODE_IMAGE_V5:
                new['mode'] = table_ids.MODE_FILE
            if new.get('system_key') == table_ids.SYSTEM_KEY_IMAGE_SETS_V5:
                new['system_key'] = table_ids.SYSTEM_KEY_FILE_SETS_V6
        else:
            names = _LOG_FIELD_RENAMES_5_TO_6[table_id]
            new = {names.get(k, k): v for k, v in changes.items()}
        if new != changes or list(new) != list(changes):
            updates.append((json.dumps(new, separators=(',', ':'), ensure_ascii=False),
                            table_id, k1, k2, k3, commit_id))
    conn.executemany("UPDATE entity_log SET changes = ? WHERE table_id = ? AND k1 = ? AND k2 = ? "
                     "AND k3 = ? AND commit_id = ?", updates)


# --- layout 6 under its first names -> content / file names (2026-12-18) -----------------------
# Layout 6 first named the contents `files` and the files `file_paths`. Two old names are new
# names of other things (`files`, `file_id`), so every swap goes through a temporary name.
# (old table, temporary name, new table), run in two passes: all old -> temporary, then all
# temporary -> new.
_TABLE_RENAMES_6 = (
    ('files', '_tmp_contents', 'contents'),
    ('file_paths', '_tmp_files', 'files'),
    ('file_ids', '_tmp_content_ids', 'content_ids'),
    ('file_values', '_tmp_content_values', 'content_values'),
    ('file_tag_values', '_tmp_content_tag_values', 'content_tag_values'),
)
# (new table, [(old column, temporary name, new column), …]), after the table renames.
_COLUMN_RENAMES_6 = (
    ('files', [('file_id', '_tmp_content_id', 'content_id')]),
    ('instance_files', [('file_id', '_tmp_content_id', 'content_id'),
                        ('path_id', '_tmp_file_id', 'file_id')]),
    ('subimages', [('file_id', '_tmp_content_id', 'content_id')]),
    ('content_values', [('file_id', '_tmp_content_id', 'content_id')]),
    ('content_tag_values', [('file_id', '_tmp_content_id', 'content_id')]),
)
# Logged field renames in `entity_log.changes`: (table id, old key, new key).
_LOG_FIELD_RENAMES_6 = (
    (table_ids.INSTANCES, 'files', 'contents'),
    (table_ids.FILES, 'file_id', 'content_id'),
)


def _has_first_names(conn: sqlite3.Connection) -> bool:
    return conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'file_paths'").fetchone() is not None


def rename_contents_files(conn: sqlite3.Connection) -> None:
    """Rename a layout 6 file made under the first names (`files` for the contents,
    `file_paths` for the files…) to the current ones, in place, in one transaction; a file with
    the current names is left as it is.

    Indexes are dropped and made again from the DDL under their new names; tables and columns
    are renamed through temporary names (ALTER TABLE RENAME keeps ids, rows and the
    AUTOINCREMENT counters, `sqlite_sequence` follows). The log is rewritten to the new field
    names: instance `files` → `contents`, file `file_id` → `content_id`. Ids, sequences,
    table ids and tombstones stay."""
    if not _has_first_names(conn):
        return
    own = not conn.in_transaction
    if own:
        conn.execute("BEGIN IMMEDIATE")
    try:
        if _has_first_names(conn):
            _rename_first_names(conn)
        if own:
            conn.execute("COMMIT")
    except BaseException:
        if own and conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _rename_first_names(conn: sqlite3.Connection) -> None:
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    tables = [old for old, _tmp, _new in _TABLE_RENAMES_6] + ['instance_files', 'subimages']
    for (name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL AND tbl_name IN "
            "(SELECT value FROM json_each(?))", (json.dumps(tables),)).fetchall():
        conn.execute(f"DROP INDEX {name}")
    renames = [(old, tmp, new) for old, tmp, new in _TABLE_RENAMES_6 if old in have]
    for old, tmp, _new in renames:
        conn.execute(f"ALTER TABLE {old} RENAME TO {tmp}")
    for _old, tmp, new in renames:
        conn.execute(f"ALTER TABLE {tmp} RENAME TO {new}")
    for table, columns in _COLUMN_RENAMES_6:
        for old, tmp, _new in columns:
            conn.execute(f"ALTER TABLE {table} RENAME COLUMN {old} TO {tmp}")
        for _old, tmp, new in columns:
            conn.execute(f"ALTER TABLE {table} RENAME COLUMN {tmp} TO {new}")
    _create_missing(conn, DDL_V7, indexes_only=True)
    for table_id, old, new in _LOG_FIELD_RENAMES_6:
        _rename_log_field(conn, table_id, old, new)


def _rename_log_field(conn: sqlite3.Connection, table_id: int, old: str, new: str) -> None:
    """Rename the key `old` of `entity_log.changes` to `new` in the rows of `table_id`, keeping
    the key order. The writers store compact JSON, where `"old":` can only be a key (a quote
    inside a string is escaped): a text replace does it. Rows in another form are rewritten
    through JSON."""
    conn.execute(
        "UPDATE entity_log SET changes = replace(changes, ?, ?) WHERE table_id = ? "
        "AND changes IS NOT NULL AND instr(changes, ?) > 0",
        (f'"{old}":', f'"{new}":', table_id, f'"{old}":'))
    rest = conn.execute(
        "SELECT k1, k2, k3, commit_id, changes FROM entity_log WHERE table_id = ? "
        "AND changes IS NOT NULL AND json_type(changes, ?) IS NOT NULL",
        (table_id, f'$.{old}')).fetchall()
    updates = []
    for k1, k2, k3, commit_id, text in rest:
        changes = json.loads(text)
        renamed = {(new if k == old else k): v for k, v in changes.items()}
        updates.append((json.dumps(renamed, separators=(',', ':'), ensure_ascii=False),
                        table_id, k1, k2, k3, commit_id))
    conn.executemany("UPDATE entity_log SET changes = ? WHERE table_id = ? AND k1 = ? AND k2 = ? "
                     "AND k3 = ? AND commit_id = ?", updates)


# --- user_version 6 -> 7: subimages become subcontents (layout §3 notes, subcontents) ---------------

# The table ids of the subimage tables of layouts 5 and 6, retired in layout 7.
V6_SUBIMAGE_VALUES = 6
V6_SUBIMAGE_TAG_VALUES = 7
V6_SUBIMAGES = 8
_V6_SET_ID = 3   # the subimage set property and tag list of layout 6
_FILE_SET_ID = table_ids.FILE_SETS_ID_V6   # its tag list too


# The 13 result tables (layout §3), which get `deleted` in layout 8.
RESULT_TABLES = ('contents', 'files', 'instances', 'file_sources', 'folders', 'property_groups',
                 'properties', 'tag_lists', 'tags', 'content_values', 'instance_values',
                 'content_tag_values', 'instance_tag_values')
# The `sequence` indexes of the cell tables: live cells only, as the dead ones have `<t>_dead`,
# so a delta's live read skips the cells a large clear just killed.
_LIVE_SEQ_INDEXES = ('content_values_seq', 'instance_values_seq', 'content_tag_values_seq',
                     'instance_tag_values_seq')
# The tables whose key columns become nullable in layout 8 (a dead row backfilled from a pre-8 history may hold NULL: `ensure_dead_rows`), which
# SQLite cannot change in place: they are copied.
_REBUILT_TABLES = ('files', 'folders', 'instances')
# The unique keys of the entity tables (layout §3): table -> (key columns, the column set NULL to
# free it, the condition of the rows the key is about). Every row holds its key, dead or alive.
UNIQUE_KEYS = {
    'files': (('folder_id', 'name'), 'name', None),
    'folders': (('parent', 'name'), 'name', 'parent IS NOT NULL'),
    'folders_root': (('source_id',), 'source_id', 'parent IS NULL'),
    'instances': (('key',), 'key', None),
    'contents': (('hash',), 'hash', None),
}
# The layout 7 indexes whose definition layout 8 changes (now partial on `deleted = 0`).
_V8_CHANGED_INDEXES = ('files_location', 'files_content', 'files_missing', 'folders_location',
                       'folders_root', 'tags_list', 'content_tag_values_tag',
                       'instance_tag_values_tag', *_LIVE_SEQ_INDEXES)


def upgrade_7_to_8(conn: sqlite3.Connection) -> None:
    """Give a layout 7 data.db the layout 8 schema in place, in one transaction, and set
    `user_version` 8: each result table gets the `deleted` column (0 everywhere) and the layout 8
    indexes; `tombstones` is dropped, `content_ids` folded into `contents`. `ADD COLUMN`
    rewrites no data; `files`, `folders` and `instances` are copied (`_REBUILT_TABLES`: their
    key columns become nullable; ids and AUTOINCREMENT counters are kept). Layout 7 live rows
    share no key (its unique indexes are full already). A file not at 7 is left as it is."""
    own = not conn.in_transaction
    if own:
        conn.execute("BEGIN IMMEDIATE")
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] == LAYOUT_V7:
            _upgrade_7_to_8(conn)
            conn.execute(f"PRAGMA user_version = {LAYOUT_VERSION}")
        if own:
            conn.execute("COMMIT")
    except BaseException:
        if own and conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _upgrade_7_to_8(conn: sqlite3.Connection) -> None:
    for name in _V8_CHANGED_INDEXES:
        conn.execute(f"DROP INDEX IF EXISTS {name}")
    for table in RESULT_TABLES:
        if table not in _REBUILT_TABLES:
            conn.execute(f"ALTER TABLE {table} ADD COLUMN deleted INTEGER NOT NULL DEFAULT 0")
    for table in _REBUILT_TABLES:
        _copy_table(conn, table)
    # delta sync reads the dead rows (`reader.dead_rows`); tombstones were dropped at every
    # open anyway, so nothing is lost
    conn.execute("DROP TABLE IF EXISTS tombstones")
    _create_missing(conn)
    ensure_dead_rows(conn)
    _fold_content_ids(conn)


def _copy_table(conn: sqlite3.Connection, table: str) -> None:
    """Rebuild `table` from its DDL statement with the columns both have, in id order; its
    indexes go (`_create_missing` makes the DDL ones again). `sqlite_sequence` is kept: a
    reserved id may lie above `MAX(id)`."""
    row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)).fetchone()
    old = f"{table}_old"
    conn.execute(f"ALTER TABLE {table} RENAME TO {old}")
    for (name,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index' "
                                "AND tbl_name = ? AND sql IS NOT NULL", (old,)).fetchall():
        conn.execute(f"DROP INDEX {name}")
    for statement in ddl_statements(DDL):
        if f'CREATE TABLE {table} (' in statement:
            conn.execute(statement)
    have = {r[1] for r in conn.execute(f"PRAGMA table_info({old})")}
    cols = ', '.join(r[1] for r in conn.execute(f"PRAGMA table_info({table})") if r[1] in have)
    conn.execute(f"INSERT INTO {table} ({cols}) SELECT {cols} FROM {old} ORDER BY id")
    conn.execute(f"DROP TABLE {old}")
    conn.execute("DELETE FROM sqlite_sequence WHERE name IN (?, ?)", (table, old))
    if row is not None:
        conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table, row[0]))


def _fold_content_ids(conn: sqlite3.Connection) -> None:
    """Fold the layout 7 register `content_ids` into `contents` and drop it. Runs after
    `ensure_dead_rows`, so every content the log knows has a row: a backfilled row with no
    hash takes its registered one when no row holds it. A registered id with no row (registered,
    never created) gets none: it is a hole below `sqlite_sequence`, like a reserved id never
    used."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'content_ids'").fetchone():
        return
    free = "NOT EXISTS (SELECT 1 FROM contents c WHERE c.hash = r.hash)"
    conn.execute(
        "UPDATE contents SET hash = (SELECT r.hash FROM content_ids r WHERE r.id = contents.id) "
        f"WHERE hash IS NULL AND id IN (SELECT r.id FROM content_ids r WHERE {free})")
    # the counter stays above every registered id
    top = conn.execute("SELECT MAX(id) FROM content_ids").fetchone()[0]
    if top is not None:
        seq = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'contents'").fetchone()
        if seq is None:
            conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('contents', ?)", (top,))
        elif seq[0] < top:
            conn.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = 'contents'", (top,))
    conn.execute("DROP TABLE content_ids")


def _ids_without_row(conn, info) -> list[int]:
    return [r[0] for r in conn.execute(
        f"SELECT DISTINCT k1 FROM entity_log WHERE table_id = ? EXCEPT SELECT id FROM {info.table}",
        (info.id,))]


def _zones_without_row(conn) -> list[int]:
    return [r[0] for r in conn.execute(
        "SELECT z.content_id FROM content_zones z WHERE NOT EXISTS "
        "(SELECT 1 FROM contents c WHERE c.id = z.content_id)")]


def ids_without_row(conn: sqlite3.Connection) -> list[tuple[str, int]]:
    """`(base table, id)` of every object id the log or `content_zones` knows that has no
    base row. Empty in a sound layout 8 file: only an erase removes a base row, and it removes
    the id's log rows too (layout §7 rule 4)."""
    out = []
    for info in table_ids.TABLES.values():
        if info.log is table_ids.LogKind.CHANGES:
            out += [(info.table, i) for i in _ids_without_row(conn, info)]
    out += [('contents', i) for i in _zones_without_row(conn)]
    return out


def key_rule_violations(conn: sqlite3.Connection, limit: int = 10) -> list[str]:
    """What breaks the key rule, at most `limit` lines: two rows
    sharing a non-NULL unique key (`UNIQUE_KEYS`, dead rows included), or a dead object row with
    no log row (an erase removes the row). Empty in a sound file."""
    out = []
    for name, (cols, free, cond) in UNIQUE_KEYS.items():
        table = 'folders' if name == 'folders_root' else name
        where = ' AND '.join([*(f"{c} IS NOT NULL" for c in cols), *([cond] if cond else [])])
        part = ', '.join(cols)
        out += [f"{name}: rows {ids} share the key {key}" for *key, ids in conn.execute(
            f"SELECT {part}, group_concat(id) FROM {table} WHERE {where} GROUP BY {part} "
            f"HAVING COUNT(*) > 1 LIMIT ?  -- any row", (limit,))]
    return out[:limit]


def ensure_dead_rows(conn: sqlite3.Connection) -> int:
    """Give every object id the log knows, and every subcontent of `content_zones`, a base row:
    a dead row (`deleted = 1`, `sequence = 0`) holding its last alive state from the log (any
    row, active or not; an op 3 marker carries one). NOT NULL columns with no known value get
    '' or 0, tags `born = 0`; a unique key (`UNIQUE_KEYS`) another row holds, or a row added
    before it, is left NULL (the holder keeps it). Run at
    the 7 -> 8 upgrade and after a v2 migration. Ids freed before layout 8 (no log row, no
    row) cannot be found and stay creatable. Returns the number of rows added."""
    from panoptic.core.databases.layout3.compaction import _fold_at_h
    from panoptic.core.databases.layout3.resolver import to_stored, value_columns
    from itertools import groupby
    added = 0
    for info in table_ids.TABLES.values():
        if info.log is not table_ids.LogKind.CHANGES:
            continue
        missing = _ids_without_row(conn, info)
        if not missing:
            continue
        values = value_columns(info)
        observed = {'born': 0} if info.id == table_ids.TAGS else table_ids.OBSERVED_DEFAULTS.get(info.id, {})
        cols = ('id', *values, *observed, 'sequence', 'deleted')
        types = {r[1]: r[2] for r in conn.execute(f"PRAGMA table_info({info.table})")}
        not_null = {r[1] for r in conn.execute(f"PRAGMA table_info({info.table})") if r[3]}
        taken = set()
        rows = []
        for start in range(0, len(missing), 500):
            chunk = missing[start:start + 500]
            log = conn.execute(
                "SELECT k1, op, value, changes FROM entity_log WHERE table_id = ? AND k1 IN "
                f"({', '.join('?' * len(chunk))}) ORDER BY k1, commit_id", (info.id, *chunk)).fetchall()
            for k1, group in groupby(log, key=lambda r: r[0]):
                _state, last = _fold_at_h(info, [(op, v, c) for _k, op, v, c in group])
                state = {f: (last or {}).get(f) for f in info.fields}
                stored = list(to_stored(info, state)[:len(values)])
                for n, (col, v) in enumerate(zip(values, stored)):
                    if col == 'hash' and isinstance(v, str):
                        stored[n] = bytes.fromhex(v)
                    elif col == 'kind' and v is None and info.id == table_ids.CONTENTS:
                        stored[n] = table_ids.KIND_IMAGE
                    elif v is None and col in not_null:
                        stored[n] = '' if types.get(col) == 'TEXT' else 0
                by_col = dict(zip(values, stored))
                _free_taken_keys(conn, info.table, by_col, taken)
                stored = [by_col[c] for c in values]
                rows.append((k1, *stored, *observed.values(), 0, 1))
        conn.executemany(f"INSERT INTO {info.table} ({', '.join(cols)}) "
                         f"VALUES ({', '.join('?' * len(cols))})", rows)
        added += len(rows)
    zones = _zones_without_row(conn)
    conn.executemany("INSERT INTO contents (id, kind, hash, size, sequence, deleted) "
                     "VALUES (?, ?, NULL, 0, 0, 1)", [(i, table_ids.KIND_IMAGE) for i in zones])
    return added + len(zones)


def _free_taken_keys(conn, table: str, row: dict, taken: set) -> None:
    """Set to NULL, in `row` (column -> stored value, changed in place), each unique key of
    `table` (`UNIQUE_KEYS`) that a row of the file or of `taken` holds; add the others to
    `taken`."""
    for name, (cols, free, cond) in UNIQUE_KEYS.items():
        if ('folders' if name == 'folders_root' else name) != table or free not in row:
            continue
        if cond == 'parent IS NULL' and row.get('parent') is not None:
            continue
        if cond == 'parent IS NOT NULL' and row.get('parent') is None:
            continue
        key = tuple(row.get(c) for c in cols)
        if None in key:
            continue
        where = ' AND '.join([*(f"{c} = ?" for c in cols), *([cond] if cond else [])])
        if (name, key) in taken or conn.execute(f"SELECT 1 FROM {table} WHERE {where}  -- any row",
                                                key).fetchone():
            row[free] = None
        else:
            taken.add((name, key))


def upgrade_6_to_7(conn: sqlite3.Connection) -> None:
    """Turn the subimages of a layout 6 data.db into subcontents, in place, in one transaction
    (`convert_subimages`), and set `user_version` 7. A file already at 7 is left as it is."""
    own = not conn.in_transaction
    if own:
        conn.execute("BEGIN IMMEDIATE")
    try:
        if conn.execute("PRAGMA user_version").fetchone()[0] == LAYOUT_V6:
            convert_subimages(conn)
            conn.execute(f"PRAGMA user_version = {LAYOUT_V7}")
        if own:
            conn.execute("COMMIT")
    except BaseException:
        if own and conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def convert_subimages(conn: sqlite3.Connection) -> dict[int, int]:
    """Layout 6 → 7 in the caller's transaction. Returns `{subimage id: content id}`.

    - `contents` is rebuilt with `hash` nullable (ids, rows and AUTOINCREMENT counter kept),
      and `content_zones` is created.
    - Every subimage known to the file (a row, or log rows) gets a new content id, after every
      content id ever handed out, in subimage id order. Its zone is registered (`parent_id` its
      content, `label` NULL, its coordinates, no polygon); an alive one gets its `contents` row
      (`kind` 1, `hash` NULL, `size` 0, its sequence).
    - The log: table 8 rows become table 14 rows of the new id (`changes`: kind 1, hash null,
      size 0); tables 6 and 7 become 2 and 5 with the new id as k2. Values and tag rows move to
      `content_values` / `content_tag_values` the same way, and so do the tombstones.
    - The subimage sets (property and tag list 3) join the file sets (2): their tags move to
      tag list 2, their memberships to property 2, in the result tables and in the log; property
      3 and tag list 3 go, with their log rows.
    - The subimage tables are dropped.
    """
    # contents: hash becomes nullable (a STRICT table's constraint cannot be altered)
    row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'contents'").fetchone()
    conn.execute("DROP INDEX IF EXISTS contents_seq")
    conn.execute("ALTER TABLE contents RENAME TO contents_v6")
    statements = ddl_statements(DDL_V7)
    conn.execute(next(s for s in statements if 'CREATE TABLE contents (' in s))
    conn.execute("INSERT INTO contents (id, kind, hash, size, sequence) "
                 "SELECT id, kind, hash, size, sequence FROM contents_v6")
    conn.execute("DROP TABLE contents_v6")
    last = max(row[0] if row else 0,
               conn.execute("SELECT COALESCE(MAX(id), 0) FROM content_ids").fetchone()[0],
               conn.execute("SELECT COALESCE(MAX(id), 0) FROM contents").fetchone()[0],
               conn.execute("SELECT COALESCE(MAX(k1), 0) FROM entity_log WHERE table_id = ?",
                            (table_ids.CONTENTS,)).fetchone()[0])
    _create_missing(conn, DDL_V7)   # contents_seq, content_zones and its index

    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    zones = {}   # subimage id -> (content id, x0, y0, x1, y1)
    if 'subimages' in have:
        for sid, cid, *rect in conn.execute("SELECT id, content_id, x0, y0, x1, y1 FROM subimages"):
            zones[sid] = (cid, *rect)
    for cid, sid, text in conn.execute(
            "SELECT k1, k2, changes FROM entity_log WHERE table_id = ? AND changes IS NOT NULL "
            "ORDER BY commit_id", (V6_SUBIMAGES,)):
        if sid not in zones:
            c = json.loads(text)
            zones[sid] = (cid, c.get('x0', 0), c.get('y0', 0), c.get('x1', 0), c.get('y1', 0))
    for (sid,) in conn.execute("SELECT DISTINCT k2 FROM entity_log WHERE table_id = ?", (V6_SUBIMAGES,)):
        zones.setdefault(sid, None)   # only a delete row left: no zone known
    new_id = {sid: last + n for n, sid in enumerate(sorted(zones), start=1)}
    if new_id:
        conn.execute("DELETE FROM sqlite_sequence WHERE name = 'contents'")
        conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('contents', ?)",
                      (max(new_id.values()),))
    elif row is not None:
        conn.execute("DELETE FROM sqlite_sequence WHERE name = 'contents'")
        conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('contents', ?)", (row[0],))
    conn.executemany(
        "INSERT INTO content_zones (content_id, parent_id, label, x0, y0, x1, y1, polygon) "
        "VALUES (?, ?, NULL, ?, ?, ?, ?, NULL)",
        [(new_id[sid], *z) for sid, z in zones.items() if z is not None])
    if 'subimages' in have:
        conn.executemany(
            "INSERT INTO contents (id, kind, hash, size, sequence) VALUES (?, ?, NULL, 0, ?)",
            [(new_id[sid], table_ids.KIND_IMAGE, seq)
             for sid, seq in conn.execute("SELECT id, sequence FROM subimages").fetchall()])

    # the log and the tombstones, through a map table
    conn.execute("CREATE TEMP TABLE subimage_map (sid INTEGER PRIMARY KEY, cid INTEGER NOT NULL)")
    conn.executemany("INSERT INTO temp.subimage_map VALUES (?, ?)", list(new_id.items()))
    state = json.dumps({'kind': table_ids.KIND_IMAGE, 'hash': None, 'size': 0}, separators=(',', ':'))
    conn.execute(
        "INSERT INTO entity_log (table_id, k1, k2, k3, commit_id, op, value, changes) "
        f"SELECT {table_ids.CONTENTS}, m.cid, 0, 0, e.commit_id, e.op, NULL, "
        "CASE WHEN e.changes IS NULL THEN NULL ELSE ? END "
        "FROM entity_log e JOIN temp.subimage_map m ON m.sid = e.k2 WHERE e.table_id = ?",
        (state, V6_SUBIMAGES))
    for old, new in ((V6_SUBIMAGE_VALUES, table_ids.CONTENT_VALUES),
                     (V6_SUBIMAGE_TAG_VALUES, table_ids.CONTENT_TAG_VALUES)):
        conn.execute(
            "INSERT INTO entity_log (table_id, k1, k2, k3, commit_id, op, value, changes) "
            "SELECT ?, e.k1, m.cid, e.k3, e.commit_id, e.op, e.value, e.changes "
            "FROM entity_log e JOIN temp.subimage_map m ON m.sid = e.k2 WHERE e.table_id = ?",
            (new, old))
    conn.execute(
        "INSERT INTO tombstones (table_id, k1, k2, k3, sequence) "
        f"SELECT {table_ids.CONTENTS}, m.cid, 0, 0, t.sequence FROM tombstones t "
        "JOIN temp.subimage_map m ON m.sid = t.k2 WHERE t.table_id = ?", (V6_SUBIMAGES,))
    for old, new in ((V6_SUBIMAGE_VALUES, table_ids.CONTENT_VALUES),
                     (V6_SUBIMAGE_TAG_VALUES, table_ids.CONTENT_TAG_VALUES)):
        conn.execute(
            "INSERT INTO tombstones (table_id, k1, k2, k3, sequence) "
            "SELECT ?, t.k1, m.cid, t.k3, t.sequence FROM tombstones t "
            "JOIN temp.subimage_map m ON m.sid = t.k2 WHERE t.table_id = ?", (new, old))
    retired = (V6_SUBIMAGE_VALUES, V6_SUBIMAGE_TAG_VALUES, V6_SUBIMAGES)
    conn.execute(f"DELETE FROM entity_log WHERE table_id IN {retired}")
    conn.execute(f"DELETE FROM tombstones WHERE table_id IN {retired}")
    if 'subimage_values' in have:
        conn.execute("INSERT INTO content_values (property_id, content_id, value, sequence) "
                     "SELECT v.property_id, m.cid, v.value, v.sequence FROM subimage_values v "
                     "JOIN temp.subimage_map m ON m.sid = v.subimage_id")
    if 'subimage_tag_values' in have:
        conn.execute("INSERT INTO content_tag_values (property_id, content_id, tag_id, sequence, weight) "
                     "SELECT v.property_id, m.cid, v.tag_id, v.sequence, v.weight FROM subimage_tag_values v "
                     "JOIN temp.subimage_map m ON m.sid = v.subimage_id")
    conn.execute("DROP TABLE temp.subimage_map")
    for table in ('subimage_tag_values', 'subimage_values', 'subimages'):
        conn.execute(f"DROP TABLE IF EXISTS {table}")   # their indexes and counter go too
    _merge_subimage_sets(conn)
    return new_id


def _merge_subimage_sets(conn: sqlite3.Connection) -> None:
    """The subimage sets (property and tag list 3) join the file sets (2): see
    `convert_subimages`. Nothing is done when the file has no property 3 of that key."""
    v6 = conn.execute("SELECT 1 FROM properties WHERE id = ? AND system_key = ?",
                      (_V6_SET_ID, table_ids.SYSTEM_KEY_SUBIMAGE_SETS_V6)).fetchone()
    logged = conn.execute(
        "SELECT 1 FROM entity_log WHERE table_id = ? AND k1 = ? AND json_extract(changes, '$.system_key') = ?",
        (table_ids.PROPERTIES, _V6_SET_ID, table_ids.SYSTEM_KEY_SUBIMAGE_SETS_V6)).fetchone()
    if v6 is None and logged is None:
        return
    conn.execute("UPDATE tags SET list_id = ? WHERE list_id = ?", (_FILE_SET_ID, _V6_SET_ID))
    rows = conn.execute(
        "SELECT k1, k2, k3, commit_id, changes FROM entity_log WHERE table_id = ? "
        "AND json_extract(changes, '$.list_id') = ?", (table_ids.TAGS, _V6_SET_ID)).fetchall()
    updates = []
    for k1, k2, k3, commit_id, text in rows:
        changes = json.loads(text)
        changes['list_id'] = _FILE_SET_ID
        updates.append((json.dumps(changes, separators=(',', ':'), ensure_ascii=False), k1, k2, k3, commit_id))
    conn.executemany(f"UPDATE entity_log SET changes = ? WHERE table_id = {table_ids.TAGS} "
                     "AND k1 = ? AND k2 = ? AND k3 = ? AND commit_id = ?", updates)
    # memberships: the subimage sets held subcontents only, the file sets root contents only,
    # so no key is taken twice
    conn.execute("UPDATE content_tag_values SET property_id = ? WHERE property_id = ?",
                 (_FILE_SET_ID, _V6_SET_ID))
    conn.execute(f"UPDATE entity_log SET k1 = ? WHERE table_id = {table_ids.CONTENT_TAG_VALUES} AND k1 = ?",
                 (_FILE_SET_ID, _V6_SET_ID))
    conn.execute(f"UPDATE tombstones SET k1 = ? WHERE table_id = {table_ids.CONTENT_TAG_VALUES} AND k1 = ?",
                 (_FILE_SET_ID, _V6_SET_ID))
    conn.execute("DELETE FROM properties WHERE id = ?", (_V6_SET_ID,))
    conn.execute("DELETE FROM tag_lists WHERE id = ?", (_V6_SET_ID,))
    conn.execute(f"DELETE FROM entity_log WHERE table_id IN ({table_ids.PROPERTIES}, {table_ids.TAG_LISTS}) "
                 "AND k1 = ?", (_V6_SET_ID,))
