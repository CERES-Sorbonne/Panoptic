"""What a plugin can do with the project it runs in.

Its reads are those of the databases: `data()`, `images()` and `vectors()` give their readers
(`panoptic.panoptic_databases`). Its writes go through the methods below, in the name of the plugin. What an action writes is
one change of the user who started it: undone at once.

A plugin imports everything it needs from `panoptic.plugin`."""
from __future__ import annotations

import threading
from random import randint
from typing import TYPE_CHECKING, Any, Callable, ContextManager, Iterable, Mapping

from panoptic.core.errors import NotFoundError
from panoptic.core.plugin.action_registry import build_function_description
from panoptic.core.project import data_queries
from panoptic.core.project.user_commit import DTYPES_WITH_TAGS
from panoptic.core.project.write_group import current_group, joined, write_group
from panoptic.core.task.task import Task
from panoptic.models.action_models import ActionContext, FunctionDescription
from panoptic.panoptic_databases.data import codec
from panoptic.panoptic_databases.data.reader import Reader as DataReader
from panoptic.panoptic_databases.data.table_ids import PROPERTIES, PROPERTY_GROUPS, TAG_LISTS, TAGS
from panoptic.panoptic_databases.data.writer import Commit, Create, Value
from panoptic.panoptic_databases.media.reader import Reader as MediaReader
from panoptic.panoptic_databases.vectors.reader import Reader as VectorsReader
from panoptic.panoptic_databases.vectors.writer import Array

if TYPE_CHECKING:
    from panoptic.core.project.project import Project

# The settings of a plugin, next to its own keys
_PARAMS = 'params'
_PROPERTIES = 'properties'      # {key of the plugin: property id}
_GROUPS = 'property_groups'     # {name: property group id}

# A plugin loaded again gets a new interface, while tasks of the old one can still write
_locks: dict[tuple[str, str], threading.RLock] = {}
_locks_guard = threading.Lock()

TagColor = int | Callable[[str], int] | None


