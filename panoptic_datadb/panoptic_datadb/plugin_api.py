"""Plugin API, shared part (09 §5): subcontents, cells by row id and level, weighted
tags. Used by the backend's in-process interface (`core/plugin/plugin_interface.py`)
and by the SDK (`panoptic_plugin.project`), so both take the
same arguments and build the same writer changes.

Conventions:

- Rows are named by their layout id: instance or content id (never a sha1).
- The plugin API's 'file' is a root content (one per hash, `contents.id`); instances are
  samples holding them. A scan makes root contents only. `read_contents` lists them (with
  their files, the API's paths), `cover_contents` gives an instance's first content.
- A subcontent (layout §3 notes, subcontents) is a content with a parent (a root content or
  another subcontent), a zone and a label: `subcontent_rows` creates them, `read_subcontents`
  lists them. Its id is a content id, its cells are the 'file' properties' cells.
  'subimage' is the older name of the subcontents (`subimage_rows`,
  `read_subimages` and level 'subimage' still work).
- `level` is 'instance', 'file' (root contents) or 'subcontent'. A read with None takes the
  mode's first level (instances, or root contents); a write with None takes any row of the
  property's mode. 'image' is accepted for 'file', 'subimage' for 'subcontent'.
- Zone coordinates are fractions of the root content's EXIF-rotated frame, 0..1, given and
  returned as `(x0, y0, x1, y1)`; a polygon as a flat `[x, y, x, y, …]` of fractions. Stored
  as integers in 1/10000 (`codec.coord_from_fraction`, rounded once at write; a read gives
  `stored / 10000`).
- A weighted cell is a list of `(tag id, weight)`, weight in 0..1.
"""
import json
import numbers

from panoptic_datadb import codec
from panoptic_datadb.reader import Reader
from panoptic_datadb.table_ids import (
    CONTENTS, LEVEL_SUBCONTENT, MODE_LEVELS, canonical_level,
)
from panoptic_datadb.writer import Create, Delete, Value

TAG_ROW_DTYPES = frozenset({codec.TAG, codec.MULTI_TAGS})
LEVEL_SUBIMAGE = 'subimage'   # the subcontent level's older name


# --- subcontents -------------------------------------------------------------------------------

def rect(x0, y0, x1, y1) -> tuple:
    """Fractions 0..1 → stored coordinates (1/10000), checked."""
    return codec.check_rect(*(codec.coord_from_fraction(c) for c in (x0, y0, x1, y1)))


def polygon(points, box) -> list | None:
    """A flat list of fractions `[x, y, x, y, …]` → stored coordinates, checked inside `box`
    (stored coordinates); None stays None."""
    if points is None:
        return None
    return codec.check_polygon([codec.coord_from_fraction(c) for c in points], box)


def subcontent_rows(ids, parents, boxes, labels=None, polygons=None) -> list:
    """`Create` writes of new subcontents `ids` (reserved content ids, or placeholders): each
    with its parent content, its box `(x0, y0, x1, y1)` in fractions, and its label and polygon
    (a flat list of fractions) when given."""
    ids, parents, boxes = list(ids), list(parents), list(boxes)
    labels = [None] * len(ids) if labels is None else list(labels)
    polygons = [None] * len(ids) if polygons is None else list(polygons)
    if not len(ids) == len(parents) == len(boxes) == len(labels) == len(polygons):
        raise ValueError("subcontents: one parent, box, label and polygon per id")
    out = []
    for sid, parent, box, label, points in zip(ids, parents, boxes, labels, polygons):
        stored = rect(*box)
        out.append(Create(CONTENTS, sid, {'parent_id': parent, 'label': label,
                                          **dict(zip(('x0', 'y0', 'x1', 'y1'), stored)),
                                          'polygon': polygon(points, stored)}))
    return out


def subimage_rows(ids, rects, labels=None) -> list:
    """`subcontent_rows` from `(content_id, x0, y0, x1, y1)` tuples (the older plugin shape)."""
    rects = [tuple(r) for r in rects]
    return subcontent_rows(ids, [r[0] for r in rects], [r[1:] for r in rects], labels)


