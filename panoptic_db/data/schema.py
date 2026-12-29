"""The tables of data.db (`DDL`), how the file is opened or created, and its transactions.

Python's sqlite3 never opens or commits a transaction here: each one is explicit
(`write_transaction`, `read_transaction`)."""
import sqlite3
import time
from contextlib import contextmanager
from pathlib import Path

from panoptic_db.data import codec, table_ids
from panoptic_db.sqlite import (
    CREATE, READ_ONLY, READ_WRITE, DamagedFileError, DbFile, FileVersionError,
    UserVersion, open_conn,
)

LAYOUT_VERSION = 11
MIN_SQLITE_VERSION = (3, 37, 0)

# Set once, at creation, in this order: a WAL file cannot change its page size.
FILE_PRAGMAS = (
    "PRAGMA page_size = 8192",
    "PRAGMA journal_mode = WAL",
)

# Set by every connection, after `sqlite.BASE_PRAGMAS`.
CONNECTION_PRAGMAS = (
    "PRAGMA mmap_size = 1073741824",
    # 64 MiB of page cache: a large write reads the same pages again, in scattered order
    "PRAGMA cache_size = -65536",
    # pages (64 MB): the copy of the -wal file into the database slows small commits; above, little gain
    "PRAGMA wal_autocheckpoint = 8192",
)

