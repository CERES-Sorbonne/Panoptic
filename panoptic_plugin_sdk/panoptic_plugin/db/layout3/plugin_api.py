# Copied from panoptic_back/panoptic/core/databases/layout3/plugin_api.py by tools/sync_layout3.py.
# Do not edit: change the backend module, then run the tool.
"""Layout 5 plugin API, shared part (09 §5): subimages, cells by row id and level, weighted
tags, sets. Used by the backend's in-process interface (`core/plugin/plugin_interface.py`)
and by the SDK (`panoptic_plugin.project`, copied by tools/sync_layout3.py), so both take the
same arguments and build the same writer changes.

Conventions:

- Rows are named by their layout id: instance, image or subimage id (never a sha1).
- `level` is 'instance', 'image' or 'subimage'; None = the property's mode's first level
  (instances for an 'instance' property, images for an 'image' property). Subimage cells
  belong to the 'image' properties.
- Subimage coordinates are fractions of the EXIF-rotated frame, 0..1, given and returned as
  `(x0, y0, x1, y1)`. Stored as integers in 1/10000 (`codec.coord_from_fraction`, rounded once
  at write; a read gives `stored / 10000`).
- A weighted cell is a list of `(tag id, weight)`, weight in 0..1.
- A set kind is 'instance', 'image' or 'subimage'; a set is a tag of the kind's set list,
  membership a tag row of the kind's set property (01 §3 notes, sets).
"""
import numbers

from . import codec
from .errors import WriteError
from .reader import Reader
from .table_ids import (
    LEVEL_SUBIMAGE, MODE_LEVELS, SET_SYSTEM_KEYS, SUBIMAGES, SYSTEM_KEY_IMAGE_SETS,
    SYSTEM_KEY_INSTANCE_SETS, SYSTEM_KEY_SUBIMAGE_SETS, TAGS,
)
from .writer import Delete, Row, TagRow, Value

SET_KINDS = {'instance': SYSTEM_KEY_INSTANCE_SETS, 'image': SYSTEM_KEY_IMAGE_SETS,
             'subimage': SYSTEM_KEY_SUBIMAGE_SETS}
TAG_ROW_DTYPES = frozenset({codec.TAG, codec.MULTI_TAGS})


# --- subimages ---------------------------------------------------------------------------------

def rect(x0, y0, x1, y1) -> tuple:
    """Fractions 0..1 → stored coordinates (1/10000), checked."""
    return codec.check_rect(*(codec.coord_from_fraction(c) for c in (x0, y0, x1, y1)))


def subimage_rows(ids, rects) -> list:
    """`Row` writes creating subimages `ids` (reserved ids) from `(image_id, x0, y0, x1, y1)`."""
    out = []
    for sid, r in zip(ids, rects):
        image_id, *coords = r
        x0, y0, x1, y1 = rect(*coords)
        out.append(Row(SUBIMAGES, sid, {'image_id': image_id, 'x0': x0, 'y0': y0, 'x1': x1, 'y1': y1}))
    return out


def subimage_deletes(ids) -> list:
    return [Delete(SUBIMAGES, sid) for sid in dict.fromkeys(ids)]


def read_subimages(reader: Reader, image_ids=None, ids=None) -> list[dict]:
    """Subimage rows `{id, image_id, x0, y0, x1, y1}`, coordinates as fractions, by id."""
    m = codec.COORD_MAX
    return [{'id': r['id'], 'image_id': r['image_id'], 'x0': r['x0'] / m, 'y0': r['y0'] / m,
             'x1': r['x1'] / m, 'y1': r['y1'] / m}
            for r in reader.subimages(ids=ids, image_ids=image_ids)]


# --- cells -------------------------------------------------------------------------------------

def _prop(reader: Reader, pid: int, pending: dict | None = None) -> dict:
    prop = (pending or {}).get(pid) or reader.property(pid)
    if prop is None:
        raise KeyError(f"Property {pid} does not exist")
    return prop


def level_of(prop: dict, level) -> str:
    """The row level of a write or read on `prop` (None: the mode's first level)."""
    levels = MODE_LEVELS.get(prop['mode'], ())
    if level is None:
        return levels[0]
    if level not in levels:
        raise ValueError(f"property {prop['id']} has mode {prop['mode']!r}: no {level!r} cells")
    return level