def subcontent_deletes(ids) -> list:
    """Deletes of subcontents (or any contents): their own subcontents die with them."""
    return [Delete(CONTENTS, sid) for sid in dict.fromkeys(ids)]


subimage_deletes = subcontent_deletes


def read_subcontents(reader: Reader, parent_ids=None, ids=None, root_ids=None) -> list[dict]:
    """The alive subcontents, by id: `{id, parent_id, root_id, label, x0, y0, x1, y1,
    polygon}`, coordinates as fractions of the root's frame. `file_id` and `image_id` repeat
    `root_id` (the older names), for older plugins."""
    m = codec.COORD_MAX
    return [{'id': r['id'], 'parent_id': r['parent_id'], 'root_id': r['root_id'],
             'file_id': r['root_id'], 'image_id': r['root_id'], 'label': r['label'],
             'x0': r['x0'] / m, 'y0': r['y0'] / m, 'x1': r['x1'] / m, 'y1': r['y1'] / m,
             'polygon': None if r['polygon'] is None else [c / m for c in r['polygon']]}
            for r in reader.subcontents(ids=ids, parent_ids=parent_ids, root_ids=root_ids)]


def read_subimages(reader: Reader, content_ids=None, ids=None) -> list[dict]:
    """`read_subcontents` of the subcontents under the contents `content_ids` (at any depth)."""
    return read_subcontents(reader, ids=ids, root_ids=content_ids)


# --- files -------------------------------------------------------------------------------------

def folder_subtree(reader: Reader, root_folder_id: int) -> list[int]:
    """`root_folder_id` and the ids of every folder under it."""
    children: dict[int, list[int]] = {}
    for fid, parent in reader.conn.execute("SELECT id, parent FROM folders WHERE deleted = 0"):
        if parent is not None:
            children.setdefault(parent, []).append(fid)
    out, seen, todo = [root_folder_id], {root_folder_id}, [root_folder_id]
    while todo:
        for c in children.get(todo.pop(), ()):
            if c not in seen:
                seen.add(c)
                out.append(c)
                todo.append(c)
    return out


def read_contents(reader: Reader, ids=None, folder_id=None) -> list[dict]:
    """Files (the content, one per hash), by id: `{file_id, sha1, kind, size, path_ids,
    paths}`. `sha1` is hex (None for another hash algorithm); `path_ids` / `paths` list the
    file's paths (full paths), present ones first. `ids` keeps the given files;
    `folder_id` the files with a path in that folder or under it. Files with no instance are
    listed too."""
    from .adapter import Adapter   # its path rule (IIIF names that are URLs)
    with reader.snapshot():
        content_ids = None if ids is None else {int(i) for i in ids}
        file_rows = None
        if folder_id is not None:
            file_rows = reader.files(folder_ids=folder_subtree(reader, folder_id))
            under = {p['content_id'] for p in file_rows}
            content_ids = under if content_ids is None else content_ids & under
        if content_ids is not None and not content_ids:
            return []
        hashes = reader.conn.execute(
            "SELECT id, kind, hash, size FROM contents WHERE hash IS NOT NULL AND deleted = 0 ORDER BY id").fetchall() \
            if content_ids is None else \
            reader.conn.execute("SELECT id, kind, hash, size FROM contents WHERE id IN "
                                "(SELECT value FROM json_each(?)) AND hash IS NOT NULL AND deleted = 0 ORDER BY id",
                                (_ids_json(sorted(content_ids)),)).fetchall()
        if content_ids is None:
            file_rows = reader.files()
        else:
            file_rows = [r for r in reader.conn.execute(
                "SELECT id FROM files WHERE deleted = 0 AND content_id IN (SELECT value FROM json_each(?))",
                (_ids_json(sorted(content_ids)),))]
            file_rows = reader.files(ids=[r[0] for r in file_rows]) if file_rows else []
        sources = reader.file_sources()
        folders = reader.folders(sources)
    folder_paths = {fid: f['path'] for fid, f in folders.items()}
    dtypes = {fid: (sources.get(f['source_id']) or {}).get('dtype') for fid, f in folders.items()}
    by_content: dict[int, list[dict]] = {}
    for p in file_rows:
        by_content.setdefault(p['content_id'], []).append(p)
    out = []
    for cid, kind, blob, size in hashes:
        blob = bytes(blob)
        ps = by_content.get(cid, [])   # by id
        out.append({'file_id': cid,
                    'sha1': blob[1:].hex() if len(blob) == 21 and blob[0] == codec.HASH_SHA1 else None,
                    'kind': kind, 'size': size, 'path_ids': [p['id'] for p in ps],
                    'paths': [Adapter._file_path(p, folder_paths, dtypes) for p in ps]})
    return out


