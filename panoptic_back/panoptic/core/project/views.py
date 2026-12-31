"""What the clients read of data.db, as JSON values.

The names are those of the contract. The rows of a project are of four kinds:

- `instance`: `{ids, offsets, content_ids}`; the contents of `ids[k]` are `content_ids[offsets[k]:offsets[k + 1]]`
- `content`: `{ids, hashes}`, the images. A subcontent is not among them
- `subcontent`: `{ids, parent_ids, boxes, polygons, infos}`
- `file`: `{ids, folder_ids, content_ids, names, created_at}`

A value is as stored: a date in unix ms, a checkbox true or false, tags as a list of ids, weighted tags as
`[id, weight]` pairs."""
from typing import Any, Iterator

from panoptic.panoptic_databases.data import codec
from panoptic.panoptic_databases.data.reader import Changes, Reader
from panoptic.panoptic_databases.data.table_ids import (
    CONTENTS, FILES, FILE_SOURCES, FOLDERS, INSTANCES, PROPERTIES, PROPERTY_GROUPS, TAG_LISTS, TAGS,
    VALUE_TABLE_IDS,
)

KINDS = ('instance', 'content', 'subcontent', 'file')
#: rows of one line of a streamed answer
CHUNK = 50_000

_SMALL = {'property_groups': PROPERTY_GROUPS, 'properties': PROPERTIES, 'tag_lists': TAG_LISTS, 'tags': TAGS,
          'file_sources': FILE_SOURCES}


def _rows(table: dict[int, dict]) -> list[dict]:
    return [{k: v for k, v in row.items() if k != 'sequence'} for row in table.values()]


def state(reader: Reader) -> dict:
    """The structure of the project, without its rows and values."""
    with reader.snapshot() as sequence:
        sources = reader.file_sources()
        return {
            'sequence': sequence,
            'file_sources': _rows(sources),
            'folders': _rows(reader.folders(sources)),
            'property_groups': _rows(reader.property_groups()),
            'properties': _rows(reader.properties()),
            'tag_lists': _rows(reader.tag_lists()),
            'tags': _rows(reader.tags()),
        }


# --- Rows

def _instances(rows: list[dict]) -> dict:
    out = {'ids': [], 'offsets': [0], 'content_ids': []}
    for r in rows:
        out['ids'].append(r['id'])
        out['content_ids'] += r['contents']
        out['offsets'].append(len(out['content_ids']))
    return out


def _subcontents(rows: list[dict]) -> dict:
    return {'ids': [r['id'] for r in rows], 'parent_ids': [r['parent_id'] for r in rows],
            'boxes': [[r['x0'], r['y0'], r['x1'], r['y1']] for r in rows],
            'polygons': [r['polygon'] for r in rows], 'infos': [r['info'] for r in rows]}


def _files(rows: list[dict]) -> dict:
    return {'ids': [r['id'] for r in rows], 'folder_ids': [r['folder_id'] for r in rows],
            'content_ids': [r['content_id'] for r in rows], 'names': [r['name'] for r in rows],
            'created_at': [r['created_at'] for r in rows]}


def _contents(hashes: dict[int, str], sub_ids: set[int]) -> dict:
    ids = [i for i in hashes if i not in sub_ids]
    return {'ids': ids, 'hashes': [hashes[i] for i in ids]}


def rows(reader: Reader, kind: str, ids=None) -> dict:
    """The rows of a kind, those of `ids` when given; an unknown id is left out."""
    with reader.snapshot():
        if kind == 'instance':
            return _instances(reader.instances(ids=ids))
        if kind == 'content':
            hashes = reader.content_hashes(ids)
            return _contents(hashes, {r['id'] for r in reader.subcontents(ids=ids)})
        if kind == 'subcontent':
            return _subcontents(reader.subcontents(ids=ids))
        if kind == 'file':
            return _files(reader.files(ids=ids))
    raise ValueError(f'unknown kind of rows {kind!r}')


def row_lines(reader: Reader, kind: str) -> Iterator[dict]:
    """Every row of a kind: `{kind, sequence, count}`, then the rows by parts."""
    with reader.snapshot() as sequence:
        every = rows(reader, kind)
        n = len(every['ids'])
        yield {'kind': kind, 'sequence': sequence, 'count': n}
        for start in range(0, n, CHUNK):
            yield _part(every, start, min(start + CHUNK, n))


