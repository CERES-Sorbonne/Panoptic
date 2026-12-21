"""File-level reads of the API: files addressed by their
integer id (`contents.id`), next to the instance routes.

Names: here the API's `file_id` is the content (`contents.id`, one per hash). The instance
routes use other names: there `sha1` / image is the content and `file_id` is a file
(`files.id`). A file property is a property of storage mode `'file'` (API mode `'sha1'`).

The file level is the root contents (layout §3 notes, subcontents): a subcontent is a row of the
subimage level (its HTTP name; `subcontent` is accepted too), never of the file level.

Every file is listed, with or without an instance or a path. A file's paths come present
first, then by id: `paths[0]` is the path the exporter and the system values use.

Not in `adapter.py` on purpose: that module is copied to the plugin SDK, this one is not.
"""
from __future__ import annotations

from panoptic.core.databases.layout3 import codec
from panoptic.core.databases.layout3.reader import dead_rows, live_count
from panoptic.core.databases.layout3.adapter import (
    Adapter, OP_DELETED, _FILE_SYSTEM_KEYS, api_values, dumps,
)
from panoptic.core.databases.layout3.table_ids import (
    FILES, CONTENTS, LEVEL_FILE, LEVEL_SUBCONTENT, MODE_FILE,
)
from panoptic.models.stream_models import FileDelta, InstanceValuesColumn, LoadState, StreamResult

_STREAM_BATCH = 10_000

# system properties of an instance: no value at the file level
_INSTANCE_SYSTEM_KEYS = frozenset({'id', 'file_id'})


class FileLevelError(ValueError):
    """The property has no values at the file level (an instance property)."""


def _hex(blob) -> str | None:
    if blob is None:
        return None
    blob = bytes(blob)
    if len(blob) == 21 and blob[0] == codec.HASH_SHA1:
        return blob[1:].hex()
    return None


def _id_filter(ids) -> tuple[str, tuple]:
    if ids is None:
        return '', ()
    import json
    return " WHERE id IN (SELECT value FROM json_each(?))", (json.dumps([int(i) for i in ids]),)


def _all_file_rows(a: Adapter) -> dict:
    """`file_rows` of every root content, without a dict per path."""
    conn = a.conn
    rows = conn.execute("SELECT id, kind, hash, size FROM contents WHERE hash IS NOT NULL "
                        "AND deleted = 0 ORDER BY id").fetchall()
    path = _path_maker(a)
    by_content: dict[int, list] = {}
    for fid, content_id, folder_id, name, status in conn.execute(
            "SELECT id, content_id, folder_id, name, status FROM files WHERE deleted = 0 ORDER BY id"):
        entry = (status, fid, path(folder_id, name))
        held = by_content.get(content_id)
        if held is None:
            by_content[content_id] = [entry]
        else:
            held.append(entry)
    out = {'ids': [r[0] for r in rows], 'hashes': [], 'sizes': [], 'kinds': [],
           'path_ids': [], 'paths': []}
    hashes, sizes, kinds, path_ids, paths = (out[k] for k in ('hashes', 'sizes', 'kinds', 'path_ids', 'paths'))
    for cid, kind, blob, size in rows:
        ps = by_content.get(cid, ())
        if len(ps) > 1:
            ps = sorted(ps, key=lambda e: (e[0], e[1]))
        hashes.append(_hex(blob))
        sizes.append(size)
        kinds.append(kind)
        path_ids.append([e[1] for e in ps])
        paths.append([e[2] for e in ps])
    return out


def file_rows(a: Adapter, ids=None) -> dict:
    """`{ids, hashes, sizes, kinds, path_ids, paths}` of the files (all, or `ids`), by id.
    `hashes` are hex sha1 (None for another algorithm); `path_ids[k]` / `paths[k]` the
    path ids and full paths of file k (lists, maybe empty)."""
    if ids is None:
        with a.snapshot():
            return _all_file_rows(a)
    with a.snapshot():
        where, params = _id_filter(ids)
        where += (" AND" if where else " WHERE") + " hash IS NOT NULL AND deleted = 0"   # root contents only
        rows = a.conn.execute(f"SELECT id, kind, hash, size FROM contents{where} ORDER BY id",
                              params).fetchall()
        content_ids = [r[0] for r in rows]
        by_content: dict[int, list[dict]] = {}
        if ids is None:
            file_list = a.reader.files()
        elif content_ids:
            file_ids = [file_id for (file_id,) in a.conn.execute(
                "SELECT id FROM files WHERE deleted = 0 AND content_id IN (SELECT value FROM json_each(?))",
                _id_filter(content_ids)[1])]
            file_list = a.reader.files(ids=file_ids)
        else:
            file_list = []
        for p in file_list:
            by_content.setdefault(p['content_id'], []).append(p)
        sources = a.reader.file_sources()
        folders = a.reader.folders(sources)
    folder_paths = {fid: f['path'] for fid, f in folders.items()}
    dtypes = {fid: (sources.get(f['source_id']) or {}).get('dtype') for fid, f in folders.items()}
    out = {'ids': content_ids, 'hashes': [], 'sizes': [], 'kinds': [], 'path_ids': [], 'paths': []}
    for cid, kind, blob, size in rows:
        ps = sorted(by_content.get(cid, []), key=lambda p: (p['status'], p['id']))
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


