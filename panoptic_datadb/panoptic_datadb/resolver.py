"""Resolver of data.db: result rows from `entity_log`
(layout §3 history and deletes, §7 writer rules 3 and 7).

An entity's state is a pure function of its enabled log rows (commit 0, the baseline, and the
active commits), folded in commit id order (`fold`). Existence is causal: op 1 creates, op 3
deletes, and an op 2 on an entity that is not alive is ignored.

A `Resolver` runs one re-resolution pass inside a write transaction, under that transaction's
sequence. The keys to resolve are collected in a temp table; tables are resolved owners first
(`RESOLVE_ORDER`), so that when a row is resolved its owners already hold their new state in
the result tables. For each key the pass compares the resolved row with the stored one and:

- writes nothing when they are equal;
- upserts the row, stamped with the sequence, when it is new or changed;
- marks the stored row dead (`deleted = 1`, stamped) when the entity resolves to nothing; the
  dead row is the delete readers see (`reader.dead_rows`). Only an erase removes an entity row, so a delete never frees its id; an
  entity alive by its log but never shown (replay order) gets a dead row too (`_dead_rows`).
  A flip brings a dead row back: the same row, `deleted = 0` again (a new commit never does,
  `_refuse_revive`). A value or tag cell that dies
  on its own stays dead as well (until `reader.erase_dead_cells`); an alive one whose owner died is
  removed (layout §3: the owner's dead row stands for the rows it owns). When a flip brings an
  owner back, its cells the log leaves empty get a dead row (`_tell_empty`).

When an owner dies, its owned cells are deleted from the result tables in bulk, with no
dead row of their own (the tags of a dead list are marked dead); a dead tag is the exception:
its rows stay, hidden from readers, until `vacuum` (layout §3, hidden rows). When an owner comes back (or a property changes kind between `tag`
and `multi_tags`), the keys of its owned rows are read from `entity_log` and added to the pass;
when they are a large share of a property's log (a property, most of a tag list or most rows
coming back), that property's log range is scanned in key order instead (`_add_range`).

Every logged table is resolved: schema (20-23), contents (14), structure (10-13) and the values
of instances and contents (1, 2 and 4, 5). The rules per table are the
small tables of functions `_ALIVE`, `_ADJUST`, `_OWNER_DEAD` and `_CASCADES`.

Contents (table 14) are logged like any row: op 1 with `kind`, `hash` (hex, null for a
subcontent) and `size` creates one (once: the writer refuses a second create), op 3 deletes it.
A flip brings a dead content back under its id; a subcontent's zone is in the register
`content_zones`. `_resolve_contents` folds
them, a subcontent alive only while its parent is; their cascades (subcontents, content values,
the files and instances showing them) are its own.

An instance's logged field `contents` is its whole ordered list of `[content_id, file_id]` pairs:
resolving an instance writes its `instances` row and rewrites its `instance_files` rows
(positions 0..n-1), stamped through `instances.sequence`. A tag row's state is `(weight,)`:
NULL for `multi_tags`, a REAL for `weighted_multi_tags` (normalized by the property's dtype).

Replay order (layout §3 notes): an undo or redo is never refused for what other commits built
on the commits it flips. The result is what the enabled commits give, in commit id order, and
what hangs on something not shown is left out, not refused:

- a folder is shown when its chain of parents reaches the root of its source, every folder on
  it alive and of that source, and the source alive (`_resolve_folders`). A folder cycle made by
  undo and redo reaches no root: its folders are left out until a flip breaks it;
- a file is shown when its folder is shown and its image alive;
- an instance's list leaves out its images that are not alive (`_instance_adjust`);
- a tag's parent links follow the cycle rule (`refused_links`, `_settle_tag_tree`), in
  writes and flips alike: the log keeps the intent, the result is cut. Each cut link is a
  `hidden_links` row (owner: the parent), a cache the log gives back, so that a pass works
  out only the cycles near the tags it touched, never a whole list.

Each other link left out is a `hidden_links` row, so that the row is resolved again when its owner
comes back (`_add_hidden`). A write (`strict`, the default) is checked instead: a pass that
would leave out a row that was shown raises `ConflictError` and the
caller's transaction writes nothing. Only flips (`strict=False`) apply the rules. The unique
indexes (`files_location`, `folders_location`, `folders_root`, `instances.key`,
`contents.hash`) hold in both: a result that breaks one raises `ConflictError` (an
`IntegrityError` the writer turns into it). The observed columns of files and folders are
never written here.
"""
import json
import sqlite3
from itertools import chain, groupby

from panoptic_datadb import codec
from panoptic_datadb.errors import ConflictError, WriteError
from panoptic_datadb.table_ids import (
    KIND_IMAGE, FILES, FILE_SOURCES, FOLDERS, CONTENTS, CONTENT_TAG_VALUES, CONTENT_VALUES,
    INSTANCES, INSTANCE_TAG_VALUES, INSTANCE_VALUES, LogKind, MODE_FILE, MODE_INSTANCE, OBSERVED_DEFAULTS, OP_CREATE, OP_DELETE, OP_UPDATE, PROPERTIES,
    PROPERTY_GROUPS, TABLES, TAGS, TAG_LISTS, TAG_ROW_DTYPES, TAG_TABLE_IDS, TableInfo,
)

# Owners before the rows they own: tag lists own tags; properties and tags own value rows;
# contents and instances own their value rows (a content's subcontents are contents, resolved
# with it). Sources, folders, files and instances come in that order so that the structure
# check and the instance references see their final state.
RESOLVE_ORDER = (TAG_LISTS, PROPERTY_GROUPS, PROPERTIES, TAGS, CONTENTS,
                 FILE_SOURCES, FOLDERS, FILES, INSTANCES,
                 INSTANCE_VALUES, CONTENT_VALUES, INSTANCE_TAG_VALUES, CONTENT_TAG_VALUES)

# The value and tag tables a property's rows can live in.
PROPERTY_ROW_TABLES = (INSTANCE_VALUES, CONTENT_VALUES, INSTANCE_TAG_VALUES, CONTENT_TAG_VALUES)

# The mode a property must have for its rows to live in each table.
TABLE_MODE = {INSTANCE_VALUES: MODE_INSTANCE, INSTANCE_TAG_VALUES: MODE_INSTANCE,
              CONTENT_VALUES: MODE_FILE, CONTENT_TAG_VALUES: MODE_FILE}

# The row owner of each value table (k2): an instance or a content.
ROW_OWNER = {INSTANCE_VALUES: INSTANCES, INSTANCE_TAG_VALUES: INSTANCES,
             CONTENT_VALUES: CONTENTS, CONTENT_TAG_VALUES: CONTENTS}

# The value and tag tables of the rows of each property mode.
MODE_TABLES = {MODE_INSTANCE: (INSTANCE_VALUES, INSTANCE_TAG_VALUES),
               MODE_FILE: (CONTENT_VALUES, CONTENT_TAG_VALUES)}

# Tables whose result rows hold observed columns or unique keys besides the id: upserted with
# `ON CONFLICT (id) DO UPDATE` (never `INSERT OR REPLACE`, which would reset the observed
# columns and silently delete a row holding the same unique key).
STRUCTURE_TABLES = (FILE_SOURCES, FOLDERS, FILES, INSTANCES)
# The column set NULL to free a dead row's unique key (`schema.UNIQUE_KEYS`); a root folder
# (no parent) also frees its source (`folders_root`).
_KEY_COLUMNS = {FILES: 'name', FOLDERS: 'name', INSTANCES: 'key'}


def _without_key(table_id: int, cols, row) -> tuple:
    """`row` (values in `cols` order) with its unique key columns NULL."""
    row = dict(zip(cols, row))
    row[_KEY_COLUMNS[table_id]] = None
    if table_id == FOLDERS and row.get('parent') is None:
        row['source_id'] = None
    return tuple(row[c] for c in cols)

PENDING_TABLE = 'temp.resolve_pending'
_PENDING_DDL = (
    "CREATE TEMP TABLE IF NOT EXISTS resolve_pending ("
    "table_id INTEGER NOT NULL, k1 INTEGER NOT NULL, k2 INTEGER NOT NULL, k3 INTEGER NOT NULL, "
    "PRIMARY KEY (table_id, k1, k2, k3)) WITHOUT ROWID"
)

# A cascade that brings back at least 1/_RANGE_SHARE of an owner table (and _RANGE_MIN rows)
# scans the log ranges of the rows it owns instead of collecting their keys (`_add_range`).
_RANGE_SHARE = 4
_RANGE_MIN = 64

_IDS_DDL = "CREATE TEMP TABLE IF NOT EXISTS resolve_ids (id INTEGER PRIMARY KEY)"
IDS_TABLE = 'temp.resolve_ids'

# JSON-encoded columns of the result tables (`changes` holds them as plain JSON values).
# An instance's `contents` is not a column: its stored form is this JSON text, built from the
# `instance_files` rows (`instance_lists`).
JSON_FIELDS = {(TAGS, 'parents'), (FILE_SOURCES, 'metadata'),
               (INSTANCES, 'contents')}
# BLOB columns, held in `changes` as hex text (JSON has no bytes). None at present; kept for
# the codepaths that honour it.
HEX_FIELDS: set = set()


# ---------------------------------------------------------------------------------------------
# fold: one entity's state from its enabled log rows

def fold(info: TableInfo, rows):
    """Fold the enabled log rows `(op, value, changes)` of one entity, in commit id order.

    Returns `None` when the entity is not alive, else its state: the value (value tables),
    `(weight,)` (tag rows; weight None for `multi_tags`), or a dict of every logged field
    (entities with `changes`).
    """
    state = None
    for op, value, changes in rows:
        state = fold_step(info, state, op, value, changes)
    return state


