"""Writer of data.db: commits, `entity_log`, switching commits off and on, id reservation.

A commit is a list of writes with no order between tables. The value writes apply in the order given. Each write logs what the caller asked,
not a diff with the stored state, so it still holds when an older commit is switched off.
"""
import json
import sqlite3
from dataclasses import dataclass, field
from operator import itemgetter
from itertools import groupby
from typing import Any, Iterable

from panoptic_db.data import codec
from panoptic_db.data.errors import ConflictError, ContentHashTaken, WriteError
from panoptic_db.data.resolver import Resolver, fold_object, from_stored, read_stored
from panoptic_db.data.schema import now_ms, plain_transaction, write_transaction
from panoptic_db.data.table_ids import (
    KIND_IMAGE, KINDS, FILES, FILE_SOURCES, FOLDERS, CONTENTS, INSTANCES, MODE_CONTENT, MODES, OP_CREATE, OP_DELETE,
    OP_RESTORE, OP_SET, OP_UPDATE, PROPERTIES, PROPERTY_GROUPS, RESERVED_MAX_ID, SOURCE_TYPES,
    TABLES, TAGS, TAG_LISTS, is_reserved, value_table_id,
)

__all__ = ['Create', 'Update', 'Delete', 'Restore', 'Value', 'TagRow', 'Commit', 'Writer', 'WriteError',
           'ConflictError', 'ContentHashTaken', 'take_ids']

SCHEMA_TABLE_IDS = (TAG_LISTS, PROPERTY_GROUPS, PROPERTIES, TAGS)
STRUCTURE_TABLE_IDS = (FILE_SOURCES, FOLDERS, FILES, INSTANCES)
# Every table written by `Create` / `Update`, owners first: the order a commit processes them.
ROW_TABLE_IDS = (*SCHEMA_TABLE_IDS, *STRUCTURE_TABLE_IDS)

RESERVABLE_TABLES = frozenset({
    'contents', 'files', 'instances', 'file_sources', 'folders',
    'property_groups', 'properties', 'tag_lists', 'tags',
})

ALL_DTYPES = codec.VALUE_DTYPES | codec.ROW_DTYPES

# Field types: 'id' (1 or more), 'ids' (a list of ids), 'json' (any JSON value), 'object' (a JSON object),
# 'contents' (an instance's list). Every field may be None unless required.
_FIELD_TYPES = {
    CONTENTS: {'kind': int, 'hash': 'hash', 'parent_id': 'id', 'info': 'object', 'x0': int, 'y0': int,
               'x1': int, 'y1': int, 'polygon': 'json'},
    TAG_LISTS: {'name': str},
    PROPERTY_GROUPS: {'name': str},
    PROPERTIES: {'dtype': str, 'mode': str, 'name': str, 'writer': str, 'tag_list_id': 'id',
                 'property_group_id': 'id'},
    TAGS: {'list_id': 'id', 'parents': 'ids', 'value': str, 'color': int},
    FILE_SOURCES: {'dtype': str, 'name': str, 'root_url': str},
    FOLDERS: {'source_id': 'id', 'parent': 'id', 'name': str},
    FILES: {'folder_id': 'id', 'content_id': 'id', 'name': str, 'created_at': int},
    INSTANCES: {'contents': 'contents'},
}

# A subcontent's zone and `info`: given in its `Create(CONTENTS)`, stored in `content_zones`, not logged.
ZONE_FIELDS = ('parent_id', 'info', 'x0', 'y0', 'x1', 'y1', 'polygon')
_RECT_COORDS = ('x0', 'y0', 'x1', 'y1')

# Fields a new row must have.
_REQUIRED = {
    PROPERTIES: ('dtype', 'mode'),
    TAGS: ('list_id',),
    FILE_SOURCES: ('dtype', 'root_url'),
    FOLDERS: ('source_id', 'name'),
    FILES: ('folder_id', 'content_id', 'name'),
}

# Fields that take one of these values.
_KNOWN_VALUES = {
    PROPERTIES: {'dtype': ALL_DTYPES, 'mode': MODES},
    FILE_SOURCES: {'dtype': SOURCE_TYPES},
    CONTENTS: {'kind': KINDS},
}

# Fields set at creation. An update may re-send one unchanged (it is not logged); a change is refused.
_IMMUTABLE = {
    PROPERTIES: ('mode', 'dtype', 'tag_list_id'),
    TAGS: ('list_id',),
    FILE_SOURCES: ('dtype',),
}

# Created or deleted, never changed: a renamed file or folder is a new one.
_NEVER_CHANGED = frozenset({FOLDERS, FILES})

# Text fields that are never empty.
_NOT_EMPTY = {FILE_SOURCES: ('root_url',), PROPERTIES: ('writer',)}

# References whose target may die without its holder: readers hide them. The target must be alive when the
# reference is written. `tags.parents` and `instances.contents` follow the same rule (`_check_references`).
_SOFT_REFERENCES = {(PROPERTIES, 'property_group_id')}

# Reference fields: a written row must name an alive row of this table.
_REFERENCES = {
    (PROPERTIES, 'tag_list_id'): TAG_LISTS,
    (PROPERTIES, 'property_group_id'): PROPERTY_GROUPS,
    (TAGS, 'list_id'): TAG_LISTS,
    (FOLDERS, 'source_id'): FILE_SOURCES,
    (FOLDERS, 'parent'): FOLDERS,
    (FILES, 'folder_id'): FOLDERS,
    (FILES, 'content_id'): CONTENTS,
    (CONTENTS, 'parent_id'): CONTENTS,
    # `instances.contents` is checked in `_check_references`
}

# The owners of an object: it is hidden while one of them is. A subcontent's is its parent, in its zone.
_OWNERS = {t: [(name, target) for (holder, name), target in _REFERENCES.items()
               if holder == t and (t, name) not in _SOFT_REFERENCES] for t in (PROPERTIES, TAGS, FOLDERS, FILES)}


def registered(cur, hashes) -> dict[bytes, int]:
    """`{hash: id}` of the hashes a content row holds, alive or dead."""
    return {h: i for h, (i, _d) in hash_states(cur, hashes).items()}


def hash_states(cur, hashes) -> dict[bytes, tuple[int, int]]:
    """`{hash: (id, deleted)}` of the hashes a content row holds, alive or dead."""
    out = {}
    hashes = list(hashes)
    for start in range(0, len(hashes), 500):
        chunk = hashes[start:start + 500]
        out.update((bytes(h), (i, d)) for h, i, d in cur.execute(
            f"SELECT hash, id, deleted FROM contents WHERE hash IN ({', '.join('?' * len(chunk))})  -- any row",
            chunk))
    return out


def _check_hash(h) -> bytes:
    if not isinstance(h, (bytes, bytearray)) or len(h) < 2:
        raise WriteError(f"content hash: expected bytes (algorithm byte + digest), got {h!r}")
    return bytes(h)


@dataclass(frozen=True)
class Create:
    """Create the row `id`: refused if a row, alive or dead, or a log row has this id."""
    table_id: int
    id: int
    fields: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Update:
    """Set `fields` on the row `id`: refused if it is not alive."""
    table_id: int
    id: int
    fields: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Delete:
    table_id: int
    id: int