def file_column(a: Adapter, prop_id: int, content_ids=None) -> tuple[list, list]:
    """(file ids, API values) of a file property, for every file holding a value (or among
    `content_ids`). System properties: `sha1` and the path ones (`path`, `name`, `folder`,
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
            hashes = a.reader.content_hashes(content_ids)
            ids = sorted(hashes)
            return ids, [hashes[i] for i in ids]
        if key in _FILE_SYSTEM_KEYS:
            where, params = (" WHERE deleted = 0", ()) if content_ids is None else (
                " WHERE deleted = 0 AND content_id IN (SELECT value FROM json_each(?))",
                _id_filter(content_ids)[1])
            first: dict[int, int] = {}
            for file_id, cid in a.conn.execute(
                    f"SELECT id, content_id FROM files{where} ORDER BY status, id", params):
                first.setdefault(cid, file_id)
            values = a.file_system_values(key, list(first.values())) if first else {}
            ids = sorted(first)
            return ids, [values.get(first[i]) for i in ids]
        if prop['mode'] != MODE_FILE:
            raise FileLevelError(f"property {prop_id} is an instance property")
        col = a.reader.load_column(prop_id, rows=None if content_ids is None else list(content_ids))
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


def file_values(a: Adapter, content_ids, prop_ids) -> dict:
    """`POST /files/values`: `{file_id: {prop_id: value}}`; instance properties and unknown
    ones are skipped."""
    out: dict = {}
    if not content_ids or not prop_ids:
        return out
    with a.snapshot():
        for pid in prop_ids:
            try:
                ids, values = file_column(a, pid, content_ids)
            except (KeyError, FileLevelError):
                continue
            for cid, v in zip(ids, values):
                out.setdefault(cid, {})[pid] = v
    return out


def _subimage_count(a: Adapter) -> int:
    """Alive subcontents. Every subcontent has a zone and every zone a `contents` row (the
    ids-kept invariant), so subcontents = zones - the dead ones, and files (root contents) =
    the rest."""
    one = lambda sql: a.conn.execute(sql).fetchone()[0]
    return one("SELECT COUNT(*) FROM content_zones") - one(
        "SELECT COUNT(*) FROM contents c INDEXED BY contents_dead CROSS JOIN content_zones z "
        "ON z.content_id = c.id WHERE c.deleted = 1")


def level_counts(a: Adapter) -> dict:
    """`GET /counts`: rows per level, in one snapshot."""
    with a.snapshot():
        one = lambda sql: a.conn.execute(sql).fetchone()[0]
        subimages = _subimage_count(a)
        return {
            'instances': live_count(a.conn, 'instances'),
            'files': live_count(a.conn, 'contents') - subimages,
            'paths': live_count(a.conn, 'files'),
            'files_with_instance': one("SELECT COUNT(DISTINCT content_id) FROM instance_files"),
            'subimages': subimages,
        }


def file_delta(a: Adapter, raw: dict, since: int) -> FileDelta:
    """The file part of a delta, read in the snapshot `raw` (`Adapter.get_delta`) was read
    in. File values come from `raw['image_values']` (by sha1), mapped to file ids: a value
    of a file deleted since is not listed (the file is in `empty_files`)."""
    seq = raw['sequence']
    changed = {r[0] for r in a.conn.execute(
        "SELECT id FROM contents WHERE sequence > ? AND deleted = 0", (since,))}
    changed |= {r[0] for r in a.conn.execute(
        "SELECT content_id FROM files WHERE sequence > ? AND deleted = 0", (since,))}
    dead = [(t[0], t[1]) for t in dead_rows(a.conn, since, upto=seq, table_ids=(CONTENTS, FILES))]
    rows = file_rows(a, sorted(changed)) if changed else None
    alive_paths = set()
    if rows:
        alive_paths = {p for ps in rows['path_ids'] for p in ps}
    empty_paths = sorted({k for t, k in dead if t == FILES} - alive_paths)
    dead_files = {k for t, k in dead if t == CONTENTS}
    if dead_files:
        import json
        # still alive, or a subcontent (not a row of the file level)
        alive = {r[0] for r in a.conn.execute(
            "SELECT id FROM contents WHERE deleted = 0 AND id IN (SELECT value FROM json_each(?)) "
            "UNION SELECT content_id FROM content_zones WHERE content_id IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(dead_files)),) * 2)}
        dead_files -= alive

    sha1s = {v.sha1 for v in raw['image_values'] if v.sha1}
    by_hash = a.reader.content_ids(sha1s) if sha1s else {}
    cols: dict[int, InstanceValuesColumn] = {}
    empty_values = []
    for v in raw['image_values']:
        cid = by_hash.get(v.sha1)
        if cid is None:
            continue
        if v.operation == OP_DELETED:
            empty_values.append({'property_id': v.property_id, 'file_id': cid})
            continue
        col = cols.setdefault(v.property_id, InstanceValuesColumn(v.property_id, [], []))
        col.ids.append(cid)
        col.values.append(dumps(v.value))
    out = FileDelta(empty_files=sorted(dead_files), empty_paths=empty_paths,
                    values=list(cols.values()), empty_values=empty_values)
    if rows:
        out.ids, out.hashes, out.sizes = rows['ids'], rows['hashes'], rows['sizes']
        out.kinds, out.path_ids, out.paths = rows['kinds'], rows['path_ids'], rows['paths']
    return out


# --- rows by level ---------------------------------------------
# One shape for the three levels: `ids` plus `parents` (the index to the level above: an
# instance's cover file, a subcontent's root content; none for files) and the level's own
# extras. The subimage level is the subcontents (`subcontent` is accepted as its name).
#
#   instance: ids, parents (cover storage file id), hashes (cover hash), path_ids (the cover's
#             path id, `instance_files.file_id`), paths (that path, full), file_counts (how
#             many images the instance has: the front's `file_count` property), image_hashes
#             (the hashes of all its images when it has several, else null)
#   file:     ids, hashes, sizes, kinds, path_ids, paths (lists per file, as /files/base)
#   subimage: ids, parents (root content id), hashes (the root's hash), parent_ids (the direct
#             parent: the root or another subcontent), labels, x0, y0, x1, y1 (fractions 0..1),
#             polygons (flat [x, y, …] fractions, or null)

LEVELS = ('instance', 'file', 'subimage')
_LEVEL_NAMES = {'subcontent': 'subimage'}


def http_level(level: str) -> str:
    """A level as these routes name it: `subcontent` is the subimage level."""
    return _LEVEL_NAMES.get(level, level)


class LevelError(ValueError):
    """Unknown level, or a property with no cells at that level."""


def _path_maker(a: Adapter):
    """(folder_id, name) → full path, as `Adapter._file_path`, without a dict per file."""
    sources = a.reader.file_sources()
    folders = a.reader.folders(sources)
    folder_paths = {fid: f['path'] for fid, f in folders.items()}
    dtypes = {fid: (sources.get(f['source_id']) or {}).get('dtype') for fid, f in folders.items()}
    bases = {fid: None if p is None else p.rstrip('/') + '/' for fid, p in folder_paths.items()}

    def path(folder_id, name):
        if name is None:
            return None
        if dtypes.get(folder_id) == 'iiif' and '://' in name:
            return name
        base = bases.get(folder_id)
        return None if base is None else base + name
    return path


# Every alive instance with its image list in order (cover first), one row per image; an
# instance without an image has one row of NULLs. The hash is the hex sha1 (NULL: dead content
# or another algorithm), as `Reader.content_hashes`.
_INSTANCE_ROWS_SQL = f"""
SELECT i.id, f.content_id, f.file_id,
       CASE WHEN length(c.hash) = 21 AND unicode(c.hash) = {codec.HASH_SHA1}
            THEN lower(hex(substr(c.hash, 2))) END
