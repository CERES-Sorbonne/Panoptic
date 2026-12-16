"""File-level reads of the API (opti/sql-changes.md §6 step 2): files addressed by their
integer id (`files.id`), next to the instance routes.

Names: here `file_id` is the storage file (`files.id`, the content, one per hash). The older
routes keep their meaning: there `sha1` / image is the storage file and `file_id` is a path
(`file_paths.id`). A file property is a property of storage mode `'file'` (API mode `'sha1'`).

Every file is listed, with or without an instance or a path. A file's paths come present
first, then by id: `paths[0]` is the path the exporter and the system values use.

Not in `adapter.py` on purpose: that module is copied to the plugin SDK, this one is not.
"""
from __future__ import annotations

from panoptic.core.databases.layout3 import codec
from panoptic.core.databases.layout3.adapter import (
    Adapter, OP_DELETED, _FILE_SYSTEM_KEYS, api_values, dumps,
)
from panoptic.core.databases.layout3.table_ids import FILE_PATHS, FILES, MODE_FILE
from panoptic.models.stream_models import FileDelta, InstanceValuesColumn, LoadState, StreamResult

_STREAM_BATCH = 10_000

# system properties of an instance: no value at the file level
_INSTANCE_SYSTEM_KEYS = frozenset({'id', 'file_id'})


class FileLevelError(ValueError):
    """The property has no values at the file level (an instance property)."""


def _hex(blob) -> str | None:
    blob = bytes(blob)
    if len(blob) == 21 and blob[0] == codec.HASH_SHA1:
        return blob[1:].hex()
    return None


def _id_filter(ids) -> tuple[str, tuple]:
    if ids is None:
        return '', ()
    import json
    return " WHERE id IN (SELECT value FROM json_each(?))", (json.dumps([int(i) for i in ids]),)


def file_rows(a: Adapter, ids=None) -> dict:
    """`{ids, hashes, sizes, kinds, path_ids, paths}` of the files (all, or `ids`), by id.
    `hashes` are hex sha1 (None for another algorithm); `path_ids[k]` / `paths[k]` the
    path ids and full paths of file k (lists, maybe empty)."""
    with a.snapshot():
        where, params = _id_filter(ids)
        rows = a.conn.execute(f"SELECT id, kind, hash, size FROM files{where} ORDER BY id",
                              params).fetchall()
        file_ids = [r[0] for r in rows]
        by_file: dict[int, list[dict]] = {}
        if ids is None:
            paths_rows = a.reader.files()
        elif file_ids:
            path_ids = [pid for (pid,) in a.conn.execute(
                "SELECT id FROM file_paths WHERE file_id IN (SELECT value FROM json_each(?))",
                _id_filter(file_ids)[1])]
            paths_rows = a.reader.files(ids=path_ids)
        else:
            paths_rows = []
        for p in paths_rows:
            by_file.setdefault(p['file_id'], []).append(p)
        sources = a.reader.file_sources()
        folders = a.reader.folders(sources)
    folder_paths = {fid: f['path'] for fid, f in folders.items()}
    dtypes = {fid: (sources.get(f['source_id']) or {}).get('dtype') for fid, f in folders.items()}
    out = {'ids': file_ids, 'hashes': [], 'sizes': [], 'kinds': [], 'path_ids': [], 'paths': []}
    for fid, kind, blob, size in rows:
        ps = sorted(by_file.get(fid, []), key=lambda p: (p['status'], p['id']))
        out['hashes'].append(_hex(blob))
        out['sizes'].append(size)
        out['kinds'].append(kind)
        out['path_ids'].append([p['id'] for p in ps])
        out['paths'].append([Adapter._file_path(p, folder_paths, dtypes) for p in ps])
    return out


def files_base_lines(a: Adapter, batch_size: int = _STREAM_BATCH):
    """`GET /files/base` lines: `{ids, hashes, sizes, kinds, path_ids, paths}`, `total` on
    the first. One line (with empty arrays) when there is no file."""
    rows = file_rows(a)
    n = len(rows['ids'])
    for start in range(0, max(n, 1), batch_size):
        line = {k: v[start:start + batch_size] for k, v in rows.items()}
        if start == 0:
            line['total'] = n
        yield line