@dataclass(frozen=True)
class Restore:
    """Bring back the object `id`, whatever older commits deleted it. Refused if its creation is switched
    off, or if what it belongs to is not alive."""
    table_id: int
    id: int


@dataclass(frozen=True)
class Value:
    """Set a cell; None clears it. A multi-tag value is the whole set of the cell."""
    property_id: int
    row_id: int
    value: Any


@dataclass(frozen=True)
class TagRow:
    """Add or remove one tag of a multi-tag cell. Logged whatever the cell holds. An add to
    `weighted_multi_tags` needs a `weight`; nothing else takes one."""
    property_id: int
    row_id: int
    tag_id: int
    add: bool = True
    weight: float | None = None


@dataclass
class Commit:
    id: int
    group_id: int | None
    source: str
    timestamp: int          # unix ms, UTC
    active: int
    author: str | None

    @classmethod
    def from_row(cls, row) -> 'Commit':
        return cls(*row)


_COMMIT_COLUMNS = "id, group_id, source, timestamp, active, author"


class _NothingToWrite(Exception):
    """Rolls back a write transaction that changes nothing, with its sequence."""


class Writer:
    """Writes data.db on one connection opened by `schema.open_data_db`."""

    def __init__(self, conn):
        self.conn = conn

    def _write(self, fn):
        """Run `fn(cur, seq)` in one write transaction. A result of None or [] rolls back."""
        try:
            with write_transaction(self.conn) as (cur, seq):
                result = fn(cur, seq)
                if result is None or result == []:
                    raise _NothingToWrite
            return result
        except _NothingToWrite:
            return None
        except sqlite3.IntegrityError as e:
            raise ConflictError(f"the result would break a unique key: {e}") from None

    # --- commits

    def commit(self, source: str, author: str | None, changes: Iterable,
               group_id: int | None = None) -> Commit | None:
        """Write `changes` as one commit. Returns it, or None when there is nothing to log.

        `group_id` is a commit to share a group with; it must be active and
        not compacted. Raises `WriteError` or `codec.ValueTypeError`; nothing is written then.
        """
        if not isinstance(source, str) or not codec.is_utf8(source):
            raise WriteError(f"source: expected text, got {source!r}")
        if author is not None and not (isinstance(author, str) and codec.is_utf8(author)):
            raise WriteError(f"author: expected text or None, got {author!r}")
        if group_id is not None:
            _check_id(group_id, "group_id")
        changes = list(changes)
        return self._write(lambda cur, seq: self._commit(cur, seq, source, author, changes, group_id))

    def _commit(self, cur, seq, source, author, changes, group_id):
        batch = _CommitBuilder(cur, seq, source)
        batch.build(changes)
        if not batch.log:
            return None
        return self._finish_commit(cur, seq, batch, source, author, group_id)

    def _finish_commit(self, cur, seq, batch: '_CommitBuilder', source, author, group_id) -> Commit:
        _check_places(cur, batch)
        timestamp = now_ms()
        commit_id = cur.execute(
            "INSERT INTO commits (group_id, source, timestamp, active, author) "
            "VALUES (NULL, ?, ?, 1, ?) RETURNING id", (source, timestamp, author)
        ).fetchall()[0][0]
        batch.log.sort(key=itemgetter(0, 1, 2, 3))   # in key order: much faster than scattered
        cur.executemany(
            "INSERT INTO entity_log (table_id, k1, k2, k3, commit_id, op, value, changes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ((t, k1, k2, k3, commit_id, op, v, c) for t, k1, k2, k3, op, v, c in batch.log))
        if group_id is not None:
            group_id = self._join_group(cur, commit_id, group_id)
        cut_before = _cut_links(cur) if batch.tag_links else set()
        resolver = Resolver(cur, seq, strict=not batch.restores)
        resolver.add_commits([commit_id])
        resolver.run()
        if batch.tag_links:
            _check_no_loop_closed(cur, set(batch.tag_links), cut_before)
        return Commit(commit_id, group_id, source, timestamp, 1, author)

    @staticmethod
    def _join_group(cur, commit_id: int, member_id: int) -> int:
        row = cur.execute("SELECT id, group_id, active FROM commits WHERE id = ?",
                          (member_id,)).fetchone()
        if row is None or row[0] == 0:
            raise WriteError(f"group_id {member_id}: no such commit")
        if not row[2]:
            raise WriteError(f"group_id {member_id}: the commit is switched off")
        if row[0] <= _horizon(cur):   # compacted: the group could not flip as one
            raise WriteError(f"group_id {member_id}: the commit is compacted")
        group_id = row[1] if row[1] is not None else row[0]
        cur.execute("UPDATE commits SET group_id = ? WHERE id = ? AND group_id IS NULL",
                    (group_id, row[0]))
        cur.execute("UPDATE commits SET group_id = ? WHERE id = ?", (group_id, commit_id))
        return group_id

    def set_commit_active(self, commit_id: int, active: bool) -> list[Commit]:
        """Switch any commit on or off, with its group. Commit 0 and compacted commits never flip."""
        if not _is_int(commit_id) or abs(commit_id) > MAX_ID:
            raise WriteError(f"expected a commit id, got {commit_id!r}")
        if type(active) is not bool:
            raise WriteError(f"active: expected true or false, got {active!r}")
        return self._write(lambda cur, seq: self._flip(cur, seq, commit_id, active)) or []

    def _flip(self, cur, seq, commit_id: int, active: bool) -> list[Commit]:
        row = cur.execute("SELECT group_id FROM commits WHERE id = ?", (commit_id,)).fetchone()
        if row is None:
            return []
        group = row[0]
        if group is None:
            members = cur.execute(f"SELECT {_COMMIT_COLUMNS} FROM commits WHERE id = ?",
                                  (commit_id,)).fetchall()
        else:
            members = cur.execute(f"SELECT {_COMMIT_COLUMNS} FROM commits WHERE group_id = ? "
                                  "ORDER BY id", (group,)).fetchall()
        members = [Commit.from_row(r) for r in members]
        # one commit that cannot flip keeps its whole group from flipping
        horizon = _horizon(cur)
        if any(c.id <= horizon for c in members):
            return []
        to_flip = [c for c in members if bool(c.active) != active]
        if not to_flip:
            return []
        ids = [c.id for c in to_flip]
        # not `id IN (...)`: a group may hold more commits than SQLite takes bound variables
        where, key = ("id = ?", commit_id) if group is None else ("group_id = ?", group)
        if active:
            cur.execute(f"UPDATE commits SET active = 1 WHERE {where} AND active = 0", (key,))
        else:
            cur.execute(f"UPDATE commits SET active = 0 WHERE {where} AND active = 1", (key,))
        for c in to_flip:
            c.active = 1 if active else 0
        # not strict: a flip hides what hangs on something absent, a new commit is refused
        resolver = Resolver(cur, seq, strict=False)
        resolver.add_commits(ids)
        resolver.run()
        return to_flip

    # --- ids

    def reserve_ids(self, table: str, n: int) -> range:
        """Reserve `n` ids of `table`, never handed out again. A content's id comes
        from `register_contents`, which knows the ids already taken by its hash."""
        with plain_transaction(self.conn) as cur:
            return take_ids(cur, table, n)

    def register_contents(self, hashes) -> dict[bytes, int]:
        """`{hash: id}`: the id of the row holding the hash (alive or dead), else a new reserved id.
        It writes no row: two callers may get two ids for one new hash, and the first
        `Create` wins (`ContentHashTaken` for the other)."""
        hashes = list(dict.fromkeys(_check_hash(h) for h in hashes))
        if not hashes:
            return {}
        with plain_transaction(self.conn) as cur:
            return take_content_ids(cur, hashes)


def _cut_links(cur) -> set[tuple[int, int]]:
    """The (tag, parent) links hidden because they close a loop."""
    return set(cur.execute("SELECT id, owner_id FROM hidden_links WHERE table_id = ? AND owner_table = ?",
                           (TAGS, TAGS)).fetchall())


def _check_no_loop_closed(cur, added: set, cut_before: set) -> None:
    """Refuse the commit if a link it adds closes a loop. `_check_tag_loops` sees only the shown links: a
    hidden one can come back in this commit, and the resolver then cuts the added link or another one."""
    cut = _cut_links(cur)
    for tag, parent in sorted(cut & added):
        raise WriteError(f"tag {tag}: it would be inside itself, by its parent {parent}")
    for tag, parent in sorted(cut - cut_before):
        # the loop goes from `parent` up to `tag`: without the added links, is it still there?
        seen, todo = {parent}, [parent]
        while todo and tag not in seen:
            node = todo.pop()
            row = cur.execute("SELECT parents FROM tags WHERE id = ? AND deleted = 0", (node,)).fetchone()
            for up in json.loads(row[0]) if row is not None and row[0] else ():
                if up not in seen and (node, up) not in added:
                    seen.add(up)
                    todo.append(up)
        if tag not in seen:
            raise WriteError(f"tag {tag}: it would be inside itself, by its parent {parent}")


def _horizon(cur) -> int:
    """The last commit compacted: no commit up to it can flip."""
    return cur.execute("SELECT horizon FROM baseline").fetchone()[0]


def take_ids(cur, table: str, n: int) -> range:
    """Take the next `n` ids of `table`, inside the caller's transaction.

    It moves the counter AUTOINCREMENT uses, so SQLite never gives these ids to another row."""
    if table not in RESERVABLE_TABLES:
        raise WriteError(f"no ids to reserve for table {table!r}")
    if not _is_int(n) or n < 0:
        raise WriteError(f"reserve_ids: expected a count of 0 or more, got {n!r}")
    last = _sequence_of(cur, table)
    if last + n > MAX_ID:
        raise WriteError(f"reserve_ids: {n} ids of {table} would pass the largest id {MAX_ID}")
    cur.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = ?", (last + n, table))
    return range(last + 1, last + n + 1)


def take_content_ids(cur, hashes) -> dict[bytes, int]:
    """`Writer.register_contents` inside the caller's transaction."""
    hashes = list(dict.fromkeys(_check_hash(h) for h in hashes))
    out = registered(cur, hashes)
    new = [h for h in hashes if h not in out]
    out.update(zip(new, take_ids(cur, 'contents', len(new))))
    return {h: out[h] for h in hashes}


# The place of a folder or a file: no two rows have the same, alive or dead. A root folder (no parent)
# is placed by its source.
_PLACES = {FOLDERS: ('parent', 'name'), FILES: ('folder_id', 'name')}


def _place(table_id: int, state: dict) -> tuple:
    if table_id == FOLDERS and state['parent'] is None:
        return ('root', state['source_id'])
    return tuple(state[f] for f in _PLACES[table_id])


def _check_places(cur, batch: '_CommitBuilder') -> None:
    """Refuse a new folder or file whose place is taken, by a dead row too."""
    wanted: dict[int, dict[tuple, int]] = {}
    for table_id, row_id in batch.created:
        if table_id in _PLACES:
            place = _place(table_id, batch.after[(table_id, row_id)])
            other = wanted.setdefault(table_id, {}).setdefault(place, row_id)
            if other != row_id:
                raise ConflictError(f"{TABLES[table_id].table} {other} and {row_id}: both at {_show_place(place)}")
    for table_id, places in wanted.items():
        table = TABLES[table_id].table
        for place, (row_id, deleted) in _place_holders(cur, table_id, places).items():
            state = "deleted: it keeps its place until it is erased" if deleted else "alive"
            raise ConflictError(f"{table} {places[place]}: the place {_show_place(place)} belongs to "
                                f"{table} {row_id}, {state}")


def _place_holders(cur, table_id: int, keys) -> dict[tuple, tuple[int, int]]:
    """`{key: (row id, deleted)}` of the keys of `keys` that a row holds, alive or dead."""
    table = TABLES[table_id].table
    out = {}
    if table_id == FOLDERS:
        roots = [k[1] for k in keys if k[0] == 'root']
        places = [list(k) for k in keys if k[0] != 'root']
        if roots:
            for source_id, row_id, deleted in cur.execute(
                    "SELECT f.source_id, f.id, f.deleted FROM json_each(?) j CROSS JOIN folders f "
                    "ON f.source_id = j.value AND f.parent IS NULL  -- any row", (json.dumps(roots),)):
                out[('root', source_id)] = (row_id, deleted)
        if places:
            for parent, name, row_id, deleted in cur.execute(
                    "SELECT f.parent, f.name, f.id, f.deleted FROM json_each(?) j CROSS JOIN folders f "
                    "ON f.parent = json_extract(j.value, '$[0]') AND f.name = json_extract(j.value, '$[1]')  -- any row",
                    (json.dumps(places),)):
                out[(parent, name)] = (row_id, deleted)
        return out
    fields = _PLACES[table_id]
    on = ' AND '.join(f"t.{f} = json_extract(j.value, '$[{n}]')" for n, f in enumerate(fields))
    for row in cur.execute(
            f"SELECT {', '.join('t.' + f for f in fields)}, t.id, t.deleted FROM json_each(?) j "
            f"CROSS JOIN {table} t ON {on}  -- any row", (json.dumps([list(k) for k in keys]),)):
        out[tuple(row[:len(fields)])] = (row[-2], row[-1])
    return out


def _show_place(place: tuple) -> str:
    return f"(root of file source {place[1]})" if place[0] == 'root' else repr(place)


def _sequence_of(cur, table: str) -> int:
    """The id counter of a table, its row added when missing (SQLite adds it at the first insert).
    At least RESERVED_MAX_ID for `properties`."""
    floor = RESERVED_MAX_ID if table == 'properties' else 0
    base = table
    row = cur.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (base,)).fetchone()
    if row is not None:
        if row[0] < floor:
            cur.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = ?", (floor, base))
        return max(row[0], floor)
    last = max(cur.execute(f"SELECT COALESCE(MAX(id), 0) FROM {base}  -- any row").fetchone()[0], floor)
    cur.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (base, last))
    return last

