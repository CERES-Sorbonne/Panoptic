"""Resolver of data.db: recomputes result rows from the active commits of `entity_log`.

Tables are resolved owners first (`RESOLVE_ORDER`), so a row reads the final state of its owners.
A deleted object keeps its row, dead (`deleted = 1`): its id stays taken. A folder, file or
instance link to something absent is left out and kept in `hidden_links`, to come back with it.
"""
import json
from itertools import chain, groupby

from panoptic_db.data import codec
from panoptic_db.data.errors import WriteError
from panoptic_db.data.table_ids import (
    KIND_IMAGE, FILES, FILE_SOURCES, FOLDERS, CONTENTS, CONTENT_TAG_VALUES, CONTENT_VALUES,
    INSTANCES, INSTANCE_TAG_VALUES, INSTANCE_VALUES, LogKind, MODE_CONTENT, MODE_INSTANCE, OP_CREATE, OP_DELETE,
    OP_SET, OP_UPDATE, PROPERTIES, PROPERTY_GROUPS, TABLES, TAGS, TAG_LISTS, TABLE_MODE, TAG_TABLE_IDS,
    TableInfo, value_table_id,
)

# Owners before the rows they own; sources, folders, files and instances in the order they
# reference each other.
RESOLVE_ORDER = (TAG_LISTS, PROPERTY_GROUPS, PROPERTIES, TAGS, CONTENTS,
                 FILE_SOURCES, FOLDERS, FILES, INSTANCES,
                 INSTANCE_VALUES, CONTENT_VALUES, INSTANCE_TAG_VALUES, CONTENT_TAG_VALUES)

# The tables that can hold a property's cells.
PROPERTY_ROW_TABLES = (INSTANCE_VALUES, CONTENT_VALUES, INSTANCE_TAG_VALUES, CONTENT_TAG_VALUES)

# The owner of a cell besides its property (k2): an instance or a content.
ROW_OWNER = {INSTANCE_VALUES: INSTANCES, INSTANCE_TAG_VALUES: INSTANCES,
             CONTENT_VALUES: CONTENTS, CONTENT_TAG_VALUES: CONTENTS}

# What a pass resolves: objects, cells, and tags of cells. k3 = 0 in a table of tags is the whole cell (`OP_SET`).
PENDING_TABLE = 'temp.resolve_pending'
_PENDING_DDL = (
    "CREATE TEMP TABLE IF NOT EXISTS resolve_pending ("
    "table_id INTEGER NOT NULL, k1 INTEGER NOT NULL, k2 INTEGER NOT NULL, k3 INTEGER NOT NULL, "
    "PRIMARY KEY (table_id, k1, k2, k3)) WITHOUT ROWID"
)

# Owners that come back are at least 1/_RANGE_SHARE of their table, and _RANGE_MIN rows: the log
# ranges of their cells are scanned instead of collecting the keys (`_add_range`).
_RANGE_SHARE = 4
_RANGE_MIN = 64

_IDS_DDL = "CREATE TEMP TABLE IF NOT EXISTS resolve_ids (id INTEGER PRIMARY KEY)"
IDS_TABLE = 'temp.resolve_ids'

# Columns stored as JSON text. An instance's `contents` is not a column: its stored form is this
# text, built from its `instance_contents` rows.
JSON_FIELDS = {(TAGS, 'parents'), (INSTANCES, 'contents')}


# --- fold: one entity's state from its active log rows

def fold(info: TableInfo, rows):
    """Fold the active log rows `(op, value, changes)` of one entity, in commit id order.

    Returns None when it is not alive, else its value, `(weight,)` for a tag row, or a dict of
    its fields.
    """
    if info.log is LogKind.CHANGES:
        fields, alive = fold_object(info, rows)
        return fields if alive else None
    state = None
    for op, value, _changes in rows:
        state = fold_cell(info, state, op, value)
    return state


def fold_cell(info: TableInfo, state, op, value):
    """The state of a cell, or of a tag of a cell, after one more log row."""
    if op == OP_DELETE:
        return None
    if op == OP_CREATE:
        return value if info.log is LogKind.VALUE else (value,)
    return state


def fold_object(info: TableInfo, rows) -> tuple:
    """`(fields, alive)` of an object after its active log rows. `fields` is None when its creation is
    switched off. A deleted object keeps its fields, for a restore."""
    fields, alive = None, False
    for op, _value, changes in rows:
        if op == OP_CREATE or (op == OP_DELETE and changes is not None):   # a compacted delete holds the fields
            fields = {**dict.fromkeys(info.fields), **_logged_fields(info, changes)}
        elif op == OP_UPDATE and fields is not None:
            fields = {**fields, **_logged_fields(info, changes)}
        alive = fields is not None and (op != OP_DELETE if op != OP_UPDATE else alive)
    return fields, alive


def _logged_fields(info: TableInfo, changes) -> dict:
    if not changes:
        return {}
    data = json.loads(changes)
    return {f: v for f, v in data.items() if f in info.fields}


# --- stored form of a state: the columns of its result row, without key and sequence

def value_columns(info: TableInfo) -> tuple[str, ...]:
    """Columns of the result table besides the key and `sequence`. An instance's `contents` is
    not one: it is its `instance_contents` rows."""
    if info.log is LogKind.VALUE:
        return ('value',)
    if info.log is LogKind.TAG_ROW:
        return ('weight',)
    if info.id == INSTANCES:
        return ()
    return info.fields


def contents_json(content_ids) -> str:
    """The stored form of an instance's list."""
    return codec.dump_json(content_ids)


def instance_lists(cur, ids) -> dict[int, list]:
    """`{instance id: [content_id, ...]}`, in position order."""
    ids = list(ids)
    out = {i: [] for i in ids}
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        for iid, content_id in cur.execute(
                "SELECT instance_id, content_id FROM instance_contents WHERE instance_id IN "
                f"({', '.join('?' * len(chunk))}) ORDER BY instance_id, position", chunk):
            out[iid].append(content_id)
    return out


def read_stored(cur, info: TableInfo, where: str, params) -> dict:
    """`{(k1, k2, k3): stored tuple}` of the alive rows matching `where` (on alias r)."""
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
        return codec.dump_json(v)
    return v


