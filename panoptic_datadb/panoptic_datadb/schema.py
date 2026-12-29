"""data.db schema: settings, open / create / refuse, transactions.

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
from dataclasses import replace
from functools import partial
from pathlib import Path

from panoptic_datadb import table_ids
from panoptic_datadb.sqlite_file import (
    CREATE, NO_UPGRADE, READ_ONLY, READ_WRITE, DamagedFileError, DbFile, FileVersionError,
    UserVersion, open_conn,
)

LAYOUT_VERSION = 8
MIN_SQLITE_VERSION = (3, 37, 0)

# Set once, when the file is created. `page_size` must come before the first table and before
# WAL mode (a WAL file cannot change its page size). `user_version` is set last, inside the
# creating transaction (see `_create`).
FILE_PRAGMAS = (
    "PRAGMA page_size = 8192",
    "PRAGMA journal_mode = WAL",
)

# Set by every connection, after the pragmas every file gets (`sqlite_file.BASE_PRAGMAS`:
# busy_timeout 30 s, synchronous NORMAL, temp_store MEMORY, checkpoint_fullfsync,
# journal_size_limit 64 MiB).
CONNECTION_PRAGMAS = (
    "PRAGMA mmap_size = 1073741824",
    # 64 MiB of page cache (the default is 2 MiB): large writes (a folder delete, a tag list
    # undo) touch the table and its indexes in scattered order and re-read evicted pages
    "PRAGMA cache_size = -65536",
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
  name  TEXT,                        -- NULL only in a dead row backfilled from a migrated history
                                      -- whose key a later row took (ensure_dead_rows)
  created_at INTEGER NOT NULL,        -- unix ms, when a scan added it
  sequence INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0  -- 0 alive, 1 dead (§3 notes, dead rows)
) STRICT;
CREATE UNIQUE INDEX files_location ON files(folder_id, name);   -- the rescan join; dead rows hold their key
CREATE INDEX files_content ON files(content_id) WHERE deleted = 0;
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

CREATE TABLE erasure (               -- one row: what erases did (layout §7)
  horizon INTEGER NOT NULL,          -- a client whose last sequence is below it must reload
  count   INTEGER NOT NULL           -- moves on every erase that removes or rewrites log or commit rows
) STRICT;
INSERT INTO erasure (horizon, count) VALUES (0, 0);
CREATE TRIGGER erasure_one_row BEFORE INSERT ON erasure WHEN (SELECT count(*) FROM erasure) > 0
BEGIN SELECT RAISE(ABORT, 'erasure holds one row'); END;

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
            f"{stray_lists}): a data.db made before the id reservation")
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


class LayoutVersionError(LayoutError, FileVersionError):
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


# What a file made before them may lack; open adds them. Any other missing object
# means the file is damaged: open refuses it instead of making the object empty.
ADDED_TO_LAYOUT_8 = frozenset({'sequence_one_row', 'baseline_one_row', 'entity_log_update',
                               'erasure', 'erasure_one_row'})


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
    - anything else: `LayoutVersionError` (a v2 file has `user_version` 0 and tables).

    `create=False` never makes a file: a missing file raises `sqlite3.OperationalError`.
    A read-only connection opens the file with `mode=ro`.
    `upgrade=False` writes nothing at open, as a read-only connection does (no creation, no
    added object), on a connection that can still write: for a reader that cannot
    open the file with `mode=ro`. It refuses any file not at `LAYOUT_VERSION`.
    `check=True` runs `PRAGMA quick_check` first (a full read of the file: once, when the
    project opens) and raises `DamagedFileError` when it fails.
    A file that lacks a table, index or trigger other than `ADDED_TO_LAYOUT_8` raises
    `DamagedFileError`: open never makes a lost table again, empty. The `ADDED_TO_LAYOUT_8`
    objects a file lacks are added (`add_missing`), unless the connection is frozen.
    A new file gets the system rows at their fixed ids (`create_system_rows`). `system_rows=False`
    leaves them out: only the deferred v2 migration uses it.
    """
    # The library Python is linked to, checked before connecting so that a refusal leaves no
    # empty file behind; check_sqlite_version (DATA_FILE.prepare) asks the connection itself.
    _check_version_text(sqlite3.sqlite_version)
    mode = READ_ONLY if readonly else NO_UPGRADE if not upgrade else CREATE if create else READ_WRITE
    file = DATA_FILE if system_rows else DATA_FILE_WITHOUT_SYSTEM_ROWS
    return open_conn(file, path, mode, check=check, check_same_thread=check_same_thread)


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


def log_contents(conn: sqlite3.Connection) -> None:
    """Give every content id without a commit-0 log row one, in the caller's transaction: op 1
    with its `kind`, `hash` (hex) and `size`, from its `contents` row, else from its newest log
    row. Contents are then logged entities like the others (the v2 migration writes their rows
    first, unlogged).
    """
    contents = table_ids.CONTENTS
    logged = {}   # id -> newest logged state
    for k1, changes in conn.execute(
            "SELECT k1, changes FROM entity_log WHERE table_id = ? AND changes IS NOT NULL "
            "ORDER BY k1, commit_id", (contents,)):
        logged[k1] = json.loads(changes)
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


