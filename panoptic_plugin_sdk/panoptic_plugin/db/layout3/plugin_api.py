# Copied from panoptic_back/panoptic/core/databases/layout3/plugin_api.py by tools/sync_layout3.py.
# Do not edit: change the backend module, then run the tool.
"""Layout 6 plugin API, shared part (09 §5): subimages, cells by row id and level, weighted
tags, sets. Used by the backend's in-process interface (`core/plugin/plugin_interface.py`)
and by the SDK (`panoptic_plugin.project`, copied by tools/sync_layout3.py), so both take the
same arguments and build the same writer changes.

Conventions:

- Rows are named by their layout id: instance, file or subimage id (never a sha1).
- Files are the content (one per hash, `files.id`); instances are samples holding files.
  A scan makes files only. `read_files` lists files, `cover_files` gives an instance's
  first file.
- `level` is 'instance', 'file' or 'subimage'; None = the property's mode's first level
  (instances for an 'instance' property, files for a 'file' property). Subimage cells
  belong to the 'file' properties. 'image' is accepted for 'file' (its name before the
  user_version 6 rename), so plugins written against it keep working.
- Subimage coordinates are fractions of the EXIF-rotated frame, 0..1, given and returned as
  `(x0, y0, x1, y1)`. Stored as integers in 1/10000 (`codec.coord_from_fraction`, rounded once
  at write; a read gives `stored / 10000`).
- A weighted cell is a list of `(tag id, weight)`, weight in 0..1.
- A set kind is 'instance', 'file' (or 'image', same) or 'subimage'; a set is a tag of the kind's set list,
  membership a tag row of the kind's set property (01 §3 notes, sets).
"""
import json
import numbers

from . import codec
from .errors import WriteError
from .reader import Reader
from .table_ids import (
    LEVEL_FILE, LEVEL_IMAGE_ALIAS, LEVEL_SUBIMAGE, MODE_LEVELS, SET_SYSTEM_KEYS, SUBIMAGES, SYSTEM_KEY_FILE_SETS,
    SYSTEM_KEY_INSTANCE_SETS, SYSTEM_KEY_SUBIMAGE_SETS, TAGS,
)
from .writer import Create, Delete, TagRow, Value

SET_KINDS = {'instance': SYSTEM_KEY_INSTANCE_SETS, 'file': SYSTEM_KEY_FILE_SETS,
             'image': SYSTEM_KEY_FILE_SETS, 'subimage': SYSTEM_KEY_SUBIMAGE_SETS}
TAG_ROW_DTYPES = frozenset({codec.TAG, codec.MULTI_TAGS})


# --- subimages ---------------------------------------------------------------------------------

def rect(x0, y0, x1, y1) -> tuple:
    """Fractions 0..1 → stored coordinates (1/10000), checked."""
    return codec.check_rect(*(codec.coord_from_fraction(c) for c in (x0, y0, x1, y1)))


def subimage_rows(ids, rects) -> list:
    """`Create` writes of subimages `ids` (reserved ids) from `(file_id, x0, y0, x1, y1)`."""
    out = []
    for sid, r in zip(ids, rects):
        file_id, *coords = r
        x0, y0, x1, y1 = rect(*coords)
        out.append(Create(SUBIMAGES, sid, {'file_id': file_id, 'x0': x0, 'y0': y0, 'x1': x1, 'y1': y1}))
    return out


def subimage_deletes(ids) -> list:
    return [Delete(SUBIMAGES, sid) for sid in dict.fromkeys(ids)]


def read_subimages(reader: Reader, file_ids=None, ids=None) -> list[dict]:
    """Subimage rows `{id, file_id, x0, y0, x1, y1}`, coordinates as fractions, by id.
    `image_id` repeats `file_id` (its name before the files rename), for older plugins."""
    m = codec.COORD_MAX
    return [{'id': r['id'], 'file_id': r['file_id'], 'image_id': r['file_id'], 'x0': r['x0'] / m, 'y0': r['y0'] / m,
             'x1': r['x1'] / m, 'y1': r['y1'] / m}
            for r in reader.subimages(ids=ids, file_ids=file_ids)]


# --- files -------------------------------------------------------------------------------------

def folder_subtree(reader: Reader, root_folder_id: int) -> list[int]:
    """`root_folder_id` and the ids of every folder under it."""
    children: dict[int, list[int]] = {}
    for fid, parent in reader.conn.execute("SELECT id, parent FROM folders"):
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


