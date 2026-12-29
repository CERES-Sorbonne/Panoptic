"""The rows and values of a project, by level: one shape for instances, files and subimages.

- `instance`: `ids`, `parents` (the cover content), `hashes` (its hex sha1), `path_ids` (the file
  its path, name and folder come from, `Reader.shown_files`), `file_counts` (how many images it
  has), `image_ids` (all of them when it has several, else null);
- `file`: a root content (`contents.id`, one per hash), with or without an instance or a path:
  `ids`, `hashes`, `sizes`, `kinds`, `path_ids`, `paths` (lists per file, by path id);
- `subimage`: a subcontent, a region of a file: `ids`, `parents` (the file), `hashes` (the
  file's), `parent_ids` (the direct parent: the file or another subimage), `labels`, `x0`, `y0`,
  `x1`, `y1` (fractions 0..1), `polygons` (flat [x, y, ...] fractions, or null).

A property of mode `id` has cells at the instance level, one of mode `sha1` at the two others.
The computed system properties have cells at the level they are read at (`property_applies`).

Not in `panoptic_datadb` on purpose: that package is copied to the plugin SDK, this one is not.
"""
from __future__ import annotations

import json

from panoptic_datadb import codec
from panoptic_datadb.reader import live_count
from panoptic.core.databases.datadb.api import Adapter
from panoptic_datadb.adapter import TAG_DTYPES, _FILE_SYSTEM_KEYS, api_values, covers
from panoptic_datadb.table_ids import (
    CONTENTS, CONTENT_TAG_VALUES, CONTENT_VALUES, INSTANCES, INSTANCE_TAG_VALUES, INSTANCE_VALUES,
    LEVEL_FILE, LEVEL_SUBCONTENT, MODE_FILE, TABLES,
)

_STREAM_BATCH = 10_000

# system properties of an instance: no value at the file level
_INSTANCE_SYSTEM_KEYS = frozenset({'id', 'file_id'})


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
    return " WHERE id IN (SELECT value FROM json_each(?))", (json.dumps([int(i) for i in ids]),)


def _all_file_rows(a: Adapter) -> dict:
    """`file_rows` of every root content, without a dict per path."""
    conn = a.conn
    rows = conn.execute("SELECT id, kind, hash, size FROM contents WHERE hash IS NOT NULL "
                        "AND deleted = 0 ORDER BY id").fetchall()
    path = _path_maker(a)
    by_content: dict[int, list] = {}
    for fid, content_id, folder_id, name in conn.execute(
            "SELECT id, content_id, folder_id, name FROM files WHERE deleted = 0 ORDER BY id"):
        entry = (fid, path(folder_id, name))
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
        hashes.append(_hex(blob))
        sizes.append(size)
        kinds.append(kind)
        path_ids.append([e[0] for e in ps])
        paths.append([e[1] for e in ps])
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
        ps = by_content.get(cid, [])   # by id
        out['hashes'].append(_hex(blob))
        out['sizes'].append(size)
        out['kinds'].append(kind)
        out['path_ids'].append([p['id'] for p in ps])
        out['paths'].append([Adapter._file_path(p, folder_paths, dtypes) for p in ps])
    return out


def file_column(a: Adapter, prop_id: int, content_ids=None) -> tuple[list, list]:
    """(file ids, API values) of a file property, for every file holding a value (or among
    `content_ids`). System properties: `sha1` and the path ones (`path`, `name`, `folder`,
    `created_at`, from the file's first path) are computed; `width`, `height`, `format` are
    plain file values. Raises `KeyError` for an unknown property, `LevelError` for an
    instance one."""
    with a.snapshot():
        prop = a._property(prop_id)
        if prop is None:
            raise KeyError(prop_id)
        key = prop['system_key']
        if key in _INSTANCE_SYSTEM_KEYS or (key is None and prop['mode'] != MODE_FILE):
            raise LevelError(f"property {prop_id} is an instance property")
        if key == 'sha1':
            hashes = a.reader.content_hashes(content_ids)
            ids = sorted(hashes)
            return ids, [hashes[i] for i in ids]
        if key in _FILE_SYSTEM_KEYS:
            if content_ids is None:
                content_ids = [r[0] for r in a.conn.execute(
                    "SELECT DISTINCT content_id FROM files WHERE deleted = 0")]
            first = a.reader.first_files(content_ids)
            values = a.file_system_values(key, list(first.values())) if first else {}
            ids = sorted(first)
            return ids, [values.get(first[i]) for i in ids]
        if prop['mode'] != MODE_FILE:
            raise LevelError(f"property {prop_id} is an instance property")
        col = a.reader.load_column(prop_id, rows=None if content_ids is None else list(content_ids))
        return list(col.ids), api_values(col.dtype, col.values)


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


# --- rows by level ---------------------------------------------------------------------------

LEVELS = ('instance', 'file', 'subimage')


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