def _create_missing(conn: sqlite3.Connection, script: str = DDL) -> None:
    """Run the statements `_missing` returns for `script`."""
    for statement in _missing(conn, script):
        conn.execute(statement)


def add_missing(conn: sqlite3.Connection, script: str = DDL) -> None:
    """Give a file the objects of `ADDED_TO_LAYOUT_8` it lacks (the one-row triggers of
    `sequence` and `baseline`, the `entity_log_update` trigger, the `erasure` table and its
    row), in place; nothing is written when none is missing."""
    if not _missing(conn, script) and not _erasure_row_missing(conn, script):
        return
    own = not conn.in_transaction
    if own:
        conn.execute("BEGIN IMMEDIATE")
    try:
        _create_missing(conn, script)
        if _erasure_row_missing(conn, script):
            conn.execute("INSERT INTO erasure (horizon, count) VALUES (0, 0)")
        if own:
            conn.execute("COMMIT")
    except BaseException:
        if own and conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _erasure_row_missing(conn: sqlite3.Connection, script: str) -> bool:
    """The `erasure` table of `script` exists in the file with no row (just added)."""
    if 'CREATE TABLE erasure' not in script:
        return False
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'erasure'").fetchone() is None:
        return False
    return conn.execute("SELECT 1 FROM erasure").fetchone() is None


def _missing_names(conn: sqlite3.Connection) -> list[str]:
    return [_object_name(statement) for statement in _missing(conn)]


def _refuse(path, version: int, has_tables: bool) -> LayoutVersionError:
    return LayoutVersionError(path, version, has_tables)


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


# What a scan saw on the disk of one computer: not data, no longer held.
_DISK_STATE = {'files': ('status', 'size', 'mtime'), 'folders': ('status',)}


def drop_disk_state(conn: sqlite3.Connection) -> None:
    """Drop the `_DISK_STATE` columns (and the index on one) from a file that has them, in
    place; nothing is written when they are gone."""
    def held() -> list[tuple[str, str]]:
        return [(table, r[1]) for table, names in _DISK_STATE.items()
                for r in conn.execute(f"PRAGMA table_info({table})") if r[1] in names]
    if not held():
        return
    own = not conn.in_transaction
    if own:
        conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("DROP INDEX IF EXISTS files_missing")
        for table, column in held():   # read again under the lock: another connection may have done it
            conn.execute(f"ALTER TABLE {table} DROP COLUMN {column}")
        if own:
            conn.execute("COMMIT")
    except BaseException:
        if own and conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def _drop_retired(conn: sqlite3.Connection) -> None:
    """Drop the columns the layout no longer has."""
    drop_source_excludes(conn)
    drop_disk_state(conn)


# The 13 result tables (layout §3), each with its `deleted` column.
RESULT_TABLES = ('contents', 'files', 'instances', 'file_sources', 'folders', 'property_groups',
                 'properties', 'tag_lists', 'tags', 'content_values', 'instance_values',
                 'content_tag_values', 'instance_tag_values')
# The unique keys of the entity tables (layout §3): table -> (key columns, the column set NULL to
# free it, the condition of the rows the key is about). Every row holds its key, dead or alive.
UNIQUE_KEYS = {
    'files': (('folder_id', 'name'), 'name', None),
    'folders': (('parent', 'name'), 'name', 'parent IS NOT NULL'),
    'folders_root': (('source_id',), 'source_id', 'parent IS NULL'),
    'instances': (('key',), 'key', None),
    'contents': (('hash',), 'hash', None),
}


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
    base row. Empty in a sound file: only an erase removes a base row, and it removes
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
    before it, is left NULL (the holder keeps it). Run after a v2
    migration. Returns the number of rows added."""
    from panoptic_datadb.resolver import fold_at_h, to_stored, value_columns
    from itertools import groupby
    added = 0
    for info in table_ids.TABLES.values():
        if info.log is not table_ids.LogKind.CHANGES:
            continue
        missing = _ids_without_row(conn, info)
        if not missing:
            continue
        values = value_columns(info)
        extra = {'born': 0} if info.id == table_ids.TAGS else {}
        cols = ('id', *values, *extra, 'sequence', 'deleted')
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
                _state, last = fold_at_h(info, [(op, v, c) for _k, op, v, c in group])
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
                rows.append((k1, *stored, *extra.values(), 0, 1))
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


# data.db for `sqlite_file.open_conn`: no upgrade step (any other layout is refused); the
# objects checked are the tables, indexes and triggers of `DDL`.
DATA_FILE = DbFile(
    name='data.db',
    version=UserVersion(LAYOUT_VERSION, refuse=_refuse),
    create=_create,
    file_pragmas=FILE_PRAGMAS,
    connection_pragmas=CONNECTION_PRAGMAS,
    missing=_missing_names,
    add_missing=add_missing,
    added_in_place=ADDED_TO_LAYOUT_8,
    prepare=check_sqlite_version,
    after_open=_drop_retired,
)
# The deferred v2 migration makes the file without the system rows
DATA_FILE_WITHOUT_SYSTEM_ROWS = replace(DATA_FILE, create=partial(_create, system_rows=False))