def _from_column(table_id: int, name: str, v):
    if v is None:
        return None
    if (table_id, name) in JSON_FIELDS:
        return json.loads(v)
    return v


def to_stored(info: TableInfo, state) -> tuple:
    if info.log is LogKind.VALUE:
        return (state,)
    if info.log is LogKind.TAG_ROW:
        return tuple(state)
    return tuple(_to_column(info.id, f, state[f]) for f in info.fields)


def from_stored(info: TableInfo, stored: tuple) -> dict:
    """The fields of a stored tuple, decoded as they are logged."""
    return {f: _from_column(info.id, f, v) for f, v in zip(info.fields, stored)}


def same_row(a, b) -> bool:
    """Equal stored rows, type included: 1 and 1.0 differ, as they do on disk."""
    if a is None or b is None:
        return a is b
    return len(a) == len(b) and all(type(x) is type(y) and x == y for x, y in zip(a, b))


def drop_contents(state, dropped):
    """An instance's state without the contents for which `dropped(content_id)` is true."""
    contents = state.get('contents') or []
    kept = [c for c in contents if not dropped(c)]
    if len(kept) == len(contents):
        return state
    return {**state, 'contents': kept}


def kind_matches(table_id: int, dtype, mode) -> bool:
    """Whether a property of this dtype and mode keeps its cells in `table_id`."""
    if TABLE_MODE.get(table_id) != mode:
        return False
    if table_id in TAG_TABLE_IDS:
        return dtype in codec.ROW_DTYPES
    return dtype not in codec.ROW_DTYPES


# --- owners

def _alive(cur, table: str, ids) -> set:
    """Those of `ids` that are alive."""
    return {r[0] for r in cur.execute(
        f"SELECT id FROM {table} WHERE deleted = 0 AND id IN (SELECT value FROM json_each(?))",
        (json.dumps(list(ids)),))}


class _Owners:
    """The alive owners of the rows to resolve, read for one table of the pass. `states`: those rows."""

    def __init__(self, cur, table_id: int, states: dict, every_row: bool = False):
        self.cur = cur
        self._lists = {}
        # links left out: (owner_table, owner_id, id)
        self.hidden = []
        states = [s for s in states.values() if s is not None]
        if table_id == FILES:
            self.folders = _alive(cur, 'folders', {s['folder_id'] for s in states})
            self.contents = _alive(cur, 'contents', {s['content_id'] for s in states})
        elif table_id == INSTANCES:
            self.contents = _alive(cur, 'contents', {c for s in states for c in s['contents'] or ()})
        owner = ROW_OWNER.get(table_id)
        self._row_table = None if owner is None else TABLES[owner].table
        self._rows = None   # the alive instances or contents of the cells (`row_alive`)
        if owner is not None and not every_row:
            self._rows = {r[0] for r in cur.execute(
                f"SELECT DISTINCT p.k2 FROM {PENDING_TABLE} p CROSS JOIN {self._row_table} o "
                "ON o.id = p.k2 AND o.deleted = 0 WHERE p.table_id = ?", (table_id,))}

    def row_alive(self, row_id) -> bool:
        """The instance or content of a cell is alive."""
        if self._rows is None:   # a range spans the whole table: every alive owner, once there is a cell
            self._rows = {r[0] for r in self.cur.execute(f"SELECT id FROM {self._row_table} WHERE deleted = 0")}
        return row_id in self._rows

    def hide(self, owner_table: int, owner_id, row_id) -> None:
        """Record that `row_id` is left out because its owner is not shown."""
        self.hidden.append((owner_table, owner_id, row_id))

    def list_alive(self, list_id) -> bool:
        if list_id not in self._lists:
            self._lists[list_id] = self.cur.execute(
                "SELECT 1 FROM tag_lists WHERE id = ? AND deleted = 0", (list_id,)).fetchone() is not None
        return self._lists[list_id]


# Whether a resolved entity is shown given its owners: `alive(owners, table_id, key, state)`.
# A cell of a dead property or tag stays: readers hide it, and an erase may remove it.

def _cell_alive(owners, table_id, key, state):
    return owners.row_alive(key[1])


_TAG_LIST_INDEX = TABLES[TAGS].fields.index('list_id')
_TAG_PARENTS_INDEX = TABLES[TAGS].fields.index('parents')


def _tag_alive(owners, table_id, key, state):
    return owners.list_alive(state['list_id'])


def _property_alive(owners, table_id, key, state):
    return state['tag_list_id'] is None or owners.list_alive(state['tag_list_id'])


def _file_alive(owners, table_id, key, state):
    file_id, folder_id, content_id = key[0], state['folder_id'], state['content_id']
    shown = True
    if folder_id not in owners.folders:
        owners.hide(FOLDERS, folder_id, file_id)
        shown = False
    if content_id not in owners.contents:
        owners.hide(CONTENTS, content_id, file_id)
        shown = False
    return shown


_ALIVE = {
    FILES: _file_alive,
    INSTANCE_VALUES: _cell_alive, CONTENT_VALUES: _cell_alive,
    INSTANCE_TAG_VALUES: _cell_alive, CONTENT_TAG_VALUES: _cell_alive,
    TAGS: _tag_alive,
    PROPERTIES: _property_alive,
}


# A state adjusted before it is stored: `adjust(owners, key, state) -> state`.
# An instance leaves out its contents that are not alive.

def _instance_adjust(owners, key, state):
    if state.get('contents') is None:
        state = {**state, 'contents': []}
    for content_id in state['contents']:
        if content_id not in owners.contents:
            owners.hide(CONTENTS, content_id, key[0])
    return drop_contents(state, lambda content_id: content_id not in owners.contents)


# The tables whose rules leave links out (`_Owners.hide`).
_HIDING_TABLES = (FILES, INSTANCES)

_ADJUST = {INSTANCES: _instance_adjust}


def _cell_owner_dead(owners, key) -> bool:
    """Whether a cell that goes away is covered by a dead owner: it is then removed, not marked dead."""
    # not its property nor its tag: a cell cleared while one is dead must tell readers it is empty when it
    # comes back
    return not owners.row_alive(key[1])


# --- the pass