_INSTANCE_ROW_KEYS = ('ids', 'parents', 'hashes', 'path_ids', 'file_counts', 'image_ids')


def _instance_row_batches(a: Adapter, batch_size: int):
    """`instance_rows` of every instance, `batch_size` instances at a time, read in one ordered
    pass: the first batch is ready before the rest is read. Call it inside a snapshot."""
    dead = a.reader.dead_files()

    def shown(rows: dict) -> dict:
        rows['path_ids'] = [f for _c, f in a.reader.shown_files(zip(rows['parents'], rows['path_ids']), dead)]
        return rows
    out = {k: [] for k in _INSTANCE_ROW_KEYS}
    ids, parents, hashes, path_ids, counts, multi = (out[k] for k in _INSTANCE_ROW_KEYS)
    last = None
    for iid, content_id, file_id, hash_ in a.conn.execute(_INSTANCE_ROWS_SQL):
        if iid == last:
            # another image of the same instance
            counts[-1] += 1
            if multi[-1] is None:
                multi[-1] = [parents[-1], content_id]
            else:
                multi[-1].append(content_id)
            continue
        if len(ids) >= batch_size:
            yield shown(out)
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
        yield shown(out)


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
        firsts = covers(a.reader, rows)
        wanted = {f for r in rows for f, _p in r['contents'] if f is not None}
        # many contents: read every hash (one scan) rather than filter on a huge id list
        hashes = a.reader.content_hashes(None if len(wanted) > 10_000 else wanted)
    return {'ids': [r['id'] for r in rows],
            'parents': [f for f, _p in firsts],
            'hashes': [hashes.get(f) for f, _p in firsts],
            'path_ids': [p for _f, p in firsts],
            'file_counts': [len(r['contents']) for r in rows],
            # every image of an instance that has several, in order (cover first); null otherwise
            'image_ids': [[f for f, _p in r['contents']] if len(r['contents']) > 1 else None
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
    if level == 'instance':
        return instance_rows(a, ids)
    if level == 'file':
        return file_rows(a, None if ids is None else sorted(ids))
    if level == 'subimage':
        return subimage_rows(a, ids)
    raise LevelError(f"unknown level {level!r}")


def rows_base_lines(a: Adapter, level: str, batch_size: int = _STREAM_BATCH):
    """`GET /rows/{level}` lines, `total` and `level` on the first; one line with empty arrays when
    the level has no row."""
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
        col = a.reader.load_column(prop_id, rows=None if ids is None else list(ids), level=LEVEL_SUBCONTENT)
        return list(col.ids), api_values(col.dtype, col.values)


def rows_column_lines(a: Adapter, level: str, prop_id: int, batch_size: int = _STREAM_BATCH):
    """`GET /rows/{level}/column/{prop_id}` lines `{property_id, ids, values}`, `total` on
    the first; one empty line for an empty column."""
    ids, values = level_column(a, level, prop_id)
    n = len(ids)
    for start in range(0, max(n, 1), batch_size):
        line = {'property_id': prop_id, 'ids': ids[start:start + batch_size],
                'values': values[start:start + batch_size]}
        if start == 0:
            line['total'] = n
        yield line


def level_exists(a: Adapter, level: str, ids) -> set:
    """The ids among `ids` that are rows of the level."""
    table, cond = {'instance': ('instances', ''), 'file': ('contents', ' AND hash IS NOT NULL'),
                   'subimage': ('contents', ' AND hash IS NULL')}[level]
    return {r[0] for r in a.conn.execute(
        f"SELECT id FROM {table} WHERE deleted = 0 AND id IN (SELECT value FROM json_each(?)){cond}",
        (json.dumps(sorted({int(i) for i in ids})),))}


def _level_tables():
    """level -> (row table, value table, tag table)."""
    return {'instance': (INSTANCES, INSTANCE_VALUES, INSTANCE_TAG_VALUES),
            'file': (CONTENTS, CONTENT_VALUES, CONTENT_TAG_VALUES),
            'subimage': (CONTENTS, CONTENT_VALUES, CONTENT_TAG_VALUES)}


def cells_of_tags(a: Adapter, level: str, tag_ids) -> dict[int, set]:
    """`{property id: row ids}` of the cells of alive properties holding one of `tag_ids`, dead tags
    included: their rows stay, hidden."""
    if not tag_ids:
        return {}
    _rows, values, tag_values = _level_tables()[level]
    ids = json.dumps(sorted(tag_ids))
    out: dict[int, set] = {}
    info = TABLES[tag_values]
    for pid, row_id in a.conn.execute(
            f"SELECT property_id, {info.keys[1]} FROM {info.table} WHERE tag_id IN "
            "(SELECT value FROM json_each(?)) AND deleted = 0", (ids,)):
        out.setdefault(pid, set()).add(row_id)
    info = TABLES[values]
    for pid, prop in a.schema().properties.items():
        if prop['dtype'] == codec.TAG:
            found = {r[0] for r in a.conn.execute(
                f"SELECT {info.keys[1]} FROM {info.table} WHERE property_id = ? AND value IN "
                "(SELECT value FROM json_each(?)) AND deleted = 0", (pid, ids))}
            if found:
                out[pid] = found
    return out


def level_delta(a: Adapter, level: str, ch, dead_tags, moved_contents, prop_ids=None) -> dict:
    """What a client of one level must change, from `ch` (`Reader.changes_since`, read in the same
    snapshot): the rows written, whole, in the shape of the level; `deleted`, row ids;
    `values`, the cells touched as `[{property_id, ids, values}]`, read again whole, null for a
    cell now empty (`prop_ids`: of these properties only).

    A row also changes through another one: `moved_contents` are the contents with a path written
    or deleted (their files and the instances showing them), `dead_tags` the tags that left every
    cell holding them."""
    if level not in LEVELS:
        raise LevelError(f"unknown level {level!r}")
    row_table, value_table, tag_table = _level_tables()[level]
    if level == 'instance':
        changed = {r['id'] for r in ch.instances}
        if moved_contents:
            changed |= {r['id'] for r in a.reader.instances(content_ids=moved_contents)}
    elif level == 'file':
        changed = {r['id'] for r in ch.contents if r['hash'] is not None} | moved_contents
    else:
        changed = {r['id'] for r in ch.subcontents}
    dead = {t[1] for t in ch.dead_rows if t[0] == row_table}
    if dead:   # the content ids of the other content level are not rows of this one
        dead &= _of_content_level(a, level, dead)
    deleted = dead - level_exists(a, level, dead) if dead else set()
    out = level_rows(a, level, sorted(changed)) if changed else {'ids': []}
    out['deleted'] = sorted(deleted)

    touched = cells_of_tags(a, level, dead_tags)
    for pid, row_id, _v, _s in ch.values.get(value_table, ()):
        touched.setdefault(pid, set()).add(row_id)
    for (table_id, pid, row_id) in ch.tag_cells:
        if table_id == tag_table:
            touched.setdefault(pid, set()).add(row_id)
    for table_id, k1, k2, _k3, _s in ch.dead_rows:
        if table_id in (value_table, tag_table):
            touched.setdefault(k1, set()).add(k2)
    if prop_ids is not None:
        touched = {pid: rows for pid, rows in touched.items() if pid in prop_ids}
    if level != 'instance' and touched:   # the cells of this content level only
        mine = _of_content_level(a, level, set().union(*touched.values()))
        touched = {pid: rows & mine for pid, rows in touched.items() if rows & mine}
    hidden = set() if a.show_hidden else a.schema().hidden_properties
    out['values'] = []
    for pid in sorted(touched):
        prop = a._property(pid)
        rows = sorted(touched[pid] - deleted)
        if prop is None or pid in hidden or not property_applies(prop, level) or not rows:
            continue
        cells = dict.fromkeys(rows)
        cells.update(zip(*level_column(a, level, pid, rows)))
        out['values'].append({'property_id': pid, 'ids': list(cells), 'values': list(cells.values())})
    return out


def _of_content_level(a: Adapter, level: str, ids) -> set:
    """The content ids among `ids` of the level, alive or dead: a subcontent has a
    `content_zones` row (a register, kept while it is dead), a root content none."""
    zoned = {r[0] for r in a.conn.execute(
        "SELECT content_id FROM content_zones WHERE content_id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(int(i) for i in ids)),))}
    return zoned if level == 'subimage' else set(ids) - zoned


# ---------------------------------------------------------------------------------------------
# Per-level views: values by ids, counts, action context.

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
            except (KeyError, LevelError):
                continue
            for rid, v in zip(row_ids, values):
                out.setdefault(rid, {})[pid] = v
    return out


def folder_counts(a: Adapter, level: str) -> dict[int, int]:
    """`{folder_id: rows under it}`, parents included. A file
    is counted once per folder however many of its paths are under it; a subcontent counts
    where its root content does."""
    if level not in LEVELS:
        raise LevelError(f"unknown level {level!r}")
    if level == 'instance':
        return a.count_instances_per_folder()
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
    """`[{tag_id, count}]`: rows of the level holding each tag, over the tag properties with cells
    at that level."""
    if level not in LEVELS:
        raise LevelError(f"unknown level {level!r}")
    counts: dict[int, int] = {}
    with a.snapshot():
        for p in a.schema().properties.values():
            if p['dtype'] not in TAG_DTYPES or (property_id is not None and p['id'] != property_id):
                continue
            if p['system_key'] is not None or not property_applies(p, level):
                continue
            if level == 'instance':
                for t, n in a.reader.tag_counts(p['id']).items():
                    counts[t] = counts.get(t, 0) + n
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
