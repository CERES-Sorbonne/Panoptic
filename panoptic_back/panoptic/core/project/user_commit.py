"""The change of a user (`POST /commit`), turned into changes of data.db.

The payload has these parts, all optional. A negative id is a new object, which the other parts can name.

- `property_groups`: `[{id, name}]`
- `properties`: `[{id, name, dtype, mode, property_group_id, tag_list_id}]`. The type, the mode and the tag
  list are set once. A new property with tags and no `tag_list_id` gets a list of its own.
- `tags`: `[{id, property_id, value, color, parents}]`. `property_id`: the property a new tag is for, set once.
- `instances`: `[{id, contents}]`
- `sources`: `[{id, name, root_url}]`, existing ones only
- `values`: `[{property_id, ids, values}]`; null clears a cell. The rows are instances or contents, as the
  mode of the property says.
- `add_tags`, `remove_tags`: `[{property_id, ids, tags}]`, the same tags for every row
- `merge_tags`: `[tag id, ...]`, alone in its commit: the others become the first
- `delete`, `restore`: `{part: [id, ...]}` for the parts of `TABLE_OF`. Deleting sources also deletes the
  contents whose files are only in the deleted sources, not in another alive source. Missing files are not
  deleted (they are only flagged by a scan), so their contents stay. Restoring a source alone does not restore
  its contents; undo brings both back. This is a soft delete: the permanent path is `source.delete`
  (scoped erase of the source and of its owned contents), retried by `source.purge`.

data.db checks everything else: a refused change writes nothing.
"""
from typing import Any, Callable

from panoptic.core.project import data_queries
from panoptic.panoptic_databases.data import codec
from panoptic.panoptic_databases.data.errors import WriteError
from panoptic.panoptic_databases.data.reader import Reader
from panoptic.panoptic_databases.data.table_ids import (
    CONTENTS, FILES, FILE_SOURCES, FOLDERS, INSTANCES, PROPERTIES, PROPERTY_GROUPS, TABLES, TAG_LISTS, TAGS,
)
from panoptic.panoptic_databases.data.writer import AddTags, Create, Delete, RemoveTags, Restore, Update, Value

TABLE_OF = {
    'instances': INSTANCES, 'contents': CONTENTS, 'properties': PROPERTIES, 'property_groups': PROPERTY_GROUPS,
    'tags': TAGS, 'tag_lists': TAG_LISTS, 'files': FILES, 'folders': FOLDERS, 'sources': FILE_SOURCES,
}
#: the parts that can hold new objects
_CREATED = ('property_groups', 'properties', 'tags', 'instances')
DTYPES_WITH_TAGS = frozenset({codec.TAG, codec.MULTI_TAGS, codec.WEIGHTED_MULTI_TAGS, codec.ZONES})
DEFAULT_COLOR = -1