def fold_step(info: TableInfo, state, op, value, changes):
    """One log row folded onto `state` (see fold)."""
    if op == OP_DELETE:
        return None
    if op == OP_CREATE:
        return _created(info, value, changes)
    if op == OP_UPDATE and state is not None:
        return _updated(info, state, value, changes)
    return state   # an update of an entity that is not alive is ignored (causal existence)


def fold_at_h(info, rows) -> tuple:
    """`(state, last)`: the entity's state after its active rows (the resolver's fold), and its
    last alive state (None if it never was alive)."""
    state = last = None
    for op, value, changes in rows:
        if op == OP_DELETE and changes is not None:   # a marker: the state it was deleted in
            last = fold_step(info, None, OP_CREATE, None, changes)
        state = fold_step(info, state, op, value, changes)
        if state is not None:
            last = state
    return state, last


def _created(info: TableInfo, value, changes):
    if info.log is LogKind.VALUE:
        return value  # a NULL value (an outside writer's) is no value
    if info.log is LogKind.TAG_ROW:
        return (value,)
    # op 1 starts from every field NULL, then sets the fields it carries
    state = dict.fromkeys(info.fields)
    state.update(_logged_fields(info, changes))
    return state


def _updated(info: TableInfo, state, value, changes):
    if info.log is LogKind.VALUE:
        return value if value is not None else state
    if info.log is LogKind.TAG_ROW:
        return (value,)   # op 2 changes the weight
    return {**state, **_logged_fields(info, changes)}


def _logged_fields(info: TableInfo, changes) -> dict:
    if not changes:
        return {}
    data = json.loads(changes)
    return {f: v for f, v in data.items() if f in info.fields}


# ---------------------------------------------------------------------------------------------
# stored form of a state, as in the result table (without key and sequence)

def value_columns(info: TableInfo) -> tuple[str, ...]:
    """Columns of the result table besides the key and `sequence`. An instance's `images` is
    not among them: it is its `instance_files` rows."""
    if info.log is LogKind.VALUE:
        return ('value',)
    if info.log is LogKind.TAG_ROW:
        return ('weight',)
    if info.id == INSTANCES:
        return ('key',)
    return info.fields


def contents_json(images) -> str:
    """The canonical stored form of an instance's list (pairs as JSON arrays, no spaces)."""
    return json.dumps([[i, f] for i, f in images], separators=(',', ':'))


def instance_lists(cur, ids) -> dict[int, list]:
    """instance id -> its `[[content_id, file_id], ...]` in position order (empty when none)."""
    ids = list(ids)
    out = {i: [] for i in ids}
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        for iid, content_id, file_id in cur.execute(
                "SELECT instance_id, content_id, file_id FROM instance_files WHERE instance_id IN "
                f"({', '.join('?' * len(chunk))}) ORDER BY instance_id, position", chunk):
            out[iid].append([content_id, file_id])
    return out


def read_stored(cur, info: TableInfo, where: str, params) -> dict:
    """key (k1, k2, k3) -> stored tuple (`to_stored` form) of the live result rows matching
    `where` (on alias r)."""
    cols = ''.join(f", r.{c}" for c in value_columns(info))
    keys = ', '.join(f"r.{k}" for k in info.keys)
    pad = ', 0' * (3 - len(info.keys))
    rows = cur.execute(f"SELECT {keys}{pad}{cols} FROM {info.table} r WHERE ({where})"
                       + " AND r.deleted = 0", params).fetchall()
    out = {tuple(r[:3]): tuple(r[3:]) for r in rows}
    if info.id == INSTANCES and out:
        lists = instance_lists(cur, [k[0] for k in out])
        out = {k: (*v, contents_json(lists[k[0]])) for k, v in out.items()}
    return out


def _to_column(table_id: int, name: str, v):
    if v is None:
        return None
    if (table_id, name) == (INSTANCES, 'contents'):
        return contents_json(v)
    if (table_id, name) in JSON_FIELDS:
        return json.dumps(v, separators=(',', ':'), ensure_ascii=False)
    if (table_id, name) in HEX_FIELDS:
        return bytes.fromhex(v)
    return v


def _from_column(table_id: int, name: str, v):
    if v is None:
        return None
    if (table_id, name) in JSON_FIELDS:
        return json.loads(v)
    if (table_id, name) in HEX_FIELDS:
        return bytes(v).hex()
    return v


def to_stored(info: TableInfo, state) -> tuple:
    if info.log is LogKind.VALUE:
        return (state,)
    if info.log is LogKind.TAG_ROW:
        return tuple(state)
    return tuple(_to_column(info.id, f, state[f]) for f in info.fields)


def from_stored(info: TableInfo, stored: tuple) -> dict:
    """Stored columns of a `changes` entity → its fields (JSON decoded, BLOBs as hex)."""
    return {f: _from_column(info.id, f, v) for f, v in zip(info.fields, stored)}


def same_row(a, b) -> bool:
    """Equal stored rows, SQLite type included (1 and 1.0 differ, as they do on disk)."""
    if a is None or b is None:
        return a is b
    return len(a) == len(b) and all(type(x) is type(y) and x == y for x, y in zip(a, b))


def normalize_weight(dtype, state):
    """A tag row's `(weight,)` as its property's dtype stores it (layout §3 notes, weighted tags):
    NULL for `multi_tags`; a weighted row with no weight (logged before a type change, then
    the change undone and redone out of order) takes 1.0, the weight a type change gives."""
    if dtype == codec.WEIGHTED_MULTI_TAGS:
        return state if state[0] is not None else (1.0,)
    return (None,)


def drop_contents(state, dropped):
    """An instance whose list names contents left out (`dropped(content_id)`) keeps the others,
    positions closed up."""
    pairs = state.get('contents') or []
    kept = [list(p) for p in pairs if not dropped(p[0])]
    if len(kept) == len(pairs):
        return state
    return {**state, 'contents': kept}


def kind_matches(table_id: int, dtype, mode) -> bool:
    """Whether a property of this dtype and mode keeps its rows in `table_id` (layout §4): a `tag`
    cell is a plain value, `multi_tags` cells are tag table rows."""
    if TABLE_MODE.get(table_id) != mode:
        return False
    if table_id in TAG_TABLE_IDS:
        return dtype in TAG_ROW_DTYPES
    return dtype not in codec.ROW_DTYPES


# ---------------------------------------------------------------------------------------------
# owners, read from the result tables

class _Owners:
    """Alive owners as the result tables hold them, cached for one table of the pass. Owners
    are resolved before the rows they own, so their rows are final when this reads them."""

    def __init__(self, cur, table_id: int, every_row: bool = False):
        self.cur = cur
        self._properties = {}
        self._kinds = {}
        self._tags = {}
        self._lists = {}
        self._contents = {}
        self._folders = {}
        # links left out by the rules of this table: (owner_table, owner_id, id, reason)
        self.hidden = []
        # the row owners (k2) of the pending keys that are alive, read in one join
        self._rows = None
        owner = ROW_OWNER.get(table_id)
        if owner is not None and every_row:
            # ranges are resolved: every alive owner, read once (a range spans the whole table)
            self._rows = {r[0] for r in cur.execute(f"SELECT id FROM {TABLES[owner].table} WHERE deleted = 0")}
        elif owner is not None:
            self._rows = {r[0] for r in cur.execute(
                f"SELECT DISTINCT p.k2 FROM {PENDING_TABLE} p CROSS JOIN {TABLES[owner].table} o "
                "ON o.id = p.k2 AND o.deleted = 0 WHERE p.table_id = ?", (table_id,))}

    def row_alive(self, row_id) -> bool:
        """The instance or content a pending value row hangs off is alive."""
        return row_id in self._rows

    def content_alive(self, content_id) -> bool:
        if content_id not in self._contents:
            self._contents[content_id] = self.cur.execute(
                "SELECT 1 FROM contents WHERE id = ? AND deleted = 0", (content_id,)).fetchone() is not None
        return self._contents[content_id]

    def content_gone(self, content_id) -> bool:
        """A content erased for good: no row and no log row (compaction folded its delete). A
        deleted content still has its delete row."""
        return not self.content_alive(content_id) and self.cur.execute(
            "SELECT 1 FROM entity_log WHERE table_id = ? AND k1 = ? LIMIT 1",
            (CONTENTS, content_id)).fetchone() is None

    def folder_shown(self, folder_id) -> bool:
        """The folder has a result row: alive and shown (folders resolve before files)."""
        if folder_id not in self._folders:
            self._folders[folder_id] = self.cur.execute(
                "SELECT 1 FROM folders WHERE id = ? AND deleted = 0", (folder_id,)).fetchone() is not None
        return self._folders[folder_id]

    def hide(self, owner_table: int, owner_id, row_id, reason: str) -> None:
        """Record a link left out: the row `row_id` hangs on an owner that is not shown."""
        self.hidden.append((owner_table, owner_id, row_id, reason))

    def property(self, pid):
        """`(dtype, mode)` of an alive property, else None."""
        if pid not in self._properties:
            self._properties[pid] = self.cur.execute(
                "SELECT dtype, mode FROM properties WHERE id = ? AND deleted = 0", (pid,)).fetchone()
        return self._properties[pid]

    def kind_property(self, table_id: int, pid):
        """`(dtype, mode)` of an alive property whose rows live in `table_id`, else None:
        memoized, as every row of a property asks the same."""
        k = (table_id, pid)
        if k not in self._kinds:
            prop = self.property(pid)
            self._kinds[k] = prop if prop is not None and kind_matches(table_id, *prop) else None
        return self._kinds[k]

    def tag_alive(self, tag_id) -> bool:
        if tag_id not in self._tags:
            self._tags[tag_id] = self.cur.execute(
                "SELECT 1 FROM tags WHERE id = ? AND deleted = 0", (tag_id,)).fetchone() is not None
        return self._tags[tag_id]

    def list_alive(self, list_id) -> bool:
        if list_id not in self._lists:
            self._lists[list_id] = self.cur.execute(
                "SELECT 1 FROM tag_lists WHERE id = ? AND deleted = 0", (list_id,)).fetchone() is not None
        return self._lists[list_id]