def value_changes(reader: Reader, pid: int, cells, level=None, dtypes=None,
                  pending: dict | None = None) -> list:
    """`Value` writes for `{row id: value}` (None clears a cell). `dtypes` restricts the
    property's dtype (set_tags, set_weighted_tags). `pending` maps a property id written in
    the same unit to `{id, dtype, mode}` (layout mode), read before the file."""
    prop = _prop(reader, pid, pending)
    if dtypes is not None and prop['dtype'] not in dtypes:
        raise ValueError(f"property {pid} has dtype {prop['dtype']!r}, not one of {sorted(dtypes)}")
    lv = level_of(prop, level)
    out = []
    for row_id, value in cells.items():
        if prop['dtype'] == codec.TAG and isinstance(value, (list, tuple, set, frozenset)):
            value = list(value)
            if len(value) > 1:
                raise ValueError(f"property {pid} is a tag property: one tag per cell")
            value = value[0] if value else None
        elif prop['dtype'] == codec.MULTI_TAGS and value is not None:
            value = sorted(set(value)) or None
        elif prop['dtype'] == codec.WEIGHTED_MULTI_TAGS and value is not None:
            value = [(t, w) for t, w in value] or None
        out.append(Value(pid, row_id, value, level=lv))
    return out


def read_values(reader: Reader, pid: int, level=None, ids=None) -> dict:
    """`{row id: value}` of one property at one level; weighted cells as `[(tag id, weight)]`,
    `multi_tags` cells as lists of tag ids, a `tag` cell as one tag id."""
    prop = _prop(reader, pid)
    col = reader.load_column(pid, rows=None if ids is None else list(ids), level=level_of(prop, level))
    return dict(zip(col.ids, col.values))


# --- sets --------------------------------------------------------------------------------------

def set_property(reader: Reader, kind: str) -> dict:
    if kind not in SET_KINDS:
        raise ValueError(f"set kind is one of {sorted(SET_KINDS)}, not {kind!r}")
    prop = reader.set_properties().get(SET_KINDS[kind])
    if prop is None:
        raise WriteError(f"no {SET_KINDS[kind]} property in this file")
    return prop


def read_sets(reader: Reader, kind: str) -> dict[str, int]:
    """`{set name: set id}` of one kind (ties on a name: the lowest id)."""
    list_id = set_property(reader, kind)['tag_list_id']
    out: dict[str, int] = {}
    for tid, t in sorted(reader.tags().items()):
        if t['list_id'] == list_id:
            out.setdefault(t['value'], tid)
    return out


def set_tag_row(reader: Reader, kind: str, tag_id: int, name: str, parent: int | None = None) -> Row:
    """The `Row` creating set `name` of `kind` under reserved tag id `tag_id`, a sub-set of
    `parent` when given (the writer checks the tree)."""
    if not isinstance(name, str) or not name:
        raise ValueError("a set name is a non-empty string")
    list_id = set_property(reader, kind)['tag_list_id']
    return Row(TAGS, tag_id, {'list_id': list_id, 'value': name, 'parents': [] if parent is None else [parent]})


def membership_changes(reader: Reader, kind: str, set_id: int, row_ids, add: bool,
                       new_sets=()) -> list:
    """`TagRow` writes adding (or removing) rows to set `set_id`: one tag row per row, op 1 if
    absent / op 3 if present, decided by the writer inside its transaction (no read here).
    `new_sets` are set ids created in the same unit."""
    prop = set_property(reader, kind)
    level = SET_SYSTEM_KEYS[prop['system_key']][1]
    if set_id not in new_sets:
        tag = reader.tags().get(set_id)
        if tag is None or tag['list_id'] != prop['tag_list_id']:
            raise ValueError(f"{set_id} is not a set of kind {kind!r}")
    return [TagRow(prop['id'], r, set_id, add, level=level) for r in dict.fromkeys(row_ids)]


def read_members(reader: Reader, kind: str, set_id: int, direct: bool = False) -> list[int]:
    """Row ids in set `set_id` and its sub-sets (`direct=True`: its own members only)."""
    set_property(reader, kind)   # checks the kind
    return reader.set_members(SET_KINDS[kind], set_id, direct=direct)


def check_row_ids(ids) -> list:
    out = list(ids)
    for i in out:
        if isinstance(i, bool) or not isinstance(i, numbers.Integral) or i < 1:
            raise ValueError(f"a row id is a positive integer, not {i!r}")
    return out


__all__ = ['SET_KINDS', 'LEVEL_SUBIMAGE', 'rect', 'subimage_rows', 'subimage_deletes',
           'read_subimages', 'level_of', 'value_changes', 'read_values', 'set_property',
           'read_sets', 'set_tag_row', 'membership_changes', 'read_members', 'check_row_ids']