# Largest id a row can have. Far below SQLite's 2**63 - 1, so that the counter never overflows.
MAX_ID = 2 ** 62


def _used_ids(cur, table_id: int, ids) -> set[int]:
    """Those of `ids` that have a row. An object keeps its row, hidden, until it is erased."""
    return {r[0] for r in cur.execute(
        f"SELECT id FROM {TABLES[table_id].table} WHERE id IN (SELECT value FROM json_each(?))  -- any row",
        (json.dumps(list(ids)),))}


def _by_table(keys) -> dict[int, list[int]]:
    """`{table id: [ids]}` of `(table id, id)` pairs."""
    out: dict = {}
    for table_id, row_id in keys:
        out.setdefault(table_id, []).append(row_id)
    return out


def _take_id(cur, table: str, row_id: int) -> None:
    """Move the table's id counter past an id a create takes."""
    if row_id > _sequence_of(cur, table):
        cur.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = ?", (row_id, table))


def _add_hash(hashes: dict[bytes, int], h: bytes, content_id: int) -> None:
    if h in hashes:
        raise WriteError(f"contents {hashes[h]} and {content_id}: one hash, two creates")
    hashes[h] = content_id


def _check_not_reserved(table_id: int, row_id) -> None:
    if is_reserved(table_id, row_id):
        raise WriteError(f"{TABLES[table_id].table} {row_id}: ids 1-{RESERVED_MAX_ID} are system "
                         "rows, created with the file; no commit can create, change or delete them")


