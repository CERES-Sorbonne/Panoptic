"""Gives real ids to the new rows of a payload, before it reaches the writer.

A payload names a new row by a negative id (a placeholder), and a content by its hash, wherever an
id goes. The writer takes real ids only."""
from panoptic.panoptic_databases.data import codec
from panoptic.panoptic_databases.data.errors import WriteError
from panoptic.panoptic_databases.data.table_ids import (
    CONTENTS, INSTANCES, MODE_INSTANCE, PROPERTIES, TABLES, TAGS,
)
from panoptic.panoptic_databases.data.writer import _REFERENCES, AddTags, Create, Delete, RemoveTags, Restore, Update, Value, hash_states


class DeadContentError(WriteError):
    """The write names, by its hash, a deleted content. Only a switch or a restore brings it back."""

    def __init__(self, hashes):
        self.hashes = sorted(bytes(h) for h in hashes)
        super().__init__("these contents were deleted (only a switch or a restore brings them "
                         f"back): {', '.join(h.hex() for h in self.hashes)}")


def _is_placeholder(v) -> bool:
    return type(v) is int and v < 0


def _is_hash(v) -> bool:
    return isinstance(v, (bytes, bytearray))


def resolve(conn, reserve, changes, register=None) -> tuple[list, dict]:
    """`changes` with real ids, and the map `{(table_id, placeholder or hash): id}`.

    `reserve(table, n)` gives `n` ids (`Writer.reserve_ids`), taken in payload order: the last row
    created gets the highest. `register(hashes)` gives the ids of contents
    (`Writer.register_contents`). The create of a content that is alive is dropped; a dead one is
    refused (`DeadContentError`)."""
    changes = list(changes)
    props = _Properties(conn, changes)
    hashes: dict[bytes, None] = {}

    def note(table_id: int, v):
        if table_id == CONTENTS and _is_hash(v):
            hashes[bytes(v)] = None
        return v
    _rewrite(changes, note, props)

    wanted: dict[int, dict[int, None]] = {}   # table -> placeholders, in payload order
    for w in changes:
        if isinstance(w, Create) and _is_placeholder(w.id):
            wanted.setdefault(w.table_id, {})[w.id] = None
    if not wanted and not hashes:
        if any(_has_placeholder(w) for w in changes):
            raise WriteError("a placeholder id names no row this payload creates")
        return changes, {}
    ids: dict[tuple, int] = {}
    for table_id, placeholders in wanted.items():
        real = reserve(TABLES[table_id].table, len(placeholders))
        ids.update(((table_id, p), r) for p, r in zip(placeholders, real))
    if hashes:
        if register is None:
            raise WriteError("a content is named by its hash: resolve needs register (Writer.register_contents)")
        states = hash_states(conn.cursor(), hashes)
        dead = [h for h, (_i, deleted) in states.items() if deleted]
        if dead:
            raise DeadContentError(dead)
        ids.update(((CONTENTS, h), i) for h, i in register(list(hashes)).items())
        changes = [_content_create(w, states) for w in changes]
        changes = [w for w in changes if w is not None]

    def real(table_id: int, v):
        if _is_hash(v) and table_id == CONTENTS:
            return ids[(CONTENTS, bytes(v))]
        if not _is_placeholder(v):
            return v
        try:
            return ids[(table_id, v)]
        except KeyError:
            raise WriteError(f"placeholder id {v} of table {table_id} names no row this payload "
                             "creates") from None

    return _rewrite(changes, real, props), ids


def _content_create(w, states: dict):
    """A `Create(CONTENTS, hash)` with the hash in its fields, None when the content exists."""
    if not (isinstance(w, Create) and w.table_id == CONTENTS and _is_hash(w.id)):
        return w
    if bytes(w.id) in states:
        return None
    return Create(CONTENTS, w.id, {**w.fields, 'hash': bytes(w.id)})


def _rewrite(changes: list, real, props) -> list:
    """`changes` with every id passed through `real(table_id, id)`."""
    out = []
    for w in changes:
        if isinstance(w, (Create, Update)):
            out.append(type(w)(w.table_id, real(w.table_id, w.id),
                               {f: _field(real, w.table_id, f, v) for f, v in w.fields.items()}))
        elif isinstance(w, (Delete, Restore)):
            out.append(type(w)(w.table_id, real(w.table_id, w.id)))
        elif isinstance(w, (Value, AddTags, RemoveTags)):
            pid = real(PROPERTIES, w.property_id)
            prop = props.get(w.property_id)
            row = real(_row_table(prop), w.row_id)
            if isinstance(w, Value):
                out.append(Value(pid, row, _tags_in_value(real, prop, w.value)))
            elif isinstance(w, AddTags):
                out.append(AddTags(pid, row, _tags_in_value(real, prop, w.tags)))
            else:
                out.append(RemoveTags(pid, row, [real(TAGS, t) for t in w.tags]))
        else:
            out.append(w)
    return out


def _field(real, table_id: int, name: str, value):
    """A field with the ids it holds passed through `real`."""
    if (table_id, name) == (INSTANCES, 'contents') and isinstance(value, (list, tuple)):
        return [real(CONTENTS, c) for c in value]
    if (table_id, name) in _REFERENCES:
        return real(_REFERENCES[(table_id, name)], value)
    if (table_id, name) == (TAGS, 'parents') and isinstance(value, (list, tuple)):
        return [real(TAGS, v) for v in value]
    return value


def _row_table(prop: dict | None) -> int:
    """The table of a value's row."""
    return INSTANCES if prop is None or prop.get('mode') == MODE_INSTANCE else CONTENTS


def _tags_in_value(real, prop: dict | None, value):
    """A cell value with the tag ids it holds passed through `real`."""
    dtype = None if prop is None else prop.get('dtype')
    if dtype == codec.TAG:
        if isinstance(value, (list, tuple)):
            return [real(TAGS, t) for t in value]
        return real(TAGS, value)
    if dtype == codec.MULTI_TAGS and isinstance(value, (list, tuple, set, frozenset)):
        return [real(TAGS, t) for t in value]
    if dtype == codec.WEIGHTED_MULTI_TAGS and isinstance(value, (list, tuple)):
        return [[real(TAGS, p[0]), *p[1:]] if isinstance(p, (list, tuple)) and p else p for p in value]
    return value


def _has_placeholder(w) -> bool:
    if isinstance(w, (Create, Update, Delete, Restore)):
        return _is_placeholder(w.id)
    if isinstance(w, (Value, AddTags, RemoveTags)):
        return _is_placeholder(w.property_id) or _is_placeholder(w.row_id)
    return False


class _Properties:
    """The dtype and mode of the properties, those of the payload included."""

    def __init__(self, conn, changes):
        self.conn = conn
        self.made = {}
        for w in changes:
            if w.__class__ in (Create, Update) and w.table_id == PROPERTIES:
                self.made.setdefault(w.id, {}).update(
                    {k: w.fields[k] for k in ('dtype', 'mode') if k in w.fields})
        self.stored = {}

    def get(self, pid) -> dict | None:
        made = self.made.get(pid)
        if made and 'dtype' in made and 'mode' in made:
            return made
        if pid not in self.stored:
            row = None if _is_placeholder(pid) else self.conn.execute(
                "SELECT dtype, mode FROM properties WHERE id = ? AND deleted = 0", (pid,)).fetchone()
            self.stored[pid] = None if row is None else {'dtype': row[0], 'mode': row[1]}
        if made:   # an update of a stored property
            return {**(self.stored[pid] or {}), **made}
        return self.stored[pid]