# Whether a resolved entity may exist given its owners: `alive(owners, table_id, key, state)`.
# A value or tag row needs its property alive and of the kind of its table; a `tag` cell also
# needs its tag alive; a `multi_tags` row needs its tag alive; a tag needs its list alive.

def _value_alive(owners, table_id, key, state):
    prop = owners.kind_property(table_id, key[0])
    if prop is None or not owners.row_alive(key[1]):
        return False
    return True   # a `tag` cell stays while its tag is dead: readers hide it (layout §3, hidden rows)


def _tag_row_alive(owners, table_id, key, state):
    # a row of a dead tag stays: readers hide it, vacuum removes it (layout §3, hidden rows)
    return owners.kind_property(table_id, key[0]) is not None and owners.row_alive(key[1])


_TAG_LIST_INDEX = TABLES[TAGS].fields.index('list_id')
_TAG_PARENTS_INDEX = TABLES[TAGS].fields.index('parents')


def _tag_alive(owners, table_id, key, state):
    return state['list_id'] is None or owners.list_alive(state['list_id'])


def _file_alive(owners, table_id, key, state):
    """A file is shown when its folder is shown and its image alive (replay order)."""
    file_id, folder_id, content_id = key[0], state['folder_id'], state['content_id']
    shown = True
    if not owners.folder_shown(folder_id):
        owners.hide(FOLDERS, folder_id, file_id, f"file {file_id}: its folder {folder_id} is not alive")
        shown = False
    if not owners.content_alive(content_id):
        owners.hide(CONTENTS, content_id, file_id, f"file {file_id}: its content {content_id} is not in the project")
        shown = False
    return shown


_ALIVE = {
    FILES: _file_alive,
    INSTANCE_VALUES: _value_alive, CONTENT_VALUES: _value_alive,
    INSTANCE_TAG_VALUES: _tag_row_alive, CONTENT_TAG_VALUES: _tag_row_alive,
    TAGS: _tag_alive,
}


# A resolved state adjusted before it is stored: `adjust(owners, key, state) -> state`.
# An instance's list leaves out its images that are not alive (replay order): a deleted one is a
# hidden link, back when the image is; one removed for good (no row, no log row) is just gone.
# `file_id` is a hint, kept as it is even when its file is deleted or removed by compaction
# (layout §3, deletes, references).

def _instance_adjust(owners, key, state):
    if state.get('contents') is None:
        state = {**state, 'contents': []}
    for content_id, _file_id in state['contents']:
        if not owners.content_alive(content_id) and not owners.content_gone(content_id):
            owners.hide(CONTENTS, content_id, key[0], f"instance {key[0]}: its content {content_id} is deleted")
    return drop_contents(state, lambda content_id: not owners.content_alive(content_id))


def _tag_row_adjust(owners, key, state):
    return normalize_weight(owners.property(key[0])[0], state)


# The tables whose rules leave links out (`_Owners.hide`): their `hidden_links` rows are
# rewritten for every row resolved.
_HIDING_TABLES = (FILES, INSTANCES)

_ADJUST = {INSTANCES: _instance_adjust, INSTANCE_TAG_VALUES: _tag_row_adjust,
           CONTENT_TAG_VALUES: _tag_row_adjust}


# Whether a stored row that goes away is covered by a dead owner's dead row:
# `owner_dead(owners, table_id, key, stored)`. Such a cell is removed, not marked dead.

def _value_owner_dead(owners, table_id, key, stored):
    # its property or its row. Not its tag: a cell cleared while its tag is dead stays dead, so
    # that a reader who sees only the tag come back learns the cell is empty
    return owners.property(key[0]) is None or not owners.row_alive(key[1])


_tag_row_owner_dead = _value_owner_dead


def _tag_owner_dead(owners, table_id, key, stored):
    list_id = stored[_TAG_LIST_INDEX]
    return list_id is not None and not owners.list_alive(list_id)


_OWNER_DEAD = {
    INSTANCE_VALUES: _value_owner_dead, CONTENT_VALUES: _value_owner_dead,
    INSTANCE_TAG_VALUES: _tag_row_owner_dead, CONTENT_TAG_VALUES: _tag_row_owner_dead,
    TAGS: _tag_owner_dead,
}


# ---------------------------------------------------------------------------------------------
# the pass