def _ids_json(ids) -> str:
    return json.dumps([int(i) for i in ids])


def cover_contents(reader: Reader, instance_ids) -> list[int]:
    """The cover content (first content) of each instance, distinct, in instance order."""
    m = reader.instance_files(list(instance_ids))
    covers = {iid: m.content_ids[m.offsets[k]] for k, iid in enumerate(m.instance_ids)
              if m.offsets[k] < m.offsets[k + 1]}
    return list(dict.fromkeys(covers[i] for i in instance_ids if i in covers))


def max_content_id(reader: Reader) -> int:
    """The highest root content id in use (0 when there is none): contents made later have
    higher ids."""
    return reader.conn.execute(
        "SELECT COALESCE(MAX(id), 0) FROM contents WHERE hash IS NOT NULL AND deleted = 0").fetchone()[0]


def contents_after(reader: Reader, after_id: int) -> list[int]:
    """Ids of the root contents made after content `after_id` (`max_content_id`), ascending."""
    return [r[0] for r in reader.conn.execute(
        "SELECT id FROM contents WHERE id > ? AND hash IS NOT NULL AND deleted = 0 ORDER BY id", (after_id,))]


# --- cells -------------------------------------------------------------------------------------

def _prop(reader: Reader, pid: int, pending: dict | None = None) -> dict:
    prop = (pending or {}).get(pid) or reader.property(pid)
    if prop is None:
        raise KeyError(f"Property {pid} does not exist")
    return prop


def level_of(prop: dict, level) -> str:
    """The row level of a read on `prop` (None: the mode's first level), old names mapped."""
    levels = MODE_LEVELS.get(prop['mode'], ())
    level = canonical_level(level)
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
    lv = None if level is None else level_of(prop, level)   # None: any row of the mode
    out = []
    for row_id, value in cells.items():
        if prop['dtype'] == codec.TAG and isinstance(value, (list, tuple, set, frozenset)):
            value = list(value)
            if len(value) > 1:
                raise codec.ValueTypeError(codec.TAG, value, f"property {pid} holds one tag per cell")
            value = value[0] if value else None
        elif prop['dtype'] == codec.MULTI_TAGS and value is not None:
            if not isinstance(value, (list, tuple, set, frozenset)):
                raise codec.ValueTypeError(codec.MULTI_TAGS, value, f"property {pid} takes a list of tag ids")
            for t in value:
                if isinstance(t, bool) or not isinstance(t, numbers.Integral):
                    raise codec.ValueTypeError(codec.MULTI_TAGS, t, "not a tag id")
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


def check_row_ids(ids) -> list:
    out = list(ids)
    for i in out:
        if isinstance(i, bool) or not isinstance(i, numbers.Integral) or i < 1:
            raise ValueError(f"a row id is a positive integer, not {i!r}")
    return out


__all__ = ['LEVEL_SUBIMAGE', 'LEVEL_SUBCONTENT', 'rect', 'polygon', 'subcontent_rows',
           'subimage_rows', 'subcontent_deletes', 'subimage_deletes', 'read_subcontents',
           'read_subimages', 'folder_subtree', 'read_contents', 'cover_contents', 'max_content_id',
           'contents_after', 'level_of', 'value_changes', 'read_values', 'check_row_ids']
