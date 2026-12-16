# Copied from panoptic_back/panoptic/core/databases/layout3/resolver.py by tools/sync_layout3.py.
# Do not edit: change the backend module, then run the tool.
"""Resolver of data.db (layout 5; module name kept from layout 3): result rows from `entity_log`
(01 §3 history and deletes, §7 writer rules 3 and 7).

An entity's state is a pure function of its enabled log rows (commit 0, the baseline, and the
active commits), folded in commit id order (`fold`). Existence is causal: op 1 creates, op 3
deletes, and an op 2 on an entity that is not alive is ignored.

A `Resolver` runs one re-resolution pass inside a write transaction, under that transaction's
sequence. The keys to resolve are collected in a temp table; tables are resolved owners first
(`RESOLVE_ORDER`), so that when a row is resolved its owners already hold their new state in
the result tables. For each key the pass compares the resolved row with the stored one and:

- writes nothing when they are equal;
- upserts the row, stamped with the sequence, when it is new or changed;
- deletes the stored row when the entity resolves to nothing, with a tombstone unless one of
  the stored row's owners is dead (01 §3: the owner's tombstone stands for the rows it owns).

When an owner dies, its owned rows are deleted from the result tables in bulk, with no
tombstone of their own; a dead tag is the exception: its rows stay, hidden from readers, until
`vacuum` (01 §3, hidden rows). When an owner comes back (or a property changes kind between `tag`
and `multi_tags`), the keys of its owned rows are read from `entity_log` and added to the pass;
when they are a large share of a property's log (a property, most of a tag list or most rows
coming back), that property's log range is scanned in key order instead (`_add_range`).

Every logged table is resolved: schema (20-23), images (14), structure (10-13), subimages (8) and
the values of instances, images and subimages (1, 2, 6 and 4, 5, 7). The rules per table are the
small tables of functions `_ALIVE`, `_ADJUST`, `_OWNER_DEAD` and `_CASCADES`.

Images are logged only when purged (op 3) or brought back by a later scan of the same picture
(op 1), with `changes` = hex hash and size (D23): an image with log rows is dead when its last
active row is a purge, alive otherwise, re-inserted from the hash and size of its log rows when
it comes back (`_resolve_images`). An image with no log row is content: its row is never touched
here.

An instance's logged field `images` is its whole ordered list of `[file_id, path_id]` pairs:
resolving an instance writes its `instances` row and rewrites its `instance_files` rows
(positions 0..n-1), stamped through `instances.sequence`. A tag row's state is `(weight,)`:
NULL for `multi_tags`, a REAL for `weighted_multi_tags` (normalized by the property's dtype).

Replay order (01 §3 notes): an undo or redo is never refused for what other commits built
on the commits it flips. The result is what the enabled commits give, in commit id order, and
what hangs on something not shown is left out, not refused:

- a folder is shown when its chain of parents reaches the root of its source, every folder on
  it alive and of that source, and the source alive (`_resolve_folders`). A folder cycle made by
  undo and redo reaches no root: its folders are left out until a flip breaks it;
- a file is shown when its folder is shown and its image alive;
- an instance's list leaves out its images that are not alive (`_instance_adjust`);
- a tag's parent links follow the cycle rule (`refused_links`, `_settle_tag_tree`).

Each link left out is a `hidden_links` row, so that the row is resolved again when its owner
comes back (`_add_hidden`). A write (`strict`, the default) is checked instead: a pass that
would leave out a row that was shown, or cut a tag link, raises `ConflictError` and the
caller's transaction writes nothing. Only flips (`strict=False`) apply the rules. The unique
indexes (`file_paths_location`, `folders_location`, `folders_root`, `instances.key`,
`files.hash`) hold in both: a result that breaks one raises `ConflictError` (an
`IntegrityError` the writer turns into it). The observed columns of files and folders are
never written here.
"""
import json
from itertools import chain, groupby

from . import codec
from .errors import ConflictError
from .table_ids import (
    KIND_IMAGE, SUBIMAGES, SUBIMAGE_TAG_VALUES, SUBIMAGE_VALUES, FILE_PATHS, FILE_SOURCES, FOLDERS, FILES,
    FILE_TAG_VALUES,
    FILE_VALUES, INSTANCES, INSTANCE_TAG_VALUES, INSTANCE_VALUES, LEVEL_FILE, LEVEL_INSTANCE, LEVEL_SUBIMAGE, LogKind, MODE_FILE,
    MODE_INSTANCE, OBSERVED_DEFAULTS, OP_CREATE, OP_DELETE, OP_UPDATE, PROPERTIES,
    PROPERTY_GROUPS, SET_TAG_LIST_IDS, TABLES, TAGS, TAG_LISTS, TAG_ROW_DTYPES, TAG_TABLE_IDS, TableInfo,
)