class UserCommit:
    def __init__(self, reader: Reader, reserve: Callable[[str, int], range]):
        self.reader = reader
        self.reserve = reserve
        self.ids: dict[str, dict[int, int]] = {}   # part → the id given to each negative one

    def build(self, payload: dict) -> list:
        payload = {part: rows for part, rows in payload.items() if rows}
        if 'merge_tags' in payload:
            if len(payload) > 1:
                raise WriteError('merge_tags is a commit of its own')
            return merge_tags(self.reader, payload['merge_tags'])
        self._give_ids(payload)
        self.lists = {p['id']: p['tag_list_id'] for p in self.reader.properties().values()}
        changes: list = []
        changes += [self._row('property_groups', g) for g in payload.get('property_groups', ())]
        for prop in payload.get('properties', ()):
            changes += self._property(prop)
        changes += [self._tag(t) for t in payload.get('tags', ())]
        changes += [self._row('instances', i) for i in payload.get('instances', ())]
        for source in payload.get('sources', ()):
            changes.append(Update(FILE_SOURCES, source['id'], _without_id(source)))
        for column in payload.get('values', ()):
            changes += self._values(column)
        for part, change in (('add_tags', AddTags), ('remove_tags', RemoveTags)):
            for cells in payload.get(part, ()):
                pid, tags = self._id('properties', cells['property_id']), self._tag_ids(cells['tags'])
                changes += [change(pid, self._id('instances', i), tags) for i in cells['ids']]
        changes += self._deletes(payload.get('delete') or {})
        changes += [Restore(_table(part), i) for part, ids in (payload.get('restore') or {}).items()
                    for i in dict.fromkeys(ids)]
        return changes

    # --- Ids

    def _give_ids(self, payload: dict) -> None:
        for part in _CREATED:
            new = [row['id'] for row in payload.get(part, ()) if row['id'] < 0]
            if len(new) != len(set(new)):
                raise WriteError(f'{part}: two new objects have the same id')
            if new:
                self.ids[part] = dict(zip(new, self.reserve(TABLES[TABLE_OF[part]].table, len(new))))

    def _id(self, part: str, row_id: int | None) -> int | None:
        if row_id is None or row_id >= 0:
            return row_id
        given = self.ids.get(part, {}).get(row_id)
        if given is None:
            raise WriteError(f'{part}: nothing new in this commit has the id {row_id}')
        return given

    def _tag_ids(self, tags):
        """The ids of tags, or of pairs (tag, weight)."""
        return [(self._id('tags', t[0]), t[1]) if isinstance(t, (list, tuple)) else self._id('tags', t)
                for t in tags]

    # --- Parts

    def _row(self, part: str, row: dict) -> Create | Update:
        change = Create if row['id'] < 0 else Update
        return change(TABLE_OF[part], self._id(part, row['id']), _without_id(row))

    def _property(self, prop: dict) -> list:
        fields = _without_id(prop)
        if 'property_group_id' in fields:
            fields['property_group_id'] = self._id('property_groups', fields['property_group_id'])
        pid = self._id('properties', prop['id'])
        if prop['id'] >= 0:
            return [Update(PROPERTIES, pid, fields)]
        out = []
        if fields.get('dtype') in DTYPES_WITH_TAGS and fields.get('tag_list_id') is None:
            fields['tag_list_id'], = self.reserve('tag_lists', 1)
            out.append(Create(TAG_LISTS, fields['tag_list_id'], {'name': fields.get('name')}))
        self.lists[pid] = fields.get('tag_list_id')
        return [*out, Create(PROPERTIES, pid, fields)]

    def _tag(self, tag: dict) -> Create | Update:
        fields = _without_id(tag)
        pid = self._id('properties', fields.pop('property_id', None))
        if fields.get('parents') is not None:
            fields['parents'] = self._tag_ids(fields['parents'])
        else:
            fields.pop('parents', None)
        if tag['id'] >= 0:
            return Update(TAGS, tag['id'], fields)
        if self.lists.get(pid) is None:
            raise WriteError(f'tag {tag["id"]}: property {pid} has no tags')
        return Create(TAGS, self._id('tags', tag['id']),
                      {'color': DEFAULT_COLOR, 'parents': [], **fields, 'list_id': self.lists[pid]})

    def _values(self, column: dict) -> list:
        pid, ids, values = self._id('properties', column['property_id']), column['ids'], column['values']
        if len(ids) != len(values):
            raise WriteError(f'values of property {pid}: {len(ids)} ids for {len(values)} values')
        if self.lists.get(pid) is not None:
            values = [self._tagged(v) for v in values]
        return [Value(pid, self._id('instances', i), v) for i, v in zip(ids, values)]

    def _tagged(self, value: Any) -> Any:
        """The value of a cell with tags. Only a tag, or a list of tags, can name a new one."""
        if type(value) is int:
            return self._id('tags', value)
        if isinstance(value, list) and all(type(t) is int or _is_weighted(t) for t in value):
            return self._tag_ids(value) or None
        return value

    def _deletes(self, delete: dict) -> list:
        ids = {}
        for part, rows in delete.items():
            _table(part)
            if rows == 'all':
                if part != 'instances':
                    raise WriteError(f'delete: {part}: expected a list of ids')
                rows = [i['id'] for i in self.reader.instances()]
            ids[part] = list(dict.fromkeys(rows))
        if ids.get('properties'):
            # a list goes with the last property that uses it
            gone = set(ids['properties'])
            kept = {tag_list for pid, tag_list in self.lists.items() if pid not in gone}
            lists = {self.lists.get(pid) for pid in gone} - kept - {None}
            ids['tag_lists'] = list(dict.fromkeys([*ids.get('tag_lists', ()), *sorted(lists)]))
        if ids.get('sources'):
            # a content goes with its only source; missing files are alive rows, so a rescan keeps them
            only = data_queries.contents_only_in_sources(self.reader.conn, ids['sources'])
            if only:
                ids['contents'] = list(dict.fromkeys([*ids.get('contents', ()), *only]))
        return [Delete(TABLE_OF[part], i) for part, rows in ids.items() for i in rows]