class PluginProjectInterface:
    def __init__(self, plugin_name: str, project: Project):
        self._name = plugin_name
        self._project = project
        self._source = self._owner = f'plugin.{plugin_name}'
        self.base_path = project.folder
        with _locks_guard:
            self._lock = _locks.setdefault((str(project.folder), plugin_name), threading.RLock())

    # --- Reads

    def data(self) -> ContextManager[DataReader]:
        """`with project.data() as reader`: the reads of data.db, in one snapshot. Read what you need, then leave: a
        long computation inside keeps the file from being cleaned."""
        return self._project.data.reader()

    def images(self) -> ContextManager[MediaReader]:
        return self._project.media.images()

    def vectors(self) -> ContextManager[VectorsReader]:
        return self._project.media.vectors()

    def contents_of(self, ctx: ActionContext) -> list[int]:
        """The images an action was called on, else every image, subcontents left out."""
        if ctx.content_ids:
            return list(dict.fromkeys(ctx.content_ids))
        with self.data() as reader:
            return data_queries.root_contents(reader.conn)

    def instances_of(self, ctx: ActionContext) -> list[dict]:
        """The instances an action was called on, in the order of the selection, else all of them: `{id, contents}`."""
        with self.data() as reader:
            if not ctx.instance_ids:
                return reader.instances()
            found = {i['id']: i for i in reader.instances(ids=ctx.instance_ids)}
        return [found[i] for i in dict.fromkeys(ctx.instance_ids) if i in found]

    def local_paths(self) -> dict[int, str]:
        """Content → the path of one of its files, for the sources of this computer. The file may be missing."""
        return self._project.local_paths()

    # --- Writes in data.db

    def reserve(self, table: str, n: int = 1) -> range:
        """`n` new ids for objects of `table`."""
        return self._project.data.reserve(table, n)

    def commit(self, changes: Iterable[Any]) -> list[Commit]:
        """Write changes of data.db (`Create`, `Update`, `Value`...), all or nothing."""
        return self._project.data.commit(self._source, changes)

    def add_property(self, name: str, dtype: str, mode: str = 'content', readonly: bool = False,
                     group_id: int | None = None) -> int:
        """A new property; returns its id. `readonly`: only this plugin writes its values."""
        property_id, = self.reserve('properties')
        fields = {'name': name, 'dtype': dtype, 'mode': mode, 'property_group_id': group_id}
        if readonly:
            fields['writer'] = self._source
        changes = []
        if dtype in DTYPES_WITH_TAGS:
            fields['tag_list_id'], = self.reserve('tag_lists')
            changes.append(Create(TAG_LISTS, fields['tag_list_id'], {'name': name}))
        self.commit([*changes, Create(PROPERTIES, property_id, fields)])
        return property_id

    def ensure_property(self, key: str, name: str, dtype: str, *, mode: str = 'content', group: str | None = None,
                        readonly: bool = False) -> int:
        """The id of the property this plugin knows as `key`, made on first use, in the property group `group`.

        It is found again even when the user renamed it. A new one is made when it was deleted, or when its type or its
        mode changed: the old one is then left as it is."""
        with self._lock:
            owned = self._setting(_PROPERTIES)
            with self.data() as reader:
                found = reader.property(owned[key]) if key in owned else None
            if found and (found['dtype'], found['mode']) == (dtype, mode):
                return found['id']
            owned[key] = self.add_property(name, dtype, mode, readonly, self._ensure_group(group) if group else None)
            self._set_setting(_PROPERTIES, owned)
            return owned[key]

    def _ensure_group(self, name: str) -> int:
        owned = self._setting(_GROUPS)
        with self.data() as reader:
            if owned.get(name) in reader.property_groups():
                return owned[name]
        owned[name], = self.reserve('property_groups')
        self.commit([Create(PROPERTY_GROUPS, owned[name], {'name': name})])
        self._set_setting(_GROUPS, owned)
        return owned[name]

    def ensure_tags(self, property_id: int, names: Iterable[str], color: TagColor = None) -> dict[str, int]:
        """The id of each of these tags of a property, the missing ones made. `color`: from 0 to 11, or a function
        of the name; random without it."""
        with self._lock:
            ids, new = self._tags(self._property(property_id), names, color)
            if new:
                self.commit(new)
            return ids

    def set_values(self, property_id: int, values: Mapping[int, Any], color: TagColor = None) -> list[Commit]:
        """`{row: value}`, all or nothing; the rows are instances or contents, as the mode of the property says. None clears
        a cell. A tag is an id or a name, a new name makes a tag (`color`: see `ensure_tags`)."""
        with self._lock:   # so that two threads do not make the same tag
            prop, new = self._property(property_id), []
            if prop['dtype'] in (codec.TAG, codec.MULTI_TAGS):
                cells = {row: _as_list(v) for row, v in values.items()}
                ids, new = self._tags(prop, (t for cell in cells.values() for t in cell if isinstance(t, str)), color)
                single = prop['dtype'] == codec.TAG
                values = {}
                for row, cell in cells.items():
                    tags = list(dict.fromkeys(ids[t] if isinstance(t, str) else t for t in cell))
                    if single and len(tags) > 1:
                        raise ValueError(f'property {property_id} holds one tag, got {len(tags)}')
                    values[row] = (tags[0] if single else tags) if tags else None
            return self.commit([*new, *(Value(property_id, row, v) for row, v in values.items())])

    def _property(self, property_id: int) -> dict:
        with self.data() as reader:
            found = reader.property(property_id)
        if found is None:
            raise NotFoundError('property', [property_id])
        return found

    def _tags(self, prop: dict, names: Iterable[str], color: TagColor) -> tuple[dict[str, int], list[Create]]:
        """`({name: id}, the tags to create)`."""
        list_id = prop['tag_list_id']
        if list_id is None:
            raise ValueError(f"property {prop['id']} has no tags")
        with self.data() as reader:
            ids = {t['value']: i for i, t in reader.tags().items() if t['list_id'] == list_id}
        names = list(dict.fromkeys(names))
        missing = [n for n in names if n not in ids]
        if missing:
            ids.update(zip(missing, self.reserve('tags', len(missing))))
        pick = color if callable(color) else lambda _name: randint(0, 11) if color is None else color
        return {n: ids[n] for n in names}, [
            Create(TAGS, ids[n], {'list_id': list_id, 'value': n, 'color': pick(n), 'parents': []}) for n in missing]

    # --- Vectors and maps

    def add_vector_type(self, params: dict) -> int:
        """A new vector type of this plugin; returns its id."""
        return self._project.media.add_vector_type(self._name, params)

    def vector_types(self) -> dict:
        """The vector types of this plugin, by id."""
        with self.vectors() as reader:
            return {i: t for i, t in reader.types().items() if t.source == self._name}

    def put_vectors(self, type_id: int, vectors: Mapping[int, Any]) -> None:
        """`{content id: vector}`, float32 numpy arrays or their bytes. Raises when the type is deleted."""
        self._project.media.put_vectors(type_id, {
            c: v if isinstance(v, bytes) else v.astype('<f4').tobytes() for c, v in vectors.items()})

    def add_points_map(self, name: str, ids, x, y, type_id: int | None = None, read_at: int | None = None,
                       info: dict | None = None) -> int:
        """A map of contents, from numpy arrays; returns its id. `read_at`: the `sequence()` of vectors.db before its
        vectors were read."""
        arrays = {'ids': Array('int32', ids.astype('<i4').tobytes()), 'x': Array('float32', x.astype('<f4').tobytes()),
                  'y': Array('float32', y.astype('<f4').tobytes())}
        return self._project.media.add_map('points', name, {'rows': 'content', 'source': self._name, **(info or {})},
                                           arrays, type_id, read_at)

    # --- Settings

    def load_params(self) -> dict | None:
        return self._project.interface.settings(self._owner).get(_PARAMS)

    def save_params(self, params: dict) -> None:
        self._set_setting(_PARAMS, params)

    def _setting(self, key: str) -> dict:
        return dict(self._project.interface.settings(self._owner).get(key) or {})

    def _set_setting(self, key: str, value: dict) -> None:
        self._project.interface.set_settings(self._owner, {key: value})

    # --- Actions (called by `APlugin`)

    def register_action(self, fn: Callable, hooks: list[str] = None, visible_if: dict[str, dict[str, list]] = None,
                        run: str = 'now', unique: bool = False, exclusive: str | None = None,
                        makes_task: bool = False) -> FunctionDescription:
        """See `APlugin.add_action_easy` for the options."""
        desc = build_function_description(self._name, fn, hooks, visible_if, run, unique, exclusive)
        self._project.actions.add(fn, desc, owner=self._name, makes_task=makes_task)
        return desc

    def register_action_with_desc(self, fn: Callable, description: FunctionDescription) -> None:
        self._project.actions.add(fn, description, owner=self._name)

    # --- Tasks

    def add_task(self, task: Task, high_priority: bool = False) -> Task:
        """Queue a task. It is stopped with the plugin. Queued by an action, what it writes is part of the change of the
        action."""
        task.owner = self._name
        group, start = current_group(), task.start

        def start_in_group(*args, **kwargs):
            with joined(group) if group is not None else write_group():
                return start(*args, **kwargs)
        task.start = start_in_group
        return self._project.task_manager.add_task(task, high_priority=high_priority)

    def run_task(self, task: Task) -> Any:
        """Run a task now, on the calling thread, and return what its `start()` returns: long work inside an action,
        whose steps the user sees and can stop. Raises TaskCancelled when stopped."""
        task.owner = self._name
        return self._project.task_manager.run_inline(task)

    # --- Events

    def on_import_complete(self, callback: Callable[[int | None], None]) -> None:
        """callback(root folder id) after each import."""
        self._subscribe('import_complete', callback)

    def on_new_contents(self, callback: Callable[[list[int]], None]) -> None:
        """callback(content ids) after an import that made new images, and after `on_import_complete`."""
        self._subscribe('new_contents', callback)

    def on_folder_delete(self, callback: Callable[[list[int]], None]) -> None:
        """callback(folder ids) after a user deleted folders, subfolders included. In a queued task. Not called for an undo nor a
        redo. The vectors of the images stay until they are erased."""
        self._subscribe('folder_delete', callback)

    def on_vector_type_delete(self, callback: Callable[[int], None]) -> None:
        self._subscribe('vector_type_delete', callback)

    def _subscribe(self, event: str, callback: Callable) -> None:
        self._project.plugin_host.subscribe(event, self._name, callback)


def _as_list(value: Any) -> list:
    if value is None:
        return []
    return [value] if isinstance(value, (int, str)) else list(value)
