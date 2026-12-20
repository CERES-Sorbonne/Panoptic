# Copied from panoptic_back/panoptic/core/databases/layout3/placeholders.py by tools/sync_layout3.py.
# Do not edit: change the backend module, then run the tool.
"""Placeholder ids and content hashes, resolved at the API boundary (layout §7 writer rule 4).

The writer takes real ids only: every `Create` names the id it creates. Callers that do not
have ids yet (the front's `/commit/upsert` body, plugins, tests) name each new row with a
negative id, and refer to it by that id in the other writes of the same payload: a tag's
parents and list, a property's tag list, a value's property, row or tags. `resolve` reserves
one real id per placeholder (`reserve_ids`, per table, in payload order: the last created
gets the highest id) and rewrites every such reference before the payload reaches the writer.
A reserved id that the commit then does not use is a hole, like a deleted id (rule 4).

Contents are named by their hash (bytes, `codec.hash_from_hex`) wherever a content id
goes: `Create(CONTENTS, hash, {...})`, a file's `content_id`, an instance's `contents`, the row
of a content value. `resolve` gives each hash its id (`Writer.register_contents`) and reads the
row holding it (`contents.hash`, any row):

- no row: the payload creates the content, `Create(CONTENTS, id, {..., 'hash': h})`, a new id;
- alive: its `Create(CONTENTS, hash)` is dropped (a content is created once), the other writes
  reference its id;
- dead (deleted, or its creation undone): `DeadContentError` naming every such hash, before
  anything is written. Only undo or redo brings a dead content back.
"""
from . import codec
from .errors import DeadContentError, WriteError
from .table_ids import (
    FILES, CONTENTS, INSTANCES, LEVEL_ROW_TABLE, MODE_INSTANCE, PROPERTIES, TABLES, TAGS,
)
from .writer import _REFERENCES, Create, Delete, TagRow, Update, Value, hash_states


def _is_placeholder(v) -> bool:
    return type(v) is int and v < 0


def _is_hash(v) -> bool:
    return isinstance(v, (bytes, bytearray))


def resolve(conn, reserve, changes, register=None) -> tuple[list, dict]:
    """`changes` with every placeholder replaced by a reserved id and every content hash by its
    id (module doc: a create of an alive content dropped, a dead one refused), and the map `{(table_id, placeholder or hash): id}`. `reserve(table, n)`
    hands out `n` ids of a table (`Writer.reserve_ids`), `register(hashes)` the ids of content
    hashes (`Writer.register_contents`); `conn` reads the properties the payload does not create."""
    changes = list(changes)
    props = _Properties(conn, changes)
    hashes: dict[bytes, None] = {}

    def note(table_id: int, v):
        if table_id == CONTENTS and _is_hash(v):
            hashes[bytes(v)] = None
        return v
    _rewrite(changes, note, props)

    wanted: dict[int, dict[int, None]] = {}   # per table, the placeholders in payload order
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
    """A `Create(CONTENTS, hash)` with the hash in its fields, None when a row is alive on it."""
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
        elif isinstance(w, Delete):
            out.append(Delete(w.table_id, real(w.table_id, w.id)))
        elif isinstance(w, Value):
            pid = real(PROPERTIES, w.property_id)
            prop = props.get(w.property_id)
            out.append(Value(pid, real(_row_table(prop, w.level), w.row_id),
                             _tags_in_value(real, prop, w.value), w.level))
        elif isinstance(w, TagRow):
            pid = real(PROPERTIES, w.property_id)
            prop = props.get(w.property_id)
            out.append(TagRow(pid, real(_row_table(prop, w.level), w.row_id), real(TAGS, w.tag_id),
                              w.add, w.level))
        else:
            out.append(w)
    return out


def _field(real, table_id: int, name: str, value):
    """A field with the placeholders it names mapped (the writer's references)."""
    if (table_id, name) == (INSTANCES, 'contents') and isinstance(value, (list, tuple)):
        return [[real(CONTENTS, p[0]), real(FILES, p[1])] if isinstance(p, (list, tuple)) and len(p) == 2 else p
                for p in value]
    if (table_id, name) in _REFERENCES:
        return real(_REFERENCES[(table_id, name)], value)
    if (table_id, name) == (TAGS, 'parents') and isinstance(value, (list, tuple)):
        return [real(TAGS, v) for v in value]
    return value


def _row_table(prop: dict | None, level) -> int:
    """The table of a value's row: by its level, else by its property's mode (an image's row is
    named by id or hash, never by a placeholder)."""
    if level is None:
        return INSTANCES if prop is None or prop.get('mode') == MODE_INSTANCE else CONTENTS
    return LEVEL_ROW_TABLE.get(level, CONTENTS)


def _tags_in_value(real, prop: dict | None, value):
    """A cell value with the new tags it names mapped: a `tag` cell, a `multi_tags` set, a
    `weighted_multi_tags` list of (tag, weight)."""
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
    if isinstance(w, (Create, Update, Delete)):
        return _is_placeholder(w.id)
    if isinstance(w, (Value, TagRow)):
        return _is_placeholder(w.property_id) or _is_placeholder(w.row_id)
    return False


class _Properties:
    """dtype and mode of the properties the values name: created by the payload, or stored."""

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
        if made:   # an update of a stored property: its new dtype or mode win
            return {**(self.stored[pid] or {}), **made}
        return self.stored[pid]