class Resolver:
    """One re-resolution pass, inside an open write transaction, under its sequence `seq`.

    Add the keys to resolve (`add_commits`, `add_keys`), then `run()`. `counts` tells what the
    pass wrote: `upserts`, `deletes`, `dead` (rows marked dead on their own: the deletes readers
    see), `owned_deletes` (rows removed with an owner, or marked dead with it). `strict` (a write) refuses what a flip leaves out (module doc):
    `run` raises `ConflictError` then, and on a broken unique key; the caller's transaction
    must roll back.
    """

    def __init__(self, cur, seq: int, strict: bool = True):
        self.cur = cur
        self.seq = seq
        self.strict = strict
        self.counts = dict.fromkeys(('upserts', 'deletes', 'dead', 'owned_deletes'), 0)
        self.structure = {}   # table_id -> (died, born, changed) of the structural tables
        # tag tree work (`_settle_tag_tree`): list id -> tags born or with new parents (a list
        # with a tag died is there too, with no tag); tags died
        self._tag_lists: dict = {}
        self._tags_died: set = set()
        self._ranges = {}   # table_id -> {k1: [(kind, ids)]} (`_add_range`)
        self._commits: list[int] = []   # `add_commits`
        # a flip brought an owner back (`_tell_empty`)
        self._reborn = False
        cur.execute(_PENDING_DDL)
        cur.execute(_IDS_DDL)
        cur.execute(f"DELETE FROM {PENDING_TABLE}")

    # --- collecting keys ---------------------------------------------------------------------

    def add_commits(self, commit_ids) -> None:
        """Every entity the commits touched (index `entity_log_commit`)."""
        self._commits.extend(commit_ids)
        self.cur.executemany(
            f"INSERT OR IGNORE INTO {PENDING_TABLE} "
            "SELECT table_id, k1, k2, k3 FROM entity_log WHERE commit_id = ?",
            [(c,) for c in commit_ids])

    def add_keys(self, table_id: int, keys) -> None:
        self.cur.executemany(f"INSERT OR IGNORE INTO {PENDING_TABLE} VALUES (?, ?, ?, ?)",
                             [(table_id, *k) for k in keys])

    def _add_from_log(self, where: str, params) -> None:
        """Keys of the log rows matching `where` (keys only, each once)."""
        self.cur.execute(
            f"INSERT OR IGNORE INTO {PENDING_TABLE} "
            f"SELECT DISTINCT table_id, k1, k2, k3 FROM entity_log WHERE {where}", params)

    def _fill_ids(self, ids) -> None:
        self.cur.execute(f"DELETE FROM {IDS_TABLE}")
        self.cur.executemany(f"INSERT OR IGNORE INTO {IDS_TABLE} VALUES (?)", [(i,) for i in ids])

    # --- running -----------------------------------------------------------------------------

    def run(self) -> dict:
        if self.strict:
            self._refuse_revive()
        for table_id in RESOLVE_ORDER:
            if table_id == CONTENTS:
                self._resolve_contents()
            elif table_id == FOLDERS:
                self._resolve_folders()
            else:
                self._resolve_table(table_id)
        self._settle_tag_tree()
        self.cur.execute(f"DELETE FROM {PENDING_TABLE}")
        return self.counts

    def _refuse_revive(self) -> None:
        """A new commit (strict) never brings a dead row back: only undo and redo do (layout §3,
        dead rows). The writer refuses a create on a used id first; this catches a missed path:
        an op 1 of the commits on an entity whose row is dead."""
        if not self._commits:
            return
        commits = json.dumps(self._commits)
        for table_id, info in TABLES.items():
            if info.log is not LogKind.CHANGES:
                continue
            row = self.cur.execute(
                # the commits' keys of this table (`add_commits` put them in the pending table,
                # a range of its primary key: none for a commit of values only), their dead
                # rows, then an op 1 among the commits' log rows of that key
                f"SELECT p.k1 FROM {PENDING_TABLE} p CROSS JOIN {info.table} t ON t.id = p.k1 "
                "WHERE p.table_id = ? AND t.deleted = 1 AND EXISTS (SELECT 1 FROM json_each(?) j "
                "CROSS JOIN entity_log l ON l.table_id = p.table_id AND l.k1 = p.k1 "
                "AND l.k2 = 0 AND l.k3 = 0 AND l.commit_id = j.value WHERE l.op = ?) "
                "LIMIT 1  -- any row",
                (table_id, commits, OP_CREATE)).fetchone()
            if row is not None:
                raise WriteError(f"{info.table} {row[0]} is dead: it would come back outside "
                                 "undo/redo (only undo or redo brings a dead row back)")

    def _resolve_table(self, table_id: int) -> None:
        info = TABLES[table_id]
        ranges = self._ranges.pop(table_id, None) or {}
        states = self._fold_pending(info, ranges)
        current = self._stored_pending(info, ranges)
        if self._reborn and info.log is not LogKind.CHANGES:
            # the cells whose every log row is undone too: `_tell_empty`
            for key in self.cur.execute(
                    f"SELECT k1, k2, k3 FROM {PENDING_TABLE} WHERE table_id = ?{_not_in('k1', ranges)}",
                    (table_id,)):
                if key not in states and key not in current:
                    current[key] = None
        if not states and not current and not ranges:
            return
        owners = _Owners(self.cur, table_id, every_row=bool(ranges))
        # states come in key order (_fold_pending): only a mix with stored rows needs a sort
        keys = sorted(states.keys() | current.keys()) if current else states
        states_get, current_get = states.get, current.get
        items = ((key, states_get(key), current_get(key)) for key in keys)
        if ranges:
            items = chain(items, *(self._range_items(info, k1, filters)
                                   for k1, filters in sorted(ranges.items())))
        self._settle(info, owners, items)

    def _settle(self, info: TableInfo, owners, items) -> None:
        """Compare each `(key, resolved state, stored row)` of one table, write the
        differences and run the table's cascade."""
        table_id = info.id
        alive_rule = _ALIVE.get(table_id)
        adjust = _ADJUST.get(table_id)
        owner_dead_rule = _OWNER_DEAD.get(table_id)
        cascade = _CASCADES.get(table_id)
        # died / born / changed feed the cascade and the structure check only
        track = cascade is not None or table_id in STRUCTURE_TABLES

        upserts, deletes, own = [], [], []
        died, born, changed = [], [], []
        # the rows whose hidden links this table rewrites (`_keep_hidden`)
        resolved = [] if table_id in _HIDING_TABLES else None
        # entities alive by their log but not shown, with no row: they get a dead row
        entity = info.log is LogKind.CHANGES
        unseen = []
        # cells with no value and no row, in a pass that brought owners back (`_tell_empty`)
        empty = [] if self._reborn and not entity else None
        # the hot loop of a large undo: lookups hoisted, the common cases first
        plain = info.log is LogKind.VALUE   # stored form (state,)
        tag_row = info.log is LogKind.TAG_ROW   # stored form: the state tuple itself
        for key, state, old in items:
            if resolved is not None:
                resolved.append(key[0])
            if state is not None:
                if alive_rule is not None and not alive_rule(owners, table_id, key, state):
                    if entity and old is None:
                        unseen.append((key, state))
                    state = None
                elif adjust is not None:
                    state = adjust(owners, key, state)
            if state is None:
                new = None
            elif plain:
                new = (state,)
            elif tag_row:
                new = state
            else:
                new = to_stored(info, state)
            if old is None:
                if new is None:
                    if empty is not None and not owner_dead_rule(owners, table_id, key, None):
                        empty.append(key)
                    continue
            elif same_row(new, old):
                continue
            if new is None:
                deletes.append(key)
                if owner_dead_rule is None or not owner_dead_rule(owners, table_id, key, old):
                    own.append(key)
                if track:
                    died.append((key, old))
            else:
                upserts.append((key, new))
                if not track:
                    pass
                elif old is None:
                    born.append((key, new))
                else:
                    changed.append((key, old, new))

        self._write(info, upserts, deletes, own)
        self._dead_rows(info, unseen)
        if empty:
            self._tell_empty(info, empty)
        if born and not self.strict:
            self._reborn = True
        if resolved is not None:
            self._keep_hidden(table_id, resolved, owners.hidden)
        if table_id in STRUCTURE_TABLES:
            self.structure[table_id] = (died, born, changed)
        if cascade is not None and (died or born or changed):
            cascade(self, died, born, changed)

    def _resolve_contents(self) -> None:
        """Contents among the pending keys, folded like any logged row: alive when the last
        active row is an op 1 (`kind`, `hash`, `size`) and, for a subcontent, its parent is
        alive; dead after an op 3 or with no active row. The registered subcontents of every
        pending content are resolved with it, down the tree (layout §3 notes, subcontents). A
        content that dies gets a dead row, which stands for its values; one that comes back gets
        them back."""
        parents = self._add_subcontents()
        rows = self.cur.execute(
            f"SELECT p.k1, e.changes, c.active, e.op FROM {PENDING_TABLE} p "
            "CROSS JOIN entity_log e ON e.table_id = p.table_id AND e.k1 = p.k1 "
            "AND e.k2 = p.k2 AND e.k3 = p.k3 "
            "CROSS JOIN commits c ON c.id = e.commit_id "
            "WHERE p.table_id = ? ORDER BY p.k1, e.commit_id", (CONTENTS,)).fetchall()
        if not rows:
            return
        logged = {}   # id -> state, None when dead
        for content_id, group in groupby(rows, key=lambda r: r[0]):
            state = None
            for _i, changes, active, op in group:
                if active:
                    state = None if op == OP_DELETE else json.loads(changes)
            logged[content_id] = state
        self._fill_ids(logged)
        stored = {r[0]: (r[1], r[2]) for r in self.cur.execute(
            f"SELECT i.id, i.kind, i.size FROM {IDS_TABLE} t CROSS JOIN contents i ON i.id = t.id "
            "AND i.deleted = 0")}
        outside = {}   # a parent out of the pass: unchanged, alive when it has a row

        def alive(i) -> bool:
            # a subcontent's chain of parents is short, and never a cycle (the writer refuses one)
            while True:
                if i in logged:
                    if logged[i] is None:
                        return False
                elif i not in outside:
                    outside[i] = self.cur.execute("SELECT 1 FROM contents WHERE id = ? AND deleted = 0",
                                                  (i,)).fetchone() is not None
                    return outside[i]
                else:
                    return outside[i]
                if i not in parents:
                    return True
                i = parents[i]

        unseen = [i for i, s in logged.items() if s is not None and i not in stored and not alive(i)]
        if unseen:   # alive by their log, under a dead parent, never shown: a dead row
            self.cur.executemany(
                "INSERT OR IGNORE INTO contents (id, kind, hash, size, sequence, deleted) "
                "VALUES (?, ?, ?, ?, ?, 1)",
                [(i, logged[i].get('kind', KIND_IMAGE),
                  None if logged[i].get('hash') is None else bytes.fromhex(logged[i]['hash']),
                  logged[i].get('size') or 0, self.seq) for i in unseen])
        logged = {i: (s if s is not None and alive(i) else None) for i, s in logged.items()}
        died = [i for i, state in logged.items() if state is None and i in stored]
        born = [(i, s.get('hash'), s.get('size') or 0, s.get('kind', KIND_IMAGE))
                for i, s in logged.items() if s is not None and i not in stored]
        resized = [(s.get('kind', KIND_IMAGE), s.get('size') or 0, self.seq, i)
                   for i, s in logged.items() if s is not None and i in stored
                   and stored[i] != (s.get('kind', KIND_IMAGE), s.get('size') or 0)]
        if resized:
            self.cur.executemany("UPDATE contents SET kind = ?, size = ?, sequence = ? WHERE id = ?", resized)
            self.counts['upserts'] += len(resized)
        if died:
            self.cur.executemany("UPDATE contents SET deleted = 1, sequence = ? WHERE id = ?",
                                 [(self.seq, i) for i in died])
        if born:
            # `contents.hash` is unique: another content holding the same hash makes this an
            # IntegrityError, which the writer turns into a ConflictError. A flip brings a dead
            # row back (a new commit never does: `_refuse_revive`).
            self.cur.executemany("INSERT INTO contents (id, kind, hash, size, sequence) VALUES (?, ?, ?, ?, ?) "
                                 "ON CONFLICT (id) DO UPDATE SET kind = excluded.kind, hash = excluded.hash, "
                                 "size = excluded.size, sequence = excluded.sequence, deleted = 0",
                                 [(i, kind, None if h is None else bytes.fromhex(h), size, self.seq)
                                  for i, h, size, kind in born])
        self.counts['deletes'] += len(died)
        self.counts['dead'] += len(died)
        self.counts['upserts'] += len(born)
        self.structure[CONTENTS] = ([((i, 0, 0), None) for i in died],
                                  [((i, 0, 0), None) for i, _h, _s, _k in born], [])
        if died:
            self._rows_gone(MODE_FILE, died)
            # the files and instances that show it: resolved again, without it (replay order)
            self._fill_ids(died)
            self.cur.execute(f"INSERT OR IGNORE INTO {PENDING_TABLE} SELECT {FILES}, p.id, 0, 0 "
                             f"FROM {IDS_TABLE} t CROSS JOIN files p ON p.content_id = t.id AND p.deleted = 0")
            self.cur.execute(f"INSERT OR IGNORE INTO {PENDING_TABLE} SELECT DISTINCT {INSTANCES}, "
                             f"i.instance_id, 0, 0 FROM {IDS_TABLE} t CROSS JOIN instance_files i "
                             "ON i.content_id = t.id")
        if born:
            self._reborn = self._reborn or not self.strict
            ids = [i for i, _h, _s, _k in born]
            self._add_hidden(CONTENTS, ids)
            self._rows_back(MODE_FILE, ids)

    def _add_subcontents(self) -> dict[int, int]:
        """Add the registered subcontents of the pending contents to the pass, down the tree,
        and return `{subcontent id: parent id}` for the pending ones (layout §3 notes, subcontents).
        A content not pending has no pending ancestor, so its state is unchanged."""
        if self.cur.execute("SELECT 1 FROM content_zones LIMIT 1").fetchone() is None:
            return {}
        self.cur.execute(f"DELETE FROM {IDS_TABLE}")
        self.cur.execute(f"INSERT INTO {IDS_TABLE} SELECT k1 FROM {PENDING_TABLE} WHERE table_id = ?",
                         (CONTENTS,))
        while True:
            added = self.cur.execute(
                f"INSERT OR IGNORE INTO {PENDING_TABLE} SELECT {CONTENTS}, z.content_id, 0, 0 "
                f"FROM {IDS_TABLE} t CROSS JOIN content_zones z ON z.parent_id = t.id "
                f"WHERE z.content_id NOT IN (SELECT k1 FROM {PENDING_TABLE} WHERE table_id = {CONTENTS}) "
                "RETURNING k1").fetchall()
            if not added:
                break
            self._fill_ids([r[0] for r in added])
        return dict(self.cur.execute(
            f"SELECT z.content_id, z.parent_id FROM {PENDING_TABLE} p CROSS JOIN content_zones z "
            "ON z.content_id = p.k1 WHERE p.table_id = ?", (CONTENTS,)).fetchall())

    def _resolve_folders(self) -> None:
        """Folders (module doc, replay order): alive by their own log, shown when their chain of
        parents reaches the root of their source. When a folder's shown state flips, its
        children are resolved with it, down to the leaves, so the pass runs until no new folder
        comes in. A hidden folder's link (to its parent, or to its source for a root) goes to
        `hidden_links`."""
        info = TABLES[FOLDERS]
        cur = self.cur
        count = f"SELECT count(*) FROM {PENDING_TABLE} WHERE table_id = {FOLDERS}"
        while True:
            states = {k[0]: s for k, s in self._fold_pending(info).items()}
            current = {k[0]: v for k, v in self._stored_pending(info).items()}
            shown, why = self._folders_shown(states, current.keys())
            before = cur.execute(count).fetchone()[0]
            gone = [f for f in current if f not in shown]
            if gone:   # their shown children follow them out
                self._fill_ids(gone)
                cur.execute(f"INSERT OR IGNORE INTO {PENDING_TABLE} SELECT {FOLDERS}, f.id, 0, 0 "
                            f"FROM {IDS_TABLE} t CROSS JOIN folders f ON f.parent = t.id AND f.deleted = 0")
            self._add_hidden(FOLDERS, [f for f in shown if f not in current], (FOLDERS,))
            if cur.execute(count).fetchone()[0] == before:
                break
        ids = sorted(states.keys() | current.keys())
        if not ids:
            return
        items = [((f, 0, 0), states.get(f) if f in shown else None, current.get(f)) for f in ids]
        self._settle(info, _Owners(cur, FOLDERS), items)
        self._dead_rows(info, [((f, 0, 0), s) for f, s in states.items()
                               if f not in shown and f not in current])
        links = []
        for f in sorted(states, key=lambda f: why.get(f, (0,))[0]):
            if f not in shown:
                state = states[f]
                owner = (FOLDERS, state['parent']) if state['parent'] is not None \
                    else (FILE_SOURCES, state['source_id'])
                links.append((*owner, f, why[f][1]))
        self._keep_hidden(FOLDERS, ids, links)

    def _folders_shown(self, states: dict, stored_ids) -> tuple[set, dict]:
        """The folders of `states` (id -> logged state, the alive ones of the pass) that are
        shown, and for the others why. A folder of the pass not in `states` (`stored_ids` holds
        the others) is dead whatever its result row says; a folder out of the pass is as its
        result row says: shown when it has one (its row is its logged state), else not."""
        cur = self.cur
        stored, sources = {}, {}

        def row(f):
            """`(source_id, parent)` of an alive folder, or None."""
            if f in states:
                s = states[f]
                return s['source_id'], s['parent']
            if f in stored_ids:
                return None   # in the pass, dead by its own log: its row is about to go
            if f not in stored:
                stored[f] = cur.execute("SELECT source_id, parent FROM folders WHERE id = ? AND deleted = 0", (f,)).fetchone()
            return stored[f]

        def source_alive(sid) -> bool:
            if sid not in sources:
                sources[sid] = cur.execute("SELECT 1 FROM file_sources WHERE id = ? AND deleted = 0", (sid,)).fetchone() is not None
            return sources[sid]

        memo: dict = {}
        why: dict = {}
        for f in states:
            # up the chain until the root, a folder already decided, or a break
            chain, on_chain, node, ok, reason = [], set(), f, False, None
            while True:
                if node in memo:
                    ok = memo[node]
                    break
                if node in on_chain:
                    reason = f"folder {node}: it would be inside itself"
                    break
                r = row(node)
                if r is None:
                    break   # a parent not alive (f itself is alive: it is in states)
                source_id, parent = r
                if not source_alive(source_id):
                    reason = f"folder {node}: its file source {source_id} is not alive"
                    break
                chain.append(node)
                on_chain.add(node)
                if parent is None:
                    ok = True
                    break
                up = row(parent)
                if up is not None and up[0] != source_id:
                    reason = f"folder {node}: its parent {parent} is in another source"
                    break
                node = parent
            for n in chain:
                memo[n] = ok
            memo.setdefault(f, ok)
            if not memo[f]:
                # (0, the cause) where the chain broke, or (1, ...) a folder under it: a write
                # names the cause first (`_keep_hidden`)
                why[f] = (0, reason) if reason else \
                    (1, f"folder {f}: its parent folder {states[f]['parent']} is not alive")
        return {f for f in states if memo[f]}, why

    def _fold_pending(self, info: TableInfo, ranges=()) -> dict:
        """key → state of the pending keys of one table that are alive by their own log
        (those of the `ranges` k1s left out: `_range_items` resolves them)."""
        # CROSS JOIN keeps the pending keys as the outer loop: one primary key range of
        # entity_log per key, never a scan of the table's whole log
        rows = self.cur.execute(
            f"SELECT p.k1, p.k2, p.k3, e.op, e.value, e.changes FROM {PENDING_TABLE} p "
            "CROSS JOIN entity_log e ON e.table_id = p.table_id AND e.k1 = p.k1 "
            "AND e.k2 = p.k2 AND e.k3 = p.k3 "
            "CROSS JOIN commits c ON c.id = e.commit_id "
            f"WHERE p.table_id = ? AND c.active = 1{_not_in('p.k1', ranges)} "
            "ORDER BY p.k1, p.k2, p.k3, e.commit_id", (info.id,))
        # fold each key's run of rows in one pass (no groupby: this is the hot loop of a large
        # undo); the dict keeps the key order of the query
        states = {}
        prev, state = None, None
        for k1, k2, k3, op, value, changes in rows:
            key = (k1, k2, k3)
            if key != prev:
                if state is not None:
                    states[prev] = state
                prev, state = key, None
            state = fold_step(info, state, op, value, changes)
        if state is not None:
            states[prev] = state
        return states

    def _stored_pending(self, info: TableInfo, ranges=()) -> dict:
        """key → stored columns of the pending keys of one table that have a result row
        (those of the `ranges` k1s left out)."""
        on = ' AND '.join(f"r.{col} = p.k{i + 1}" for i, col in enumerate(info.keys))
        cols = ''.join(f", r.{c}" for c in value_columns(info))
        rows = self.cur.execute(
            f"SELECT p.k1, p.k2, p.k3{cols} FROM {PENDING_TABLE} p CROSS JOIN {info.table} r "
            f"ON {on} AND r.deleted = 0 WHERE p.table_id = ?{_not_in('p.k1', ranges)}", (info.id,))
        out = {r[:3]: r[3:] for r in rows}
        if info.id == INSTANCES and out:
            lists = instance_lists(self.cur, [k[0] for k in out])
            out = {k: (*v, contents_json(lists[k[0]])) for k, v in out.items()}
        return out

    # --- ranges: a large share of one property's log, scanned instead of collected ------------

    def _add_range(self, table_id: int, k1: int, kind: str, ids=None) -> None:
        """Resolve the keys of the log range `(table_id, k1)` (a property's rows in one value
        or tag table) that have a log row matching `kind`: 'all', or 'k2' / 'k3' / 'value'
        in `ids`. Same keys as `_add_from_log` with that condition, but read by one scan of
        the range in key order when the table is resolved, not collected in the pending
        table and looked up one by one: the shape of a mass rebirth (a tag list, a property
        or many rows coming back)."""
        self._ranges.setdefault(table_id, {}).setdefault(k1, []).append(
            (kind, None if ids is None else frozenset(ids)))

    def _range_items(self, info: TableInfo, k1: int, filters):
        """`(key, state, stored)` of the keys of one range in scope (a log row matches one of
        `filters`, or the key is pending), in key order: the log range and the result range
        read side by side, both in primary key order."""
        cur, table_id = self.cur, info.id
        pending = set(cur.execute(f"SELECT k2, k3 FROM {PENDING_TABLE} WHERE table_id = ? AND k1 = ?",
                                  (table_id, k1)).fetchall())
        match = _range_match(filters)
        row_col = info.keys[1]
        tag_col = info.keys[2] if len(info.keys) == 3 else None
        cols = ', '.join(value_columns(info))
        # both ranges are streamed on cursors of their own: the rules run statements on `cur`
        # while they are read
        stored = cur.connection.cursor().execute(
            f"SELECT {row_col}, {tag_col or 0}, {cols} FROM {info.table} WHERE property_id = ? "
            f"AND deleted = 0 ORDER BY {row_col}{', ' + tag_col if tag_col else ''}", (k1,))
        log = cur.connection.cursor().execute(
            "SELECT e.k2, e.k3, e.op, e.value, e.changes, c.active FROM entity_log e "
            "CROSS JOIN commits c ON c.id = e.commit_id WHERE e.table_id = ? AND e.k1 = ? "
            "ORDER BY e.k2, e.k3, e.commit_id", (table_id, k1))
        s = next(stored, None)
        prev, state, hit = None, None, False
        for k2, k3, op, value, changes, active in chain(log, ((None, None, None, None, None, 0),)):
            key = (k2, k3)
            if key != prev:
                if prev is not None and (hit or prev in pending):
                    # stored rows before this key: in scope only when pending (no log row)
                    while s is not None and (s[0], s[1]) < prev:
                        if (s[0], s[1]) in pending:
                            yield (k1, s[0], s[1]), None, s[2:]
                        s = next(stored, None)
                    old = None
                    if s is not None and s[0] == prev[0] and s[1] == prev[1]:
                        old = s[2:]
                        s = next(stored, None)
                    yield (k1, *prev), state, old
                prev, state, hit = key, None, False
                if k2 is None:
                    break
            if not hit and match(k2, k3, value):
                hit = True
            if active:
                state = fold_step(info, state, op, value, changes)
        while s is not None:
            if (s[0], s[1]) in pending:
                yield (k1, s[0], s[1]), None, s[2:]
            s = next(stored, None)

    def _write(self, info: TableInfo, upserts, deletes, own) -> None:
        """`own`: the deletes not covered by a dead owner (`_OWNER_DEAD`)."""
        n = len(info.keys)
        # deletes first (the unique indexes hold on every row, dead ones too: a create on a
        # dead row's key is refused before the resolver runs)
        if deletes:
            where = ' AND '.join(f"{col} = ?" for col in info.keys)
            if info.log is LogKind.CHANGES:
                dead, gone = deletes, ()   # an entity row stays, dead: its id stays taken
            else:
                # a cell that dies on its own stays dead (the delete readers see); one whose
                # owner died goes (the owner's dead row stands for it)
                mine = set(own)
                dead = [k for k in deletes if k in mine]
                gone = [k for k in deletes if k not in mine]
            self.cur.executemany(f"UPDATE {info.table} SET deleted = 1, sequence = ? WHERE {where}",
                                 [(self.seq, *key[:n]) for key in dead])
            self.cur.executemany(f"DELETE FROM {info.table} WHERE {where}", [key[:n] for key in gone])
        if info.id == INSTANCES:
            # the list is part of the instance: rewritten whole, gone with it (layout §3 notes)
            if deletes:
                self._fill_ids([key[0] for key in deletes])
                self._delete_owned('instance_files', f"instance_id IN (SELECT id FROM {IDS_TABLE})", ())
            self.cur.executemany("DELETE FROM instance_files WHERE instance_id = ?",
                                 [(key[0],) for key, _new in upserts])
            self.cur.executemany(
                "INSERT INTO instance_files (instance_id, position, content_id, file_id) VALUES (?, ?, ?, ?)",
                [(key[0], pos, img, f) for key, new in upserts
                 for pos, (img, f) in enumerate(json.loads(new[1]))])
            upserts = [(key, new[:1]) for key, new in upserts]
        if upserts:
            values = value_columns(info)
            if info.id in STRUCTURE_TABLES or info.id == TAGS:
                # a new row, or a dead one back, gets the "unknown" observed values; an alive
                # one keeps its own. A tag: a new row (created, or back from the dead) is born
                # now, a rename keeps `born` (layout §3, hidden rows). In the DO UPDATE, the base
                # table's `deleted` is the old value.
                observed = {'born': self.seq} if info.id == TAGS else OBSERVED_DEFAULTS.get(info.id, {})
                cols = (*info.keys, *values, *observed, 'sequence')
                sets = ', '.join([*(f"{c} = excluded.{c}" for c in (*values, 'sequence')),
                                  *(f"{c} = CASE WHEN {info.table}.deleted = 1 THEN excluded.{c} "
                                    f"ELSE {info.table}.{c} END" for c in observed),
                                  'deleted = 0'])
                sql = (f"INSERT INTO {info.table} ({', '.join(cols)}) "
                       f"VALUES ({', '.join('?' * len(cols))}) "
                       f"ON CONFLICT ({', '.join(info.keys)}) DO UPDATE SET {sets}")
                extra = tuple(observed.values())
                try:
                    self.cur.executemany(sql, [(*key[:n], *new, *extra, self.seq) for key, new in upserts])
                except sqlite3.IntegrityError:
                    self._explain_taken_key(info, upserts)
                    raise
            else:
                cols = (*info.keys, *values, 'sequence')
                self.cur.executemany(
                    f"INSERT OR REPLACE INTO {info.table} ({', '.join(cols)}) "
                    f"VALUES ({', '.join('?' * len(cols))})",
                    [(*key[:n], *new, self.seq) for key, new in upserts])
        self.counts['upserts'] += len(upserts)
        self.counts['deletes'] += len(deletes)
        self.counts['dead'] += len(own)

    def _explain_taken_key(self, info: TableInfo, upserts) -> None:
        """After a unique key broke in an upsert: raise `ConflictError` naming the key and the
        row holding it. A row keeps its key while dead (layout §3, dead rows), so an undo or redo
        that gives a key back to a row while another row (alive or dead) holds it is refused,
        and the caller's transaction writes nothing. Returns when no such key is found (the
        caller raises the IntegrityError)."""
        if info.id not in _KEY_COLUMNS:
            return
        values = value_columns(info)
        for key, new in upserts:
            row = dict(zip(values, new))
            if info.id == FOLDERS and row.get('parent') is None:
                where, params, shown = "parent IS NULL AND source_id = ?", (row['source_id'],), \
                    f"(root of file source {row['source_id']})"
            elif info.id == FOLDERS:
                where, params, shown = "parent = ? AND name = ?", (row['parent'], row['name']), \
                    repr((row['parent'], row['name']))
            elif info.id == FILES:
                where, params, shown = "folder_id = ? AND name = ?", (row['folder_id'], row['name']), \
                    repr((row['folder_id'], row['name']))
            else:
                where, params, shown = "key = ?", (row['key'],), repr(row['key'])
            holder = self.cur.execute(
                f"SELECT id, deleted FROM {info.table} WHERE {where} AND id != ?  -- any row",
                (*params, key[0])).fetchone()
            if holder is not None:
                state = "deleted, it keeps its key until erased" if holder[1] else "alive"
                raise ConflictError(
                    f"{info.table} {key[0]}: this undo or redo would give it back the key {shown}, "
                    f"held by {info.table} {holder[0]} ({state}); nothing was changed")

    def _dead_rows(self, info: TableInfo, items) -> None:
        """Entities alive by their log but never shown (a redo under a dead owner, replay
        order) and without a row: a dead row with their logged fields, so that every id with log
        rows has a base row. `items`: `(key, logged state)`."""
        if not items:
            return
        observed = {'born': self.seq} if info.id == TAGS else OBSERVED_DEFAULTS.get(info.id, {})
        values = value_columns(info)
        cols = ('id', *values, *observed, 'sequence', 'deleted')
        rows = [(key[0], *to_stored(info, state)[:len(values)], *observed.values(), self.seq, 1)
                for key, state in items]
        sql = f"INSERT OR IGNORE INTO {info.table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})"
        self.cur.executemany(sql, rows)
        # a unique key another row holds (a migrated history may reuse one)
        # must not leave an id without a row: insert again with the key NULL
        if info.id in _KEY_COLUMNS:
            have = {r[0] for r in self.cur.execute(
                f"SELECT id FROM {info.table} WHERE id IN (SELECT value FROM json_each(?))  -- any row",
                (json.dumps([r[0] for r in rows]),))}
            missing = [r for r in rows if r[0] not in have]
            if missing:
                self.cur.executemany(sql, [_without_key(info.id, cols, r) for r in missing])

    def _tell_empty(self, info: TableInfo, keys) -> None:
        """Cells the log leaves empty, of owners (property, row or tag) that came back: a dead row
        each. An owner that dies takes its cells with it, and one that died and
        came back since a reader's sequence reads as alive only (layout §7 readers rule 2): the
        dead row tells that reader the cell it holds is gone. `value` is NOT NULL: 0, never read."""
        value = value_columns(info)[0]
        cols = (*info.keys, value, 'sequence', 'deleted')
        filler = 0 if info.log is LogKind.VALUE else None
        self.cur.executemany(
            f"INSERT INTO {info.table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))}) "
            f"ON CONFLICT ({', '.join(info.keys)}) DO UPDATE SET sequence = excluded.sequence "
            f"WHERE {info.table}.deleted = 1",
            [(*key[:len(info.keys)], filler, self.seq, 1) for key in keys])
        self.counts['dead'] += len(keys)

    def _delete_owned(self, table: str, where: str, params) -> None:
        """Delete rows owned by a dead owner: no dead row, no log row (layout §3, owned rows)."""
        self.cur.execute(f"DELETE FROM {table} WHERE {where}", params)
        self.counts['owned_deletes'] += self.cur.rowcount

    # --- hidden links (replay order) -------------------------------------------------------

    def _add_hidden(self, owner_table: int, owner_ids, tables=None) -> None:
        """Owners came back: the rows hidden on them (of `tables`, default all) join the pass."""
        if not owner_ids:
            return
        self._fill_ids(owner_ids)
        only = '' if tables is None else f" AND h.table_id IN ({', '.join(str(t) for t in tables)})"
        self.cur.execute(
            f"INSERT OR IGNORE INTO {PENDING_TABLE} SELECT h.table_id, h.id, 0, 0 FROM {IDS_TABLE} t "
            f"CROSS JOIN hidden_links h ON h.owner_table = ? AND h.owner_id = t.id{only}", (owner_table,))

    def _keep_hidden(self, table_id: int, ids, links) -> None:
        """Rewrite the hidden links of the rows `ids` of `table_id`, just resolved: `links` holds
        `(owner_table, owner_id, id, reason)` of each link left out now. A write (`strict`) may
        keep a row hidden, never hide one more: a row with no link before raises
        `ConflictError(reason)`."""
        cur = self.cur
        if not links and cur.execute("SELECT 1 FROM hidden_links WHERE table_id = ? LIMIT 1",
                                     (table_id,)).fetchone() is None:
            return
        self._fill_ids(ids)
        if self.strict and links:
            before = {r[0] for r in cur.execute(
                f"SELECT h.id FROM {IDS_TABLE} t CROSS JOIN hidden_links h "
                "ON h.table_id = ? AND h.id = t.id", (table_id,))}
            for _owner_table, _owner_id, row_id, reason in links:
                if row_id not in before:
                    raise ConflictError(reason)
        cur.execute(f"DELETE FROM hidden_links WHERE table_id = ? AND id IN (SELECT id FROM {IDS_TABLE})",
                    (table_id,))
        cur.executemany("INSERT OR IGNORE INTO hidden_links (owner_table, owner_id, table_id, id) "
                        "VALUES (?, ?, ?, ?)", [(ot, oi, table_id, i) for ot, oi, i, _r in links])

    # --- cascades: an owner died, came back, or changed kind -------------------------------

    def _sources_changed(self, died, born, changed) -> None:
        """A source died: its folders are resolved again (and leave). One came back: the root
        folders hidden on it."""
        if died:
            self._fill_ids([key[0] for key, _old in died])
            self.cur.execute(f"INSERT OR IGNORE INTO {PENDING_TABLE} SELECT {FOLDERS}, f.id, 0, 0 "
                             f"FROM {IDS_TABLE} t CROSS JOIN folders f ON f.source_id = t.id AND f.deleted = 0")
        self._add_hidden(FILE_SOURCES, [key[0] for key, _new in born])

    def _folders_changed(self, died, born, changed) -> None:
        """Folders left (deleted or hidden): their files are resolved again. Folders came back:
        the files hidden on them. (Subfolders follow in `_resolve_folders`.)"""
        if died:
            self._fill_ids([key[0] for key, _old in died])
            self.cur.execute(f"INSERT OR IGNORE INTO {PENDING_TABLE} SELECT {FILES}, p.id, 0, 0 "
                             f"FROM {IDS_TABLE} t CROSS JOIN files p ON p.folder_id = t.id AND p.deleted = 0")
        self._add_hidden(FOLDERS, [key[0] for key, _new in born], (FILES,))

    def _properties_changed(self, died, born, changed) -> None:
        dtype, mode = (TABLES[PROPERTIES].fields.index(f) for f in ('dtype', 'mode'))
        for (pid, _, _), old in died:
            for table_id in PROPERTY_ROW_TABLES:
                self._delete_owned(TABLES[table_id].table, "property_id = ? AND deleted = 0", (pid,))
        back = [key[0] for key, _new in born]
        # a property that changed kind (`tag` <-> `multi_tags`) re-resolves all its rows: those
        # of the old kind go, those of the new kind come.
        # (`multi_tags` <-> `weighted_multi_tags` too: the rows stay, their weights change)
        back += [key[0] for key, old, new in changed
                 if (old[dtype], old[mode]) != (new[dtype], new[mode])]
        for pid in back:
            for table_id in PROPERTY_ROW_TABLES:
                self._add_range(table_id, pid, 'all')

    def _rows_gone(self, mode: str, row_ids) -> None:
        """Instances or contents died: delete their value rows, per property of their mode, one
        short key range each (layout §3, finding owned rows). A cell already dead keeps its dead
        row: if its owner comes back, it is what tells a late reader the cell is empty."""
        if not row_ids:
            return
        self._fill_ids(row_ids)
        for (pid,) in self.cur.execute("SELECT id FROM properties WHERE mode = ? AND deleted = 0",
                                       (mode,)).fetchall():
            for table_id in MODE_TABLES[mode]:
                info = TABLES[table_id]
                self._delete_owned(info.table, f"property_id = ? AND deleted = 0 AND {info.keys[1]} IN "
                                               f"(SELECT id FROM {IDS_TABLE})", (pid,))

    def _rows_back(self, mode: str, row_ids) -> None:
        """Instances or contents came back: their value rows, from the log, per property of their
        mode (`table_id = ? AND k1 = ? AND k2 IN ...`: primary key lookups)."""
        if not row_ids:
            return
        owner = TABLES[ROW_OWNER[MODE_TABLES[mode][0]]].table
        # most of the rows back (an undone mass delete): a scan of each property's range
        ranged = len(row_ids) >= _RANGE_MIN and len(row_ids) * _RANGE_SHARE >= \
            self.cur.execute(f"SELECT count(*) FROM {owner} WHERE deleted = 0").fetchone()[0]
        if not ranged:
            self._fill_ids(row_ids)
        for (pid,) in self.cur.execute("SELECT id FROM properties WHERE mode = ? AND deleted = 0",
                                       (mode,)).fetchall():
            for table_id in MODE_TABLES[mode]:
                if ranged:
                    self._add_range(table_id, pid, 'k2', row_ids)
                else:
                    self._add_from_log(f"table_id = ? AND k1 = ? AND k2 IN (SELECT id FROM {IDS_TABLE})",
                                       (table_id, pid))

    def _instances_changed(self, died, born, changed) -> None:
        self._rows_gone(MODE_INSTANCE, [key[0] for key, _old in died])
        self._rows_back(MODE_INSTANCE, [key[0] for key, _new in born])

    def _tags_changed(self, died, born, changed) -> None:
        # the rows of a dead tag stay, hidden (layout §3, hidden rows), unless `vacuum` removed
        # them: those come back from the log
        if born:
            self._fill_ids([key[0] for key, _new in born])
            vacuumed = {r[0] for r in self.cur.execute(
                f"SELECT tag_id FROM vacuumed_tags WHERE tag_id IN (SELECT id FROM {IDS_TABLE})")}
            if vacuumed:
                self.cur.executemany("DELETE FROM vacuumed_tags WHERE tag_id = ?", [(t,) for t in vacuumed])
                self._tags_back(_by_list((key[0], new[_TAG_LIST_INDEX]) for key, new in born
                                         if key[0] in vacuumed))
        # the tag tree: a tag born, or with new parents, may close a cycle; one gone may free a
        # cut link (`_settle_tag_tree`)
        for key, new in born:
            self._tag_lists.setdefault(new[_TAG_LIST_INDEX], set()).add(key[0])
        for key, old, new in changed:
            if old[_TAG_PARENTS_INDEX] != new[_TAG_PARENTS_INDEX]:
                self._tag_lists.setdefault(new[_TAG_LIST_INDEX], set()).add(key[0])
        for key, old in died:
            self._tag_lists.setdefault(old[_TAG_LIST_INDEX], set())
            self._tags_died.add(key[0])

    def _tag_lists_changed(self, died, born, changed) -> None:
        for (list_id, _, _), _old in died:
            # its tags go with it, and their rows with them (ownership is transitive)
            self.cur.execute(f"DELETE FROM hidden_links WHERE table_id = {TAGS} AND id IN "
                             "(SELECT id FROM tags WHERE list_id = ? AND deleted = 0)", (list_id,))
            # they stay, dead (`deleted = 0`: the `tags_list` index is partial on it)
            self.cur.execute("UPDATE tags SET deleted = 1, sequence = ? WHERE list_id = ? AND deleted = 0",
                             (self.seq, list_id))
            self.counts['owned_deletes'] += self.cur.rowcount
        for (list_id, _, _), _new in born:
            # the tags of a list are found by filtering the table 22 range on `changes` (layout §3)
            self.cur.execute(
                f"INSERT OR IGNORE INTO {PENDING_TABLE} "
                "SELECT DISTINCT table_id, k1, k2, k3 FROM entity_log "
                "WHERE table_id = ? AND json_extract(changes, '$.list_id') = ?", (TAGS, list_id))

    def _tag_properties(self, list_id) -> list[tuple[int, str]]:
        """`(id, mode)` of the alive `tag` properties of a tag list: where its tag cells are."""
        if list_id is None:
            return []
        return self.cur.execute(
            "SELECT id, mode FROM properties WHERE dtype = ? AND tag_list_id = ? AND deleted = 0",
            (codec.TAG, list_id)).fetchall()

    def _tags_back(self, by_list: dict) -> None:
        """Vacuumed tags came back ({list_id: [tag ids]}): their rows, rebuilt from the log.
        One statement per tag property, not per tag: a tag cell has no index on `value`, so
        each statement scans the property's range once."""
        for list_id, tag_ids in by_list.items():
            if not tag_ids:
                continue
            if list_id is not None and len(tag_ids) >= _RANGE_MIN and len(tag_ids) * _RANGE_SHARE >= \
                    self.cur.execute("SELECT count(*) FROM tags WHERE list_id = ? AND deleted = 0", (list_id,)).fetchone()[0]:
                self._tags_back_ranges(list_id, tag_ids)
                continue
            self._fill_ids(tag_ids)
            # their multi_tags rows: the partial index entity_log_tag, whose condition the query
            # repeats or SQLite scans the whole log (layout §3)
            self._add_from_log(f"k3 IN (SELECT id FROM {IDS_TABLE}) AND k3 > 0", ())
            # their tag cells: one range per tag property of the list, keeping the rows holding them
            for pid, mode in self._tag_properties(list_id):
                for table_id in _value_tables(mode):
                    self._add_from_log(f"table_id = ? AND k1 = ? AND value IN (SELECT id FROM {IDS_TABLE})",
                                       (table_id, pid))

    def _tags_back_ranges(self, list_id, tag_ids) -> None:
        """Most of a list's tags came back (an undone list delete): the ranges of the list's
        properties, scanned (`_add_range`). A tag's rows live under the properties of its
        list only (the writer refuses a tag of another list, `_check_tags`)."""
        for pid, dtype, mode in self.cur.execute(
                "SELECT id, dtype, mode FROM properties WHERE tag_list_id = ? AND deleted = 0", (list_id,)).fetchall():
            for table_id in PROPERTY_ROW_TABLES:
                if not kind_matches(table_id, dtype, mode):
                    continue   # rows of the other kind stay dead (no stored row either)
                if table_id in TAG_TABLE_IDS:
                    self._add_range(table_id, pid, 'k3', tag_ids)
                elif dtype == codec.TAG:
                    self._add_range(table_id, pid, 'value', tag_ids)

    # --- tag tree (layout §3 notes, tag cycles) ---------------------------------------------------

    def _settle_tag_tree(self) -> None:
        """The parent links of the tags this pass touched follow the cycle rule
        (`refused_links`): a tag's stored `parents` is its logged list less its refused links,
        each refused link a `hidden_links` row (owner: the parent). Whether a link is refused
        depends only on the links of its cycle group (the tags on a cycle with it): a link on
        no cycle is kept. So the pass works out the groups of the tags born or moved in it and
        of the tags holding a cut link (their cycle may have opened), found in one walk up the
        parents from those tags (`_TagTree.cycle_groups`), never a whole list. Every write is
        intent: a cycle is never refused, writes and flips alike; the result is cut. The cut
        rows are a cache: the log gives them back."""
        if not self._tag_lists:
            return
        cur = self.cur
        if self._tags_died:
            self._fill_ids(self._tags_died)
            cur.execute(f"DELETE FROM hidden_links WHERE table_id = {TAGS} AND id IN (SELECT id FROM {IDS_TABLE})")
        touched = set()
        for tags in self._tag_lists.values():
            touched |= tags
        tree = _TagTree(cur, touched)
        # every cycle group above the touched tags and the tags holding a cut: a new cycle goes
        # through a touched tag, and a group whose cut may change holds its cut tag
        groups = tree.cycle_groups(sorted(touched | set(tree.cuts)))
        if not groups and not tree.cuts:
            return   # the common pass: no cycle, and none to reopen
        refused: set = set()
        for group in groups:
            refused |= refused_links({t: [p for p in tree.links(t) if p in group] for t in group})
        old = {(c, p) for c, ps in tree.cuts.items() for p in ps}
        # to rewrite: the tags whose cut links changed, and the touched ones holding a cut (the
        # pass just stored their logged parents)
        changed = {c for c, _p in refused ^ old} | (touched & {c for c, _p in refused})
        if not changed:
            return
        info = TABLES[TAGS]
        for tid in sorted(changed):
            if tree.stored(tid) is None:
                continue
            # a touched tag's stored parents are its logged ones; another's lack its cut links
            if tid in tree.cuts and tid not in touched:
                logged = (self._logged(info, tid) or {}).get('parents')
            else:
                logged = tree.stored(tid)
            kept = None if logged is None else [p for p in logged if (tid, p) not in refused]
            cur.execute("UPDATE tags SET parents = ?, sequence = ? WHERE id = ?",
                        (_to_column(TAGS, 'parents', kept), self.seq, tid))
            self.counts['upserts'] += 1
        self._fill_ids(changed)
        cur.execute(f"DELETE FROM hidden_links WHERE table_id = {TAGS} AND id IN (SELECT id FROM {IDS_TABLE})")
        cur.executemany("INSERT INTO hidden_links (owner_table, owner_id, table_id, id) VALUES (?, ?, ?, ?)",
                        [(TAGS, p, TAGS, c) for c, p in sorted(refused) if c in changed])

    def _logged(self, info: TableInfo, row_id):
        """The state of one entity (k1 = `row_id`) from its enabled log rows."""
        return fold(info, self.cur.execute(
            "SELECT e.op, e.value, e.changes FROM entity_log e CROSS JOIN commits c ON c.id = e.commit_id "
            "WHERE e.table_id = ? AND e.k1 = ? AND e.k2 = 0 AND e.k3 = 0 AND c.active = 1 "
            "ORDER BY e.commit_id", (info.id, row_id)))