# --- building a commit's log rows

_REMOVED = object()   # a tag taken out of a cell


class _CommitBuilder:
    """The log rows of one commit, built from its writes and the current tables: `log` holds
    `(table_id, k1, k2, k3, op, value, changes)`."""

    def __init__(self, cur, seq: int, source: str):
        self.cur = cur
        self.source = source   # of the commit
        self.seq = seq
        self.log: list[tuple] = []
        self.after: dict[tuple[int, int], dict | None] = {}   # rows this commit writes, None when deleted
        self._stored: dict[tuple[int, int], dict | None] = {}
        self._zones: dict[int, dict | None] = {}     # content id -> its zone, None for a root
        self.created: set[tuple[int, int]] = set()
        self.sent: dict[tuple[int, int], set] = {}   # the fields written on each row
        self.moved = False      # the commit deletes or restores: what hangs on a row changes with it
        self.restores = False
        self._memo: dict | None = None   # of `alive_after`, once `after` is final
        self.tag_links: list[tuple[int, int]] = []   # the (tag, parent) links this commit adds

    def build(self, changes: list) -> None:
        contents, rows, deletes, restores, values = [], [], [], [], []
        for w in changes:
            if isinstance(w, Create) and w.table_id == CONTENTS:
                contents.append(w)
            elif isinstance(w, (Create, Update)):
                rows.append(w)
            elif isinstance(w, Delete):
                deletes.append(w)
            elif isinstance(w, Restore):
                restores.append(w)
            elif isinstance(w, (Value, TagRow)):
                values.append(w)
            else:
                raise WriteError(f"unknown write {w!r}")
            if isinstance(w, (Create, Update)) and not isinstance(w.fields, dict):
                raise WriteError(f"{type(w).__name__} {w.id}: expected the fields as a dict, got {w.fields!r}")
        for w in rows:
            if w.table_id not in ROW_TABLE_IDS:
                raise WriteError(f"table {w.table_id} is not written by Update"
                                 if w.table_id == CONTENTS else
                                 f"table {w.table_id} is not written by Create / Update")
            if w.table_id in _NEVER_CHANGED and isinstance(w, Update):
                raise WriteError(f"{TABLES[w.table_id].table} {w.id}: created or deleted, never changed")
        written = {(w.table_id, w.id) for w in (*contents, *rows) if _is_int(w.id)}
        for w in (*deletes, *restores):
            what = type(w).__name__
            if w.table_id not in ROW_TABLE_IDS and w.table_id != CONTENTS:
                raise WriteError(f"table {w.table_id} is not written by {what}")
            _check_id(w.id, f"{TABLES[w.table_id].table} id")
            _check_not_reserved(w.table_id, w.id)
            if (w.table_id, w.id) in written:
                raise WriteError(f"{TABLES[w.table_id].table} {w.id}: written and {what.lower()}d in the same commit")
        deletes = dict.fromkeys((d.table_id, d.id) for d in deletes)   # in order, each once
        restores = dict.fromkeys((r.table_id, r.id) for r in restores)
        for t, i in restores:
            if (t, i) in deletes:
                raise WriteError(f"{TABLES[t].table} {i}: deleted and restored in the same commit")
        self.moved, self.restores = bool(deletes or restores), bool(restores)
        self._delete(deletes)   # first: nothing may use what is deleted here
        self._restore(restores)
        self._contents(contents)
        self._rows(rows)
        self._values(values)

    # --- contents

    def _contents(self, creates: list[Create]) -> None:
        """Log the new contents: a root content is given its hash, a subcontent its zone, which makes
        its hash. Each is created once; a hash another row holds raises `ContentHashTaken`."""
        if not creates:
            return
        merged: dict[int, dict] = {}
        for w in creates:
            _check_id(w.id, "content id")
            fields = dict(w.fields)
            _check_fields(CONTENTS, fields, _FIELD_TYPES[CONTENTS])
            if merged.get(w.id, fields) != fields:   # the same create twice is one image found twice
                raise WriteError(f"content {w.id}: created twice in the same commit, with different fields")
            merged[w.id] = fields
        used = _used_ids(self.cur, CONTENTS, merged)
        _take_id(self.cur, 'contents', max(merged))
        new_zones = {}
        hashes: dict[bytes, int] = {}
        for content_id, fields in merged.items():
            zone = {f: fields.pop(f) for f in ZONE_FIELDS if f in fields}
            if content_id in used:
                raise WriteError(f"content {content_id} exists or was deleted: a content is created "
                                 "once; name an alive one by its hash, which references it")
            h = fields.get('hash')
            if h is not None:
                h = _check_hash(h)
                if zone:
                    raise WriteError(f"content {content_id} is a root content (it has a hash): "
                                     "it takes no zone")
                _add_hash(hashes, h, content_id)
                self._zones[content_id] = None
                state = {'kind': fields.get('kind') or KIND_IMAGE, 'hash': h.hex()}
            else:
                new_zones[content_id] = self._new_zone(content_id, zone)
                state = {'kind': KIND_IMAGE, 'hash': None}   # both set from its parent below
            self.after[(CONTENTS, content_id)] = state
            self.created.add((CONTENTS, content_id))
        self._load(CONTENTS, [z['parent_id'] for z in new_zones.values()])
        by_id = {i: h for h, i in hashes.items()}   # the hashes of the parents
        for content_id, zone in new_zones.items():   # after the loop: a parent may be created here too
            parent_id = zone['parent_id']
            self._check_parent(content_id, parent_id, new_zones)
            parent = self.alive_after(CONTENTS, parent_id)
            self.after[(CONTENTS, content_id)]['kind'] = parent.get('kind') or KIND_IMAGE
            if parent_id not in by_id:
                by_id[parent_id] = parent['hash']
            h = codec.zone_hash(by_id[parent_id], [zone[c] for c in _RECT_COORDS], zone['polygon'])
            _add_hash(hashes, h, content_id)
            self.after[(CONTENTS, content_id)]['hash'] = h.hex()
        for h, holder in registered(self.cur, list(hashes)).items():
            raise ContentHashTaken(h, holder)
        for content_id in merged:
            self._log(CONTENTS, content_id, 0, 0, OP_CREATE, changes=self.after[(CONTENTS, content_id)])
        self.cur.executemany(
            "INSERT INTO content_zones (content_id, parent_id, info, x0, y0, x1, y1, polygon) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(i, z['parent_id'], None if z['info'] is None else codec.dump_json(z['info']), *(z[c] for c in _RECT_COORDS),
              None if z['polygon'] is None else codec.dump_json(z['polygon']))
             for i, z in new_zones.items()])
        for i, z in new_zones.items():
            self._zones[i] = z

    def _new_zone(self, content_id: int, zone: dict) -> dict:
        """The checked zone of a new subcontent."""
        if zone.get('parent_id') is None:
            raise WriteError(f"content {content_id}: a root content needs its hash (its id from "
                             "Writer.register_contents), a subcontent needs parent_id and its zone")
        for c in _RECT_COORDS:
            if zone.get(c) is None:
                raise WriteError(f"subcontent {content_id}: {c} is required")
        rect = codec.check_rect(*(zone[c] for c in _RECT_COORDS))
        polygon = codec.check_polygon(zone.get('polygon'), rect)
        return {'parent_id': zone['parent_id'], 'info': zone.get('info'),
                **dict(zip(_RECT_COORDS, rect)), 'polygon': polygon}

    def _check_parent(self, content_id: int, parent_id: int, new_zones: dict) -> None:
        """The parent is a root content, alive after the commit."""
        if self.alive_after(CONTENTS, parent_id) is None:
            raise WriteError(f"subcontent {content_id}: its parent {parent_id} is not alive")
        if parent_id in new_zones or self.zone(parent_id) is not None:
            raise WriteError(f"subcontent {content_id}: its parent {parent_id} is a subcontent, expected a root content")

    def zone(self, content_id: int) -> dict | None:
        """The zone of a subcontent, None for a root content."""
        if content_id not in self._zones:
            self._load(CONTENTS, [content_id])
        return self._zones[content_id]

    # --- rows

    def _load(self, table_id: int, ids) -> None:
        """Read rows at once, for `stored` and `zone`: one query for all, not one each."""
        ids = [i for i in ids if (table_id, i) not in self._stored and (table_id, i) not in self.created]
        if not ids:
            return
        info, ref = TABLES[table_id], json.dumps(ids)
        self._stored.update(dict.fromkeys((table_id, i) for i in ids))
        for key, row in read_stored(self.cur, info, "r.id IN (SELECT value FROM json_each(?))", (ref,)).items():
            self._stored[(table_id, key[0])] = from_stored(info, row)
        if table_id == CONTENTS:
            self._zones.update(dict.fromkeys(ids))
            for content_id, *zone, polygon in self.cur.execute(
                    "SELECT content_id, parent_id, info, x0, y0, x1, y1, polygon FROM content_zones "
                    "WHERE content_id IN (SELECT value FROM json_each(?))", (ref,)):
                self._zones[content_id] = {**dict(zip(ZONE_FIELDS, zone)),
                                           'polygon': None if polygon is None else json.loads(polygon)}

    def stored(self, table_id: int, row_id) -> dict | None:
        """The alive row before this commit, as a field dict, or None."""
        if (table_id, row_id) not in self._stored:
            self._load(table_id, [row_id])
        return self._stored.get((table_id, row_id))

    def alive_after(self, table_id: int, row_id) -> dict | None:
        """The row after this commit, or None when it is not alive."""
        key = (table_id, row_id)
        if key in self.after:
            return self.after[key]
        if not self.moved:
            return self.stored(table_id, row_id)
        if self._memo is not None and key in self._memo:
            return self._memo[key]
        state = self.stored(table_id, row_id)
        if state is None and self.restores:   # perhaps hidden by an owner that this commit restores
            fields, alive = self._logged(table_id, [row_id]).get(row_id, (None, False))
            state = fields if alive else None
        if state is not None and self._dead_owner(table_id, row_id, state) is not None:
            state = None
        if self._memo is not None:
            self._memo[key] = state
        return state

    def _dead_owner(self, table_id: int, row_id, state: dict) -> tuple | None:
        """The first `(field, table, id)` that owns the object and is not alive after this commit."""
        owners = [(name, target, state[name]) for name, target in _OWNERS.get(table_id, ())]
        if table_id == CONTENTS:
            owners = [('parent_id', CONTENTS, (self.zone(row_id) or {}).get('parent_id'))]
        for name, target, i in owners:
            if i is not None and self.alive_after(target, i) is None:
                return name, target, i
        return None

    def _logged(self, table_id: int, ids) -> dict[int, tuple]:
        """`{id: (fields, alive)}` of objects by their own log, whatever their owners (`fold_object`)."""
        info, out = TABLES[table_id], {}
        rows = self.cur.execute(
            "SELECT e.k1, e.op, e.value, e.changes FROM json_each(?) j CROSS JOIN entity_log e ON e.table_id = ? "
            "AND e.k1 = j.value AND e.k2 = 0 AND e.k3 = 0 CROSS JOIN commits c ON c.id = e.commit_id "
            "WHERE c.active = 1 ORDER BY e.k1, e.commit_id", (json.dumps(sorted(ids)), table_id))
        for i, group in groupby(rows, key=itemgetter(0)):
            fields, alive = fold_object(info, [r[1:] for r in group])
            if table_id == CONTENTS and fields is not None:
                fields['hash'] = bytes.fromhex(fields['hash'])
            out[i] = fields, alive
        return out

    # --- deletes and restores

    def _delete(self, keys) -> None:
        """Log each delete, even of an object already deleted: it stays so until both are undone. What
        belongs to it is hidden with it by the resolver, and not logged."""
        for table_id, ids in _by_table(keys).items():
            self._check_known(table_id, ids, "delete")
            for i in ids:
                self._log_row(table_id, i, OP_DELETE)
                self.after[(table_id, i)] = None

    def _restore(self, keys) -> None:
        """Log each restore, even of an object that is alive: an older delete switched on again does nothing."""
        for table_id, ids in _by_table(keys).items():
            self._check_known(table_id, ids, "restore")
            self._load(table_id, ids)
            logged = self._logged(table_id, ids)
            for i in ids:
                fields = logged.get(i, (None, False))[0]
                if fields is None:
                    raise WriteError(f"{TABLES[table_id].table} {i}: its creation is switched off, switch it on "
                                     "to bring it back")
                self._log_row(table_id, i, OP_RESTORE)
                self.after[(table_id, i)] = self.stored(table_id, i) or fields

    def _check_known(self, table_id: int, ids, what: str) -> None:
        """The objects exist, alive or deleted."""
        unknown = set(ids) - _used_ids(self.cur, table_id, ids)
        if unknown:
            raise WriteError(f"{TABLES[table_id].table} {min(unknown)} does not exist: nothing to {what}")

    def _rows(self, rows: list) -> None:
        """Log the row writes, and check what the commit leaves."""
        # one write per row: an update after the create of the same commit joins it
        merged: dict[tuple[int, int], Any] = {}
        creates: set[tuple[int, int]] = set()
        replaced = []   # (key, {field: value}) that a later write of this commit replaces
        for w in rows:
            row_id = w.id
            _check_id(row_id, f"table {w.table_id} id")
            key = (w.table_id, row_id)
            if isinstance(w, Create):
                if key in merged:
                    raise WriteError(f"{TABLES[w.table_id].table} {row_id}: created after another "
                                     "write of the same commit")
                creates.add(key)
                _check_required(w.table_id, row_id, {**dict.fromkeys(_REQUIRED.get(w.table_id, ())), **w.fields})
            fields = dict(w.fields)
            for t, f in ((INSTANCES, 'contents'), (TAGS, 'parents')):   # an empty list, never None
                if w.table_id == t and (f in fields or isinstance(w, Create)) and fields.get(f) is None:
                    fields[f] = []
            for f, v in fields.items():   # as they are read back from the log: lists, not tuples
                if (w.table_id, f) in ((INSTANCES, 'contents'), (TAGS, 'parents')) and isinstance(v, tuple):
                    fields[f] = list(v)
            _check_fields(w.table_id, fields, _FIELD_TYPES[w.table_id])
            before = merged.get(key, {})
            if key in creates and isinstance(w, Update):
                for f in _IMMUTABLE.get(w.table_id, ()):
                    if f in fields and not _same_field(before.get(f), fields[f]):
                        raise WriteError(f"{TABLES[w.table_id].table} {row_id}: {f} is set once, at creation")
            lost = {f: before[f] for f, v in fields.items() if f in before and not _same_field(before[f], v)}
            if lost:
                replaced.append((key, lost))
            merged[key] = {**before, **fields}

        for table_id, ids in _by_table(merged).items():
            self._load(table_id, ids)
        used = set()   # the ids to create that have a row
        for table_id, ids in _by_table(creates).items():
            used.update((table_id, i) for i in _used_ids(self.cur, table_id, ids))
            _take_id(self.cur, TABLES[table_id].table, max(ids))
        ordered = sorted(merged.items(), key=lambda kv: ROW_TABLE_IDS.index(kv[0][0]))
        for (table_id, row_id), fields in ordered:
            current = self.stored(table_id, row_id)
            table = TABLES[table_id].table
            if (table_id, row_id) in creates:
                if current is not None:
                    raise WriteError(f"{table} {row_id} already exists")
                _check_not_reserved(table_id, row_id)
                if (table_id, row_id) in used:
                    raise WriteError(f"{table} {row_id} was used before: deleted, or its creation switched off; "
                                     "a create takes a new id")
                self._create(table_id, row_id, fields)
            elif current is None:
                _check_not_reserved(table_id, row_id)
                raise WriteError(f"{table} {row_id} is not alive: nothing to update")
            else:
                self._update(table_id, row_id, current, fields)
        self._memo = {}
        self._load_references()
        for (table_id, row_id), state in self.after.items():
            if state is not None:
                self._check_references(table_id, row_id, state, self.sent.get((table_id, row_id), ()))
                self._check_row(table_id, row_id, state)
        self._check_tag_loops()
        for key, fields in replaced:
            self._check_replaced(*key, fields)

    def _check_replaced(self, table_id: int, row_id: int, fields: dict) -> None:
        """Values that a later write of the same commit replaces must be valid too."""
        _check_not_reserved(table_id, row_id)
        for f in _IMMUTABLE.get(table_id, ()):
            if f in fields:
                raise WriteError(f"{TABLES[table_id].table} {row_id}: {f} is set once, at creation")
        _check_required(table_id, row_id, fields)
        state = {**self.after[(table_id, row_id)], **fields}
        self._check_references(table_id, row_id, state, fields)
        if table_id == TAGS and 'parents' in fields:
            stored = (self.stored(TAGS, row_id) or {}).get('parents') or ()
            todo, seen = [p for p in state['parents'] or () if p not in stored], set()
            while todo:
                up = todo.pop()
                if up == row_id:
                    raise WriteError(f"tag {row_id}: it would be inside itself, by its parents")
                if up not in seen:
                    seen.add(up)
                    todo += (self.alive_after(TAGS, up) or {}).get('parents') or ()

    def _check_tag_loops(self) -> None:
        """Refuse a parent link that closes a loop of tags, so that its author is told. The tags had no
        loop before (the resolver cuts those a flip makes), so only an added link can close one."""
        for (t, tag), state in self.after.items():
            if t == TAGS and state is not None:
                before = () if (t, tag) in self.created else (self.stored(t, tag) or {}).get('parents') or ()
                self.tag_links += [(tag, p) for p in state['parents'] or () if p not in before]

        def parents(tag):
            return iter((self.alive_after(TAGS, tag) or {}).get('parents') or ())
        done: set[int] = set()
        for start in dict.fromkeys(tag for tag, _p in self.tag_links):
            if start in done:
                continue
            path, walk = {start: None}, [parents(start)]   # the tags from `start` up, in order
            while walk:
                up = next(walk[-1], None)
                if up is None:
                    walk.pop()
                    done.add(path.popitem()[0])
                elif up in path:
                    raise WriteError(f"tag {up}: it would be inside itself, by its parents")
                elif up not in done:
                    path[up] = None
                    walk.append(parents(up))

    def _create(self, table_id: int, row_id: int, fields: dict) -> None:
        self.created.add((table_id, row_id))
        if table_id == PROPERTIES:
            if fields['dtype'] == codec.ZONES and fields['mode'] != MODE_CONTENT:
                raise WriteError(f"property {row_id}: a zones property is of mode {MODE_CONTENT!r}")
            tagged = fields['dtype'] in (codec.TAG, codec.ZONES) or fields['dtype'] in codec.ROW_DTYPES
            if tagged and fields.get('tag_list_id') is None:
                raise WriteError(f"property {row_id}: a {fields['dtype']} property needs a tag list")
            if not tagged and fields.get('tag_list_id') is not None:
                raise WriteError(f"property {row_id}: a {fields['dtype']} property has no tag list")
        state = dict.fromkeys(TABLES[table_id].fields)
        state.update(fields)
        logged = {f: v for f, v in fields.items() if v is not None}
        self._log_row(table_id, row_id, OP_CREATE, changes=logged)
        self.after[(table_id, row_id)] = state
        self.sent[(table_id, row_id)] = set(fields)

    def _update(self, table_id: int, row_id: int, current: dict, fields: dict) -> None:
        # `diff` is what the rules check; every field given is logged, even unchanged
        diff = {f: v for f, v in fields.items() if not _same_field(current[f], v)}
        if is_reserved(table_id, row_id):
            if diff:
                _check_not_reserved(table_id, row_id)
            return
        table = TABLES[table_id].table
        immutable = _IMMUTABLE.get(table_id, ())
        for f in immutable:
            if f in diff:
                raise WriteError(f"{table} {row_id}: {f} is set once, at creation")
        _check_required(table_id, row_id, fields)
        logged = {f: v for f, v in fields.items() if f not in immutable}
        if not logged:
            return
        self._log_row(table_id, row_id, OP_UPDATE, changes=logged)
        self.after[(table_id, row_id)] = {**current, **logged}
        self.sent[(table_id, row_id)] = set(logged)

    def _load_references(self) -> None:
        """Read at once the stored rows that the written ones name."""
        named: dict[int, set] = {}
        for (table_id, _id), state in self.after.items():
            if state is None:
                continue
            for (t, name), target in _REFERENCES.items():
                if t == table_id and state.get(name) is not None:
                    named.setdefault(target, set()).add(state[name])
            if table_id == INSTANCES:
                named.setdefault(CONTENTS, set()).update(state['contents'] or ())
        for table_id, ids in named.items():
            self._load(table_id, ids)

    def _check_references(self, table_id: int, row_id: int, state: dict, sent) -> None:
        """What the row belongs to is alive, and so is all that its fields `sent` name."""
        what = f"{TABLES[table_id].table} {row_id}"
        dead = self._dead_owner(table_id, row_id, state)
        if dead is not None:
            name, target, i = dead
            raise WriteError(f"{what}: {name} {i} is not an alive {TABLES[target].table} row")
        for t, name in _SOFT_REFERENCES:
            target = _REFERENCES[(t, name)]
            if t == table_id and name in sent and state[name] is not None \
                    and self.alive_after(target, state[name]) is None:
                raise WriteError(f"{what}: {name} {state[name]} is not an alive {TABLES[target].table} row")
        if table_id == TAGS and 'parents' in sent:
            parents = state['parents']
            if row_id in parents:
                raise WriteError(f"tag {row_id}: a tag cannot be its own parent")
            if len(set(parents)) != len(parents):
                raise WriteError(f"tag {row_id}: parents {parents} name a tag twice")
            for parent in parents:
                target = self.alive_after(TAGS, parent)
                if target is None:
                    raise WriteError(f"tag {row_id}: parent {parent} is not an alive tag")
                if target['list_id'] != state['list_id']:
                    raise WriteError(f"tag {row_id}: parent {parent} is in another tag list")
        if table_id == INSTANCES and 'contents' in sent:
            for content_id in state['contents']:
                if self.alive_after(CONTENTS, content_id) is None:
                    raise WriteError(f"instance {row_id}: content {content_id} is not alive")

    def _check_row(self, table_id: int, row_id: int, state: dict) -> None:
        if table_id == FOLDERS and state['parent'] is not None:
            if self._is_local(state['source_id']):
                _check_name('folder', row_id, state['name'])
            parent = self.alive_after(FOLDERS, state['parent'])
            if parent['source_id'] != state['source_id']:
                raise WriteError(f"folder {row_id}: its parent is in another file source")
            # a parent never changes, so only folders of the same commit can be inside each other
            node, seen = state['parent'], {row_id}
            while (FOLDERS, node) in self.created:
                if node in seen:
                    raise WriteError(f"folder {row_id}: it would be inside itself")
                seen.add(node)
                node = self.after[(FOLDERS, node)]['parent']
        elif table_id == FILES:
            if self.zone(state['content_id']) is not None:
                raise WriteError(f"file {row_id}: content {state['content_id']} is a subcontent: a "
                                 "file holds a root content")
            folder = self.alive_after(FOLDERS, state['folder_id'])
            if folder is not None and self._is_local(folder['source_id']):
                _check_name('file', row_id, state['name'])

    def _is_local(self, source_id) -> bool:
        """Whether a file source is a disk folder, whose names must be valid in a path."""
        source = self.alive_after(FILE_SOURCES, source_id)
        return source is not None and source['dtype'] == 'local'

    # --- values

    def _values(self, values: list) -> None:
        """Log the value writes, applied in the order given. Each one must be valid, even when a later one
        replaces it. A write on a row this commit deletes is refused."""
        by_property: dict[int, list] = {}
        for v in values:
            pid = v.property_id
            _check_id(pid, "property id")
            by_property.setdefault(pid, []).append(v)
        for pid, writes in by_property.items():
            prop = self.alive_after(PROPERTIES, pid)
            if prop is None:
                raise WriteError(f"property {pid} is not alive")
            if prop['writer'] is not None and prop['writer'] != self.source:
                raise WriteError(f"property {pid}: only commits of source {prop['writer']!r} write its values, "
                                 f"not {self.source!r}")
            dtype, mode = prop['dtype'], prop['mode']
            row_table = CONTENTS if mode == MODE_CONTENT else INSTANCES
            table_id = value_table_id(mode, dtype)
            # cells: row -> value to store; edits: row -> {tag: weight, or _REMOVED}, for the rows without a whole-cell write
            cells, edits, used_tags = {}, {}, set()
            for v in writes:
                row_id = v.row_id
                _check_id(row_id, "row id")
                if isinstance(v, TagRow):
                    if dtype not in codec.ROW_DTYPES:
                        raise WriteError(f"property {pid}: a tag row edit needs a multi_tags or "
                                         "weighted_multi_tags property")
                    tag_id = codec.encode_tag_id(v.tag_id, dtype)
                    if type(v.add) is not bool:
                        raise WriteError(f"property {pid}: a tag row adds (True) or removes (False), got {v.add!r}")
                    weight = v.weight
                    if v.add and dtype == codec.WEIGHTED_MULTI_TAGS:
                        weight = codec.encode_weight(weight)
                    elif weight is not None:
                        raise WriteError(f"property {pid}: only an add to weighted tags takes a weight")
                    used_tags.add(tag_id)
                    if row_id not in cells:
                        edits.setdefault(row_id, {})[tag_id] = weight if v.add else _REMOVED
                    elif v.add:
                        cells[row_id][tag_id] = weight
                    else:
                        cells[row_id].pop(tag_id, None)
                else:
                    edits.pop(row_id, None)
                    cells[row_id], tags = _encode_cell(dtype, v.value)
                    used_tags.update(tags)
            row_ids = [*cells, *sorted(edits)]
            self._check_rows_alive(row_table, row_ids)
            self._check_tags(pid, prop, used_tags)
            if is_reserved(PROPERTIES, pid):
                self._load(CONTENTS, row_ids)   # for their zones
                for r in row_ids:
                    if self.zone(r) is not None:
                        raise WriteError(f"property {pid}: {prop['name']!r} is of a whole image, content {r} "
                                         "is a subcontent")
            for row_id, tags in sorted(edits.items()):
                for tag_id in sorted(tags):
                    if tags[tag_id] is _REMOVED:
                        self._log(table_id, pid, row_id, tag_id, OP_DELETE)
                    else:
                        self._log(table_id, pid, row_id, tag_id, OP_CREATE, value=tags[tag_id])
            if dtype in codec.ROW_DTYPES:
                self._tag_cells(pid, cells, table_id)
            else:
                self._scalar_cells(pid, cells, table_id)

    def _check_rows_alive(self, table_id: int, row_ids: list) -> None:
        if self.moved:   # an owner of theirs may go or come back: read them with it
            self._load(table_id, row_ids)
        unknown = []
        for r in row_ids:
            key = (table_id, r)
            if key in self.after or key in self._stored:
                if self.alive_after(table_id, r) is None:
                    raise WriteError(f"{TABLES[table_id].table} {r} is not alive: it holds no values")
            else:
                unknown.append(r)
        if not unknown:
            return
        found = {row[0] for row in self.cur.execute(
            f"SELECT id FROM {TABLES[table_id].table} WHERE deleted = 0 "
            "AND id IN (SELECT value FROM json_each(?))", (json.dumps(unknown),))}
        missing = [r for r in unknown if r not in found]
        if missing:
            raise WriteError(f"{TABLES[table_id].table} {missing[:5]} not alive: they hold no values")

    def _scalar_cells(self, pid: int, cells: dict, table_id: int) -> None:
        # logged even when the cell already holds the value: the write holds when an older one is switched off
        for row_id, value in cells.items():
            if value is None:
                self._log(table_id, pid, row_id, 0, OP_DELETE)
            else:
                self._log(table_id, pid, row_id, 0, OP_CREATE, value=value)

    def _tag_cells(self, pid: int, cells: dict, table_id: int) -> None:
        """Whole cells of tags, `{tag id: weight}`."""
        self._log_sets(pid, table_id, cells)
        for row_id, tags in cells.items():
            for tag_id in sorted(tags):
                self._log(table_id, pid, row_id, tag_id, OP_CREATE, value=tags[tag_id])

    def _log_sets(self, pid: int, table_id: int, row_ids) -> None:
        """Log that these whole cells are set: the resolver ignores what older commits did to them. A cell that
        no commit wrote yet needs none."""
        for (row_id,) in self.cur.execute(
                "SELECT value FROM json_each(?) j WHERE EXISTS (SELECT 1 FROM entity_log e "
                "WHERE e.table_id = ? AND e.k1 = ? AND e.k2 = j.value)", (json.dumps(list(row_ids)), table_id, pid)):
            self._log(table_id, pid, row_id, 0, OP_SET)

    def _check_tags(self, pid: int, prop: dict, tag_ids: set) -> None:
        """Every tag must be alive and in the property's tag list."""
        if not tag_ids:
            return
        list_id = prop['tag_list_id']
        for tag_id in tag_ids:
            tag = self.alive_after(TAGS, tag_id)
            if tag is None or tag['list_id'] != list_id:
                raise codec.ValueTypeError(prop['dtype'], tag_id,
                                           f"not an alive tag of the tag list of property {pid}")

    # --- log rows

    def _log_row(self, table_id, row_id, op, changes=None) -> None:
        self._log(table_id, row_id, 0, 0, op, changes=changes)

    def _log(self, table_id, k1, k2, k3, op, value=None, changes=None) -> None:
        self.log.append((table_id, k1, k2, k3, op, value, None if changes is None else codec.dump_json(changes)))