def file_column(a: Adapter, prop_id: int, file_ids=None) -> tuple[list, list]:
    """(file ids, API values) of a file property, for every file holding a value (or among
    `file_ids`). System properties: `sha1` and the path ones (`path`, `name`, `folder`,
    `created_at`, from the file's first path) are computed; `width`, `height`, `format` are
    plain file values. Raises `KeyError` for an unknown property, `FileLevelError` for an
    instance one."""
    with a.snapshot():
        prop = a._property(prop_id)
        if prop is None:
            raise KeyError(prop_id)
        key = prop['system_key']
        if key in _INSTANCE_SYSTEM_KEYS or (key is None and prop['mode'] != MODE_FILE):
            raise FileLevelError(f"property {prop_id} is an instance property")
        if key == 'sha1':
            hashes = a.reader.file_hashes(file_ids)
            ids = sorted(hashes)
            return ids, [hashes[i] for i in ids]
        if key in _FILE_SYSTEM_KEYS:
            where, params = ("", ()) if file_ids is None else (
                " WHERE file_id IN (SELECT value FROM json_each(?))", _id_filter(file_ids)[1])
            first: dict[int, int] = {}
            for path_id, fid in a.conn.execute(
                    f"SELECT id, file_id FROM file_paths{where} ORDER BY status, id", params):
                first.setdefault(fid, path_id)
            values = a.file_system_values(key, list(first.values())) if first else {}
            ids = sorted(first)
            return ids, [values.get(first[i]) for i in ids]
        if prop['mode'] != MODE_FILE:
            raise FileLevelError(f"property {prop_id} is an instance property")
        col = a.reader.load_column(prop_id, rows=None if file_ids is None else list(file_ids))
        return list(col.ids), api_values(col.dtype, col.values)


def file_column_lines(a: Adapter, prop_id: int, batch_size: int = _STREAM_BATCH):
    """`GET /files/column/{prop_id}` lines: StreamResult with
    `file_columns: [{property_id, ids, values}]` (file ids, values as JSON strings) and
    `state: {counter_file_value, max_file_value}`; one empty line for an empty column."""
    ids, values = file_column(a, prop_id)
    n = len(ids)
    for start in range(0, max(n, 1), batch_size):
        chunk = ids[start:start + batch_size]
        yield StreamResult(
            file_columns=[InstanceValuesColumn(prop_id, chunk,
                                               [dumps(v) for v in values[start:start + batch_size]])],
            state=LoadState(counter_file_value=start + len(chunk), max_file_value=n))


def file_values(a: Adapter, file_ids, prop_ids) -> dict:
    """`POST /files/values`: `{file_id: {prop_id: value}}`; instance properties and unknown
    ones are skipped."""
    out: dict = {}
    if not file_ids or not prop_ids:
        return out
    with a.snapshot():
        for pid in prop_ids:
            try:
                ids, values = file_column(a, pid, file_ids)
            except (KeyError, FileLevelError):
                continue
            for fid, v in zip(ids, values):
                out.setdefault(fid, {})[pid] = v
    return out


def level_counts(a: Adapter) -> dict:
    """`GET /counts`: rows per level, in one snapshot."""
    with a.snapshot():
        one = lambda sql: a.conn.execute(sql).fetchone()[0]
        return {
            'instances': one("SELECT COUNT(*) FROM instances"),
            'files': one("SELECT COUNT(*) FROM files"),
            'paths': one("SELECT COUNT(*) FROM file_paths"),
            'files_with_instance': one("SELECT COUNT(DISTINCT file_id) FROM instance_files"),
            'subimages': one("SELECT COUNT(*) FROM subimages"),
        }