class _TagTree:
    """The tag graph as the result tables hold it, read one tag at a time: `stored(t)`, the
    parents in `tags.parents` (None when the tag is not alive), and `cuts`, the cut links
    (`hidden_links`, few). A tag's links are its logged parents among the alive tags: its
    stored parents, plus its cut ones unless the pass touched it (`fresh`: the pass just
    stored its logged parents, so its old cuts no longer apply)."""

    def __init__(self, cur, fresh: set):
        self.cur = cur
        self.fresh = fresh
        self._rows: dict = {}
        self.cuts: dict = {}
        for child, parent in cur.execute(f"SELECT id, owner_id FROM hidden_links WHERE table_id = {TAGS}"):
            self.cuts.setdefault(child, set()).add(parent)

    def stored(self, tid):
        if tid not in self._rows:
            row = self.cur.execute("SELECT parents FROM tags WHERE id = ? AND deleted = 0", (tid,)).fetchone()
            self._rows[tid] = None if row is None else (_from_column(TAGS, 'parents', row[0]) or [])
        return self._rows[tid]

    def links(self, tid) -> set:
        """The alive tags among the tag's logged parents."""
        parents = set(self.stored(tid) or ())
        if tid not in self.fresh:
            parents |= self.cuts.get(tid, set())
        return {p for p in parents if p != tid and self.stored(p) is not None}

    def cycle_groups(self, seeds) -> list[set]:
        """The cycle groups (strongly connected components of two tags or more) among the tags
        reachable by going up links from `seeds`: one pass over them (Tarjan, iterative), so a
        long chain is read once whatever the number of seeds on it."""
        index: dict = {}
        low: dict = {}
        on_stack: set = set()
        stack: list = []
        groups = []
        for seed in seeds:
            if seed in index or self.stored(seed) is None:
                continue
            index[seed] = low[seed] = len(index)
            stack.append(seed)
            on_stack.add(seed)
            work = [(seed, iter(self.links(seed)))]
            while work:
                node, links = work[-1]
                for parent in links:
                    if parent not in index:
                        index[parent] = low[parent] = len(index)
                        stack.append(parent)
                        on_stack.add(parent)
                        work.append((parent, iter(self.links(parent))))
                        break
                    if parent in on_stack:
                        low[node] = min(low[node], index[parent])
                else:
                    work.pop()
                    if work:
                        up = work[-1][0]
                        low[up] = min(low[up], low[node])
                    if low[node] == index[node]:
                        group = set()
                        while True:
                            t = stack.pop()
                            on_stack.discard(t)
                            group.add(t)
                            if t == node:
                                break
                        if len(group) > 1:
                            groups.append(group)
        return groups