# The only definition of the tables.
DDL = """\
-- In every table: `sequence` is the write that last changed the row. `deleted` = 1 is a dead row,
-- hidden from reads: an object keeps its id and its name or hash there until it is erased.
-- AUTOINCREMENT: an id is never handed out twice, even after its row is erased.

-- An image, or a zone of one (a subcontent, which has a content_zones row).
CREATE TABLE contents (
  id   INTEGER PRIMARY KEY AUTOINCREMENT,
  kind INTEGER NOT NULL,              -- 1 image
  hash BLOB NOT NULL UNIQUE,          -- one byte for the algorithm, then the digest. For a
                                      -- subcontent: of its parent's hash and its zone
  sequence INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0
) STRICT;
CREATE INDEX contents_seq ON contents(sequence);
CREATE INDEX contents_dead ON contents(deleted) WHERE deleted = 1;
-- The zone of each subcontent. Written once with it and never changed, so not logged; kept while
-- the subcontent is dead, removed only by an erase.
CREATE TABLE content_zones (
  content_id INTEGER PRIMARY KEY,     -- → contents.id, the subcontent
  parent_id  INTEGER NOT NULL,        -- → contents.id, a root content
  info       TEXT,                    -- where it comes from, a free JSON object, e.g. label, confidence
  x0 INTEGER NOT NULL, y0 INTEGER NOT NULL, -- box, in 1/10000 of the parent's frame
  x1 INTEGER NOT NULL, y1 INTEGER NOT NULL, -- after EXIF rotation
  polygon    TEXT                     -- outline inside the box, JSON [x, y, x, y, …] in the same
                                      -- unit; NULL: the zone is the box
) STRICT;
CREATE INDEX content_zones_parent ON content_zones(parent_id);

-- A name in a folder, which points to one content.
CREATE TABLE files (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  folder_id INTEGER NOT NULL,         -- → folders.id
  content_id INTEGER NOT NULL,        -- → contents.id
  name  TEXT NOT NULL,
  created_at INTEGER,                 -- unix ms. NULL: unknown
  sequence INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0
) STRICT;
CREATE UNIQUE INDEX files_location ON files(folder_id, name);   -- dead rows included
CREATE INDEX files_content ON files(content_id) WHERE deleted = 0;
CREATE INDEX files_seq     ON files(sequence);
CREATE INDEX files_dead ON files(deleted) WHERE deleted = 1;

-- An entry of the collection.
CREATE TABLE instances (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  sequence INTEGER NOT NULL,          -- also moves when its instance_contents rows change
  deleted INTEGER NOT NULL DEFAULT 0
) STRICT;
CREATE INDEX instances_seq ON instances(sequence);
CREATE INDEX instances_dead ON instances(deleted) WHERE deleted = 1;

-- The ordered contents of each instance, always rewritten whole.
CREATE TABLE instance_contents (
  instance_id INTEGER NOT NULL,       -- → instances.id
  position    INTEGER NOT NULL,       -- 0, 1, 2… with no gap
  content_id  INTEGER NOT NULL,       -- → contents.id
  PRIMARY KEY (instance_id, position)
) STRICT, WITHOUT ROWID;
CREATE UNIQUE INDEX instance_contents_content ON instance_contents(content_id, instance_id);

-- Where folders and files come from.
CREATE TABLE file_sources (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dtype TEXT NOT NULL, name TEXT,
  root_url TEXT NOT NULL,             -- the path of the root folder; the other paths follow from it
  sequence INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0
) STRICT;

-- A folder stores its name, not its path.
CREATE TABLE folders (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source_id INTEGER NOT NULL,         -- → file_sources.id
  parent INTEGER,                     -- → folders.id. NULL: the root folder of the source
  name TEXT NOT NULL,                 -- '' for a root
  sequence INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0
) STRICT;
CREATE UNIQUE INDEX folders_location ON folders(parent, name);
CREATE UNIQUE INDEX folders_root ON folders(source_id) WHERE parent IS NULL;  -- one root per source
CREATE INDEX folders_seq ON folders(sequence);

CREATE TABLE property_groups (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, sequence INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0
) STRICT;

CREATE TABLE properties (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  dtype TEXT NOT NULL,                -- the type of its values
  mode TEXT NOT NULL,                 -- 'content' (subcontents included) or 'instance'
  name TEXT,
  writer TEXT,                        -- the only commit source that writes its values. NULL: every one
  tag_list_id INTEGER,                -- → tag_lists.id, for the tag types
  property_group_id INTEGER,          -- → property_groups.id
  sequence INTEGER NOT NULL,
  born INTEGER NOT NULL DEFAULT 0,    -- sequence at which it last came back, 0 if never: its
                                      -- cells are sent again
  deleted INTEGER NOT NULL DEFAULT 0
) STRICT;

CREATE TABLE tag_lists (
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT, sequence INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0
) STRICT;

CREATE TABLE tags (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  list_id INTEGER NOT NULL,           -- → tag_lists.id
  parents TEXT NOT NULL DEFAULT '[]', -- JSON array of tag ids
  value TEXT, color INTEGER, sequence INTEGER NOT NULL,
  born INTEGER NOT NULL DEFAULT 0,    -- sequence at which it last came back, 0 if never: its
                                      -- cells are sent again to a reader older than that
  deleted INTEGER NOT NULL DEFAULT 0  -- a dead tag hides its cells, which keep their own `deleted`
) STRICT;
CREATE INDEX tags_list ON tags(list_id) WHERE deleted = 0;
CREATE INDEX tags_seq ON tags(sequence);
CREATE INDEX tags_dead ON tags(deleted) WHERE deleted = 1;
-- Dead tags whose hidden cells were removed: the cells are rebuilt from the log if the tag comes back.
CREATE TABLE vacuumed_tags (tag_id INTEGER PRIMARY KEY) STRICT;
-- Links left out of the tables though the log has them: their owner is not shown, or the tag parent
-- would close a loop. A row is resolved again when its owner comes back. Not logged.
CREATE TABLE hidden_links (
  owner_table INTEGER NOT NULL,       -- table id of the owner: folder, source, content or parent tag
  owner_id    INTEGER NOT NULL,
  table_id    INTEGER NOT NULL,       -- table id of the row: instance, file, folder or tag
  id          INTEGER NOT NULL,
  PRIMARY KEY (owner_table, owner_id, table_id, id)
) STRICT, WITHOUT ROWID;
CREATE INDEX hidden_links_row ON hidden_links(table_id, id);

-- The history. Commit 0 is the baseline, made with the file: it holds the compacted history.
CREATE TABLE commits (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  group_id INTEGER,                   -- commits of one group are switched together
  source TEXT NOT NULL,               -- what wrote it, e.g. 'ui'; 'baseline' for commit 0
  timestamp INTEGER NOT NULL,         -- unix ms, UTC
  active INTEGER NOT NULL,            -- 0 once switched off
  author TEXT                         -- the user
) STRICT;

-- One row per row a commit touched. All the tables above and below that hold data are the result of
-- the active commits of this log, but for content_zones.
CREATE TABLE entity_log (
  table_id  INTEGER NOT NULL,         -- table_ids.TABLES, which gives the meaning of k1, k2, k3
  k1        INTEGER NOT NULL,
  k2        INTEGER NOT NULL DEFAULT 0,   -- 0: not part of this key
  k3        INTEGER NOT NULL DEFAULT 0,   -- the tag id in the *_tag_values tables (0 for op 4), else 0
  commit_id INTEGER NOT NULL,         -- → commits.id
  op        INTEGER NOT NULL,         -- 1 create, 2 update, 3 delete, 4 the whole cell of tags is set,
                                      -- 5 restore
  value     ANY,                      -- *_values: the value. *_tag_values: the weight. Else NULL
  changes   TEXT,                     -- other tables: JSON object of the fields set. For a delete,
                                      -- NULL, or the last state once compacted
  PRIMARY KEY (table_id, k1, k2, k3, commit_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX entity_log_commit ON entity_log(commit_id);
CREATE INDEX entity_log_tag    ON entity_log(k3) WHERE k3 > 0;

CREATE TABLE sequence (id INTEGER NOT NULL) STRICT;   -- one row: the last sequence handed out
INSERT INTO sequence (id) VALUES (0);

CREATE TABLE baseline (               -- one row: how far the history is compacted
  horizon INTEGER NOT NULL            -- the last compacted commit
) STRICT;
INSERT INTO baseline (horizon) VALUES (0);

CREATE TABLE erasure (               -- one row: what a reader cannot learn from the changes
  horizon INTEGER NOT NULL,          -- a reader whose last sequence is below it must reload
  count   INTEGER NOT NULL           -- moves when log or commit rows are removed or rewritten
) STRICT;
INSERT INTO erasure (horizon, count) VALUES (0, 0);

-- The cells. The property comes first in the key: one column is one contiguous range.
CREATE TABLE content_values (
  property_id INTEGER NOT NULL,       -- → properties.id
  content_id  INTEGER NOT NULL,       -- → contents.id
  value       ANY NOT NULL,           -- stored as `codec.encode_value` gives it; a tag id for `tag`,
                                      -- the JSON list of the zones for `zones`
  sequence    INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (property_id, content_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX content_values_seq ON content_values(sequence) WHERE deleted = 0;
CREATE INDEX content_values_dead ON content_values(sequence) WHERE deleted = 1;

CREATE TABLE instance_values (
  property_id INTEGER NOT NULL,
  instance_id INTEGER NOT NULL,       -- → instances.id
  value       ANY NOT NULL,
  sequence    INTEGER NOT NULL,
  deleted INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (property_id, instance_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX instance_values_seq ON instance_values(sequence) WHERE deleted = 0;
CREATE INDEX instance_values_dead ON instance_values(sequence) WHERE deleted = 1;

-- The cells of the types multi_tags and weighted_multi_tags: one row per tag of a cell.
CREATE TABLE content_tag_values (
  property_id INTEGER NOT NULL,
  content_id  INTEGER NOT NULL,       -- → contents.id
  tag_id      INTEGER NOT NULL,       -- → tags.id
  sequence    INTEGER NOT NULL,
  weight      REAL,                   -- 0 to 1 for weighted_multi_tags, NULL for multi_tags
  deleted INTEGER NOT NULL DEFAULT 0,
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
  deleted INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (property_id, instance_id, tag_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX instance_tag_values_tag ON instance_tag_values(tag_id) WHERE deleted = 0;
CREATE INDEX instance_tag_values_seq ON instance_tag_values(sequence) WHERE deleted = 0;
CREATE INDEX instance_tag_values_dead ON instance_tag_values(sequence) WHERE deleted = 1;

-- The labels of the zones, to search by tag: a copy of the cells of type `zones`, written with them by the
-- resolver. The labels of a dead tag are kept.
CREATE TABLE zone_labels (
  property_id INTEGER NOT NULL,
  content_id  INTEGER NOT NULL,
  position    INTEGER NOT NULL,       -- of the zone in the list of its cell, from 0
  tag_id      INTEGER NOT NULL,       -- → tags.id
  weight      REAL NOT NULL,          -- 0 to 1
  PRIMARY KEY (property_id, content_id, position, tag_id)
) STRICT, WITHOUT ROWID;
CREATE INDEX zone_labels_tag ON zone_labels(tag_id);

"""