FROM instances i
LEFT JOIN instance_files f ON f.instance_id = i.id
LEFT JOIN contents c ON c.id = f.content_id AND c.deleted = 0
WHERE i.deleted = 0
ORDER BY i.id, f.position"""

# Every root content (a file of the file level), by id, with its hex sha1 as above.
_FILE_ROWS_SQL = f"""
SELECT id, CASE WHEN length(hash) = 21 AND unicode(hash) = {codec.HASH_SHA1}
                THEN lower(hex(substr(hash, 2))) END
FROM contents WHERE hash IS NOT NULL AND deleted = 0
ORDER BY id"""

_INSTANCE_ROW_KEYS = ('ids', 'parents', 'hashes', 'path_ids', 'file_counts', 'image_hashes')


def _instance_row_batches(a: Adapter, batch_size: int):
    """`instance_rows` of every instance, `batch_size` instances at a time, read in one ordered
    pass: the first batch is ready before the rest is read. Call it inside a snapshot."""
    out = {k: [] for k in _INSTANCE_ROW_KEYS}
    ids, parents, hashes, path_ids, counts, multi = (out[k] for k in _INSTANCE_ROW_KEYS)
    last = None
    for iid, content_id, file_id, hash_ in a.conn.execute(_INSTANCE_ROWS_SQL):
        if iid == last:
            # another image of the same instance
            counts[-1] += 1
            if multi[-1] is None:
                multi[-1] = [hashes[-1], hash_]
            else:
                multi[-1].append(hash_)
            continue
        if len(ids) >= batch_size:
            yield out
            out = {k: [] for k in _INSTANCE_ROW_KEYS}
            ids, parents, hashes, path_ids, counts, multi = (out[k] for k in _INSTANCE_ROW_KEYS)
        last = iid
        ids.append(iid)
        parents.append(content_id)
        hashes.append(hash_)
        path_ids.append(file_id)
        counts.append(0 if content_id is None else 1)
        multi.append(None)
    if ids:
        yield out


def _all_instance_rows(a: Adapter) -> dict:
    """`instance_rows` of every instance."""
    out = {k: [] for k in _INSTANCE_ROW_KEYS}
    for batch in _instance_row_batches(a, 1 << 30):
        out = batch
    return out


def instance_rows(a: Adapter, ids=None) -> dict:
    if ids is None:
        with a.snapshot():
            return _all_instance_rows(a)
    with a.snapshot():
        rows = a.reader.instances(ids=None if ids is None else sorted(ids))
        firsts = [r['contents'][0] if r['contents'] else (None, None) for r in rows]
        wanted = {f for r in rows for f, _p in r['contents'] if f is not None}
        # many contents: read every hash (one scan) rather than filter on a huge id list
        hashes = a.reader.content_hashes(None if len(wanted) > 10_000 else wanted)
    return {'ids': [r['id'] for r in rows],
            'parents': [f for f, _p in firsts],
            'hashes': [hashes.get(f) for f, _p in firsts],
            'path_ids': [p for _f, p in firsts],
            'file_counts': [len(r['contents']) for r in rows],
            # every image of an instance that has several, in order (cover first); null otherwise
            'image_hashes': [[hashes.get(f) for f, _p in r['contents']] if len(r['contents']) > 1 else None
                             for r in rows]}


def subimage_rows(a: Adapter, ids=None) -> dict:
    """The rows of the subimage level: the alive subcontents (`Reader.subcontents`)."""
    m = codec.COORD_MAX
    with a.snapshot():
        rows = a.reader.subcontents(ids=None if ids is None else sorted(ids))
        hashes = a.reader.content_hashes({r['root_id'] for r in rows})
    return {'ids': [r['id'] for r in rows],
            'parents': [r['root_id'] for r in rows],
            'hashes': [hashes.get(r['root_id']) for r in rows],
            'parent_ids': [r['parent_id'] for r in rows],
            'labels': [r['label'] for r in rows],
            'x0': [r['x0'] / m for r in rows], 'y0': [r['y0'] / m for r in rows],
            'x1': [r['x1'] / m for r in rows], 'y1': [r['y1'] / m for r in rows],
            'polygons': [None if r['polygon'] is None else [c / m for c in r['polygon']] for r in rows]}


def level_rows(a: Adapter, level: str, ids=None) -> dict:
    level = http_level(level)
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
    level = http_level(level)
    if level == 'instance':
        # streamed as it is read: the first line leaves before the last row is read
        with a.snapshot():
            n = a.conn.execute("SELECT COUNT(*) FROM instances WHERE deleted = 0").fetchone()[0]
            first = True
            for line in _instance_row_batches(a, batch_size):
                if first:
                    line['total'] = n
                    line['level'] = level
                    first = False
                yield line
            if first:
                yield {**{k: [] for k in _INSTANCE_ROW_KEYS}, 'total': 0, 'level': level}
        return
    if level == 'file':
        # only what the front's row store keeps: ids and hashes (a file's sizes, kinds and
        # paths come with `/rows/file/rows`, per file); streamed as it is read
        with a.snapshot():
            n = live_count(a.conn, 'contents') - _subimage_count(a)
            line = {'ids': [], 'hashes': [], 'total': n, 'level': level}
            for cid, hash_ in a.conn.execute(_FILE_ROWS_SQL):
                line['ids'].append(cid)
                line['hashes'].append(hash_)
                if len(line['ids']) >= batch_size:
                    yield line
                    line = {'ids': [], 'hashes': []}
            if line['ids'] or 'total' in line:
                yield line
        return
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
    file's first path); subimage: the user file properties and the file sets (a subcontent's
    own cells)."""
    level = http_level(level)
    key = prop['system_key']
    if level == 'instance':
        return prop['mode'] != MODE_FILE
    if level == 'file':
        if key in _INSTANCE_SYSTEM_KEYS:
            return False
        return key in ('sha1', *_FILE_SYSTEM_KEYS) or prop['mode'] == MODE_FILE
    if level == 'subimage':
        return prop['mode'] == MODE_FILE and key is None
    raise LevelError(f"unknown level {level!r}")