def _part(every: dict, start: int, end: int) -> dict:
    if 'offsets' not in every:
        return {name: column[start:end] for name, column in every.items()}
    offsets = every['offsets'][start:end + 1]
    return {'ids': every['ids'][start:end], 'offsets': [o - offsets[0] for o in offsets],
            'content_ids': every['content_ids'][offsets[0]:offsets[-1]]}


# --- Values

def _shown(dtype: str, values: list) -> list:
    return [None if v is None else bool(v) for v in values] if dtype == codec.CHECKBOX else values


def column_lines(reader: Reader, property_id: int) -> Iterator[dict]:
    """The cells of a property: `{property_id, sequence, count}`, then `{ids, values}` by parts. The rows are
    instances or contents, as the mode of the property says."""
    with reader.snapshot() as sequence:
        column = reader.load_column(property_id)
        values = _shown(column.dtype, column.values)
        yield {'property_id': property_id, 'sequence': sequence, 'count': len(column.ids)}
        for start in range(0, len(column.ids), CHUNK):
            yield {'ids': column.ids[start:start + CHUNK], 'values': values[start:start + CHUNK]}


def values(reader: Reader, property_ids: list[int], ids: list[int]) -> list[dict]:
    """`[{property_id, ids, values}]`, the cells of some rows."""
    with reader.snapshot():
        out = []
        for pid in property_ids:
            column = reader.load_column(pid, rows=ids)
            out.append({'property_id': pid, 'ids': column.ids, 'values': _shown(column.dtype, column.values)})
        return out


# --- Changes

def delta(reader: Reader, since: int) -> dict:
    """What a client at `since` must change: `{reset: true}` to load everything again, else `{sequence, rows,
    deleted, values}` and each part of `state` that changed, whole.

    `deleted`: `{kind: ids}`, applied first. In `values`, null clears a cell. What goes with something deleted is not
    told: the values of a row or of a property, and a tag in the cells that hold it."""
    with reader.snapshot() as sequence:
        changes = reader.changes_since(since)
        if changes is None:
            return {'reset': True, 'sequence': sequence}
        out: dict[str, Any] = {'reset': False, 'sequence': changes.sequence}
        dead: dict[int, list[int]] = {}
        for table_id, k1, _k2, _tag, _seq in changes.dead_rows:
            dead.setdefault(table_id, []).append(k1)
        for part, table_id in _SMALL.items():
            if part in changes.small:
                out[part] = _rows(changes.small[part])
        if changes.folders or FOLDERS in dead or 'file_sources' in out:
            out['folders'] = _rows(reader.folders())
        sub_ids = {r['id'] for r in changes.subcontents}
        contents = [r['id'] for r in changes.contents]
        out['rows'] = _not_empty({
            'instance': _instances(changes.instances),
            'content': _contents(reader.content_hashes(contents) if contents else {}, sub_ids),
            'subcontent': _subcontents(changes.subcontents),
            'file': _files(changes.files),
        })
        out['deleted'] = {kind: dead[table_id] for kind, table_id in
                          (('instance', INSTANCES), ('content', CONTENTS), ('file', FILES)) if table_id in dead}
        out['values'] = _changed_values(reader, changes)
        return out


def _not_empty(kinds: dict[str, dict]) -> dict:
    return {kind: table for kind, table in kinds.items() if table['ids']}


def _changed_values(reader: Reader, changes: Changes) -> list[dict]:
    cells: dict[int, dict[int, Any]] = {}
    for table_id, k1, k2, _tag, _seq in changes.dead_rows:
        if table_id in VALUE_TABLE_IDS:
            cells.setdefault(k1, {})[k2] = None
    for table in changes.values.values():
        for pid, row_id, value, _seq in table:
            cells.setdefault(pid, {})[row_id] = value
    for (_table_id, pid, row_id), tags in changes.tag_cells.items():
        cells.setdefault(pid, {})[row_id] = tags or None
    properties = reader.properties()
    return [{'property_id': pid, 'ids': list(column), 'values': _shown(properties[pid]['dtype'], list(column.values()))}
            for pid, column in cells.items() if pid in properties]
