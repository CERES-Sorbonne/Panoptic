# Copied from panoptic_back/panoptic/core/databases/layout3/placeholders.py by tools/sync_layout3.py.
# Do not edit: change the backend module, then run the tool.
"""Placeholder ids, resolved at the API boundary (01 §7 writer rule 4).

The writer takes real ids only: every `Create` names the id it creates. Callers that do not
have ids yet (the front's `/commit/upsert` body, plugins, tests) name each new row with a
negative id, and refer to it by that id in the other writes of the same payload: a tag's
parents and list, a property's tag list, a value's property, row or tags. `resolve` reserves
one real id per placeholder (`reserve_ids`, per table, in payload order: the last created
gets the highest id) and rewrites every such reference before the payload reaches the writer.
A reserved id that the commit then does not use is a hole, like a deleted id (rule 4).

Images are not placeholders: an image is named by its hash (`writer.Image`), and the other
writes refer to it by that hash.
"""
from . import codec
from .errors import WriteError
from .table_ids import (
    FILE_PATHS, FILES, INSTANCES, LEVEL_ROW_TABLE, MODE_INSTANCE, PROPERTIES, TABLES, TAGS,
)
from .writer import _REFERENCES, Create, Delete, TagRow, Update, Value


def _is_placeholder(v) -> bool:
    return type(v) is int and v < 0


def resolve(conn, reserve, changes) -> tuple[list, dict]:
    """`changes` with every placeholder replaced by a reserved id, and the map
    `{(table_id, placeholder): id}`. `reserve(table, n)` hands out `n` ids of a table
    (`Writer.reserve_ids`); `conn` reads the properties the payload does not create."""
    changes = list(changes)
    wanted: dict[int, dict[int, None]] = {}   # per table, the placeholders in payload order
    for w in changes:
        if isinstance(w, Create) and _is_placeholder(w.id):
            wanted.setdefault(w.table_id, {})[w.id] = None
    if not wanted:
        if any(_has_placeholder(w) for w in changes):
            raise WriteError("a placeholder id names no row this payload creates")
        return changes, {}
    ids: dict[tuple[int, int], int] = {}
    for table_id, placeholders in wanted.items():
        real = reserve(TABLES[table_id].table, len(placeholders))
        ids.update(((table_id, p), r) for p, r in zip(placeholders, real))

    def real(table_id: int, v):
        if not _is_placeholder(v):
            return v
        try:
            return ids[(table_id, v)]
        except KeyError:
            raise WriteError(f"placeholder id {v} of table {table_id} names no row this payload "
                             "creates") from None

    props = _Properties(conn, changes)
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
    return out, ids


def _field(real, table_id: int, name: str, value):
    """A field with the placeholders it names mapped (the writer's references)."""
    if (table_id, name) == (INSTANCES, 'files') and isinstance(value, (list, tuple)):
        return [[p[0], real(FILE_PATHS, p[1])] if isinstance(p, (list, tuple)) and len(p) == 2 else p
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
        return INSTANCES if prop is None or prop.get('mode') == MODE_INSTANCE else FILES
    return LEVEL_ROW_TABLE.get(level, FILES)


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
                "SELECT dtype, mode FROM properties WHERE id = ?", (pid,)).fetchone()
            self.stored[pid] = None if row is None else {'dtype': row[0], 'mode': row[1]}
        if made:   # an update of a stored property: its new dtype or mode win
            return {**(self.stored[pid] or {}), **made}
        return self.stored[pid]