def _is_int(value) -> bool:
    """A Python integer. A numpy one is not: SQLite stores it as bytes, which match no id."""
    return isinstance(value, int) and not isinstance(value, bool)


def _check_id(value, what: str) -> None:
    if not _is_int(value) or value < 1:
        raise WriteError(f"{what}: expected an id (integer, 1 or more), got {value!r}")
    if value > MAX_ID:
        raise WriteError(f"{what}: id {value} is above the largest id {MAX_ID}")


def _encode_cell(dtype: str, value) -> tuple:
    """The checked value of a whole cell, and the tags it uses. The value of a multi-tag cell is
    `{tag id: weight}`, with None for the weights of `multi_tags`; any other is the value to store."""
    if dtype == codec.MULTI_TAGS:
        if value is None:
            value = []
        if not isinstance(value, (list, tuple, set, frozenset)):
            raise codec.ValueTypeError(dtype, value, "expected a list of tag ids")
        for t in value:
            if isinstance(t, (list, tuple)):
                raise codec.ValueTypeError(dtype, t, "a multi_tags cell takes no weight (weighted_multi_tags does)")
        tags = {codec.encode_tag_id(t, dtype): None for t in value}
        if len(tags) != len(value):
            raise codec.ValueTypeError(dtype, value, "a tag appears twice")
        return tags, tags
    if dtype == codec.WEIGHTED_MULTI_TAGS:
        weights = dict(codec.encode_weighted_tags(value) or [])
        return weights, weights
    stored = codec.encode_value(dtype, value)
    if stored is None:
        return None, ()
    if dtype == codec.TAG:
        return stored, (stored,)
    return stored, codec.zone_tags(json.loads(stored)) if dtype == codec.ZONES else ()