class Resolver:
    """One pass inside an open write transaction, under its sequence `seq`: add the keys to
    resolve, then `run()`.

    `strict` is True for a new commit that brings no dead row back, and False for a flip or a restore.
    A broken unique key raises in both. After an error the caller must roll back.
    """

    def __init__(self, cur, seq: int, strict: bool = True):
        self.cur = cur
        self.seq = seq
        self.strict = strict
        # list id -> its tags born or with new parents (empty when a tag only died)
        self._tag_lists: dict = {}
        self._tags_died: set = set()
        self._ranges = {}   # table_id -> {k1: [(kind, ids)]} (`_add_range`)
        self._commits: list[int] = []
        self._reborn = False   # a flip brought an owner back (`_tell_empty`)
        cur.execute(_PENDING_DDL)
        cur.execute(_IDS_DDL)
        cur.execute(f"DELETE FROM {PENDING_TABLE}")

    # --- collecting keys

    def add_commits(self, commit_ids) -> None:
        """Add every entity the commits touched."""
        self._commits.extend(commit_ids)
        self.cur.executemany(
            f"INSERT OR IGNORE INTO {PENDING_TABLE} "
            "SELECT table_id, k1, k2, k3 FROM entity_log WHERE commit_id = ?",
            [(c,) for c in commit_ids])

    def _add_from_log(self, where: str, params) -> None:
        """Add the keys of the log rows matching `where`."""
        self.cur.execute(
            f"INSERT OR IGNORE INTO {PENDING_TABLE} "
            f"SELECT table_id, k1, k2, k3 FROM entity_log WHERE {where}", params)

    def _fill_ids(self, ids) -> None:
        self.cur.execute(f"DELETE FROM {IDS_TABLE}")
        self.cur.executemany(f"INSERT OR IGNORE INTO {IDS_TABLE} VALUES (?)", [(i,) for i in ids])

    # --- running

    def run(self) -> None:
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

    def _refuse_revive(self) -> None:
        """A new commit brings a dead row back only by a restore. The writer already
        refuses a create on a used id: this catches a path that missed the check."""
        if not self._commits:
            return
        commits = json.dumps(self._commits)
        for table_id, info in TABLES.items():
            if info.log is not LogKind.CHANGES:
                continue
            row = self.cur.execute(
                # the pending keys whose row is dead, with an op 1 in the commits
                f"SELECT p.k1 FROM {PENDING_TABLE} p CROSS JOIN {info.table} t ON t.id = p.k1 "
                "WHERE p.table_id = ? AND t.deleted = 1 AND EXISTS (SELECT 1 FROM json_each(?) j "
                "CROSS JOIN entity_log l ON l.table_id = p.table_id AND l.k1 = p.k1 "
                "AND l.k2 = 0 AND l.k3 = 0 AND l.commit_id = j.value WHERE l.op = ?) "
                "LIMIT 1  -- any row",
                (table_id, commits, OP_CREATE)).fetchone()
            if row is not None:
                raise WriteError(f"{info.table} {row[0]} is dead: a new commit cannot bring "
                                 "it back, only a switch or a restore can")

    def _resolve_table(self, table_id: int) -> None:
        info = TABLES[table_id]
        ranges = self._ranges.pop(table_id, None) or {}
        if table_id in TAG_TABLE_IDS:   # a whole cell covers its tags
            self.cur.execute(
                f"DELETE FROM {PENDING_TABLE} AS p WHERE table_id = ? AND k3 > 0 AND EXISTS (SELECT 1 FROM "
                f"{PENDING_TABLE} w WHERE w.table_id = p.table_id AND w.k1 = p.k1 AND w.k2 = p.k2 AND w.k3 = 0)",
                (table_id,))
        states = self._fold_pending(info, ranges)
        current = self._stored_pending(info, ranges)
        if not states and not current and not ranges:
            return
        owners = _Owners(self.cur, table_id, states, every_row=bool(ranges))
        # `states` is in key order already, and has all the keys but those of rows without a log row
        keys = states if current.keys() <= states.keys() else sorted(states.keys() | current.keys())
        states_get, current_get = states.get, current.get
        items = ((key, states_get(key), current_get(key)) for key in keys)
        if ranges:
            items = chain(items, *(self._range_items(info, k1, filters)
                                   for k1, filters in sorted(ranges.items())))
        self._settle(info, owners, items)

    def _settle(self, info: TableInfo, owners, items) -> None:
        """Compare each `(key, resolved state, stored row)` of one table, write the differences
        and run the table's cascade."""
        table_id = info.id
        alive_rule = _ALIVE.get(table_id)
        adjust = _ADJUST.get(table_id)
        cascade = _CASCADES.get(table_id)
        is_cell = info.log is not LogKind.CHANGES

        upserts, dead, gone = [], [], []
        died, born, changed = [], [], []
        # rows whose hidden links are rewritten
        resolved = [] if table_id in _HIDING_TABLES else None
        # cells with no value and no row (`_tell_empty`)
        empty = [] if self._reborn and is_cell else None
        # the hot loop of a large switch: lookups hoisted, the common cases first
        plain = info.log is LogKind.VALUE
        tag_row = info.log is LogKind.TAG_ROW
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
                    if empty is not None and not _cell_owner_dead(owners, key):
                        empty.append(key)
                    continue
            elif same_row(new, old):
                continue
            if new is None:
                if is_cell and _cell_owner_dead(owners, key):
                    gone.append(key)
                else:
                    dead.append(key)
                if cascade is not None:
                    died.append((key, old))
            else:
                upserts.append((key, new))
                if cascade is None:
                    pass
                elif old is None:
                    born.append((key, new))
                else:
                    changed.append((key, old, new))

        self._write(info, upserts, dead, gone)
        if empty:
            self._tell_empty(info, empty)
        if born and not self.strict:
            self._reborn = True
        if resolved is not None:
            self._keep_hidden(table_id, resolved, owners.hidden)
        if cascade is not None and (died or born or changed):
            cascade(self, died, born, changed)

    def _resolve_contents(self) -> None:
        """Resolve the pending contents and all their subcontents. A subcontent is alive only
        while its parent is."""
        info = TABLES[CONTENTS]
        parents = self._add_subcontents()
        rows = self.cur.execute(
            f"SELECT p.k1, e.changes, c.active, e.op FROM {PENDING_TABLE} p "
            "CROSS JOIN entity_log e ON e.table_id = p.table_id AND e.k1 = p.k1 "
            "AND e.k2 = p.k2 AND e.k3 = p.k3 "
            "CROSS JOIN commits c ON c.id = e.commit_id "
            "WHERE p.table_id = ? ORDER BY p.k1, e.commit_id", (CONTENTS,)).fetchall()
        if not rows:
            return
        logged = {}   # id -> state, None when deleted
        for content_id, group in groupby(rows, key=lambda r: r[0]):
            logged[content_id] = fold(info, [(op, None, changes) for _i, changes, active, op in group if active])
        self._fill_ids(logged)
        stored = {r[0] for r in self.cur.execute(
            f"SELECT i.id FROM {IDS_TABLE} t CROSS JOIN contents i ON i.id = t.id "
            "AND i.deleted = 0")}
        # parents not pending: as their row says
        shown = _alive(self.cur, 'contents', {p for p in parents.values() if p not in logged})

        def alive(i) -> bool:
            parent = parents.get(i)
            return logged[i] is not None and (
                parent is None or parent in shown or logged.get(parent) is not None)

        logged = {i: (s if s is not None and alive(i) else None) for i, s in logged.items()}
        died = [i for i, state in logged.items() if state is None and i in stored]
        born = [(i, s['hash'], s.get('kind', KIND_IMAGE))
                for i, s in logged.items() if s is not None and i not in stored]
        if died:
            self.cur.executemany("UPDATE contents SET deleted = 1, sequence = ? WHERE id = ?",
                                 [(self.seq, i) for i in died])
        if born:
            # an update on conflict: a flip brings a dead row back. `contents.hash` is unique: a
            # hash another content holds raises an IntegrityError.
            self.cur.executemany("INSERT INTO contents (id, kind, hash, sequence) VALUES (?, ?, ?, ?) "
                                 "ON CONFLICT (id) DO UPDATE SET kind = excluded.kind, hash = excluded.hash, "
                                 "sequence = excluded.sequence, deleted = 0",
                                 [(i, kind, bytes.fromhex(h), self.seq)
                                  for i, h, kind in born])
        if died:
            self._rows_gone(MODE_CONTENT, died)
            # the files and instances that show them are resolved again
            self._fill_ids(died)
            self.cur.execute(f"INSERT OR IGNORE INTO {PENDING_TABLE} SELECT {FILES}, p.id, 0, 0 "
                             f"FROM {IDS_TABLE} t CROSS JOIN files p ON p.content_id = t.id AND p.deleted = 0")
            self.cur.execute(f"INSERT OR IGNORE INTO {PENDING_TABLE} SELECT DISTINCT {INSTANCES}, "
                             f"i.instance_id, 0, 0 FROM {IDS_TABLE} t CROSS JOIN instance_contents i "
                             "ON i.content_id = t.id")
        if born:
            self._reborn = self._reborn or not self.strict
            ids = [i for i, _h, _k in born]
            self._add_hidden(CONTENTS, ids)
            self._rows_back(MODE_CONTENT, ids)

    def _add_subcontents(self) -> dict[int, int]:
        """Add all the subcontents of the pending contents to the pass. Returns
        `{subcontent id: parent id}` for the pending ones."""
        if self.cur.execute("SELECT 1 FROM content_zones LIMIT 1").fetchone() is None:
            return {}
        self.cur.execute(f"DELETE FROM {IDS_TABLE}")
        self.cur.execute(f"INSERT INTO {IDS_TABLE} SELECT k1 FROM {PENDING_TABLE} WHERE table_id = ?",
                         (CONTENTS,))
        self.cur.execute(
            f"INSERT OR IGNORE INTO {PENDING_TABLE} SELECT {CONTENTS}, z.content_id, 0, 0 "
            f"FROM {IDS_TABLE} t CROSS JOIN content_zones z ON z.parent_id = t.id")
        return dict(self.cur.execute(
            f"SELECT z.content_id, z.parent_id FROM {PENDING_TABLE} p CROSS JOIN content_zones z "
            "ON z.content_id = p.k1 WHERE p.table_id = ?", (CONTENTS,)).fetchall())

    def _resolve_folders(self) -> None:
        """A folder is shown when its chain of parents reaches the root of an alive source. When
        one appears or goes, its children are resolved too, until no new folder comes in."""
        info = TABLES[FOLDERS]
        cur = self.cur
        count = f"SELECT count(*) FROM {PENDING_TABLE} WHERE table_id = {FOLDERS}"
        while True:
            states = {k[0]: s for k, s in self._fold_pending(info).items() if s is not None}
            current = {k[0]: v for k, v in self._stored_pending(info).items()}
            shown = self._folders_shown(states, current.keys())
            before = cur.execute(count).fetchone()[0]
            gone = [f for f in current if f not in shown]
            if gone:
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
        self._settle(info, _Owners(cur, FOLDERS, states), items)
        links = []
        for f in states:
            if f not in shown:
                state = states[f]
                owner = (FOLDERS, state['parent']) if state['parent'] is not None \
                    else (FILE_SOURCES, state['source_id'])
                links.append((*owner, f))
        self._keep_hidden(FOLDERS, ids, links)

    def _folders_shown(self, states: dict, stored_ids) -> set:
        """The folders shown among `states` (the pending ones alive by their log).
        `stored_ids`: the pending folders that have a row; one not in `states`
        is deleted. A folder not pending is as its row says."""
        cur = self.cur
        stored, sources = {}, {}

        def row(f):
            """`(source_id, parent)` of an alive folder, or None."""
            if f in states:
                s = states[f]
                return s['source_id'], s['parent']
            if f in stored_ids:
                return None   # deleted by its own log: its row is about to go
            if f not in stored:
                stored[f] = cur.execute("SELECT source_id, parent FROM folders WHERE id = ? AND deleted = 0", (f,)).fetchone()
            return stored[f]

        def source_alive(sid) -> bool:
            if sid not in sources:
                sources[sid] = cur.execute("SELECT 1 FROM file_sources WHERE id = ? AND deleted = 0", (sid,)).fetchone() is not None
            return sources[sid]

        memo: dict = {}
        for f in states:
            # up the chain until the root, a folder already decided, or a break
            chain, node, ok = [], f, False
            while True:
                if node in memo:
                    ok = memo[node]
                    break
                if node in chain:
                    break   # a damaged file
                r = row(node)
                if r is None:
                    break   # a parent not alive
                source_id, parent = r
                if not source_alive(source_id):
                    break
                chain.append(node)
                if parent is None:
                    ok = True
                    break
                node = parent
            for n in chain:
                memo[n] = ok
            memo.setdefault(f, ok)
        return {f for f in states if memo[f]}

    def _fold_pending(self, info: TableInfo, ranges=()) -> dict:
        """`{key: state}` of the pending keys by their own log, None when not alive, in key order, without
        the k1s of `ranges`. A whole cell of tags gives a key per tag it ever had."""
        # CROSS JOIN keeps the pending keys as the outer loop: never a scan of the whole log
        rows = self.cur.execute(
            f"SELECT p.k1, p.k2, e.k3, e.op, e.value, e.changes, e.commit_id, c.active FROM {PENDING_TABLE} p "
            "CROSS JOIN entity_log e ON e.table_id = p.table_id AND e.k1 = p.k1 AND e.k2 = p.k2 "
            "AND (p.k3 = 0 OR e.k3 IN (0, p.k3)) "
            "CROSS JOIN commits c ON c.id = e.commit_id "
            # `_tell_empty` needs the keys without an active row too
            f"WHERE p.table_id = ?{'' if self._reborn else ' AND c.active = 1'}{_not_in('p.k1', ranges)} "
            "ORDER BY p.k1, p.k2, p.k3, e.k3, e.commit_id", (info.id,))
        if info.log is LogKind.CHANGES:
            return {key: fold(info, [r[3:6] for r in group if r[7]]) for key, group in groupby(rows, key=lambda r: r[:3])}
        # no groupby: this is the hot loop of a large switch
        states = {}
        prev = state = None
        cell = set_at = None   # the last active set of a whole cell of tags: its rows come first (k3 = 0)
        for k1, k2, k3, op, value, _changes, commit_id, active in rows:
            if op == OP_SET:
                if active:
                    cell, set_at = (k1, k2), commit_id
                continue
            key = (k1, k2, k3)
            if key != prev:
                prev = key
                state = states[key] = None
            if active and (cell is None or commit_id >= set_at or cell != (k1, k2)):
                state = states[key] = fold_cell(info, state, op, value)
        return states

    def _stored_pending(self, info: TableInfo, ranges=()) -> dict:
        """`{key: stored columns}` of the alive rows that are pending, without the k1s of `ranges`."""
        on = ' AND '.join(f"r.{col} = p.{k}" for col, k in zip(info.keys, ('k1', 'k2')))
        if info.id in TAG_TABLE_IDS:
            on += " AND (p.k3 = 0 OR r.tag_id = p.k3)"
        cols = ', '.join([*(f"r.{k}" for k in info.keys), *['0'] * (3 - len(info.keys)),
                          *(f"r.{c}" for c in value_columns(info))])
        rows = self.cur.execute(
            f"SELECT {cols} FROM {PENDING_TABLE} p CROSS JOIN {info.table} r "
            f"ON {on} AND r.deleted = 0 WHERE p.table_id = ?{_not_in('p.k1', ranges)}", (info.id,))
        out = {r[:3]: r[3:] for r in rows}
        if info.id == INSTANCES and out:
            lists = instance_lists(self.cur, [k[0] for k in out])
            out = {k: (*v, contents_json(lists[k[0]])) for k, v in out.items()}
        return out

    # --- ranges: the log of one property, scanned instead of collected

    def _add_range(self, table_id: int, k1: int, kind: str, ids) -> None:
        """Resolve the keys of property `k1` in `table_id` that have a log row matching `kind`:
        'k2' / 'k3' / 'value' in `ids`. Like `_add_from_log`, but read by one scan of
        the range: faster when many rows come back."""
        self._ranges.setdefault(table_id, {}).setdefault(k1, []).append(
            (kind, frozenset(ids)))

    def _range_items(self, info: TableInfo, k1: int, filters):
        """`(key, state, stored)` of the keys of one range that match `filters` or are pending, in
        key order: the log and the result table read side by side."""
        cur, table_id = self.cur, info.id
        keys = set(cur.execute(f"SELECT k2, k3 FROM {PENDING_TABLE} WHERE table_id = ? AND k1 = ?", (table_id, k1)))

        def pending(k2, k3) -> bool:
            return (k2, k3) in keys or (k2, 0) in keys
        match = _range_match(filters)
        row_col = info.keys[1]
        tag_col = info.keys[2] if len(info.keys) == 3 else None
        cols = ', '.join(value_columns(info))
        # cursors of their own: the rules run statements on `cur` while these are read
        stored = cur.connection.cursor().execute(
            f"SELECT {row_col}, {tag_col or 0}, {cols} FROM {info.table} WHERE property_id = ? "
            f"AND deleted = 0 ORDER BY {row_col}{', ' + tag_col if tag_col else ''}", (k1,))
        log = cur.connection.cursor().execute(
            "SELECT e.k2, e.k3, e.op, e.value, e.changes, c.active, e.commit_id FROM entity_log e "
            "CROSS JOIN commits c ON c.id = e.commit_id WHERE e.table_id = ? AND e.k1 = ? "
            "ORDER BY e.k2, e.k3, e.commit_id", (table_id, k1))
        s = next(stored, None)
        prev, state, hit = None, None, False
        set_row = set_at = None   # the last active set of a whole cell of tags: its rows come first (k3 = 0)
        for k2, k3, op, value, changes, active, commit_id in chain(log, ((None, None, None, None, None, 0, 0),)):
            if op == OP_SET:
                if active:
                    set_row, set_at = k2, commit_id
                continue
            key = (k2, k3)
            if key != prev:
                if prev is not None and (hit or pending(*prev)):
                    # stored rows with no log row: only when pending
                    while s is not None and (s[0], s[1]) < prev:
                        if pending(s[0], s[1]):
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
            if active and (k2 != set_row or commit_id >= set_at):
                state = fold_cell(info, state, op, value)
        while s is not None:
            if pending(s[0], s[1]):
                yield (k1, s[0], s[1]), None, s[2:]
            s = next(stored, None)

    def _write(self, info: TableInfo, upserts, dead, gone) -> None:
        """`dead`: the rows to mark dead. `gone`: the cells that die with their owner, whose dead row stands
        for them (`_cell_owner_dead`): they are removed."""
        n = len(info.keys)
        if info.id == CONTENT_VALUES:
            self._write_labels(upserts, dead + gone)
        where = ' AND '.join(f"{col} = ?" for col in info.keys)
        self.cur.executemany(f"UPDATE {info.table} SET deleted = 1, sequence = ? WHERE {where}",
                             ((self.seq, *key[:n]) for key in dead))
        self.cur.executemany(f"DELETE FROM {info.table} WHERE {where}", (key[:n] for key in gone))
        if info.id == INSTANCES:
            # the list is part of the instance: rewritten whole, removed with it
            if dead:
                self._fill_ids([key[0] for key in dead])
                self._delete_owned('instance_contents', f"instance_id IN (SELECT id FROM {IDS_TABLE})", ())
            self.cur.executemany("DELETE FROM instance_contents WHERE instance_id = ?",
                                 [(key[0],) for key, _new in upserts])
            self.cur.executemany(
                "INSERT INTO instance_contents (instance_id, position, content_id) VALUES (?, ?, ?)",
                [(key[0], pos, content_id) for key, new in upserts
                 for pos, content_id in enumerate(json.loads(new[0]))])
            upserts = [(key, ()) for key, _new in upserts]
        if upserts:
            values = value_columns(info)
            # `born` is set when a property or a tag comes back, never on a new one: it has no cell to
            # send again. In DO UPDATE, `{table}.deleted` is the old value.
            extra = {'born': 0 if self.strict else self.seq} if info.id in (TAGS, PROPERTIES) else {}
            cols = (*info.keys, *values, *extra, 'sequence')
            sets = ', '.join([*(f"{c} = excluded.{c}" for c in (*values, 'sequence')),
                              *(f"{c} = CASE WHEN {info.table}.deleted = 1 THEN excluded.{c} "
                                f"ELSE {info.table}.{c} END" for c in extra),
                              'deleted = 0'])
            # not `INSERT OR REPLACE`: it would silently delete another row holding the same unique key
            self.cur.executemany(
                f"INSERT INTO {info.table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))}) "
                f"ON CONFLICT ({', '.join(info.keys)}) DO UPDATE SET {sets}",
                ((*key[:n], *new, *extra.values(), self.seq) for key, new in upserts))

    def _write_labels(self, upserts, deletes) -> None:
        """Copy the labels of the `zones` cells written to `zone_labels`."""
        pids = {r[0] for r in self.cur.execute("SELECT id FROM properties WHERE dtype = ?  -- any row", (codec.ZONES,))}
        if not pids:
            return
        self.cur.executemany("DELETE FROM zone_labels WHERE property_id = ? AND content_id = ?",
                             [k[:2] for k in chain(deletes, (key for key, _new in upserts)) if k[0] in pids])
        self.cur.executemany(
            "INSERT INTO zone_labels (property_id, content_id, position, tag_id, weight) VALUES (?, ?, ?, ?, ?)",
            [(*key[:2], position, tag_id, weight) for key, new in upserts if key[0] in pids
             for position, zone in enumerate(codec.decode_value(codec.ZONES, new[0])) for tag_id, weight in zone[5]])

    def _tell_empty(self, info: TableInfo, keys) -> None:
        """Cells without a value whose owner came back: a dead row each. A reader that missed the
        owner's delete still holds the old cell, and sees the owner alive: the dead row tells it
        the cell is empty."""
        value = value_columns(info)[0]
        cols = (*info.keys, value, 'sequence', 'deleted')
        filler = 0 if info.log is LogKind.VALUE else None   # `value` is NOT NULL; never read
        self.cur.executemany(
            f"INSERT INTO {info.table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))}) "
            f"ON CONFLICT ({', '.join(info.keys)}) DO UPDATE SET sequence = excluded.sequence "
            f"WHERE {info.table}.deleted = 1",
            [(*key[:len(info.keys)], filler, self.seq, 1) for key in keys])

    def _delete_owned(self, table: str, where: str, params) -> None:
        """Delete rows owned by a dead owner, whose dead row stands for them."""
        self.cur.execute(f"DELETE FROM {table} WHERE {where}", params)

    # --- hidden links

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
        """Replace the hidden links of the rows `ids` by `links`: `(owner_table, owner_id, id)`."""
        cur = self.cur
        if not links and cur.execute("SELECT 1 FROM hidden_links WHERE table_id = ? LIMIT 1",
                                     (table_id,)).fetchone() is None:
            return
        self._fill_ids(ids)
        cur.execute(f"DELETE FROM hidden_links WHERE table_id = ? AND id IN (SELECT id FROM {IDS_TABLE})",
                    (table_id,))
        cur.executemany("INSERT OR IGNORE INTO hidden_links (owner_table, owner_id, table_id, id) "
                        "VALUES (?, ?, ?, ?)", [(ot, oi, table_id, i) for ot, oi, i in links])

    # --- cascades: an owner died, came back, or changed

    def _sources_changed(self, died, born, changed) -> None:
        if died:
            self._fill_ids([key[0] for key, _old in died])
            self.cur.execute(f"INSERT OR IGNORE INTO {PENDING_TABLE} SELECT {FOLDERS}, f.id, 0, 0 "
                             f"FROM {IDS_TABLE} t CROSS JOIN folders f ON f.source_id = t.id AND f.deleted = 0")
        self._add_hidden(FILE_SOURCES, [key[0] for key, _new in born])

    def _folders_changed(self, died, born, changed) -> None:
        """The files of these folders are resolved again (`_resolve_folders` does the subfolders)."""
        if died:
            self._fill_ids([key[0] for key, _old in died])
            self.cur.execute(f"INSERT OR IGNORE INTO {PENDING_TABLE} SELECT {FILES}, p.id, 0, 0 "
                             f"FROM {IDS_TABLE} t CROSS JOIN files p ON p.folder_id = t.id AND p.deleted = 0")
        self._add_hidden(FOLDERS, [key[0] for key, _new in born], (FILES,))

    def _rows_gone(self, mode: str, row_ids) -> None:
        """Instances or contents died: delete their cells. A cell already dead keeps its row, which
        tells a late reader it is empty if the owner comes back."""
        if not row_ids:
            return
        self._fill_ids(row_ids)
        for pid, table_id in self._cell_tables(mode):
            info = TABLES[table_id]
            self._delete_owned(info.table, f"property_id = ? AND deleted = 0 AND {info.keys[1]} IN "
                                           f"(SELECT id FROM {IDS_TABLE})", (pid,))
            if table_id == CONTENT_VALUES:
                self.cur.execute("DELETE FROM zone_labels WHERE property_id = ? AND content_id IN "
                                 f"(SELECT id FROM {IDS_TABLE})", (pid,))

    def _cell_tables(self, mode: str) -> list[tuple[int, int]]:
        """`(property id, table id)`: where the cells of each property of this mode are, a dead one too."""
        return [(pid, value_table_id(mode, dtype)) for pid, dtype in self.cur.execute(
            "SELECT id, dtype FROM properties WHERE mode = ?  -- any row", (mode,))]

    def _rows_back(self, mode: str, row_ids) -> None:
        """Instances or contents came back: resolve their cells from the log. A new one has no older cell."""
        if self.strict or not row_ids:
            return
        owner = 'contents' if mode == MODE_CONTENT else 'instances'
        # most of the rows are back: scan each property's range
        ranged = len(row_ids) >= _RANGE_MIN and len(row_ids) * _RANGE_SHARE >= \
            self.cur.execute(f"SELECT count(*) FROM {owner} WHERE deleted = 0").fetchone()[0]
        if not ranged:
            self._fill_ids(row_ids)
        for pid, table_id in self._cell_tables(mode):
            if ranged:
                self._add_range(table_id, pid, 'k2', row_ids)
            else:
                self._add_from_log(f"table_id = ? AND k1 = ? AND k2 IN (SELECT id FROM {IDS_TABLE})",
                                   (table_id, pid))

    def _instances_changed(self, died, born, changed) -> None:
        self._rows_gone(MODE_INSTANCE, [key[0] for key, _old in died])
        self._rows_back(MODE_INSTANCE, [key[0] for key, _new in born])

    def _tags_changed(self, died, born, changed) -> None:
        # the cells of a dead tag stayed, hidden; only those a vacuum removed come from the log
        if born:
            self._fill_ids([key[0] for key, _new in born])
            vacuumed = {r[0] for r in self.cur.execute(
                f"SELECT tag_id FROM vacuumed_tags WHERE tag_id IN (SELECT id FROM {IDS_TABLE})")}
            if vacuumed:
                self.cur.executemany("DELETE FROM vacuumed_tags WHERE tag_id = ?", [(t,) for t in vacuumed])
                self._tags_back(_by_list((key[0], new[_TAG_LIST_INDEX]) for key, new in born
                                         if key[0] in vacuumed))
        # for `_settle_tag_tree`: these tags may close a cycle, or open one
        for key, new in born:
            self._tag_lists.setdefault(new[_TAG_LIST_INDEX], set()).add(key[0])
        for key, old, new in changed:
            if old[_TAG_PARENTS_INDEX] != new[_TAG_PARENTS_INDEX]:
                self._tag_lists.setdefault(new[_TAG_LIST_INDEX], set()).add(key[0])
        for key, old in died:
            self._tag_lists.setdefault(old[_TAG_LIST_INDEX], set())
            self._tags_died.add(key[0])

    def _tag_lists_changed(self, died, born, changed) -> None:
        """The tags and the properties of a list go and come back with it."""
        for (list_id, _, _), _old in died:
            self.cur.execute(f"INSERT OR IGNORE INTO {PENDING_TABLE} SELECT {PROPERTIES}, id, 0, 0 "
                             "FROM properties WHERE tag_list_id = ? AND deleted = 0", (list_id,))
            self.cur.execute(f"DELETE FROM hidden_links WHERE table_id = {TAGS} AND id IN "
                             "(SELECT id FROM tags WHERE list_id = ? AND deleted = 0)", (list_id,))
            # its tags stay as dead rows
            self.cur.execute("UPDATE tags SET deleted = 1, sequence = ? WHERE list_id = ? AND deleted = 0",
                             (self.seq, list_id))
        for (list_id, _, _), _new in () if self.strict else born:
            # no index gives the tags or properties of a list: filter their log rows
            for table_id, field in ((TAGS, 'list_id'), (PROPERTIES, 'tag_list_id')):
                self.cur.execute(
                    f"INSERT OR IGNORE INTO {PENDING_TABLE} "
                    "SELECT DISTINCT table_id, k1, k2, k3 FROM entity_log "
                    f"WHERE table_id = ? AND json_extract(changes, '$.{field}') = ?", (table_id, list_id))

    def _tag_properties(self, list_id) -> list[tuple[int, str]]:
        """`(id, mode)` of the `tag` properties of a tag list, the dead ones too."""
        return self.cur.execute(
            "SELECT id, mode FROM properties WHERE dtype = ? AND tag_list_id = ?  -- any row",
            (codec.TAG, list_id)).fetchall()

    def _tags_back(self, by_list: dict) -> None:
        """Vacuumed tags came back (`{list_id: [tag ids]}`): resolve their cells from the log.
        One statement per property, not per tag: `value` has no index, each one scans a range."""
        for list_id, tag_ids in by_list.items():
            if not tag_ids:
                continue
            if len(tag_ids) >= _RANGE_MIN and len(tag_ids) * _RANGE_SHARE >= \
                    self.cur.execute("SELECT count(*) FROM tags WHERE list_id = ? AND deleted = 0", (list_id,)).fetchone()[0]:
                self._tags_back_ranges(list_id, tag_ids)
                continue
            self._fill_ids(tag_ids)
            # `k3 > 0` is needed: SQLite uses the partial index `entity_log_tag` only when the
            # query repeats its condition
            self._add_from_log(f"k3 IN (SELECT id FROM {IDS_TABLE}) AND k3 > 0", ())
            for pid, mode in self._tag_properties(list_id):
                self._add_from_log(f"table_id = ? AND k1 = ? AND value IN (SELECT id FROM {IDS_TABLE})",
                                   (value_table_id(mode, codec.TAG), pid))

    def _tags_back_ranges(self, list_id, tag_ids) -> None:
        """`_tags_back` for most of a list's tags: scan the ranges of the list's properties. A tag
        is only used by properties of its own list (`_check_tags`)."""
        for pid, dtype, mode in self.cur.execute(
                "SELECT id, dtype, mode FROM properties WHERE tag_list_id = ?  -- any row", (list_id,)).fetchall():
            table_id = value_table_id(mode, dtype)
            if table_id in TAG_TABLE_IDS:
                self._add_range(table_id, pid, 'k3', tag_ids)
            elif dtype == codec.TAG:
                self._add_range(table_id, pid, 'value', tag_ids)

    # --- tag tree

    def _settle_tag_tree(self) -> None:
        """Cut the parent links that close a cycle (`refused_links`): `tags.parents` is the logged
        list less the cut links, each kept as a `hidden_links` row (owner: the parent). The writer
        refuses a write that closes a cycle, so they come from flips. Only the cycles near the tags touched by the pass
        or holding a cut link are worked out, never a whole list."""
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
        # a new cycle goes through a touched tag; a cycle already cut holds a tag with a cut link
        groups = tree.cycle_groups(sorted(touched | set(tree.cuts)))
        if not groups and not tree.cuts:
            return
        refused: set = set()
        for group in groups:
            refused |= refused_links({t: [p for p in tree.links(t) if p in group] for t in group})
        old = {(c, p) for c, ps in tree.cuts.items() for p in ps}
        # the touched tags holding a cut too: the pass just stored their logged parents
        changed = {c for c, _p in refused ^ old} | (touched & {c for c, _p in refused})
        if not changed:
            return
        info = TABLES[TAGS]
        for tid in sorted(changed):
            if tree.stored(tid) is None:
                continue
            # a touched tag's stored parents are the logged ones; another's lack its cut links
            if tid in tree.cuts and tid not in touched:
                logged = self._logged(info, tid)['parents']
            else:
                logged = tree.stored(tid)
            kept = [p for p in logged if (tid, p) not in refused]
            cur.execute("UPDATE tags SET parents = ?, sequence = ? WHERE id = ?",
                        (_to_column(TAGS, 'parents', kept), self.seq, tid))
        self._fill_ids(changed)
        cur.execute(f"DELETE FROM hidden_links WHERE table_id = {TAGS} AND id IN (SELECT id FROM {IDS_TABLE})")
        cur.executemany("INSERT INTO hidden_links (owner_table, owner_id, table_id, id) VALUES (?, ?, ?, ?)",
                        [(TAGS, p, TAGS, c) for c, p in sorted(refused) if c in changed])

    def _logged(self, info: TableInfo, row_id):
        """The state of the entity `row_id` from its active log rows."""
        return fold(info, self.cur.execute(
            "SELECT e.op, e.value, e.changes FROM entity_log e CROSS JOIN commits c ON c.id = e.commit_id "
            "WHERE e.table_id = ? AND e.k1 = ? AND e.k2 = 0 AND e.k3 = 0 AND c.active = 1 "
            "ORDER BY e.commit_id", (info.id, row_id)))