def _checked_prop(a: Adapter, level: str, prop_id: int) -> dict:
    level = http_level(level)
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
    level = http_level(level)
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
        col = a.reader.load_column(prop_id, rows=None if ids is None else list(ids), level=LEVEL_SUBCONTENT)
        return list(col.ids), api_values(col.dtype, col.values)


def rows_column_lines(a: Adapter, level: str, prop_id: int, batch_size: int = _STREAM_BATCH):
    """`GET /rows/{level}/column/{prop_id}` lines `{property_id, ids, values, total}` (values
    as JSON strings, as the other column routes; `total` on the first line); one empty line
    for an empty column."""
    ids, values = level_column(a, http_level(level), prop_id)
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
    level = http_level(level)
    table, cond = {'instance': ('instances', ''), 'file': ('contents', ' AND hash IS NOT NULL'),
                   'subimage': ('contents', ' AND hash IS NULL')}[level]
    return {r[0] for r in a.conn.execute(
        f"SELECT id FROM {table} WHERE deleted = 0 AND id IN (SELECT value FROM json_each(?)){cond}",
        (json.dumps(sorted({int(i) for i in ids})),))}


def _level_tables():
    from panoptic.core.databases.layout3.table_ids import (
        CONTENT_TAG_VALUES, CONTENT_VALUES, INSTANCE_TAG_VALUES, INSTANCE_VALUES, INSTANCES,
    )
    # level -> (row table id, key index of the row id in its delete tuple, value table, tag table)
    return {'instance': (INSTANCES, 1, INSTANCE_VALUES, INSTANCE_TAG_VALUES),
            'file': (CONTENTS, 1, CONTENT_VALUES, CONTENT_TAG_VALUES),
            'subimage': (CONTENTS, 1, CONTENT_VALUES, CONTENT_TAG_VALUES)}