def _same_field(a, b) -> bool:
    if isinstance(a, (list, dict)) or isinstance(b, (list, dict)):
        return a == b
    return type(a) is type(b) and a == b


def _check_contents(table: str, name: str, value) -> None:
    """An instance's `contents`: content ids, each once."""
    if not isinstance(value, list):
        raise WriteError(f"{table}.{name}: expected a list of content ids, got {value!r}")
    seen = set()
    for content_id in value:
        _check_id(content_id, f"{table}.{name} content id")
        if content_id in seen:
            raise WriteError(f"{table}.{name}: content {content_id} appears twice (a content is at most "
                             "once in an instance)")
        seen.add(content_id)


def _check_required(table_id: int, row_id: int, fields: dict) -> None:
    for f in _REQUIRED.get(table_id, ()):
        if f in fields and fields[f] is None:
            raise WriteError(f"{TABLES[table_id].table} {row_id}: {f} is required")


def _check_name(what: str, row_id: int, name: str) -> None:
    """One step of a disk path. The rule is the same on every computer: `\\` and `:`, legal on macOS and
    Linux, are accepted on Windows too."""
    if name in ('', '.', '..') or '/' in name or '\0' in name:
        raise WriteError(f"{what} {row_id}: {name!r} is not a valid name")


def _check_fields(table_id: int, fields: dict, types: dict) -> None:
    table = TABLES[table_id].table
    for name, value in fields.items():
        kind = types.get(name)
        if kind is None:
            raise WriteError(f"{table}: unknown field {name!r}")
        if value is None:
            continue
        if kind == 'id':
            _check_id(value, f"{table}.{name}")
        elif kind == 'ids':
            if not isinstance(value, list):
                raise WriteError(f"{table}.{name}: expected a list of ids, got {value!r}")
            for v in value:
                _check_id(v, f"{table}.{name}")
        elif kind == 'json':
            try:   # a lone surrogate cannot be stored as UTF-8: UnicodeEncodeError is a ValueError
                json.dumps(value, allow_nan=False, ensure_ascii=False).encode('utf-8')
            except (TypeError, ValueError):
                raise WriteError(f"{table}.{name}: expected a JSON value, got {value!r}") from None
        elif kind == 'object':   # read back as given: a key that is not text would be converted
            try:
                text = json.dumps(value, allow_nan=False, ensure_ascii=False)
                valid = isinstance(value, dict) and codec.is_utf8(text) and json.loads(text) == value
            except (TypeError, ValueError, RecursionError):
                valid = False
            if not valid:
                raise WriteError(f"{table}.{name}: expected a JSON object, got {value!r}")
        elif kind == 'contents':
            _check_contents(table, name, value)
        elif kind == 'hash':
            _check_hash(value)
        elif kind is int:
            if not _is_int(value) or not codec.INT64_MIN <= value <= codec.INT64_MAX:
                raise WriteError(f"{table}.{name}: expected a 64-bit integer, got {value!r}")
        elif not isinstance(value, kind):
            raise WriteError(f"{table}.{name}: expected {kind.__name__}, got {value!r}")
        elif kind is str and not codec.is_utf8(value):
            raise WriteError(f"{table}.{name}: expected valid text (a lone surrogate), got {value!r}")
    for name in _NOT_EMPTY.get(table_id, ()):
        if fields.get(name) == '':
            raise WriteError(f"{table}.{name}: an empty text is not valid")
    for name, known in _KNOWN_VALUES.get(table_id, {}).items():
        if fields.get(name) is not None and fields[name] not in known:
            raise WriteError(f"{table}.{name}: unknown {name} {fields[name]!r}, expected one of {', '.join(map(str, known))}")