def read_files(reader: Reader, ids=None, folder_id=None) -> list[dict]:
    """Files (the content, one per hash), by id: `{file_id, sha1, kind, size, path_ids,
    paths}`. `sha1` is hex (None for another hash algorithm); `path_ids` / `paths` list the
    file's paths (full paths), present ones first. `ids` keeps the given files;
    `folder_id` the files with a path in that folder or under it. Files with no instance are
    listed too."""
    from .adapter import Adapter   # its path rule (IIIF names that are URLs)
    with reader.snapshot():
        file_ids = None if ids is None else {int(i) for i in ids}
        path_rows = None
        if folder_id is not None:
            path_rows = reader.files(folder_ids=folder_subtree(reader, folder_id))
            under = {p['file_id'] for p in path_rows}
            file_ids = under if file_ids is None else file_ids & under
        if file_ids is not None and not file_ids:
            return []
        hashes = reader.conn.execute(
            "SELECT id, kind, hash, size FROM files ORDER BY id").fetchall() if file_ids is None else \
            reader.conn.execute("SELECT id, kind, hash, size FROM files WHERE id IN "
                                "(SELECT value FROM json_each(?)) ORDER BY id",
                                (_ids_json(sorted(file_ids)),)).fetchall()
        if file_ids is None:
            path_rows = reader.files()
        else:
            path_rows = [r for r in reader.conn.execute(
                "SELECT id FROM file_paths WHERE file_id IN (SELECT value FROM json_each(?))",
                (_ids_json(sorted(file_ids)),))]
            path_rows = reader.files(ids=[r[0] for r in path_rows]) if path_rows else []
        sources = reader.file_sources()
        folders = reader.folders(sources)
    folder_paths = {fid: f['path'] for fid, f in folders.items()}
    dtypes = {fid: (sources.get(f['source_id']) or {}).get('dtype') for fid, f in folders.items()}
    by_file: dict[int, list[dict]] = {}
    for p in path_rows:
        by_file.setdefault(p['file_id'], []).append(p)
    out = []
    for fid, kind, blob, size in hashes:
        blob = bytes(blob)
        ps = sorted(by_file.get(fid, []), key=lambda p: (p['status'], p['id']))
        out.append({'file_id': fid,
                    'sha1': blob[1:].hex() if len(blob) == 21 and blob[0] == codec.HASH_SHA1 else None,
                    'kind': kind, 'size': size, 'path_ids': [p['id'] for p in ps],
                    'paths': [Adapter._file_path(p, folder_paths, dtypes) for p in ps]})
    return out


def _ids_json(ids) -> str:
    return json.dumps([int(i) for i in ids])


def cover_files(reader: Reader, instance_ids) -> list[int]:
    """The cover file (first file) of each instance, distinct, in instance order."""
    m = reader.instance_files(list(instance_ids))
    covers = {iid: m.file_ids[m.offsets[k]] for k, iid in enumerate(m.instance_ids)
              if m.offsets[k] < m.offsets[k + 1]}
    return list(dict.fromkeys(covers[i] for i in instance_ids if i in covers))


def max_file_id(reader: Reader) -> int:
    """The highest file id in use (0 when there is none): files made later have higher ids."""
    return reader.conn.execute("SELECT COALESCE(MAX(id), 0) FROM files").fetchone()[0]


def files_after(reader: Reader, after_id: int) -> list[int]:
    """Ids of the files made after file `after_id` (`max_file_id`), ascending."""
    return [r[0] for r in reader.conn.execute("SELECT id FROM files WHERE id > ? ORDER BY id", (after_id,))]


# --- cells -------------------------------------------------------------------------------------

def _prop(reader: Reader, pid: int, pending: dict | None = None) -> dict:
    prop = (pending or {}).get(pid) or reader.property(pid)
    if prop is None:
        raise KeyError(f"Property {pid} does not exist")
    return prop


def level_of(prop: dict, level) -> str:
    """The row level of a write or read on `prop` (None: the mode's first level)."""
    levels = MODE_LEVELS.get(prop['mode'], ())
    if level == LEVEL_IMAGE_ALIAS:
        level = LEVEL_FILE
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


def set_tag_row(reader: Reader, kind: str, tag_id: int, name: str, parent: int | None = None) -> Create:
    """The `Create` of set `name` of `kind` under reserved tag id `tag_id`, a sub-set of
    `parent` when given (the writer checks the tree)."""
    if not isinstance(name, str) or not name:
        raise ValueError("a set name is a non-empty string")
    list_id = set_property(reader, kind)['tag_list_id']
    return Create(TAGS, tag_id, {'list_id': list_id, 'value': name, 'parents': [] if parent is None else [parent]})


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
           'read_subimages', 'folder_subtree', 'read_files', 'cover_files', 'max_file_id',
           'files_after', 'level_of', 'value_changes', 'read_values', 'set_property',
           'read_sets', 'set_tag_row', 'membership_changes', 'read_members', 'check_row_ids']