BASELINE_COMMIT_SQL = (
    "INSERT INTO commits (id, group_id, source, timestamp, active, author) "
    "VALUES (0, NULL, 'baseline', ?, 1, NULL)"
)


def _create_system_rows(conn: sqlite3.Connection) -> None:
    """Insert the built-in properties the file stores, logged under commit 0. The ids of other
    properties start above `RESERVED_MAX_ID`."""
    seq = conn.execute("UPDATE sequence SET id = id + 1 RETURNING id").fetchall()[0][0]
    for p in table_ids.SYSTEM_PROPERTY_ROWS:
        fields = {'dtype': p.dtype, 'mode': p.mode, 'name': p.name, 'writer': p.writer,
                  'tag_list_id': None, 'property_group_id': None}
        conn.execute(
            "INSERT INTO properties (id, dtype, mode, name, writer, tag_list_id, "
            "property_group_id, sequence) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", (p.id, *fields.values(), seq))
        _log_create(conn, table_ids.PROPERTIES, p.id, fields)
    # the insert above made the row of `properties` in `sqlite_sequence`
    conn.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = 'properties'", (table_ids.RESERVED_MAX_ID,))


def _log_create(conn: sqlite3.Connection, table_id: int, row_id: int, fields: dict) -> None:
    changes = {f: fields[f] for f in table_ids.TABLES[table_id].fields}
    conn.execute(
        "INSERT INTO entity_log (table_id, k1, k2, k3, commit_id, op, value, changes) "
        "VALUES (?, ?, 0, 0, 0, ?, NULL, ?)",
        (table_id, row_id, table_ids.OP_CREATE, codec.dump_json(changes)))