def refused_links(parents: dict) -> set:
    """The parent links the cycle rule refuses (layout §3 notes, tag cycles). `parents`: each tag of
    one list -> its parents among those tags. In order of lowest id (the child's, then the
    parent's), a link is kept unless the links kept before it already lead from the parent up to
    the child. A tree refuses nothing; a cycle loses the link of its highest id that closes it.
    Returns the refused `(child, parent)` pairs."""
    up: dict = {}     # kept links: tag -> its kept parents
    down: dict = {}   # and the other way: tag -> its kept children
    refused = set()
    for child in sorted(parents):
        for parent in sorted(set(parents[child])):
            if _leads_up(up, down, parent, child):
                refused.add((child, parent))
            else:
                up.setdefault(child, []).append(parent)
                down.setdefault(parent, []).append(child)
    return refused


def _leads_up(up: dict, down: dict, start, target) -> bool:
    """Whether the kept links lead from `start` up to `target`: a search from both ends, up from
    `start` and down from `target`, that grows the side seen less so far, so a long chain costs
    what its short side does."""
    if start == target:
        return True
    above, below = {start}, {target}
    rising, falling = [start], [target]
    while rising and falling:
        grow_up = len(above) <= len(below)   # the side seen less so far: they take turns
        frontier, links, mine, theirs = (rising, up, above, below) if grow_up else (falling, down, below, above)
        nxt = []
        for node in frontier:
            for other in links.get(node, ()):
                if other in theirs:
                    return True
                if other not in mine:
                    mine.add(other)
                    nxt.append(other)
        if grow_up:
            rising = nxt
        else:
            falling = nxt
    return False