# Owners before the rows they own: tag lists own tags; properties and tags own value rows;
# images own their value rows and subimages; instances and subimages own their value rows. Sources, folders, files and instances come in that order so that the structure
# check and the instance references see their final state.
RESOLVE_ORDER = (TAG_LISTS, PROPERTY_GROUPS, PROPERTIES, TAGS, FILES,
                 FILE_SOURCES, FOLDERS, FILE_PATHS, INSTANCES, SUBIMAGES,
                 INSTANCE_VALUES, FILE_VALUES, SUBIMAGE_VALUES,
                 INSTANCE_TAG_VALUES, FILE_TAG_VALUES, SUBIMAGE_TAG_VALUES)

# The value and tag tables a property's rows can live in.
PROPERTY_ROW_TABLES = (INSTANCE_VALUES, FILE_VALUES, SUBIMAGE_VALUES,
                       INSTANCE_TAG_VALUES, FILE_TAG_VALUES, SUBIMAGE_TAG_VALUES)

# The mode a property must have for its rows to live in each table.
TABLE_MODE = {INSTANCE_VALUES: MODE_INSTANCE, INSTANCE_TAG_VALUES: MODE_INSTANCE,
              FILE_VALUES: MODE_FILE, FILE_TAG_VALUES: MODE_FILE,
              SUBIMAGE_VALUES: MODE_FILE, SUBIMAGE_TAG_VALUES: MODE_FILE}

# The row owner of each value table (k2): an instance, an image or a subimage.
ROW_OWNER = {INSTANCE_VALUES: INSTANCES, INSTANCE_TAG_VALUES: INSTANCES,
             FILE_VALUES: FILES, FILE_TAG_VALUES: FILES,
             SUBIMAGE_VALUES: SUBIMAGES, SUBIMAGE_TAG_VALUES: SUBIMAGES}

# The value and tag tables of each row level, and the property mode whose cells they hold.
MODE_TABLES = {LEVEL_INSTANCE: (INSTANCE_VALUES, INSTANCE_TAG_VALUES),
               LEVEL_FILE: (FILE_VALUES, FILE_TAG_VALUES),
               LEVEL_SUBIMAGE: (SUBIMAGE_VALUES, SUBIMAGE_TAG_VALUES)}
_LEVEL_MODE = {LEVEL_INSTANCE: MODE_INSTANCE, LEVEL_FILE: MODE_FILE, LEVEL_SUBIMAGE: MODE_FILE}

# Tables whose result rows hold observed columns or unique keys besides the id: upserted with
# `ON CONFLICT (id) DO UPDATE` (never `INSERT OR REPLACE`, which would reset the observed
# columns and silently delete a row holding the same unique key).
STRUCTURE_TABLES = (FILE_SOURCES, FOLDERS, FILE_PATHS, INSTANCES)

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
# An instance's `images` is not a column: its stored form is this JSON text, built from the
# `instance_files` rows (`instance_lists`).
JSON_FIELDS = {(TAGS, 'parents'), (FILE_SOURCES, 'excludes'), (FILE_SOURCES, 'metadata'),
               (INSTANCES, 'files')}
# BLOB columns, held in `changes` as hex text (JSON has no bytes). None since layout 5 (the
# box region key is gone); kept for the codepaths that honour it.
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


def images_json(images) -> str:
    """The canonical stored form of an instance's list (pairs as JSON arrays, no spaces)."""
    return json.dumps([[i, f] for i, f in images], separators=(',', ':'))


def instance_lists(cur, ids) -> dict[int, list]:
    """instance id -> its `[[file_id, path_id], ...]` in position order (empty when none)."""
    ids = list(ids)
    out = {i: [] for i in ids}
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        for iid, file_id, path_id in cur.execute(
                "SELECT instance_id, file_id, path_id FROM instance_files WHERE instance_id IN "
                f"({', '.join('?' * len(chunk))}) ORDER BY instance_id, position", chunk):
            out[iid].append([file_id, path_id])
    return out


def read_stored(cur, info: TableInfo, where: str, params) -> dict:
    """key (k1, k2, k3) -> stored tuple (`to_stored` form) of the result rows matching
    `where` (on alias r)."""
    cols = ''.join(f", r.{c}" for c in value_columns(info))
    keys = ', '.join(f"r.{k}" for k in info.keys)
    pad = ', 0' * (3 - len(info.keys))
    rows = cur.execute(f"SELECT {keys}{pad}{cols} FROM {info.table} r WHERE {where}", params).fetchall()
    out = {tuple(r[:3]): tuple(r[3:]) for r in rows}
    if info.id == INSTANCES and out:
        lists = instance_lists(cur, [k[0] for k in out])
        out = {k: (*v, images_json(lists[k[0]])) for k, v in out.items()}
    return out


def _to_column(table_id: int, name: str, v):
    if v is None:
        return None
    if (table_id, name) == (INSTANCES, 'files'):
        return images_json(v)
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
    """A tag row's `(weight,)` as its property's dtype stores it (01 §3 notes, weighted tags):
    NULL for `multi_tags`; a weighted row with no weight (logged before a type change, then
    the change undone and redone out of order) takes 1.0, the weight a type change gives."""
    if dtype == codec.WEIGHTED_MULTI_TAGS:
        return state if state[0] is not None else (1.0,)
    return (None,)