class LayoutError(Exception):
    """data.db cannot be opened as version `LAYOUT_VERSION`."""


class SQLiteVersionError(LayoutError):
    """The SQLite library is older than `MIN_SQLITE_VERSION`."""

    def __init__(self, found: str):
        self.found = found
        need = '.'.join(map(str, MIN_SQLITE_VERSION))
        super().__init__(
            f"SQLite {found} is too old for data.db layout {LAYOUT_VERSION}: "
            f"SQLite {need} or later is needed (STRICT tables). Upgrade Python or its SQLite library."
        )


class LayoutVersionError(LayoutError, FileVersionError):
    """The file is not at version `LAYOUT_VERSION`.

    `found` is its `user_version`. 0 with `has_tables` is a file of an older format; 0 without is an
    empty file opened without create."""

    def __init__(self, path, found: int, has_tables: bool):
        self.path = Path(path)
        self.found = found
        self.has_tables = has_tables
        if found == 0 and has_tables:
            why = "it has tables but no layout version (a file of an older format)"
        elif found == 0:
            why = "it is empty and was opened without create"
        else:
            why = f"its layout version is {found}"
        super().__init__(f"{self.path} is not a data.db of layout {LAYOUT_VERSION}: {why}")


def check_sqlite_version(conn: sqlite3.Connection) -> None:
    """Refuse a SQLite library older than `MIN_SQLITE_VERSION`."""
    _check_version_text(conn.execute("SELECT sqlite_version()").fetchone()[0])


def _check_version_text(found: str) -> None:
    if _version_tuple(found) < MIN_SQLITE_VERSION:
        raise SQLiteVersionError(found)


def _version_tuple(text: str) -> tuple[int, ...]:
    return tuple(int(part) for part in text.split('.')[:3])


def open_data_db(path, *, create: bool = True, readonly: bool = False, check: bool = False,
                 check_same_thread: bool = False) -> sqlite3.Connection:
    """Open data.db, creating it when it is new.

    - `create=False`: never makes a file.
    - `readonly=True`: the connection cannot write.
    - `check=True`: runs `quick_check` first, a full read of the file.

    Raises `LayoutVersionError` for a file of another version, `DamagedFileError` for a file that is
    corrupt or lacks a table or index."""
    # checked before connecting, so that a refusal leaves no empty file behind
    _check_version_text(sqlite3.sqlite_version)
    mode = READ_ONLY if readonly else CREATE if create else READ_WRITE
    return open_conn(DATA_FILE, path, mode, check=check, check_same_thread=check_same_thread)