def _value_tables(mode):
    """The value tables of a property mode (a `tag` cell is a plain value)."""
    return {MODE_INSTANCE: (INSTANCE_VALUES,), MODE_FILE: (CONTENT_VALUES,)}.get(mode, ())


_CASCADES = {
    FILE_SOURCES: Resolver._sources_changed,
    FOLDERS: Resolver._folders_changed,
    PROPERTIES: Resolver._properties_changed,
    TAGS: Resolver._tags_changed,
    TAG_LISTS: Resolver._tag_lists_changed,
    INSTANCES: Resolver._instances_changed,
}


def _not_in(column: str, values) -> str:
    """` AND column NOT IN (...)` for a few integer ids, '' when none."""
    if not values:
        return ''
    return f" AND {column} NOT IN ({', '.join(str(int(v)) for v in values)})"


def _range_match(filters):
    """`match(k2, k3, value)`: whether a log row puts its key in the scope of a range."""
    tests = []
    for kind, ids in filters:
        if kind == 'all':
            return lambda k2, k3, value: True
        if kind == 'k2':
            tests.append(lambda k2, k3, value, ids=ids: k2 in ids)
        elif kind == 'k3':
            tests.append(lambda k2, k3, value, ids=ids: k3 in ids)
        elif kind == 'value':
            tests.append(lambda k2, k3, value, ids=ids: value in ids)
        else:
            raise ValueError(kind)
    if len(tests) == 1:
        return tests[0]
    return lambda k2, k3, value: any(t(k2, k3, value) for t in tests)


def _by_list(pairs) -> dict:
    """{list_id: [tag ids]} from (tag id, list id) pairs."""
    out: dict = {}
    for tag_id, list_id in pairs:
        out.setdefault(list_id, []).append(tag_id)
    return out
