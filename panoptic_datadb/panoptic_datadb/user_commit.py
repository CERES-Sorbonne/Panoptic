"""The write of a user: `POST /commit`, the one way a client changes data.db.

`ApiWriter.commit(payload)` turns the payload into the writer changes of one commit. It is called
inside the transaction that writes them: every rule below is checked on the state the commit
applies to, so nothing can change between a check and its write, and a refusal writes nothing.

    {
      "property_groups": [{"id", "name"}],
      "properties":      [{"id", "name", "dtype", "mode", "property_group_id"}],
      "tags":            [{"id", "property_id", "value", "parents", "color"}],
      "instances":       [{"id", "file_ids"}],
      "values":          [{"property_id", "level", "ids", "values"}],
      "merge_tags":      [tag, tag, ...],
      "delete":          {"instances", "properties", "tags", "property_groups", "folders",
                          "file_sources"}
    }

Every part may be left out.

- Ids. A negative id names a new row, here and in the rest of the payload; the answer maps it to
  its real id. An id of 0 or more names a row that exists: `NotFoundError` otherwise.
- Fields. A new property needs `name`, `dtype` and `mode` (`id`: one value per instance, `sha1`:
  one per file), a new tag `property_id` and `value`. An existing row keeps the fields left out.
  `dtype`, `mode` and a tag's property never change.
- `parents` is the whole list. The deleted parents a tag still names are kept: the client does not
  see them, and an undo of their delete brings the links back.
- `instances` are new ones only: `file_ids` are the files (contents) each holds, cover first.
- `values` is one column of cells: `values[i]` goes to the row `ids[i]` of `level` (`instance`,
  `file`, `subimage`), None clears it. It is the shape `/delta` gives them in.
- `merge_tags`: the first tag replaces the others in every cell of every level and as a parent,
  takes their parents, and the others are deleted. A cell only gains the first tag: an edit of its
  other tags made by someone else stays. It is a commit of its own, without another part.
- `delete` takes what depends on a row with it (`Writer.remove`). `"instances": "all"` is every
  instance.
- `ReadOnlyError`: a property Panoptic computes, or whose owner declared it read-only (a plugin,
  an import), keeps its fields, its tags and its values. The second kind can be deleted whole.
- What a client is not shown (`adapter.front_hidden`) does not exist here.
"""
from __future__ import annotations

from panoptic_datadb import codec
from panoptic_datadb.adapter import STORED_MODE, Adapter, _Schema
from panoptic_datadb.errors import NotFoundError, ReadOnlyError, WriteError
from panoptic_datadb.plugin_api import level_of, value_changes
from panoptic_datadb.table_ids import (
    FILE_SOURCES, FOLDERS, INSTANCES, LEVEL_FILE, LEVEL_INSTANCE, LEVEL_SUBCONTENT,
    MODE_LEVELS, PROPERTIES, PROPERTY_GROUPS, TAGS, TAG_LISTS,
)
from panoptic_datadb.writer import Create, Delete, TagRow, Update, Value, ids_json

#: the dtypes a user may give a property
USER_DTYPES = codec.VALUE_DTYPES | {codec.MULTI_TAGS}
TAG_DTYPES = frozenset({codec.TAG, codec.MULTI_TAGS})
DEFAULT_COLOR = -1

PARTS = ('property_groups', 'properties', 'tags', 'instances', 'values', 'merge_tags', 'delete')
#: the parts whose rows have ids, and their tables: the answer's `ids` has one map for each
ROW_PARTS = {'property_groups': PROPERTY_GROUPS, 'properties': PROPERTIES, 'tags': TAGS,
             'instances': INSTANCES}
DELETE_PARTS = {'instances': INSTANCES, 'properties': PROPERTIES, 'tags': TAGS,
                'property_groups': PROPERTY_GROUPS, 'folders': FOLDERS, 'file_sources': FILE_SOURCES}

_ALIVE_ROWS = {
    INSTANCES: "SELECT id FROM instances WHERE deleted = 0",
    FOLDERS: "SELECT id FROM folders WHERE deleted = 0",
    FILE_SOURCES: "SELECT id FROM file_sources WHERE deleted = 0",
    LEVEL_INSTANCE: "SELECT id FROM instances WHERE deleted = 0",
    LEVEL_FILE: "SELECT id FROM contents WHERE deleted = 0 AND hash IS NOT NULL",
    LEVEL_SUBCONTENT: "SELECT id FROM contents WHERE deleted = 0 AND hash IS NULL",
}