def file_delta(a: Adapter, raw: dict, since: int) -> FileDelta:
    """The file part of a delta, read in the snapshot `raw` (`Adapter.get_delta`) was read
    in. File values come from `raw['image_values']` (by sha1), mapped to file ids: a value
    of a file purged since is not listed (the file is in `empty_files`)."""
    seq = raw['sequence']
    changed = {r[0] for r in a.conn.execute(
        "SELECT id FROM files WHERE sequence > ?", (since,))}
    changed |= {r[0] for r in a.conn.execute(
        "SELECT file_id FROM file_paths WHERE sequence > ?", (since,))}
    dead = a.conn.execute(
        "SELECT table_id, k1 FROM tombstones WHERE sequence > ? AND sequence <= ? "
        "AND table_id IN (?, ?)", (since, seq, FILES, FILE_PATHS)).fetchall()
    rows = file_rows(a, sorted(changed)) if changed else None
    alive_paths = set()
    if rows:
        alive_paths = {p for ps in rows['path_ids'] for p in ps}
    empty_paths = sorted({k for t, k in dead if t == FILE_PATHS} - alive_paths)
    dead_files = {k for t, k in dead if t == FILES}
    if dead_files:
        import json
        alive = {r[0] for r in a.conn.execute(
            "SELECT id FROM files WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(dead_files)),))}
        dead_files -= alive

    sha1s = {v.sha1 for v in raw['image_values'] if v.sha1}
    by_hash = a.reader.file_ids(sha1s) if sha1s else {}
    cols: dict[int, InstanceValuesColumn] = {}
    empty_values = []
    for v in raw['image_values']:
        fid = by_hash.get(v.sha1)
        if fid is None:
            continue
        if v.operation == OP_DELETED:
            empty_values.append({'property_id': v.property_id, 'file_id': fid})
            continue
        col = cols.setdefault(v.property_id, InstanceValuesColumn(v.property_id, [], []))
        col.ids.append(fid)
        col.values.append(dumps(v.value))
    out = FileDelta(empty_files=sorted(dead_files), empty_paths=empty_paths,
                    values=list(cols.values()), empty_values=empty_values)
    if rows:
        out.ids, out.hashes, out.sizes = rows['ids'], rows['hashes'], rows['sizes']
        out.kinds, out.path_ids, out.paths = rows['kinds'], rows['path_ids'], rows['paths']
    return out


# --- rows by level (opti/sql-changes.md §7 step 2) ---------------------------------------------
# One shape for the three levels: `ids` plus `parents` (the index to the level above: an
# instance's cover file, a subimage's file; none for files) and the level's own extras.
#
#   instance: ids, parents (cover storage file id), hashes (cover hash), path_ids (the cover's
#             path id, `instance_files.path_id`), paths (that path, full), file_counts (how
#             many images the instance has: the front's `file_count` property), image_hashes
#             (the hashes of all its images when it has several, else null)
#   file:     ids, hashes, sizes, kinds, path_ids, paths (lists per file, as /files/base)
#   subimage: ids, parents (file id), hashes (the file's hash), x0, y0, x1, y1 (fractions 0..1)

LEVELS = ('instance', 'file', 'subimage')


class LevelError(ValueError):
    """Unknown level, or a property with no cells at that level."""


def _full_paths(a: Adapter, path_ids) -> dict:
    """path id → full path."""
    path_ids = [p for p in path_ids if p is not None]
    if not path_ids:
        return {}
    sources = a.reader.file_sources()
    folders = a.reader.folders(sources)
    folder_paths = {fid: f['path'] for fid, f in folders.items()}
    dtypes = {fid: (sources.get(f['source_id']) or {}).get('dtype') for fid, f in folders.items()}
    return {p['id']: Adapter._file_path(p, folder_paths, dtypes)
            for p in a.reader.files(ids=sorted(set(path_ids)))}


def instance_rows(a: Adapter, ids=None) -> dict:
    with a.snapshot():
        rows = a.reader.instances(ids=None if ids is None else sorted(ids))
        firsts = [r['files'][0] if r['files'] else (None, None) for r in rows]
        hashes = a.reader.file_hashes({f for r in rows for f, _p in r['files'] if f is not None})
        paths = _full_paths(a, [p for _f, p in firsts])
    return {'ids': [r['id'] for r in rows],
            'parents': [f for f, _p in firsts],
            'hashes': [hashes.get(f) for f, _p in firsts],
            'path_ids': [p for _f, p in firsts],
            'paths': [paths.get(p) for _f, p in firsts],
            'file_counts': [len(r['files']) for r in rows],
            # every image of an instance that has several, in order (cover first); null otherwise
            'image_hashes': [[hashes.get(f) for f, _p in r['files']] if len(r['files']) > 1 else None
                             for r in rows]}


def subimage_rows(a: Adapter, ids=None) -> dict:
    m = codec.COORD_MAX
    with a.snapshot():
        rows = a.reader.subimages(ids=None if ids is None else sorted(ids))
        hashes = a.reader.file_hashes({r['file_id'] for r in rows})
    return {'ids': [r['id'] for r in rows],
            'parents': [r['file_id'] for r in rows],
            'hashes': [hashes.get(r['file_id']) for r in rows],
            'x0': [r['x0'] / m for r in rows], 'y0': [r['y0'] / m for r in rows],
            'x1': [r['x1'] / m for r in rows], 'y1': [r['y1'] / m for r in rows]}


def level_rows(a: Adapter, level: str, ids=None) -> dict:
    if level == 'instance':
        return instance_rows(a, ids)
    if level == 'file':
        return file_rows(a, None if ids is None else sorted(ids))
    if level == 'subimage':
        return subimage_rows(a, ids)
    raise LevelError(f"unknown level {level!r}")


def rows_base_lines(a: Adapter, level: str, batch_size: int = _STREAM_BATCH):
    """`GET /rows/{level}/base` lines, `total` and `level` on the first; one line with empty
    arrays when the level has no row."""
    rows = level_rows(a, level)
    n = len(rows['ids'])
    for start in range(0, max(n, 1), batch_size):
        line = {k: v[start:start + batch_size] for k, v in rows.items()}
        if start == 0:
            line['total'] = n
            line['level'] = level
        yield line


def property_applies(prop: dict, level: str) -> bool:
    """Has the property cells at this level? instance: instance properties (with the computed
    system ones); file: file properties plus `sha1` and the path system properties (from the
    file's first path); subimage: user file properties (their own `subimage_values`)."""
    key = prop['system_key']
    if level == 'instance':
        return prop['mode'] != MODE_FILE
    if level == 'file':
        if key in _INSTANCE_SYSTEM_KEYS:
            return False
        return key in ('sha1', *_FILE_SYSTEM_KEYS) or prop['mode'] == MODE_FILE
    if level == 'subimage':
        return key is None and prop['mode'] == MODE_FILE
    raise LevelError(f"unknown level {level!r}")


def _checked_prop(a: Adapter, level: str, prop_id: int) -> dict:
    if level not in LEVELS:
        raise LevelError(f"unknown level {level!r}")
    prop = a._property(prop_id)
    if prop is None:
        raise KeyError(prop_id)
    if not property_applies(prop, level):
        raise LevelError(f"property {prop_id} has no {level} cells")
    return prop


def level_column(a: Adapter, level: str, prop_id: int, ids=None) -> tuple[list, list]:
    """(row ids, API values) of one property at one level, every row holding a value (or
    among `ids`). KeyError: unknown property; LevelError: not at this level."""
    with a.snapshot():
        _checked_prop(a, level, prop_id)
        if level == 'file':
            return file_column(a, prop_id, ids)
        if level == 'instance':
            if ids is not None:
                found = a.get_values_for_instances(list(ids), prop_id, 'id', None)
                out = sorted(found)
                return out, [found[i] for i in out]
            prop = a._property(prop_id)
            key = a._system_key(prop, None)
            if key:
                found = a._system_values(key)
                return list(found), list(found.values())
            row_ids, values = a._expanded(prop)
            return list(row_ids), list(values)
        col = a.reader.load_column(prop_id, rows=None if ids is None else list(ids), level='subimage')
        return list(col.ids), api_values(col.dtype, col.values)


def rows_column_lines(a: Adapter, level: str, prop_id: int, batch_size: int = _STREAM_BATCH):
    """`GET /rows/{level}/column/{prop_id}` lines `{property_id, ids, values, total}` (values
    as JSON strings, as the other column routes; `total` on the first line); one empty line
    for an empty column."""
    ids, values = level_column(a, level, prop_id)
    n = len(ids)
    for start in range(0, max(n, 1), batch_size):
        line = {'property_id': prop_id, 'ids': ids[start:start + batch_size],
                'values': [dumps(v) for v in values[start:start + batch_size]]}
        if start == 0:
            line['total'] = n
        yield line


def level_exists(a: Adapter, level: str, ids) -> set:
    """The ids among `ids` that are rows of the level."""
    import json
    table = {'instance': 'instances', 'file': 'files', 'subimage': 'subimages'}[level]
    return {r[0] for r in a.conn.execute(
        f"SELECT id FROM {table} WHERE id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted({int(i) for i in ids})),))}


def _level_tables():
    from panoptic.core.databases.layout3.table_ids import (
        FILE_TAG_VALUES, FILE_VALUES, INSTANCE_TAG_VALUES, INSTANCE_VALUES, INSTANCES,
        SUBIMAGE_TAG_VALUES, SUBIMAGE_VALUES, SUBIMAGES,
    )
    # level -> (row table id, key index of the row id in its tombstone, value table, tag table)
    return {'instance': (INSTANCES, 1, INSTANCE_VALUES, INSTANCE_TAG_VALUES),
            'file': (FILES, 1, FILE_VALUES, FILE_TAG_VALUES),
            'subimage': (SUBIMAGES, 2, SUBIMAGE_VALUES, SUBIMAGE_TAG_VALUES)}


def level_delta(a: Adapter, level: str, ch) -> dict:
    """The part of a delta for one level, from `ch` (`Reader.changes_since`, read in the
    same snapshot): rows created or changed (whole, the base shape), `removed` (row ids
    deleted), `values` (`[{property_id, ids, values}]`, values as JSON strings) and
    `empty_values` (`[{property_id, id}]`, cells cleared). A touched cell is re-read whole, so
    a tag cell comes as its full current value. Properties hidden from the front are left
    out."""
    row_table, row_k, vt, tt = _level_tables()[level]
    since = ch.since
    # rows
    if level == 'instance':
        changed = {r['id'] for r in ch.instances}
    elif level == 'file':
        changed = {r[0] for r in a.conn.execute("SELECT id FROM files WHERE sequence > ?", (since,))}
        changed |= {r['file_id'] for r in ch.files}
    else:
        changed = {r['id'] for r in ch.subimages}
    dead = {t[row_k] for t in ch.tombstones if t[0] == row_table}
    removed = sorted(dead - level_exists(a, level, dead)) if dead else []
    out = level_rows(a, level, sorted(changed)) if changed else {'ids': []}
    out['removed'] = removed
    # cells touched in the window, re-read now
    touched: dict[int, set] = {}
    for pid, row_id, _v, _s in ch.values.get(vt, ()):
        touched.setdefault(pid, set()).add(row_id)
    for (table_id, pid, row_id) in ch.tag_cells:
        if table_id == tt:
            touched.setdefault(pid, set()).add(row_id)
    for table_id, k1, k2, _k3, _s in ch.tombstones:
        if table_id in (vt, tt):
            touched.setdefault(k1, set()).add(k2)
    hidden = set() if a.show_hidden else a.schema().hidden_properties
    values, empty = [], []
    gone = set(removed)
    for pid in sorted(touched):
        prop = a._property(pid)
        if prop is None or pid in hidden or not property_applies(prop, level):
            continue
        rows = sorted(touched[pid] - gone)
        if not rows:
            continue
        ids, vals = level_column(a, level, pid, rows)
        if ids:
            values.append({'property_id': pid, 'ids': ids, 'values': [dumps(v) for v in vals]})
        have = set(ids)
        empty += [{'property_id': pid, 'id': r} for r in rows if r not in have]
    out['values'] = values
    out['empty_values'] = empty
    return out


def levels_delta(a: Adapter, levels, since: int) -> dict:
    """`{level: level_delta}` for the asked levels, in one snapshot."""
    for lv in levels:
        if lv not in LEVELS:
            raise LevelError(f"unknown level {lv!r}")
    with a.snapshot():
        ch = a.reader.changes_since(since)
        return {lv: level_delta(a, lv, ch) for lv in levels}


# ---------------------------------------------------------------------------------------------
# Per-level views (opti/sql-changes.md §7 step 4): values by ids, counts, action context.

def level_values(a: Adapter, level: str, ids, prop_ids) -> dict:
    """`POST /rows/{level}/values`: `{row_id: {prop_id: value}}` for the asked rows; properties
    unknown or without cells at the level are skipped, rows without a value are left out."""
    out: dict = {}
    if not ids or not prop_ids:
        return out
    with a.snapshot():
        for pid in prop_ids:
            try:
                row_ids, values = level_column(a, level, pid, list(ids))
            except (KeyError, LevelError, FileLevelError):
                continue
            for rid, v in zip(row_ids, values):
                out.setdefault(rid, {})[pid] = v
    return out


def folder_counts(a: Adapter, level: str) -> dict[int, int]:
    """`{folder_id: rows under it}`, parents included, for the file or subimage level. A file
    is counted once per folder however many of its paths are under it; a subimage counts
    where its file does."""
    if level not in ('file', 'subimage'):
        raise LevelError(f"unknown level {level!r}")
    weight = ("(SELECT COUNT(*) FROM subimages s WHERE s.file_id = fa.file_id)"
              if level == 'subimage' else "1")
    sql = f"""
        WITH RECURSIVE anc(folder_id, ancestor) AS (
            SELECT id, id FROM folders
            UNION SELECT anc.folder_id, f.parent FROM anc JOIN folders f ON f.id = anc.ancestor
                  WHERE f.parent IS NOT NULL),
        fa AS (SELECT DISTINCT anc.ancestor AS folder_id, p.file_id
               FROM file_paths p JOIN anc ON anc.folder_id = p.folder_id)
        SELECT folder_id, SUM({weight}) FROM fa GROUP BY folder_id"""
    with a.snapshot():
        return {fid: n for fid, n in a.conn.execute(sql).fetchall() if n}


def tag_counts(a: Adapter, level: str, property_id: int | None = None) -> list[dict]:
    """`[{tag_id, count}]`: rows of the level (file or subimage) holding each tag, over the
    tag properties with cells at that level."""
    from panoptic.core.databases.layout3.adapter import TAG_DTYPES
    if level not in ('file', 'subimage'):
        raise LevelError(f"unknown level {level!r}")
    counts: dict[int, int] = {}
    with a.snapshot():
        for p in a.schema().properties.values():
            if p['dtype'] not in TAG_DTYPES or (property_id is not None and p['id'] != property_id):
                continue
            if p['system_key'] is not None or p['mode'] != MODE_FILE:
                continue
            col = a.reader.load_column(p['id'], level=None if level == 'file' else level)
            for v in col.values:
                for t in (v if col.dtype == codec.MULTI_TAGS else (v,)):
                    counts[t] = counts.get(t, 0) + 1
    return [{'tag_id': t, 'count': n} for t, n in sorted(counts.items())]


def subimage_files(a: Adapter, ids) -> list[int]:
    """Parent files of the subimages `ids`, in order, distinct."""
    rows = a.reader.subimages(ids=sorted({int(i) for i in ids}))
    parent = {r['id']: r['file_id'] for r in rows}
    return list(dict.fromkeys(parent[i] for i in ids if i in parent))