def level_delta(a: Adapter, level: str, ch) -> dict:
    """The part of a delta for one level, from `ch` (`Reader.changes_since`, read in the
    same snapshot): rows created or changed (whole, the base shape), `removed` (row ids
    deleted), `values` (`[{property_id, ids, values}]`, values as JSON strings) and
    `empty_values` (`[{property_id, id}]`, cells cleared). A touched cell is re-read whole, so
    a tag cell comes as its full current value. Properties hidden from the front are left
    out."""
    level = http_level(level)
    row_table, row_k, vt, tt = _level_tables()[level]
    since = ch.since
    # rows
    if level == 'instance':
        changed = {r['id'] for r in ch.instances}
    elif level == 'file':
        changed = {r[0] for r in a.conn.execute(
            "SELECT id FROM contents WHERE sequence > ? AND hash IS NOT NULL AND deleted = 0", (since,))}
        changed |= {r['content_id'] for r in ch.files}
    else:
        changed = {r['id'] for r in ch.subcontents}
    dead = {t[row_k] for t in ch.dead_rows if t[0] == row_table}
    if dead:   # the content ids of the other content level are not rows of this one
        dead &= _of_content_level(a, level, dead)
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
    for table_id, k1, k2, _k3, _s in ch.dead_rows:
        if table_id in (vt, tt):
            touched.setdefault(k1, set()).add(k2)
    if level != 'instance' and touched:   # the cells of this content level only
        mine = _of_content_level(a, level, set().union(*touched.values()))
        touched = {pid: rows & mine for pid, rows in touched.items() if rows & mine}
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