def drop_images(state, dropped):
    """An instance whose list names images left out (`dropped(file_id)`) keeps the others,
    positions closed up."""
    images = state.get('files') or []
    kept = [list(p) for p in images if not dropped(p[0])]
    if len(kept) == len(images):
        return state
    return {**state, 'files': kept}


def kind_matches(table_id: int, dtype, mode) -> bool:
    """Whether a property of this dtype and mode keeps its rows in `table_id` (01 §4): a `tag`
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
        self._images = {}
        self._folders = {}
        # links left out by the rules of this table: (owner_table, owner_id, id, reason)
        self.hidden = []
        # the row owners (k2) of the pending keys that are alive, read in one join
        self._rows = None
        owner = ROW_OWNER.get(table_id)
        if owner is not None and every_row:
            # ranges are resolved: every alive owner, read once (a range spans the whole table)
            self._rows = {r[0] for r in cur.execute(f"SELECT id FROM {TABLES[owner].table}")}
        elif owner is not None:
            self._rows = {r[0] for r in cur.execute(
                f"SELECT DISTINCT p.k2 FROM {PENDING_TABLE} p CROSS JOIN {TABLES[owner].table} o "
                "ON o.id = p.k2 WHERE p.table_id = ?", (table_id,))}

    def row_alive(self, row_id) -> bool:
        """The instance, image or subimage a pending value row hangs off is alive."""
        return row_id in self._rows

    def image_alive(self, file_id) -> bool:
        if file_id not in self._images:
            self._images[file_id] = self.cur.execute(
                "SELECT 1 FROM files WHERE id = ?", (file_id,)).fetchone() is not None
        return self._images[file_id]

    def image_gone(self, file_id) -> bool:
        """An image removed for good: no row and no log row (compaction folded its purge). A
        purged image still has its purge row."""
        return not self.image_alive(file_id) and self.cur.execute(
            "SELECT 1 FROM entity_log WHERE table_id = ? AND k1 = ? LIMIT 1",
            (FILES, file_id)).fetchone() is None

    def folder_shown(self, folder_id) -> bool:
        """The folder has a result row: alive and shown (folders resolve before files)."""
        if folder_id not in self._folders:
            self._folders[folder_id] = self.cur.execute(
                "SELECT 1 FROM folders WHERE id = ?", (folder_id,)).fetchone() is not None
        return self._folders[folder_id]

    def hide(self, owner_table: int, owner_id, row_id, reason: str) -> None:
        """Record a link left out: the row `row_id` hangs on an owner that is not shown."""
        self.hidden.append((owner_table, owner_id, row_id, reason))

    def property(self, pid):
        """`(dtype, mode)` of an alive property, else None."""
        if pid not in self._properties:
            self._properties[pid] = self.cur.execute(
                "SELECT dtype, mode FROM properties WHERE id = ?", (pid,)).fetchone()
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
                "SELECT 1 FROM tags WHERE id = ?", (tag_id,)).fetchone() is not None
        return self._tags[tag_id]

    def list_alive(self, list_id) -> bool:
        if list_id not in self._lists:
            self._lists[list_id] = self.cur.execute(
                "SELECT 1 FROM tag_lists WHERE id = ?", (list_id,)).fetchone() is not None
        return self._lists[list_id]


# Whether a resolved entity may exist given its owners: `alive(owners, table_id, key, state)`.
# A value or tag row needs its property alive and of the kind of its table; a `tag` cell also
# needs its tag alive; a `multi_tags` row needs its tag alive; a tag needs its list alive.

# A subimage needs its image (k1, 01 §3 table ids).

def _value_alive(owners, table_id, key, state):
    prop = owners.kind_property(table_id, key[0])
    if prop is None or not owners.row_alive(key[1]):
        return False
    return True   # a `tag` cell stays while its tag is dead: readers hide it (01 §3, hidden rows)


def _tag_row_alive(owners, table_id, key, state):
    # a row of a dead tag stays: readers hide it, vacuum removes it (01 §3, hidden rows)
    return owners.kind_property(table_id, key[0]) is not None and owners.row_alive(key[1])


def _subimage_alive(owners, table_id, key, state):
    return owners.image_alive(key[0])


_TAG_LIST_INDEX = TABLES[TAGS].fields.index('list_id')
_TAG_PARENTS_INDEX = TABLES[TAGS].fields.index('parents')


def _tag_alive(owners, table_id, key, state):
    return state['list_id'] is None or owners.list_alive(state['list_id'])


def _file_path_alive(owners, table_id, key, state):
    """A file is shown when its folder is shown and its image alive (replay order)."""
    path_id, folder_id, file_id = key[0], state['folder_id'], state['file_id']
    shown = True
    if not owners.folder_shown(folder_id):
        owners.hide(FOLDERS, folder_id, path_id, f"file {path_id}: its folder {folder_id} is not alive")
        shown = False
    if not owners.image_alive(file_id):
        owners.hide(FILES, file_id, path_id, f"file {path_id}: its image {file_id} is not in the project")
        shown = False
    return shown


_ALIVE = {
    FILE_PATHS: _file_path_alive,
    INSTANCE_VALUES: _value_alive, FILE_VALUES: _value_alive, SUBIMAGE_VALUES: _value_alive,
    INSTANCE_TAG_VALUES: _tag_row_alive, FILE_TAG_VALUES: _tag_row_alive,
    SUBIMAGE_TAG_VALUES: _tag_row_alive,
    TAGS: _tag_alive, SUBIMAGES: _subimage_alive,
}


# A resolved state adjusted before it is stored: `adjust(owners, key, state) -> state`.
# An instance's list leaves out its images that are not alive (replay order): a purged one is a
# hidden link, back when the image is; one removed for good (no row, no log row) is just gone.
# `path_id` is a hint, kept as it is even when its file is deleted or removed by compaction
# (01 §3, deletes, references).

def _instance_adjust(owners, key, state):
    if state.get('files') is None:
        state = {**state, 'files': []}
    for file_id, _path_id in state['files']:
        if not owners.image_alive(file_id) and not owners.image_gone(file_id):
            owners.hide(FILES, file_id, key[0], f"instance {key[0]}: its image {file_id} is purged")
    return drop_images(state, lambda file_id: not owners.image_alive(file_id))


def _tag_row_adjust(owners, key, state):
    return normalize_weight(owners.property(key[0])[0], state)


# The tables whose rules leave links out (`_Owners.hide`): their `hidden_links` rows are
# rewritten for every row resolved.
_HIDING_TABLES = (FILE_PATHS, INSTANCES)

_ADJUST = {INSTANCES: _instance_adjust, INSTANCE_TAG_VALUES: _tag_row_adjust,
           FILE_TAG_VALUES: _tag_row_adjust, SUBIMAGE_TAG_VALUES: _tag_row_adjust}


# Whether a stored row that goes away is covered by a dead owner's tombstone:
# `owner_dead(owners, table_id, key, stored)`. Such a row gets no tombstone of its own.

def _value_owner_dead(owners, table_id, key, stored):
    prop = owners.property(key[0])
    if prop is None or not owners.row_alive(key[1]):
        return True
    # a `tag` cell is owned by the tag it holds (01 §3, owned rows)
    return prop[0] == codec.TAG and kind_matches(table_id, *prop) and not owners.tag_alive(stored[0])


def _tag_row_owner_dead(owners, table_id, key, stored):
    return (owners.property(key[0]) is None or not owners.row_alive(key[1])
            or not owners.tag_alive(key[2]))


def _subimage_owner_dead(owners, table_id, key, stored):
    return not owners.image_alive(key[0])


def _tag_owner_dead(owners, table_id, key, stored):
    list_id = stored[_TAG_LIST_INDEX]
    return list_id is not None and not owners.list_alive(list_id)


_OWNER_DEAD = {
    INSTANCE_VALUES: _value_owner_dead, FILE_VALUES: _value_owner_dead,
    SUBIMAGE_VALUES: _value_owner_dead,
    INSTANCE_TAG_VALUES: _tag_row_owner_dead, FILE_TAG_VALUES: _tag_row_owner_dead,
    SUBIMAGE_TAG_VALUES: _tag_row_owner_dead,
    TAGS: _tag_owner_dead, SUBIMAGES: _subimage_owner_dead,
}


# ---------------------------------------------------------------------------------------------
# the pass

class Resolver:
    """One re-resolution pass, inside an open write transaction, under its sequence `seq`.

    Add the keys to resolve (`add_commits`, `add_keys`), then `run()`. `counts` tells what the
    pass wrote: `upserts`, `deletes`, `tombstones`, `owned_deletes` (rows removed with an
    owner, without tombstone). `strict` (a write) refuses what a flip leaves out (module doc):
    `run` raises `ConflictError` then, and on a broken unique key; the caller's transaction
    must roll back.
    """

    def __init__(self, cur, seq: int, strict: bool = True):
        self.cur = cur
        self.seq = seq
        self.strict = strict
        self.counts = dict.fromkeys(('upserts', 'deletes', 'tombstones', 'owned_deletes'), 0)
        self.structure = {}   # table_id -> (died, born, changed) of the structural tables
        # tag tree work (`_settle_tag_tree`): list id -> tags born or with new parents; tags died
        self._tag_lists: dict = {}
        self._tags_died: set = set()
        self._ranges = {}   # table_id -> {k1: [(kind, ids)]} (`_add_range`)
        cur.execute(_PENDING_DDL)
        cur.execute(_IDS_DDL)
        cur.execute(f"DELETE FROM {PENDING_TABLE}")

    # --- collecting keys ---------------------------------------------------------------------

    def add_commits(self, commit_ids) -> None:
        """Every entity the commits touched (index `entity_log_commit`)."""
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
        for table_id in RESOLVE_ORDER:
            if table_id == FILES:
                self._resolve_images()
            elif table_id == FOLDERS:
                self._resolve_folders()
            else:
                self._resolve_table(table_id)
        self._settle_tag_tree()
        self.cur.execute(f"DELETE FROM {PENDING_TABLE}")
        return self.counts

    def _resolve_table(self, table_id: int) -> None:
        info = TABLES[table_id]
        ranges = self._ranges.pop(table_id, None) or {}
        states = self._fold_pending(info, ranges)
        current = self._stored_pending(info, ranges)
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

        upserts, deletes, tombstones = [], [], []
        died, born, changed = [], [], []
        # the rows whose hidden links this table rewrites (`_keep_hidden`)
        resolved = [] if table_id in _HIDING_TABLES else None
        # the hot loop of a large undo: lookups hoisted, the common cases first
        plain = info.log is LogKind.VALUE   # stored form (state,)
        tag_row = info.log is LogKind.TAG_ROW   # stored form: the state tuple itself
        for key, state, old in items:
            if resolved is not None:
                resolved.append(key[0])
            if state is not None:
                if alive_rule is not None and not alive_rule(owners, table_id, key, state):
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
                    continue
            elif same_row(new, old):
                continue
            if new is None:
                deletes.append(key)
                if owner_dead_rule is None or not owner_dead_rule(owners, table_id, key, old):
                    tombstones.append(key)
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

        self._write(info, upserts, deletes, tombstones)
        if resolved is not None:
            self._keep_hidden(table_id, resolved, owners.hidden)
        if table_id in STRUCTURE_TABLES:
            self.structure[table_id] = (died, born, changed)
        if cascade is not None and (died or born or changed):
            cascade(self, died, born, changed)

    def _resolve_images(self) -> None:
        """Images with log rows among the pending keys: dead when the last active row is a
        purge (op 3), else alive with the hash and size of the log rows. A died image gets a
        tombstone that stands for its values and subimages; a born one gets them back."""
        rows = self.cur.execute(
            f"SELECT p.k1, e.changes, c.active, e.op FROM {PENDING_TABLE} p "
            "CROSS JOIN entity_log e ON e.table_id = p.table_id AND e.k1 = p.k1 "
            "AND e.k2 = p.k2 AND e.k3 = p.k3 "
            "CROSS JOIN commits c ON c.id = e.commit_id "
            "WHERE p.table_id = ? ORDER BY p.k1, e.commit_id", (FILES,)).fetchall()
        if not rows:
            return
        logged = {}
        for file_id, group in groupby(rows, key=lambda r: r[0]):
            group = list(group)
            data = json.loads(group[-1][1] or '{}')
            ops = [op for _i, _c, active, op in group if active]
            logged[file_id] = (bool(ops) and ops[-1] == OP_DELETE, data.get('hash'),
                               data.get('size') or 0, data.get('kind', KIND_IMAGE))
        self._fill_ids(logged)
        stored = {r[0] for r in self.cur.execute(
            f"SELECT i.id FROM {IDS_TABLE} t CROSS JOIN files i ON i.id = t.id")}
        died = [i for i, (dead, _h, _s, _k) in logged.items() if dead and i in stored]
        born = [(i, h, size, kind) for i, (dead, h, size, kind) in logged.items()
                if not dead and i not in stored and h is not None]
        if died:
            self.cur.executemany("DELETE FROM files WHERE id = ?", [(i,) for i in died])
            self.cur.executemany(
                "INSERT INTO tombstones (table_id, k1, k2, k3, sequence) VALUES (?, ?, 0, 0, ?)",
                [(FILES, i, self.seq) for i in died])
        if born:
            # `files.hash` is unique: an alive file holding the same hash makes this an
            # IntegrityError, which the writer turns into a ConflictError
            self.cur.executemany("INSERT INTO files (id, kind, hash, size, sequence) VALUES (?, ?, ?, ?, ?)",
                                 [(i, kind, bytes.fromhex(h), size, self.seq) for i, h, size, kind in born])
        self.counts['deletes'] += len(died)
        self.counts['tombstones'] += len(died)
        self.counts['upserts'] += len(born)
        self.structure[FILES] = ([((i, 0, 0), None) for i in died],
                                  [((i, 0, 0), None) for i, _h, _s, _k in born], [])
        if died:
            subimages = [r[0] for r in self.cur.execute(
                "SELECT id FROM subimages WHERE file_id IN (SELECT value FROM json_each(?))",
                (json.dumps(died),)).fetchall()]
            self._rows_gone(LEVEL_SUBIMAGE, subimages)
            self._delete_owned('subimages', "file_id IN (SELECT value FROM json_each(?))",
                               (json.dumps(died),))
            self._rows_gone(LEVEL_FILE, died)
            # the files and instances that show it: resolved again, without it (replay order)
            self._fill_ids(died)
            self.cur.execute(f"INSERT OR IGNORE INTO {PENDING_TABLE} SELECT {FILE_PATHS}, p.id, 0, 0 "
                             f"FROM {IDS_TABLE} t CROSS JOIN file_paths p ON p.file_id = t.id")
            self.cur.execute(f"INSERT OR IGNORE INTO {PENDING_TABLE} SELECT DISTINCT {INSTANCES}, "
                             f"i.instance_id, 0, 0 FROM {IDS_TABLE} t CROSS JOIN instance_files i "
                             "ON i.file_id = t.id")
        if born:
            ids = [i for i, _h, _s, _k in born]
            self._add_hidden(FILES, ids)
            self._rows_back(LEVEL_FILE, ids)
            # the subimages of an image: one range (8, file_id) of the log (01 §3, purged
            # images and subimages); their values follow when they are born
            self._fill_ids(ids)
            self._add_from_log(f"table_id = ? AND k1 IN (SELECT id FROM {IDS_TABLE})", (SUBIMAGES,))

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
                            f"FROM {IDS_TABLE} t CROSS JOIN folders f ON f.parent = t.id")
            self._add_hidden(FOLDERS, [f for f in shown if f not in current], (FOLDERS,))
            if cur.execute(count).fetchone()[0] == before:
                break
        ids = sorted(states.keys() | current.keys())
        if not ids:
            return
        items = [((f, 0, 0), states.get(f) if f in shown else None, current.get(f)) for f in ids]
        self._settle(info, _Owners(cur, FOLDERS), items)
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
                stored[f] = cur.execute("SELECT source_id, parent FROM folders WHERE id = ?", (f,)).fetchone()
            return stored[f]

        def source_alive(sid) -> bool:
            if sid not in sources:
                sources[sid] = cur.execute("SELECT 1 FROM file_sources WHERE id = ?", (sid,)).fetchone() is not None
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
            f"ON {on} WHERE p.table_id = ?{_not_in('p.k1', ranges)}", (info.id,))
        out = {r[:3]: r[3:] for r in rows}
        if info.id == INSTANCES and out:
            lists = instance_lists(self.cur, [k[0] for k in out])
            out = {k: (*v, images_json(lists[k[0]])) for k, v in out.items()}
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
            f"ORDER BY {row_col}{', ' + tag_col if tag_col else ''}", (k1,))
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

    def _write(self, info: TableInfo, upserts, deletes, tombstones) -> None:
        n = len(info.keys)
        # deletes first: a row that goes and another that comes may share a unique key
        if deletes:
            where = ' AND '.join(f"{col} = ?" for col in info.keys)
            self.cur.executemany(f"DELETE FROM {info.table} WHERE {where}",
                                 [key[:n] for key in deletes])
        if info.id == INSTANCES:
            # the list is part of the instance: rewritten whole, gone with it (01 §3 notes)
            if deletes:
                self._fill_ids([key[0] for key in deletes])
                self._delete_owned('instance_files', f"instance_id IN (SELECT id FROM {IDS_TABLE})", ())
            self.cur.executemany("DELETE FROM instance_files WHERE instance_id = ?",
                                 [(key[0],) for key, _new in upserts])
            self.cur.executemany(
                "INSERT INTO instance_files (instance_id, position, file_id, path_id) VALUES (?, ?, ?, ?)",
                [(key[0], pos, img, f) for key, new in upserts
                 for pos, (img, f) in enumerate(json.loads(new[1]))])
            upserts = [(key, new[:1]) for key, new in upserts]
        if upserts:
            values = value_columns(info)
            if info.id in STRUCTURE_TABLES or info.id == TAGS:
                # a new row gets the "unknown" observed values; an existing one keeps its own.
                # A tag: a new row (created, or back from the dead) is born now, a rename keeps
                # `born` (01 §3, hidden rows)
                observed = {'born': self.seq} if info.id == TAGS else OBSERVED_DEFAULTS.get(info.id, {})
                cols = (*info.keys, *values, *observed, 'sequence')
                sets = ', '.join(f"{c} = excluded.{c}" for c in (*values, 'sequence'))
                sql = (f"INSERT INTO {info.table} ({', '.join(cols)}) "
                       f"VALUES ({', '.join('?' * len(cols))}) "
                       f"ON CONFLICT ({', '.join(info.keys)}) DO UPDATE SET {sets}")
                extra = tuple(observed.values())
                self.cur.executemany(sql, [(*key[:n], *new, *extra, self.seq) for key, new in upserts])
            else:
                cols = (*info.keys, *values, 'sequence')
                self.cur.executemany(
                    f"INSERT OR REPLACE INTO {info.table} ({', '.join(cols)}) "
                    f"VALUES ({', '.join('?' * len(cols))})",
                    [(*key[:n], *new, self.seq) for key, new in upserts])
        if tombstones:
            self.cur.executemany(
                "INSERT INTO tombstones (table_id, k1, k2, k3, sequence) VALUES (?, ?, ?, ?, ?)",
                [(info.id, *key, self.seq) for key in tombstones])
        self.counts['upserts'] += len(upserts)
        self.counts['deletes'] += len(deletes)
        self.counts['tombstones'] += len(tombstones)

    def _delete_owned(self, table: str, where: str, params) -> None:
        """Delete rows owned by a dead owner: no tombstone, no log row (01 §3, owned rows)."""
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
                             f"FROM {IDS_TABLE} t CROSS JOIN folders f ON f.source_id = t.id")
        self._add_hidden(FILE_SOURCES, [key[0] for key, _new in born])

    def _folders_changed(self, died, born, changed) -> None:
        """Folders left (deleted or hidden): their files are resolved again. Folders came back:
        the files hidden on them. (Subfolders follow in `_resolve_folders`.)"""
        if died:
            self._fill_ids([key[0] for key, _old in died])
            self.cur.execute(f"INSERT OR IGNORE INTO {PENDING_TABLE} SELECT {FILE_PATHS}, p.id, 0, 0 "
                             f"FROM {IDS_TABLE} t CROSS JOIN file_paths p ON p.folder_id = t.id")
        self._add_hidden(FOLDERS, [key[0] for key, _new in born], (FILE_PATHS,))

    def _properties_changed(self, died, born, changed) -> None:
        dtype, mode = (TABLES[PROPERTIES].fields.index(f) for f in ('dtype', 'mode'))
        for (pid, _, _), old in died:
            for table_id in PROPERTY_ROW_TABLES:
                self._delete_owned(TABLES[table_id].table, "property_id = ?", (pid,))
        back = [key[0] for key, _new in born]
        # a property that changed kind (`tag` <-> `multi_tags`) re-resolves all its rows: those
        # of the old kind go, those of the new kind come.
        # (`multi_tags` <-> `weighted_multi_tags` too: the rows stay, their weights change)
        back += [key[0] for key, old, new in changed
                 if (old[dtype], old[mode]) != (new[dtype], new[mode])]
        for pid in back:
            for table_id in PROPERTY_ROW_TABLES:
                self._add_range(table_id, pid, 'all')

    def _rows_gone(self, level: str, row_ids) -> None:
        """Instances, images or subimages died: delete their value rows, per property of their
        mode, one short key range each (01 §3, finding owned rows)."""
        if not row_ids:
            return
        self._fill_ids(row_ids)
        for (pid,) in self.cur.execute("SELECT id FROM properties WHERE mode = ?",
                                       (_LEVEL_MODE[level],)).fetchall():
            for table_id in MODE_TABLES[level]:
                info = TABLES[table_id]
                self._delete_owned(info.table, f"property_id = ? AND {info.keys[1]} IN "
                                               f"(SELECT id FROM {IDS_TABLE})", (pid,))

    def _rows_back(self, level: str, row_ids) -> None:
        """Instances, images or subimages came back: their value rows, from the log, per property of their
        mode (`table_id = ? AND k1 = ? AND k2 IN ...`: primary key lookups)."""
        if not row_ids:
            return
        owner = TABLES[ROW_OWNER[MODE_TABLES[level][0]]].table
        # most of the rows back (an undone mass delete): a scan of each property's range
        ranged = len(row_ids) >= _RANGE_MIN and len(row_ids) * _RANGE_SHARE >= \
            self.cur.execute(f"SELECT count(*) FROM {owner}").fetchone()[0]
        if not ranged:
            self._fill_ids(row_ids)
        for (pid,) in self.cur.execute("SELECT id FROM properties WHERE mode = ?",
                                       (_LEVEL_MODE[level],)).fetchall():
            for table_id in MODE_TABLES[level]:
                if ranged:
                    self._add_range(table_id, pid, 'k2', row_ids)
                else:
                    self._add_from_log(f"table_id = ? AND k1 = ? AND k2 IN (SELECT id FROM {IDS_TABLE})",
                                       (table_id, pid))

    def _instances_changed(self, died, born, changed) -> None:
        self._rows_gone(LEVEL_INSTANCE, [key[0] for key, _old in died])
        self._rows_back(LEVEL_INSTANCE, [key[0] for key, _new in born])

    def _subimages_changed(self, died, born, changed) -> None:
        self._rows_gone(LEVEL_SUBIMAGE, [key[1] for key, _old in died])
        self._rows_back(LEVEL_SUBIMAGE, [key[1] for key, _new in born])

    def _tags_changed(self, died, born, changed) -> None:
        # the rows of a dead tag stay, hidden (01 §3, hidden rows), unless `vacuum` removed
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
                             "(SELECT id FROM tags WHERE list_id = ?)", (list_id,))
            self._delete_owned('tags', "list_id = ?", (list_id,))
        for (list_id, _, _), _new in born:
            # the tags of a list are found by filtering the table 22 range on `changes` (01 §3)
            self.cur.execute(
                f"INSERT OR IGNORE INTO {PENDING_TABLE} "
                "SELECT DISTINCT table_id, k1, k2, k3 FROM entity_log "
                "WHERE table_id = ? AND json_extract(changes, '$.list_id') = ?", (TAGS, list_id))

    def _tag_properties(self, list_id) -> list[tuple[int, str]]:
        """`(id, mode)` of the alive `tag` properties of a tag list: where its tag cells are."""
        if list_id is None:
            return []
        return self.cur.execute(
            "SELECT id, mode FROM properties WHERE dtype = ? AND tag_list_id = ?",
            (codec.TAG, list_id)).fetchall()

    def _tags_back(self, by_list: dict) -> None:
        """Vacuumed tags came back ({list_id: [tag ids]}): their rows, rebuilt from the log.
        One statement per tag property, not per tag: a tag cell has no index on `value`, so
        each statement scans the property's range once."""
        for list_id, tag_ids in by_list.items():
            if not tag_ids:
                continue
            if list_id is not None and len(tag_ids) >= _RANGE_MIN and len(tag_ids) * _RANGE_SHARE >= \
                    self.cur.execute("SELECT count(*) FROM tags WHERE list_id = ?", (list_id,)).fetchone()[0]:
                self._tags_back_ranges(list_id, tag_ids)
                continue
            self._fill_ids(tag_ids)
            # their multi_tags rows: the partial index entity_log_tag, whose condition the query
            # repeats or SQLite scans the whole log (01 §3)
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
                "SELECT id, dtype, mode FROM properties WHERE tag_list_id = ?", (list_id,)).fetchall():
            for table_id in PROPERTY_ROW_TABLES:
                if not kind_matches(table_id, dtype, mode):
                    continue   # rows of the other kind stay dead (no stored row either)
                if table_id in TAG_TABLE_IDS:
                    self._add_range(table_id, pid, 'k3', tag_ids)
                elif dtype == codec.TAG:
                    self._add_range(table_id, pid, 'value', tag_ids)

    # --- tag tree (01 §3 notes, tag cycles) ---------------------------------------------------

    def _settle_tag_tree(self) -> None:
        """The parent links of the tags this pass touched follow the cycle rule
        (`refused_links`): a tag's stored `parents` is its logged list less its refused links,
        each refused link a `hidden_links` row (owner: the parent). Whether a link is refused
        depends only on the links of its cycle group (the tags on a cycle with it): a link on
        no cycle is kept. So the pass works out the groups of the tags born or moved in it and
        of the tags holding a cut link (their cycle may have opened), found in one walk up the
        parents from those tags (`_TagTree.cycle_groups`), never a whole list. A write (`strict`) never cuts a link: it
        raises `ConflictError`. A set has one parent at most."""
        if not self._tag_lists:
            return
        cur = self.cur
        if self._tags_died:
            self._fill_ids(self._tags_died)
            cur.execute(f"DELETE FROM hidden_links WHERE table_id = {TAGS} AND id IN (SELECT id FROM {IDS_TABLE})")
        tree = _TagTree(cur)
        touched = set()
        for list_id, tags in self._tag_lists.items():
            touched |= tags
            for tid in sorted(tags):
                parents = tree.stored(tid)
                if list_id in SET_TAG_LIST_IDS and parents is not None and len(parents) > 1:
                    raise ConflictError(f"set {tid}: a set has one parent at most, not {parents}")
        # every cycle group above the touched tags and the tags holding a cut: a new cycle goes
        # through a touched tag, and a group whose cut may change holds its cut tag
        groups = tree.cycle_groups(sorted(touched | set(tree.cuts)))
        if not groups and not tree.cuts:
            return   # the common pass: no cycle, and none to reopen
        refused: set = set()
        for group in groups:
            refused |= refused_links({t: [p for p in tree.links(t) if p in group] for t in group})
        old = {(c, p) for c, ps in tree.cuts.items() for p in ps}
        if self.strict:
            new = sorted(refused - old)
            if new:
                raise ConflictError(f"tag {new[0][0]}: it would be under itself")
        # to rewrite: the tags whose cut links changed, and the touched ones holding a cut (the
        # pass just stored their logged parents)
        changed = {c for c, _p in refused ^ old} | (touched & {c for c, _p in refused})
        if not changed:
            return
        info = TABLES[TAGS]
        for tid in sorted(changed):
            if tree.stored(tid) is None:
                continue
            logged = (self._logged(info, tid) or {}).get('parents') if tid in tree.cuts else tree.stored(tid)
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
    (`hidden_links`, few). A tag's links are its stored parents and its cut ones, the alive
    tags only: its logged parents, as a set."""

    def __init__(self, cur):
        self.cur = cur
        self._rows: dict = {}
        self.cuts: dict = {}
        for child, parent in cur.execute(f"SELECT id, owner_id FROM hidden_links WHERE table_id = {TAGS}"):
            self.cuts.setdefault(child, set()).add(parent)

    def stored(self, tid):
        if tid not in self._rows:
            row = self.cur.execute("SELECT parents FROM tags WHERE id = ?", (tid,)).fetchone()
            self._rows[tid] = None if row is None else (_from_column(TAGS, 'parents', row[0]) or [])
        return self._rows[tid]

    def links(self, tid) -> set:
        """The alive tags among the tag's logged parents."""
        parents = set(self.stored(tid) or ()) | self.cuts.get(tid, set())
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
    """The parent links the cycle rule refuses (01 §3 notes, tag cycles). `parents`: each tag of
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
    return {MODE_INSTANCE: (INSTANCE_VALUES,), MODE_FILE: (FILE_VALUES, SUBIMAGE_VALUES)}.get(mode, ())


_CASCADES = {
    FILE_SOURCES: Resolver._sources_changed,
    FOLDERS: Resolver._folders_changed,
    PROPERTIES: Resolver._properties_changed,
    TAGS: Resolver._tags_changed,
    TAG_LISTS: Resolver._tag_lists_changed,
    INSTANCES: Resolver._instances_changed,
    SUBIMAGES: Resolver._subimages_changed,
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