def _is_weighted(value) -> bool:
    return isinstance(value, (list, tuple)) and len(value) == 2 and type(value[0]) is int


def _without_id(row: dict) -> dict:
    return {field: value for field, value in row.items() if field != 'id'}


def _table(part: str) -> int:
    if part not in TABLE_OF:
        raise WriteError(f'unknown part {part!r}')
    return TABLE_OF[part]


def merge_tags(reader: Reader, tag_ids: list[int]) -> list:
    """Make several tags of one list the first of them: it takes their cells, their labels in the zones, their
    children and their parents, then they are deleted."""
    ids = list(dict.fromkeys(tag_ids))
    if len(ids) < 2:
        raise WriteError('a merge needs at least 2 tags')
    tags = reader.tags()
    unknown = [i for i in ids if i not in tags]
    if unknown:
        raise WriteError(f'tags {unknown} do not exist')
    if len({tags[i]['list_id'] for i in ids}) != 1:
        raise WriteError('the tags to merge must be of one list')
    main, removed = ids[0], set(ids[1:])
    list_id = tags[main]['list_id']
    changes = _merged_parents(tags, ids)
    for prop in reader.properties().values():
        if prop['tag_list_id'] != list_id:
            continue
        column = reader.load_column(prop['id'])
        for row_id, value in zip(column.ids, column.values):
            new = _merged_cell(prop['dtype'], value, main, removed)
            if new is not None:
                change = Value if prop['dtype'] in (codec.TAG, codec.ZONES) else AddTags
                changes.append(change(prop['id'], row_id, new))
    return [*changes, *(Delete(TAGS, i) for i in ids[1:])]


def _merged_parents(tags: dict, ids: list[int]) -> list[Update]:
    main, removed = ids[0], set(ids[1:])
    parents = {i: list(dict.fromkeys(main if p in removed else p for p in t['parents'] or ()))
               for i, t in tags.items() if i not in removed}

    def leads_to_main(tag_id: int, seen: set) -> bool:
        if tag_id == main:
            return True
        if tag_id in seen:
            return False
        seen.add(tag_id)
        return any(leads_to_main(p, seen) for p in parents.get(tag_id, ()))

    parents[main] = []
    wanted = dict.fromkeys(p for i in ids for p in tags[i]['parents'] or () if p not in ids)
    # a parent now below the first tag would close a loop
    parents[main] = [p for p in wanted if not leads_to_main(p, set())]
    return [Update(TAGS, i, {'parents': p}) for i, p in parents.items() if p != list(tags[i]['parents'] or ())]


def _merged_cell(dtype: str, value, main: int, removed: set):
    """What to write in a cell so that it has `main` in place of `removed`, None when it has none of them."""
    if dtype == codec.TAG:
        return main if value in removed else None
    if dtype == codec.MULTI_TAGS:
        return [main] if removed.intersection(value) else None
    if dtype == codec.WEIGHTED_MULTI_TAGS:
        return [(main, _heaviest(value, main, removed))] if any(t in removed for t, _w in value) else None
    if not any(t in removed for zone in value for t, _w in zone[5] or ()):
        return None
    out = []
    for *zone, labels in value:
        if any(t in removed for t, _w in labels or ()):
            labels = [[main, _heaviest(labels, main, removed)],
                      *([t, w] for t, w in labels if t != main and t not in removed)]
        out.append([*zone, labels])
    return out


def _heaviest(labels, main: int, removed: set) -> float:
    return max(w for t, w in labels if t == main or t in removed)
