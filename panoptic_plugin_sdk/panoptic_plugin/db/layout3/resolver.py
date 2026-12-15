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
tombstone of their own. When an owner comes back (or a property changes kind between `tag`
and `multi_tags`), the keys of its owned rows are read from `entity_log` and added to the pass.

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

Structure (step 4): a file needs its folder alive, a folder its parent and its source, a file
and every image of an instance their image, and the unique indexes (`file_paths_location`, `folders_location`,
`folders_root`, `instances.key`, `images.hash`) must hold. A pass whose result breaks one of these raises `ConflictError`, and the caller's
transaction writes nothing (`_check_structure`). The observed columns of files and folders are
never written here.
"""
import json
from itertools import groupby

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
        if op == OP_DELETE:
            state = None
        elif op == OP_CREATE:
            state = _created(info, value, changes)
        elif op == OP_UPDATE and state is not None:
            state = _updated(info, state, value, changes)
        # an update of an entity that is not alive is ignored (causal existence)
    return state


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


def drop_gone_images(state, gone):
    """An instance whose list names images removed for good (`gone(file_id)`) keeps the
    others, positions closed up."""
    images = state.get('files') or []
    kept = [list(p) for p in images if not gone(p[0])]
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

    def __init__(self, cur, table_id: int):
        self.cur = cur
        self._properties = {}
        self._tags = {}
        self._lists = {}
        self._images = {}
        # the row owners (k2) of the pending keys that are alive, read in one join
        self._rows = None
        owner = ROW_OWNER.get(table_id)
        if owner is not None:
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

    def property(self, pid):
        """`(dtype, mode)` of an alive property, else None."""
        if pid not in self._properties:
            self._properties[pid] = self.cur.execute(
                "SELECT dtype, mode FROM properties WHERE id = ?", (pid,)).fetchone()
        return self._properties[pid]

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
    prop = owners.property(key[0])
    if prop is None or not kind_matches(table_id, *prop) or not owners.row_alive(key[1]):
        return False
    return prop[0] != codec.TAG or owners.tag_alive(state)


def _tag_row_alive(owners, table_id, key, state):
    prop = owners.property(key[0])
    return (prop is not None and kind_matches(table_id, *prop) and owners.row_alive(key[1])
            and owners.tag_alive(key[2]))


def _subimage_alive(owners, table_id, key, state):
    return owners.image_alive(key[0])


_TAG_LIST_INDEX = TABLES[TAGS].fields.index('list_id')


def _tag_alive(owners, table_id, key, state):
    return state['list_id'] is None or owners.list_alive(state['list_id'])


_ALIVE = {
    INSTANCE_VALUES: _value_alive, FILE_VALUES: _value_alive, SUBIMAGE_VALUES: _value_alive,
    INSTANCE_TAG_VALUES: _tag_row_alive, FILE_TAG_VALUES: _tag_row_alive,
    SUBIMAGE_TAG_VALUES: _tag_row_alive,
    TAGS: _tag_alive, SUBIMAGES: _subimage_alive,
}


# A resolved state adjusted before it is stored: `adjust(owners, key, state) -> state`.
# An instance's list drops an image with no row and no log row (none, or one compaction
# removed). A reference to a purged image that can come back is refused by the
# structure check instead. `path_id` is a hint, kept as it is even when its file is deleted or
# removed by compaction (01 §3, deletes, references).

def _instance_adjust(owners, key, state):
    if state.get('files') is None:
        state = {**state, 'files': []}
    return drop_gone_images(state, owners.image_gone)


def _tag_row_adjust(owners, key, state):
    return normalize_weight(owners.property(key[0])[0], state)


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
    owner, without tombstone). `run` raises `ConflictError` when the result breaks the
    structure; the caller's transaction must then roll back.
    """

    def __init__(self, cur, seq: int):
        self.cur = cur
        self.seq = seq
        self.counts = dict.fromkeys(('upserts', 'deletes', 'tombstones', 'owned_deletes'), 0)
        self.structure = {}   # table_id -> (died, born, changed) of the structural tables
        self.tags_touched = set()   # tags born or changed in this pass (set tree check)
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
            else:
                self._resolve_table(table_id)
        self._check_structure()
        self.cur.execute(f"DELETE FROM {PENDING_TABLE}")
        return self.counts

    def _resolve_table(self, table_id: int) -> None:
        info = TABLES[table_id]
        states = self._fold_pending(info)
        current = self._stored_pending(info)
        if not states and not current:
            return
        owners = _Owners(self.cur, table_id)
        alive_rule = _ALIVE.get(table_id)
        adjust = _ADJUST.get(table_id)
        owner_dead_rule = _OWNER_DEAD.get(table_id)

        upserts, deletes, tombstones = [], [], []
        died, born, changed = [], [], []
        for key in sorted(states.keys() | current.keys()):
            state = states.get(key)
            if state is not None and alive_rule is not None and not alive_rule(owners, table_id, key, state):
                state = None
            if state is not None and adjust is not None:
                state = adjust(owners, key, state)
            new = None if state is None else to_stored(info, state)
            old = current.get(key)
            if same_row(new, old):
                continue
            if new is None:
                deletes.append(key)
                if owner_dead_rule is None or not owner_dead_rule(owners, table_id, key, old):
                    tombstones.append(key)
                died.append((key, old))
            else:
                upserts.append((key, new))
                if old is None:
                    born.append((key, new))
                else:
                    changed.append((key, old, new))

        self._write(info, upserts, deletes, tombstones)
        if table_id in STRUCTURE_TABLES:
            self.structure[table_id] = (died, born, changed)
        cascade = _CASCADES.get(table_id)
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
        if born:
            ids = [i for i, _h, _s, _k in born]
            self._rows_back(LEVEL_FILE, ids)
            # the subimages of an image: one range (8, file_id) of the log (01 §3, purged
            # images and subimages); their values follow when they are born
            self._fill_ids(ids)
            self._add_from_log(f"table_id = ? AND k1 IN (SELECT id FROM {IDS_TABLE})", (SUBIMAGES,))

    def _fold_pending(self, info: TableInfo) -> dict:
        """key → state of the pending keys of one table that are alive by their own log."""
        # CROSS JOIN keeps the pending keys as the outer loop: one primary key range of
        # entity_log per key, never a scan of the table's whole log
        rows = self.cur.execute(
            f"SELECT p.k1, p.k2, p.k3, e.op, e.value, e.changes FROM {PENDING_TABLE} p "
            "CROSS JOIN entity_log e ON e.table_id = p.table_id AND e.k1 = p.k1 "
            "AND e.k2 = p.k2 AND e.k3 = p.k3 "
            "CROSS JOIN commits c ON c.id = e.commit_id "
            "WHERE p.table_id = ? AND c.active = 1 "
            "ORDER BY p.k1, p.k2, p.k3, e.commit_id", (info.id,))
        states = {}
        for key, group in groupby(rows, key=lambda r: r[:3]):
            state = fold(info, (r[3:] for r in group))
            if state is not None:
                states[key] = state
        return states

    def _stored_pending(self, info: TableInfo) -> dict:
        """key → stored columns of the pending keys of one table that have a result row."""
        on = ' AND '.join(f"r.{col} = p.k{i + 1}" for i, col in enumerate(info.keys))
        cols = ''.join(f", r.{c}" for c in value_columns(info))
        rows = self.cur.execute(
            f"SELECT p.k1, p.k2, p.k3{cols} FROM {PENDING_TABLE} p CROSS JOIN {info.table} r "
            f"ON {on} WHERE p.table_id = ?", (info.id,))
        out = {r[:3]: r[3:] for r in rows}
        if info.id == INSTANCES and out:
            lists = instance_lists(self.cur, [k[0] for k in out])
            out = {k: (*v, images_json(lists[k[0]])) for k, v in out.items()}
        return out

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
            if info.id in STRUCTURE_TABLES:
                # a new row gets the "unknown" observed values; an existing one keeps its own
                observed = OBSERVED_DEFAULTS.get(info.id, {})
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

    # --- cascades: an owner died, came back, or changed kind -------------------------------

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
                self._add_from_log("table_id = ? AND k1 = ?", (table_id, pid))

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
        self._fill_ids(row_ids)
        for (pid,) in self.cur.execute("SELECT id FROM properties WHERE mode = ?",
                                       (_LEVEL_MODE[level],)).fetchall():
            for table_id in MODE_TABLES[level]:
                self._add_from_log(f"table_id = ? AND k1 = ? AND k2 IN (SELECT id FROM {IDS_TABLE})",
                                   (table_id, pid))

    def _instances_changed(self, died, born, changed) -> None:
        self._rows_gone(LEVEL_INSTANCE, [key[0] for key, _old in died])
        self._rows_back(LEVEL_INSTANCE, [key[0] for key, _new in born])

    def _subimages_changed(self, died, born, changed) -> None:
        self._rows_gone(LEVEL_SUBIMAGE, [key[1] for key, _old in died])
        self._rows_back(LEVEL_SUBIMAGE, [key[1] for key, _new in born])

    def _tags_changed(self, died, born, changed) -> None:
        for (tag_id, _, _), old in died:
            self._tag_gone(tag_id, old[_TAG_LIST_INDEX])
        for (tag_id, _, _), new in born:
            self._tag_back(tag_id, new[_TAG_LIST_INDEX])
        self.tags_touched.update(key[0] for key, _new in born)
        self.tags_touched.update(key[0] for key, _old, _new in changed)

    def _tag_lists_changed(self, died, born, changed) -> None:
        for (list_id, _, _), _old in died:
            # its tags go with it, and their rows with them (ownership is transitive)
            for (tag_id,) in self.cur.execute("SELECT id FROM tags WHERE list_id = ?",
                                              (list_id,)).fetchall():
                self._tag_gone(tag_id, list_id)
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

    def _tag_gone(self, tag_id: int, list_id) -> None:
        for table_id in TAG_TABLE_IDS:
            self._delete_owned(TABLES[table_id].table, "tag_id = ?", (tag_id,))
        for pid, mode in self._tag_properties(list_id):
            for table_id in _value_tables(mode):
                self._delete_owned(TABLES[table_id].table, "property_id = ? AND value = ?",
                                   (pid, tag_id))

    def _tag_back(self, tag_id: int, list_id) -> None:
        # its multi_tags rows: the partial index entity_log_tag, whose condition the query
        # repeats or SQLite scans the whole log (01 §3)
        self._add_from_log("k3 = ? AND k3 > 0", (tag_id,))
        # its tag cells: one range per tag property of its list, keeping the rows holding it
        for pid, mode in self._tag_properties(list_id):
            for table_id in _value_tables(mode):
                self._add_from_log("table_id = ? AND k1 = ? AND value = ?", (table_id, pid, tag_id))

    # --- structure check ---------------------------------------------------------------------

    def _check_structure(self) -> None:
        """Refuse a result that leaves a file in a dead folder, a folder under a dead parent or
        source (or under itself), a file or an instance on a purged image, or a dead source,
        folder or image that still holds rows."""
        def ids(table_id, which):
            died, born, changed = self.structure.get(table_id, ((), (), ()))
            if which == 'died':
                return [key[0] for key, _old in died]
            return [key[0] for key, _new in born] + [key[0] for key, _old, _new in changed]

        def exists(sql, params) -> bool:
            return self.cur.execute(sql, params).fetchone() is not None

        for fid in ids(FOLDERS, 'alive'):
            source_id, parent = self.cur.execute(
                "SELECT source_id, parent FROM folders WHERE id = ?", (fid,)).fetchone()
            if not exists("SELECT 1 FROM file_sources WHERE id = ?", (source_id,)):
                raise ConflictError(f"folder {fid}: its file source {source_id} is not alive")
            seen = {fid}
            while parent is not None:
                if parent in seen:
                    raise ConflictError(f"folder {fid}: it would be inside itself")
                seen.add(parent)
                row = self.cur.execute("SELECT source_id, parent FROM folders WHERE id = ?",
                                       (parent,)).fetchone()
                if row is None:
                    raise ConflictError(f"folder {fid}: its parent folder {parent} is not alive")
                if row[0] != source_id:
                    raise ConflictError(f"folder {fid}: its parent {parent} is in another source")
                parent = row[1]
        for iid in ids(INSTANCES, 'alive'):
            row = self.cur.execute(
                "SELECT file_id FROM instance_files WHERE instance_id = ? AND file_id NOT IN "
                "(SELECT id FROM files) LIMIT 1", (iid,)).fetchone()
            if row is not None:
                raise ConflictError(f"instance {iid}: its image {row[0]} is purged")
        for file_id in ids(FILES, 'died'):
            if exists("SELECT 1 FROM file_paths WHERE file_id = ? LIMIT 1", (file_id,)) or \
                    exists("SELECT 1 FROM instance_files WHERE file_id = ? LIMIT 1", (file_id,)):
                raise ConflictError(f"image {file_id} would be purged while a file or an instance uses it")
        for path_id in ids(FILE_PATHS, 'alive'):
            folder_id, file_id = self.cur.execute(
                "SELECT folder_id, file_id FROM file_paths WHERE id = ?", (path_id,)).fetchone()
            if not exists("SELECT 1 FROM folders WHERE id = ?", (folder_id,)):
                raise ConflictError(f"file {path_id}: its folder {folder_id} is not alive")
            if not exists("SELECT 1 FROM files WHERE id = ?", (file_id,)):
                raise ConflictError(f"file {path_id}: its image {file_id} is not in the project")
        for fid in ids(FOLDERS, 'died'):
            if exists("SELECT 1 FROM folders WHERE parent = ? LIMIT 1", (fid,)) or \
                    exists("SELECT 1 FROM file_paths WHERE folder_id = ? LIMIT 1", (fid,)):
                raise ConflictError(f"folder {fid} would go while it still holds folders or files")
        for sid in ids(FILE_SOURCES, 'died'):
            if exists("SELECT 1 FROM folders WHERE source_id = ? LIMIT 1", (sid,)):
                raise ConflictError(f"file source {sid} would go while it still holds folders")
        self._check_set_tree()

    def _check_set_tree(self) -> None:
        """Sets form a tree (01 §3 notes, sets): a set tag has at most one parent, a set of
        its own list, and is never under itself. Other tag lists keep several parents."""
        if not self.tags_touched:
            return
        set_lists = SET_TAG_LIST_IDS   # fixed system ids (01 §3 notes, reserved system ids)

        def tag(tid):
            row = self.cur.execute("SELECT list_id, parents FROM tags WHERE id = ?", (tid,)).fetchone()
            return None if row is None else (row[0], json.loads(row[1]) if row[1] else [])

        for tid in sorted(self.tags_touched):
            row = tag(tid)
            if row is None or row[0] not in set_lists:
                continue
            list_id, parents = row
            if len(parents) > 1:
                raise ConflictError(f"set {tid}: a set has one parent at most, not {parents}")
            seen = {tid}
            while parents:
                parent = parents[0]
                if parent in seen:
                    raise ConflictError(f"set {tid}: it would be inside itself (parent {parent})")
                seen.add(parent)
                prow = tag(parent)
                if prow is None:   # a dead parent ends the chain
                    break
                if prow[0] != list_id:
                    raise ConflictError(f"set {tid}: its parent {parent} is not a set of the same list")
                parents = prow[1][:1]


def _value_tables(mode):
    """The value tables of a property mode (a `tag` cell is a plain value)."""
    return {MODE_INSTANCE: (INSTANCE_VALUES,), MODE_FILE: (FILE_VALUES, SUBIMAGE_VALUES)}.get(mode, ())


_CASCADES = {
    PROPERTIES: Resolver._properties_changed,
    TAGS: Resolver._tags_changed,
    TAG_LISTS: Resolver._tag_lists_changed,
    INSTANCES: Resolver._instances_changed,
    SUBIMAGES: Resolver._subimages_changed,
}