class _TagTree:
    """The tag graph, read one tag at a time. `cuts` holds the cut links, child -> parents. `fresh`:
    the tags touched by the pass, whose stored parents are the logged ones, cuts included."""

    def __init__(self, cur, fresh: set):
        self.cur = cur
        self.fresh = fresh
        self._rows: dict = {}
        self.cuts: dict = {}
        for child, parent in cur.execute(f"SELECT id, owner_id FROM hidden_links WHERE table_id = {TAGS}"):
            self.cuts.setdefault(child, set()).add(parent)

    def stored(self, tid):
        """The tag's stored parents, None when it is not alive."""
        if tid not in self._rows:
            row = self.cur.execute("SELECT parents FROM tags WHERE id = ? AND deleted = 0", (tid,)).fetchone()
            self._rows[tid] = None if row is None else _from_column(TAGS, 'parents', row[0])
        return self._rows[tid]

    def links(self, tid) -> set:
        """The tag's logged parents that are alive."""
        parents = set(self.stored(tid) or ())
        if tid not in self.fresh:
            parents |= self.cuts.get(tid, set())
        return {p for p in parents if p != tid and self.stored(p) is not None}

    def cycle_groups(self, seeds) -> list[set]:
        """The groups of two tags or more on a common cycle, among the tags reachable by going up
        from `seeds` (strongly connected components, Tarjan, iterative)."""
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
    """The `(child, parent)` links to cut so that no cycle is left. `parents`: tag -> its parents.
    Links are taken by lowest child id, then parent id; one is cut when the links kept so far
    already lead from its parent up to its child."""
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
    """Whether the kept links lead from `start` up to `target`. Searched from both ends, growing
    the smaller side, so a long chain costs what its short side does."""
    if start == target:
        return True
    above, below = {start}, {target}
    rising, falling = [start], [target]
    while rising and falling:
        grow_up = len(above) <= len(below)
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


_CASCADES = {
    FILE_SOURCES: Resolver._sources_changed,
    FOLDERS: Resolver._folders_changed,
    TAGS: Resolver._tags_changed,
    TAG_LISTS: Resolver._tag_lists_changed,
    INSTANCES: Resolver._instances_changed,
}


def _not_in(column: str, values) -> str:
    """` AND column NOT IN (...)`, or '' when there are no values."""
    if not values:
        return ''
    return f" AND {column} NOT IN ({', '.join(str(int(v)) for v in values)})"


def _range_match(filters):
    """`match(k2, k3, value)`: whether a log row matches one of `filters`."""
    tests = []
    for kind, ids in filters:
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
    """`{list_id: [tag ids]}` from (tag id, list id) pairs."""
    out: dict = {}
    for tag_id, list_id in pairs:
        out.setdefault(list_id, []).append(tag_id)
    return out