def _is_new(row_id) -> bool:
    return row_id < 0


class UserCommit:
    """The changes of one payload. Made and used inside its write transaction."""

    def __init__(self, adapter: Adapter, payload: dict):
        unknown = set(payload) - set(PARTS)
        if unknown:
            raise WriteError(f"unknown parts: {sorted(unknown)}")
        self.payload = {part: rows for part, rows in payload.items() if rows}
        self.reader = adapter.reader
        self.schema = _Schema(self.reader, show_hidden=False)
        self.new_properties: dict[int, dict] = {}   # placeholder -> {id, dtype, mode, tag_list_id}
        self.changes: list = []

    def build(self) -> list:
        """The writer changes, new rows named by their placeholders (`placeholders.resolve`)."""
        if 'merge_tags' in self.payload:
            if len(self.payload) > 1:
                raise WriteError("merge_tags is a commit of its own")
            self._merge_tags(self.payload['merge_tags'])
            return self.changes
        for part in ROW_PARTS:
            new = [r['id'] for r in self._rows(part) if _is_new(r['id'])]
            if len(new) != len(set(new)):
                raise WriteError(f"{part}: two new rows have the same id")
        for group in self._rows('property_groups'):
            self._property_group(group)
        for prop in self._rows('properties'):
            self._property(prop)
        for tag in self._rows('tags'):
            self._tag(tag)
        self._instances(self._rows('instances'))
        for column in self._rows('values'):
            self._values(column)
        self._delete(self.payload.get('delete') or {})
        return self.changes

    def _rows(self, part: str) -> list:
        return self.payload.get(part) or []

    # --- rules shared by the parts -----------------------------------------------------------

    def _stored_property(self, pid: int) -> dict:
        prop = self.schema.properties.get(pid)
        if prop is None:
            raise NotFoundError('property', [pid])
        return prop

    def _writable_property(self, pid: int) -> dict:
        """A property of the payload or of the project whose fields, tags and values can change."""
        if _is_new(pid):
            if pid not in self.new_properties:
                raise WriteError(f"property {pid}: no new property of this commit has this id")
            return self.new_properties[pid]
        prop = self._stored_property(pid)
        if prop['system_key'] or prop['access'] == 'read':
            raise ReadOnlyError(f"property {pid} ({prop['name']}) is read-only")
        return prop

    def _stored_tag(self, tid: int) -> dict:
        tag = self.schema.tags.get(tid)
        if tag is None:
            raise NotFoundError('tag', [tid])
        return tag

    def _properties_of_list(self, list_id: int) -> list[dict]:
        return [p for p in self.schema.properties.values() if p['tag_list_id'] == list_id]

    def _writable_tag(self, tid: int, leaving=frozenset()) -> dict:
        """An existing tag whose property can change. `leaving`: properties this commit deletes."""
        tag = self._stored_tag(tid)
        for prop in self._properties_of_list(tag['list_id']):
            if prop['id'] not in leaving:
                self._writable_property(prop['id'])
        return tag

    def _check_alive(self, table, ids, what: str) -> None:
        ids = {i for i in ids if not _is_new(i)}
        if ids:
            alive = {r[0] for r in self.reader.conn.execute(
                f"{_ALIVE_ROWS[table]} AND id IN (SELECT value FROM json_each(?))", (ids_json(ids),))}
            if ids - alive:
                raise NotFoundError(what, sorted(ids - alive))

    # --- rows --------------------------------------------------------------------------------

    def _property_group(self, group: dict) -> None:
        gid = group['id']
        if _is_new(gid):
            self.changes.append(Create(PROPERTY_GROUPS, gid, {'name': _required(group, 'name', 'property group')}))
            return
        if gid not in self.schema.groups:
            raise NotFoundError('property group', [gid])
        self._update(PROPERTY_GROUPS, gid, group, ('name',))

    def _property(self, prop: dict) -> None:
        pid = prop['id']
        if prop.get('mode') is not None and prop['mode'] not in STORED_MODE:
            raise WriteError(f"property {pid}: unknown mode {prop['mode']!r}")
        if prop.get('dtype') is not None and prop['dtype'] not in USER_DTYPES:
            raise WriteError(f"property {pid}: unknown dtype {prop['dtype']!r}")
        group = prop.get('property_group_id')
        if group is not None and not _is_new(group) and group not in self.schema.groups:
            raise NotFoundError('property group', [group])
        if not _is_new(pid):
            stored = self._writable_property(pid)
            for field, value in (('dtype', stored['dtype']), ('mode', stored['mode'])):
                given = prop.get(field)
                if given is not None and (STORED_MODE[given] if field == 'mode' else given) != value:
                    raise WriteError(f"property {pid}: its {field} is set once, at creation")
            self._update(PROPERTIES, pid, prop, ('name', 'property_group_id'))
            return
        fields = {'name': _required(prop, 'name', 'property'), 'dtype': _required(prop, 'dtype', 'property'),
                  'mode': STORED_MODE[_required(prop, 'mode', 'property')], 'access': 'write',
                  'property_group_id': group, 'tag_list_id': None}
        if fields['dtype'] in TAG_DTYPES:
            fields['tag_list_id'] = -len(self.new_properties) - 1
            self.changes.append(Create(TAG_LISTS, fields['tag_list_id'], {'name': fields['name']}))
        self.new_properties[pid] = {**fields, 'id': pid}
        self.changes.append(Create(PROPERTIES, pid, fields))

    def _tag(self, tag: dict) -> None:
        tid = tag['id']
        if not _is_new(tid):
            stored = self._writable_tag(tid)
            owner = tag.get('property_id')
            if owner is not None and self._writable_property(owner)['tag_list_id'] != stored['list_id']:
                raise WriteError(f"tag {tid}: its property is set once, at creation")
            if tag.get('parents') is not None:
                self._check_parents(tid, tag['parents'], stored['list_id'])
                hidden = [p for p in self._dead_parents(tid) if p not in tag['parents']]
                tag = {**tag, 'parents': [*tag['parents'], *hidden]}
            self._update(TAGS, tid, {k: v for k, v in tag.items() if v is not None}, ('value', 'color', 'parents'))
            return
        prop = self._writable_property(_required(tag, 'property_id', 'tag'))
        if prop['tag_list_id'] is None:
            raise WriteError(f"property {prop['id']} ({prop['dtype']}) has no tags")
        parents = tag.get('parents') or []
        self._check_parents(tid, parents, prop['tag_list_id'])
        color = tag.get('color')
        self.changes.append(Create(TAGS, tid, {
            'list_id': prop['tag_list_id'], 'value': _required(tag, 'value', 'tag'),
            'color': DEFAULT_COLOR if color is None else color, 'parents': list(parents)}))

    def _check_parents(self, tid: int, parents, list_id: int) -> None:
        for parent in parents:
            if not _is_new(parent) and self._stored_tag(parent)['list_id'] != list_id:
                raise WriteError(f"tag {tid}: its parent {parent} is a tag of another property")

    def _dead_parents(self, tid: int) -> list[int]:
        return [r[0] for r in self.reader.conn.execute(
            "SELECT p.value FROM tags t, json_each(t.parents) p WHERE t.id = ? AND t.deleted = 0 "
            "AND p.value NOT IN (SELECT id FROM tags WHERE deleted = 0)", (tid,))]

    def _update(self, table_id: int, row_id: int, row: dict, fields) -> None:
        given = {f: row[f] for f in fields if f in row}
        if given:
            self.changes.append(Update(table_id, row_id, given))

    def _instances(self, instances: list[dict]) -> None:
        if not instances:
            return
        wanted = {f for i in instances for f in i['file_ids']}
        self._check_alive(LEVEL_FILE, wanted, 'file')
        # an instance names, with each file, the path it was made from
        path = self.reader.first_files(wanted)
        for inst in instances:
            if not _is_new(inst['id']):
                raise WriteError(f"instance {inst['id']}: a commit creates instances (a negative id), "
                                 "it does not change them")
            if not inst['file_ids'] or any(_is_new(f) for f in inst['file_ids']):
                raise WriteError(f"instance {inst['id']}: it needs the id of at least one file")
            files = dict.fromkeys(inst['file_ids'])
            self.changes.append(Create(INSTANCES, inst['id'], {'contents': [[f, path.get(f)] for f in files]}))

    # --- values ------------------------------------------------------------------------------

    def _values(self, column: dict) -> None:
        pid, ids, values = column['property_id'], column['ids'], column['values']
        if len(ids) != len(values):
            raise WriteError(f"values of property {pid}: {len(ids)} ids for {len(values)} values")
        prop = self._writable_property(pid)
        try:
            level = level_of(prop, column['level'])
        except ValueError as e:
            raise WriteError(str(e)) from None
        self._check_alive(level, ids, column['level'])
        if any(_is_new(i) for i in ids) and level != LEVEL_INSTANCE:
            raise WriteError(f"values of property {pid}: a new {column['level']} is not made by a commit")
        self.changes += value_changes(self.reader, pid, dict(zip(ids, values)), level, pending=self.new_properties)

    # --- merge -------------------------------------------------------------------------------

    def _merge_tags(self, tag_ids) -> None:
        ids = list(dict.fromkeys(tag_ids))
        if len(ids) < 2:
            raise WriteError("a merge needs at least 2 tags")
        main, removed = ids[0], set(ids[1:])
        lists = {self._writable_tag(i)['list_id'] for i in ids}
        if len(lists) != 1:
            raise WriteError("the tags to merge must belong to the same property")
        list_id, = lists
        tags = {tid: t for tid, t in self.schema.tags.items() if t['list_id'] == list_id}

        def renamed(tid: int) -> list[int]:
            return list(dict.fromkeys(main if p in removed else p for p in tags[tid]['parents'] or []))

        def under_main(tid: int, seen: set) -> bool:
            if tid == main:
                return True
            if tid in seen or tid not in tags:
                return False
            seen.add(tid)
            return any(under_main(p, seen) for p in renamed(tid))

        for tid, tag in tags.items():
            if tid not in ids and removed & set(tag['parents'] or []):
                self.changes.append(Update(TAGS, tid, {'parents': renamed(tid)}))
        # a parent that is now below the first tag would make a loop
        parents = [p for p in dict.fromkeys(p for i in ids for p in tags[i]['parents'] or [])
                   if p not in ids and not under_main(p, set())]
        self.changes.append(Update(TAGS, main, {'parents': parents}))
        self.changes += [Delete(TAGS, tid) for tid in ids[1:]]
        for prop in self._properties_of_list(list_id):
            for level in MODE_LEVELS[prop['mode']]:
                column = self.reader.load_column(prop['id'], level=level)
                for row_id, value in zip(column.ids, column.values):
                    if prop['dtype'] == codec.TAG:
                        if value in removed:
                            self.changes.append(Value(prop['id'], row_id, main, level=level))
                    elif not removed.isdisjoint(value):
                        self.changes.append(TagRow(prop['id'], row_id, main, level=level))

    # --- deletes -----------------------------------------------------------------------------

    def _delete(self, delete: dict) -> None:
        unknown = set(delete) - set(DELETE_PARTS)
        if unknown:
            raise WriteError(f"delete: unknown parts: {sorted(unknown)}")
        ids = {part: list(dict.fromkeys(rows)) for part, rows in delete.items() if rows and rows != 'all'}
        if delete.get('instances') == 'all':
            ids['instances'] = [r[0] for r in self.reader.conn.execute(_ALIVE_ROWS[INSTANCES])]
        for part, rows in ids.items():
            if any(_is_new(i) for i in rows):
                raise WriteError(f"delete: {part}: a delete names rows that exist")
        properties = set(ids.get('properties', ()))
        for pid in properties:
            prop = self._stored_property(pid)
            if prop['system_key']:
                raise ReadOnlyError(f"property {pid} ({prop['name']}) is a system property")
        for tid in ids.get('tags', ()):
            self._writable_tag(tid, leaving=properties)
        unknown_groups = [g for g in ids.get('property_groups', ()) if g not in self.schema.groups]
        if unknown_groups:
            raise NotFoundError('property group', unknown_groups)
        for part, what in (('instances', 'instance'), ('folders', 'folder'), ('file_sources', 'file source')):
            self._check_alive(DELETE_PARTS[part], ids.get(part, ()), what)
        for part, rows in ids.items():
            self.changes += [Delete(DELETE_PARTS[part], i) for i in rows]
        # a tag list goes with its last property, the ones a client is not shown included
        lists = {self.schema.properties[pid]['tag_list_id'] for pid in properties} - {None}
        kept = {p['tag_list_id'] for pid, p in self.reader.properties().items() if pid not in properties}
        self.changes += [Delete(TAG_LISTS, lid) for lid in sorted(lists - kept)]


def _required(row: dict, field: str, what: str):
    if row.get(field) is None:
        raise WriteError(f"{what} {row['id']}: a new one needs its {field}")
    return row[field]


__all__ = ['UserCommit', 'ROW_PARTS', 'DELETE_PARTS', 'PARTS']