def _of_content_level(a: Adapter, level: str, ids) -> set:
    """The content ids among `ids` of the level, alive or dead: a subcontent has a
    `content_zones` row (a register, kept while it is dead), a root content none."""
    import json
    zoned = {r[0] for r in a.conn.execute(
        "SELECT content_id FROM content_zones WHERE content_id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(int(i) for i in ids)),))}
    return zoned if level == 'subimage' else set(ids) - zoned


def levels_delta(a: Adapter, levels, since: int) -> dict:
    """`{level: level_delta}` for the asked levels, in one snapshot."""
    levels = [http_level(lv) for lv in levels]
    for lv in levels:
        if lv not in LEVELS:
            raise LevelError(f"unknown level {lv!r}")
    with a.snapshot():
        ch = a.reader.changes_since(since)
        return {lv: level_delta(a, lv, ch) for lv in levels}


# ---------------------------------------------------------------------------------------------
# Per-level views: values by ids, counts, action context.

def level_values(a: Adapter, level: str, ids, prop_ids) -> dict:
    """`POST /rows/{level}/values`: `{row_id: {prop_id: value}}` for the asked rows; properties
    unknown or without cells at the level are skipped, rows without a value are left out."""
    out: dict = {}
    if not ids or not prop_ids:
        return out
    level = http_level(level)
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
    is counted once per folder however many of its paths are under it; a subcontent counts
    where its root content does."""
    level = http_level(level)
    if level not in ('file', 'subimage'):
        raise LevelError(f"unknown level {level!r}")
    weight = "1"
    if level == 'subimage':
        roots = {}
        for r in a.reader.subcontents():
            roots[r['root_id']] = roots.get(r['root_id'], 0) + 1
        a.conn.execute("CREATE TEMP TABLE IF NOT EXISTS subcontent_counts (id INTEGER PRIMARY KEY, n INTEGER)")
        a.conn.execute("DELETE FROM temp.subcontent_counts")
        a.conn.executemany("INSERT INTO temp.subcontent_counts VALUES (?, ?)", list(roots.items()))
        weight = "(SELECT n FROM temp.subcontent_counts s WHERE s.id = fa.content_id)"
    sql = f"""
        WITH RECURSIVE anc(folder_id, ancestor) AS (
            SELECT id, id FROM folders WHERE deleted = 0
            UNION SELECT anc.folder_id, f.parent FROM anc JOIN folders f ON f.id = anc.ancestor
                  WHERE f.parent IS NOT NULL AND f.deleted = 0),
        fa AS (SELECT DISTINCT anc.ancestor AS folder_id, p.content_id
               FROM files p JOIN anc ON anc.folder_id = p.folder_id WHERE p.deleted = 0)
        SELECT folder_id, SUM({weight}) FROM fa GROUP BY folder_id"""
    with a.snapshot():
        return {fid: n for fid, n in a.conn.execute(sql).fetchall() if n}


def tag_counts(a: Adapter, level: str, property_id: int | None = None) -> list[dict]:
    """`[{tag_id, count}]`: rows of the level (file or subimage) holding each tag, over the
    tag properties with cells at that level."""
    from panoptic.core.databases.layout3.adapter import TAG_DTYPES
    level = http_level(level)
    if level not in ('file', 'subimage'):
        raise LevelError(f"unknown level {level!r}")
    counts: dict[int, int] = {}
    with a.snapshot():
        for p in a.schema().properties.values():
            if p['dtype'] not in TAG_DTYPES or (property_id is not None and p['id'] != property_id):
                continue
            if p['system_key'] is not None or p['mode'] != MODE_FILE:
                continue
            col = a.reader.load_column(p['id'], level=LEVEL_FILE if level == 'file' else LEVEL_SUBCONTENT)
            for v in col.values:
                for t in (v if col.dtype == codec.MULTI_TAGS else (v,)):
                    counts[t] = counts.get(t, 0) + 1
    return [{'tag_id': t, 'count': n} for t, n in sorted(counts.items())]


def subimage_files(a: Adapter, ids) -> list[int]:
    """Root contents (files) of the subcontents `ids`, in order, distinct."""
    rows = a.reader.subcontents(ids=sorted({int(i) for i in ids}))
    parent = {r['id']: r['root_id'] for r in rows}
    return list(dict.fromkeys(parent[i] for i in ids if i in parent))