def _layout_state(conn: sqlite3.Connection) -> tuple[int, bool]:
    # one statement, so one snapshot: two reads could straddle the creation by another connection
    version, objects = conn.execute(
        "SELECT (SELECT user_version FROM pragma_user_version), "
        "(SELECT count(*) FROM sqlite_master)").fetchone()
    return version, objects > 0


def _create(conn: sqlite3.Connection) -> None:
    """Create the tables in a new file, in one transaction: a crash leaves an empty file.

    A file another process made meanwhile is left as it is."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        version, has_tables = _layout_state(conn)
        if version == 0 and not has_tables:
            # not executescript: it commits the open transaction first
            for statement in ddl_statements():
                conn.execute(statement)
            conn.execute(BASELINE_COMMIT_SQL, (now_ms(),))
            _create_system_rows(conn)
            conn.execute(f"PRAGMA user_version = {LAYOUT_VERSION}")
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def ddl_statements(script: str = DDL) -> list[str]:
    """Split an SQL script into statements. Comments may hold `;`."""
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
    """Unix ms, UTC."""
    return time.time_ns() // 1_000_000


@contextmanager
def plain_transaction(conn: sqlite3.Connection):
    """One write that takes no sequence: yields a cursor. An exception, that of the COMMIT included (a full
    disk), rolls everything back."""
    if conn.in_transaction:
        raise RuntimeError("a transaction is already open on this connection")
    cur = conn.cursor()
    cur.execute("BEGIN IMMEDIATE")
    try:
        yield cur
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    finally:
        cur.close()


@contextmanager
def write_transaction(conn: sqlite3.Connection):
    """One write: yields `(cursor, seq)`, `seq` being the new sequence to stamp on every row written.

    An exception rolls everything back, the sequence included."""
    with plain_transaction(conn) as cur:
        # fetchall: a RETURNING statement must be read to its end before anything else runs
        yield cur, cur.execute("UPDATE sequence SET id = id + 1 RETURNING id").fetchall()[0][0]


@contextmanager
def read_transaction(conn: sqlite3.Connection):
    """One snapshot: yields `(cursor, seq)`; every read through it sees the file exactly at `seq`."""
    if conn.in_transaction:
        raise RuntimeError("read_transaction: a transaction is already open on this connection")
    cur = conn.cursor()
    cur.execute("BEGIN")
    try:
        # the snapshot is taken at the first read, not at BEGIN
        seq = cur.execute("SELECT id FROM sequence").fetchall()[0][0]
        yield cur, seq
    finally:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        cur.close()


def _missing(conn: sqlite3.Connection, script: str = DDL) -> list[str]:
    """The statements of `script` that create an object the file lacks, in order."""
    have = {r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type IN ('table', 'index')")}
    out = []
    for statement in ddl_statements(script):
        name = _object_name(statement)
        if name is not None and name not in have:
            out.append(statement)
    return out


def _object_name(statement: str) -> str | None:
    """The name of the object a `CREATE` statement makes, None for another statement."""
    bare = ' '.join(line for line in statement.splitlines() if not line.lstrip().startswith('--'))
    words = bare.split()
    kind = next((w for w in ('TABLE', 'INDEX') if w in words[:3]), None)
    return None if kind is None else words[words.index(kind) + 1].split('(')[0]


def _missing_names(conn: sqlite3.Connection) -> list[str]:
    return [_object_name(statement) for statement in _missing(conn)]


# There is no upgrade step: a file of another version is refused.
DATA_FILE = DbFile(
    name='data.db',
    version=UserVersion(LAYOUT_VERSION, refuse=LayoutVersionError),
    create=_create,
    file_pragmas=FILE_PRAGMAS,
    connection_pragmas=CONNECTION_PRAGMAS,
    missing=_missing_names,
    prepare=check_sqlite_version,
)
