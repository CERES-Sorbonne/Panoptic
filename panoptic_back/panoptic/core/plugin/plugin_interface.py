"""PluginProjectInterface — self-contained project API for plugin authors.

Uses the project's connections (`ProjectConns`), or opens its own per call from the DB paths
when built without them. No reference to Project is kept — plugins cannot reach internal project
state through this interface. Only the public methods are plugin API: the DB
connections are private (name-mangled). `_media_db` / `_project_db` remain as
deprecated aliases until the plugins that still call them are ported.

Plugins import everything they need from `panoptic.plugin`.
"""
from __future__ import annotations

import logging
import threading
from contextlib import contextmanager
from pathlib import Path
from random import randint
from typing import TYPE_CHECKING, Any, Callable, Iterable, List, Mapping

from panoptic.core.databases.datadb.api import Adapter
from panoptic_datadb import plugin_api
from panoptic_datadb.reader import Reader
from panoptic_datadb.schema import open_data_db
from panoptic.core.databases.media.create import datastore_desc
from panoptic.core.databases.media.media_db import MediaDB
from panoptic.core.databases.vectors.create import vectors_desc
from panoptic.core.databases.vectors.vector_db import VectorDB
from panoptic.core.databases.media.models import ImageType
from panoptic.core.databases.vectors.models import Map, Vector, VectorType
from panoptic.core.databases.project.models import UserDefaults
from panoptic.core.databases.project.project_db import ProjectDB, open_project_db, project_db
from panoptic.core.databases.sqlite_db import open_helper
from panoptic_datadb.sqlite_file import close_conn
from panoptic.core.databases.datadb.models import (
    Commit, DataCommit, DeleteCommit, File, FileSource, Folder, Instance, InstanceValue,
    Property, PropertyGroup, Sha1Value, Tag, UpsertCommit,
)
from panoptic.core.databases.entity_schema import OP_CREATE
from panoptic.core.plugin.action_registry import ActionRegistry, build_function_description
from panoptic.core.project.data_writer import DataWriter
from panoptic.core.project.write_group import current_group, joined, write_group
from panoptic.core.task.task import Task
from panoptic.models.action_models import ActionContext, FunctionDescription
from panoptic.models.models import PropertyMode, PropertyType

if TYPE_CHECKING:
    from panoptic.core.task.task_manager import TaskManager
    from panoptic.core.project.project_conns import ProjectConns

_TAG_DTYPES = {PropertyType.tag.value, PropertyType.multi_tags.value}
_TAG_LIST_DTYPES = _TAG_DTYPES | {'weighted_multi_tags'}   # properties with a tag list
# user_defaults keys under user_id 'plugin.<name>'
_OWNED_PROPERTIES = 'properties'      # {plugin key: property id}
_OWNED_GROUPS     = 'property_groups' # {group name: property group id}

# One lock per (project, plugin), shared by every interface built for it: a reloaded
# plugin gets a new interface while the old one's task threads may still be writing.
_locks: dict[tuple[str, str], threading.RLock] = {}
_locks_guard = threading.Lock()


def _plugin_lock(project_db_path: Path, name: str) -> threading.RLock:
    with _locks_guard:
        return _locks.setdefault((str(project_db_path), name), threading.RLock())


class _LegacyProjectDB(ProjectDB):
    """project.db as deepfaune-panoptic-plugin opens it (`_project_db`), with the data id
    allocations it still calls answered by data.db, which reserves them (project.db holds no ids)."""

    def __init__(self, conn, allocate):
        super().__init__(conn)
        self._allocate = allocate   # (table, n) -> first id

    def _ids(self, table: str, n: int):
        first = self._allocate(table, n)
        return first if n == 1 else range(first, first + n)

    def allocate_tags(self, n: int = 1):
        return self._ids('tags', n)

    def allocate_property_groups(self, n: int = 1):
        return self._ids('property_groups', n)

    def allocate_properties(self, n: int = 1):
        return self._ids('properties', n)


class PluginProjectInterface:
    def __init__(
        self,
        plugin_name: str,
        base_path: Path,
        data_db_path: Path,
        media_db_path: Path,
        project_db_path: Path,
        task_manager: TaskManager,
        action_registry: ActionRegistry,
        register_import_complete: Callable,
        register_folder_delete: Callable,
        on_write: Callable[[], None] | None = None,
        register_vector_type_delete: Callable | None = None,
        register_new_files: Callable | None = None,
        vector_db_path: Path | None = None,
        conns: ProjectConns | None = None,
    ):
        self._name         = plugin_name
        self._source       = f'plugin:{plugin_name}'   # commits.source of its writes
        self.base_path     = Path(base_path)
        self._data_path    = Path(data_db_path)
        self._media_path   = Path(media_db_path)
        self._vector_path  = Path(vector_db_path) if vector_db_path else self._media_path.parent / 'vectors.db'
        self._project_path = Path(project_db_path)
        self._tasks        = task_manager
        self._actions      = action_registry
        self._reg_import_complete = register_import_complete
        self._reg_delete   = register_folder_delete
        self._on_write     = on_write   # after each data.db write, done or failed
        self._reg_vector_type_delete = register_vector_type_delete
        self._reg_new_files = register_new_files
        # the project's kept connections; without them each call opens the file for itself
        self._conns = conns
        self.__writer = DataWriter(conns.data_write if conns is not None else self.__data_write_once)
        self._dbs = ({'media': conns.plugin_media, 'vectors': conns.plugin_vectors,
                      'project': conns.project} if conns is not None else {})
        # Serializes this plugin's ensure_* and tag-creating writes across its threads
        self.__lock = _plugin_lock(self._project_path, plugin_name)

    # ------------------------------------------------------------------
    # Private DB helpers: `with self.__x_db() as db`
    # ------------------------------------------------------------------

    @contextmanager
    def __data_conn(self):
        """A data.db connection: the project's for this thread, else one for the call only."""
        if self._conns is not None:
            with self._conns.data() as conn:
                yield conn
            return
        conn = open_data_db(self._data_path, create=False)
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def __data_reader(self):
        """The data.db read adapter (v2 `DataReader` API)."""
        with self.__data_conn() as conn:
            yield Adapter(conn, show_hidden=True)   # plugins see weighted, subcontents

    @contextmanager
    def __data_write_once(self):
        """A data.db connection for one write, without the project's connections: `on_write`
        is told once it is over (the project's `data_write` tells its follower itself)."""
        try:
            with self.__data_conn() as conn:
                yield conn
        finally:
            self._fire_on_write()

    def __allocate(self, table: str, n: int) -> int:
        """First of `n` new ids of a data.db table (data.db hands them out)."""
        with self.__writer.writer(show_hidden=True) as w:
            return w.allocate(table, n)[0]

    def __write(self, fn, group_id: int | None):
        """`fn(writer, group_id)`, joining the unit of the current action call when no
        `group_id` is given (`DataWriter.write`)."""
        return self.__writer.write(fn, group_id, show_hidden=True)

    def __use(self, key: str, make, desc, path):
        dbs = self._dbs.get(key)
        return dbs.use() if dbs is not None else open_helper(make, desc, path)

    def __media_db(self):
        return self.__use('media', MediaDB, datastore_desc, self._media_path)

    def __vector_db(self):
        return self.__use('vectors', VectorDB, vectors_desc, self._vector_path)

    @contextmanager
    def __project_db(self):
        dbs = self._dbs.get('project')
        if dbs is not None:
            with dbs.use() as db:
                yield db
            return
        with project_db(self._project_path) as db:
            yield db

    # Deprecated, not plugin API. Kept only because deepfaune-panoptic-plugin still opens
    # the databases directly (`with iface._media_db() as db`); remove once it uses the public
    # methods.
    def _media_db(self):
        return open_helper(MediaDB, datastore_desc, self._media_path)

    @contextmanager
    def _project_db(self):
        conn = open_project_db(self._project_path)
        try:
            yield _LegacyProjectDB(conn, self.__allocate)
        finally:
            close_conn(conn)

    # ------------------------------------------------------------------
    # Read — data.db
    # ------------------------------------------------------------------

    def get_folders(self, **filters) -> List[Folder]:
        with self.__data_reader() as r:
            return r.get_folders(**filters)

    def get_files(self, **filters) -> List[File]:
        with self.__data_reader() as r:
            return r.get_files(**filters)

    def get_file_sources(self, **filters) -> List[FileSource]:
        with self.__data_reader() as r:
            return r.get_file_sources(**filters)

    def get_instances(self, **filters) -> List[Instance]:
        with self.__data_reader() as r:
            return r.get_instances(**filters)

    def get_properties(self, **filters) -> List[Property]:
        with self.__data_reader() as r:
            return r.get_properties(**filters)

    def get_property_groups(self, **filters) -> List[PropertyGroup]:
        with self.__data_reader() as r:
            return r.get_property_groups(**filters)

    def get_tags(self, **filters) -> List[Tag]:
        with self.__data_reader() as r:
            return r.get_tags(**filters)

    def get_instance_values(self, **filters) -> List[InstanceValue]:
        with self.__data_reader() as r:
            return r.get_instance_values(**filters)

    def get_sha1_values(self, **filters) -> List[Sha1Value]:
        with self.__data_reader() as r:
            return r.get_sha1_values(**filters)

    def instances_of(self, ctx: ActionContext) -> List[Instance]:
        """Instances an action was called on, in selection order. No selection means all."""
        if not ctx.instance_ids:
            return self.get_instances()
        order = {iid: i for i, iid in enumerate(dict.fromkeys(ctx.instance_ids))}
        return sorted(self.get_instances(id=list(order)), key=lambda inst: order[inst.id])

    def sha1s_of(self, ctx: ActionContext) -> List[str]:
        """Unique sha1s an action was called on, in first-seen order: those of
        `ctx.file_ids` when given, else of the selected instances, else of every file (not
        only the files with an instance: a scan makes no instance)."""
        if ctx.file_ids:
            hashes = self.file_sha1s(ctx.file_ids)
            return list(dict.fromkeys(hashes[f] for f in ctx.file_ids if f in hashes))
        if ctx.instance_ids:
            return list(dict.fromkeys(i.sha1 for i in self.instances_of(ctx) if i.sha1))
        hashes = self.file_sha1s()
        return [hashes[f] for f in sorted(hashes)]

    def content_ids_of(self, ctx: ActionContext) -> List[int]:
        """Unique content ids (`file_ids`) an action was called on, in first-seen order:
        `ctx.file_ids` when given, else the contents of the selected instances, else every
        content (not only those with an instance: a scan makes no instance). Media and
        vectors are keyed by these ids."""
        if ctx.file_ids:
            return list(dict.fromkeys(ctx.file_ids))
        if ctx.instance_ids:
            sha1s = list(dict.fromkeys(i.sha1 for i in self.instances_of(ctx) if i.sha1))
            ids = self.file_ids_of(sha1s)
            return [ids[h] for h in sha1s if h in ids]
        return sorted(self.file_sha1s())

    # Files: the content, one per hash (`files.id`). A scan makes files and no instance, so
    # a compute over the project's images (vectors, clustering, ...) walks files.

    def list_files(self, ids: Iterable[int] | None = None,
                   folder_id: int | None = None) -> list[dict]:
        """Files by id: `{file_id, sha1, kind, size, path_ids, paths}` (hex sha1, full
        paths, present ones first). `ids`: only these files; `folder_id`: files with a path
        in that folder or under it. Files with no instance are listed."""
        with self.__reader() as r:
            return plugin_api.read_contents(r, None if ids is None else list(ids), folder_id)

    def file_sha1s(self, file_ids: Iterable[int] | None = None) -> dict[int, str]:
        """{file id: hex sha1} (all files when None)."""
        with self.__reader() as r:
            return r.content_hashes(None if file_ids is None else list(file_ids))

    def file_ids_of(self, sha1s: Iterable[str]) -> dict[str, int]:
        """{hex sha1: file id} for the hashes that have a file."""
        with self.__reader() as r:
            return r.content_ids(list(sha1s))

    def files_of(self, ctx: ActionContext) -> list[int]:
        """File ids an action was called on: `ctx.file_ids`, else the cover files of
        `ctx.instance_ids` (in selection order, distinct), else every file."""
        if ctx.file_ids:
            return list(dict.fromkeys(ctx.file_ids))
        with self.__reader() as r:
            if ctx.instance_ids:
                return plugin_api.cover_contents(r, list(dict.fromkeys(ctx.instance_ids)))
            return [fid for (fid,) in r.conn.execute("SELECT id FROM contents WHERE deleted = 0 ORDER BY id")]

    def file_values(self, property_id: int, file_ids: Iterable[int] | None = None) -> dict:
        """{file id: value} of a file (API mode 'sha1') property; a tag cell is a list of tag
        ids. Same as cell_values(property_id, 'file', file_ids)."""
        return self.cell_values(property_id, 'file', file_ids)

    def set_file_values(self, property_id: int, values: Mapping[int, Any], *,
                        tag_color: int | Callable[[str], int] | None = None) -> Commit | None:
        """Write {file id: value} for a file property in one commit (same value rules as
        set_sha1_values_many: None clears, tag labels make new tags). See set_file_values_many."""
        return self.set_file_values_many({property_id: values}, tag_color=tag_color)

    def set_file_values_many(self, values: Mapping[int, Mapping[int, Any]], *,
                             tag_color: int | Callable[[str], int] | None = None) -> Commit | None:
        """Write {property_id: {file id: value}} for file properties, all in one undoable
        commit (joining the action call's unit). Raises KeyError for an unknown file id."""
        wanted = {fid for cells in values.values() for fid in cells}
        sha1s = self.file_sha1s(wanted) if wanted else {}
        missing = wanted - set(sha1s)
        if missing:
            raise KeyError(f'Unknown file ids: {sorted(missing)}')
        return self.set_sha1_values_many(
            {pid: {sha1s[fid]: v for fid, v in cells.items()} for pid, cells in values.items()},
            tag_color=tag_color)

    def get_instances_under_folder(self, folder_id: int | None) -> List[Instance]:
        """Instances of the files in a folder and all its sub-folders. None means all."""
        if folder_id is None:
            return self.get_instances()
        with self.__data_reader() as r:
            children: dict[int, list[int]] = {}
            for f in r.get_folders():
                children.setdefault(f.parent, []).append(f.id)
            folder_ids, frontier = {folder_id}, [folder_id]
            while frontier:
                frontier = [c for f in frontier for c in children.get(f, ()) if c not in folder_ids]
                folder_ids.update(frontier)
            file_ids = [f.id for f in r.get_files(folder_id=list(folder_ids))]
            return r.get_instances(file_id=file_ids) if file_ids else []

    # ------------------------------------------------------------------
    # Write — data.db  (source is always the plugin name)
    # ------------------------------------------------------------------

    def add_property(self, name: str, dtype: str, mode: str = 'sha1',
                     readonly: bool = False, property_group_id: int = None) -> Property:
        """Create a property owned by this plugin and return it with its allocated id.

        readonly=True marks the property non-editable (access='read'): the UI renders it
        read-only and the HTTP routes refuse any write to it. The plugin itself keeps
        writing its values normally — this interface commits straight through the writer,
        which is deliberately not guarded.
        """
        new_id = self.__allocate('properties', 1)
        prop = Property(
            id=new_id, dtype=dtype, mode=mode, name=name,
            access='read' if readonly else 'write',
            tag_list_id=new_id, property_group_id=property_group_id,
            commit_id=0, operation=OP_CREATE,
        )
        commit = UpsertCommit()
        commit.properties[new_id] = prop
        self.apply_upsert_commit(commit)
        return prop

    def add_property_group(self, name: str) -> PropertyGroup:
        """Create a property group and return it with its allocated id."""
        new_id = self.__allocate('property_groups', 1)
        group = PropertyGroup(id=new_id, name=name, commit_id=0, operation=OP_CREATE)
        commit = UpsertCommit()
        commit.property_groups[new_id] = group
        self.apply_upsert_commit(commit)
        return group

    def ensure_property(self, key: str, name: str, dtype: str, *, mode: str = 'sha1',
                        group: str | None = None, readonly: bool = False) -> Property:
        """Return the plugin's property known as `key`, creating it on first use.

        `key` is the plugin's own stable id for the property; the key → id map is kept in
        project.db, so the property is found again after a restart even if the user renamed
        it. A new property is created (in property group `group`, itself created once) when
        the old one was deleted or no longer has this dtype/mode; such an old property is
        left as it is. name, group and readonly only apply on creation. Thread-safe.
        """
        with self.__lock:
            owned = self.__load_owned(_OWNED_PROPERTIES)
            pid = owned.get(key)
            found = self.get_properties(id=pid) if pid is not None else []
            if found and found[0].dtype == dtype and found[0].mode == mode:
                return found[0]
            group_id = self.__ensure_group(group) if group else None
            prop = self.add_property(name, dtype, mode, readonly=readonly,
                                     property_group_id=group_id)
            owned[key] = prop.id
            self.__save_owned(_OWNED_PROPERTIES, owned)
            return prop

    def adopt_property(self, key: str, property_id: int, *, group: str | None = None,
                       group_id: int | None = None) -> Property | None:
        """Record an existing property as the plugin's property `key`, for ensure_property.

        Used to carry over ids a plugin kept on its own. Returns the property, or None (and
        records nothing) if property_id is not alive. A key already mapped to a live property
        keeps its mapping and that property is returned, so calling it again is harmless.
        With group and group_id, the group is recorded too when it is alive and the name is
        not already mapped to a live group. Thread-safe.
        """
        with self.__lock:
            owned = self.__load_owned(_OWNED_PROPERTIES)
            current = self.get_properties(id=owned[key]) if key in owned else []
            if current:
                prop = current[0]
            else:
                found = self.get_properties(id=property_id)
                if not found:
                    return None
                prop = found[0]
                owned[key] = prop.id
                self.__save_owned(_OWNED_PROPERTIES, owned)
            if group is not None and group_id is not None:
                groups = self.__load_owned(_OWNED_GROUPS)
                mapped = groups.get(group)
                if not (mapped is not None and self.get_property_groups(id=mapped)) \
                        and self.get_property_groups(id=group_id):
                    groups[group] = group_id
                    self.__save_owned(_OWNED_GROUPS, groups)
            return prop

    def __ensure_group(self, name: str) -> int:
        owned = self.__load_owned(_OWNED_GROUPS)
        gid = owned.get(name)
        if gid is not None and self.get_property_groups(id=gid):
            return gid
        owned[name] = self.add_property_group(name).id
        self.__save_owned(_OWNED_GROUPS, owned)
        return owned[name]

    def __load_owned(self, key: str) -> dict:
        with self.__project_db() as db:
            row = db.get_user_defaults(user_id=f'plugin.{self._name}', key=key)
        return dict(row.data) if row and row.data else {}

    def __save_owned(self, key: str, data: dict) -> None:
        with self.__project_db() as db:
            db.set_user_defaults(UserDefaults(user_id=f'plugin.{self._name}', key=key, data=data))

    def ensure_tags(self, property_id: int, labels: Iterable[str], *,
                    color: int | Callable[[str], int] | None = None) -> dict[str, int]:
        """Map tag labels to tag ids for a tag / (weighted_)multi_tags property, creating the missing
        ones in one commit. Returns {label: id} for the given labels.

        color: an int, or a function label -> int, in the UI's 0..11 range. Default: random.
        Thread-safe.
        """
        with self.__lock:
            ids, new = self.__tag_ids(self.__tag_property(property_id), labels, color)
            if new:
                self.apply_commit(DataCommit(tags=new))
            return ids

    def __tag_property(self, property_id: int) -> Property:
        found = self.get_properties(id=property_id)
        if not found:
            raise KeyError(f'Property {property_id} does not exist')
        if found[0].dtype not in _TAG_LIST_DTYPES:
            raise ValueError(f'Property {property_id} is not a tag property')
        return found[0]

    def __tag_ids(self, prop: Property, labels: Iterable[str],
                  color: int | Callable[[str], int] | None) -> tuple[dict[str, int], list[Tag]]:
        """{label: id} for labels, plus the Tag rows still to commit for the missing ones."""
        wanted = list(dict.fromkeys(labels))
        existing = {t.value: t.id for t in self.get_tags(list_id=prop.tag_list_id)}
        missing = [label for label in wanted if label not in existing]
        new: list[Tag] = []
        if missing:
            first = self.__allocate('tags', len(missing))
            for tag_id, label in enumerate(missing, start=first):
                c = color(label) if callable(color) else color
                new.append(Tag(id=tag_id, list_id=prop.tag_list_id, parents=[], value=label,
                               color=randint(0, 11) if c is None else c))
                existing[label] = tag_id
        return {label: existing[label] for label in wanted}, new

    def set_sha1_values(self, property_id: int, values: Mapping[str, Any], *,
                        tag_color: int | Callable[[str], int] | None = None) -> Commit | None:
        """Write {sha1: value} for a sha1-mode property in one commit. See set_sha1_values_many."""
        return self.set_sha1_values_many({property_id: values}, tag_color=tag_color)

    def set_instance_values(self, property_id: int, values: Mapping[int, Any], *,
                            tag_color: int | Callable[[str], int] | None = None) -> Commit | None:
        """Write {instance_id: value} for an id-mode property in one commit."""
        return self.set_instance_values_many({property_id: values}, tag_color=tag_color)

    def set_sha1_values_many(self, values: Mapping[int, Mapping[str, Any]], *,
                             tag_color: int | Callable[[str], int] | None = None) -> Commit | None:
        """Write {property_id: {sha1: value}} for sha1-mode properties, all in one commit.

        Values: None clears a cell (as the UI does). A tag / multi_tags property takes a tag
        id, a label, or a list mixing both; unknown labels become new tags (colored by
        tag_color, see ensure_tags) in the same commit; None or [] removes every tag.
        A cell already holding the value is written too: the commit is one undo step. Returns
        None when there is no cell to write.
        """
        return self.__set_values(PropertyMode.sha1.value, values, tag_color)

    def set_instance_values_many(self, values: Mapping[int, Mapping[int, Any]], *,
                                 tag_color: int | Callable[[str], int] | None = None) -> Commit | None:
        """Write {property_id: {instance_id: value}} for id-mode properties, all in one commit.
        Same value rules as set_sha1_values_many."""
        return self.__set_values(PropertyMode.id.value, values, tag_color)

    def __set_values(self, mode: str, values: Mapping[int, Mapping[Any, Any]],
                     color: int | Callable[[str], int] | None) -> Commit | None:
        values = {pid: cells for pid, cells in values.items() if cells}
        if not values:
            return None
        # Held through the commit, so two threads never create the same new label twice
        with self.__lock:
            props = {p.id: p for p in self.get_properties(id=list(values))}
            commit = DataCommit()
            for pid, cells in values.items():
                prop = props.get(pid)
                if prop is None:
                    raise KeyError(f'Property {pid} does not exist')
                if prop.mode != mode:
                    raise ValueError(f'Property {pid} has mode {prop.mode!r}, not {mode!r}')
                if prop.dtype in _TAG_DTYPES:
                    cells = {k: _tag_list(v) for k, v in cells.items()}
                    labels = [t for v in cells.values() for t in v if isinstance(t, str)]
                    if labels:
                        ids, new = self.__tag_ids(prop, labels, color)
                        commit.tags.extend(new)
                        cells = {k: [ids[t] if isinstance(t, str) else t for t in v]
                                 for k, v in cells.items()}
                if mode == PropertyMode.sha1.value:
                    commit.sha1_values.extend(Sha1Value(property_id=pid, sha1=k, value=v)
                                              for k, v in cells.items())
                else:
                    commit.instance_values.extend(InstanceValue(property_id=pid, instance_id=k, value=v)
                                                  for k, v in cells.items())
            return self.apply_commit(commit)

    def apply_commit(self, commit: DataCommit, group_id: int = None) -> Commit | None:
        """Unified create/update/delete for the logged (revertable) entities.

        Returns None when the payload logs nothing. A write that sets what is already stored
        still makes a commit.
        """
        return self.__write(lambda w, gid: w.apply_commit(self._source, commit, group_id=gid),
                            group_id)

    def apply_upsert_commit(self, commit: UpsertCommit, group_id: int = None) -> Commit | None:
        return self.__write(lambda w, gid: w.apply_upsert_commit(self._source, commit, group_id=gid),
                            group_id)

    def apply_delete_commit(self, commit: DeleteCommit, group_id: int = None) -> Commit | None:
        return self.__write(lambda w, gid: w.apply_delete_commit(self._source, commit, group_id=gid),
                            group_id)

    # ------------------------------------------------------------------
    # Subcontents, cells by row id, weighted tags (09 §5, `plugin_api`)
    # Rows are named by id; `level` is 'instance' | 'file' | 'subcontent' (a read with None:
    # the property's first level; a write with None: any row of its mode; 'image' is accepted
    # for 'file', 'subimage' for 'subcontent'); zone coordinates are fractions 0..1 of the root
    # content's frame. Each write is one commit (joining the action call's group), undone
    # as one.
    # ------------------------------------------------------------------

    @contextmanager
    def __reader(self):
        with self.__data_conn() as conn:
            yield Reader(conn)

    def __commit_changes(self, build) -> Commit | None:
        """One commit of `build(reader, writer)`'s writer changes (None: nothing to write)."""
        def fn(w, gid):
            changes = build(Reader(w.conn), w.writer)
            if not changes:
                return None
            return w._api_commit(w.writer.commit(self._source, None, changes, group_id=gid))
        return self.__write(fn, None)

    def subcontents(self, parent_ids: Iterable[int] | None = None, ids: Iterable[int] | None = None,
                    root_ids: Iterable[int] | None = None) -> list[dict]:
        """Subcontent rows {id, parent_id, root_id, label, x0, y0, x1, y1, polygon}
        (fractions 0..1 of the root's frame), by id."""
        with self.__reader() as r:
            return plugin_api.read_subcontents(r, None if parent_ids is None else list(parent_ids),
                                       None if ids is None else list(ids),
                                       None if root_ids is None else list(root_ids))

    def create_subcontents(self, parents: Iterable[int], boxes: Iterable[tuple],
                           labels: Iterable[str | None] | None = None,
                           polygons: Iterable[list | None] | None = None) -> list[int]:
        """Create subcontents: one per parent content, with its box (x0, y0, x1, y1) and its
        polygon (a flat [x, y, …]) as fractions 0..1 of the root's EXIF-rotated frame (rounded
        to 1/10000), and its label. Returns the new content ids, in order."""
        parents, boxes = list(parents), list(boxes)
        if not parents:
            return []
        labels = None if labels is None else list(labels)
        polygons = None if polygons is None else list(polygons)
        made: list[int] = []

        def build(r, writer):
            made[:] = list(writer.reserve_ids('contents', len(parents)))
            return plugin_api.subcontent_rows(made, parents, boxes, labels, polygons)
        self.__commit_changes(build)
        return list(made)

    def delete_subcontents(self, ids: Iterable[int]) -> Commit | None:
        """Delete subcontents, with their values and their own subcontents (undoable)."""
        ids = plugin_api.check_row_ids(ids)
        return self.__commit_changes(lambda r, w: plugin_api.subcontent_deletes(ids))

    def subimages(self, file_ids: Iterable[int] | None = None,
                  ids: Iterable[int] | None = None, *, image_ids: Iterable[int] | None = None) -> list[dict]:
        """`subcontents` under the root contents `file_ids` (the older name; `image_ids=`
        is accepted for `file_ids=`)."""
        if file_ids is None:
            file_ids = image_ids
        with self.__reader() as r:
            return plugin_api.read_subimages(r, None if file_ids is None else list(file_ids),
                                     None if ids is None else list(ids))

    def create_subimages(self, rects: Iterable[tuple], labels: Iterable[str | None] | None = None) -> list[int]:
        """`create_subcontents` from (file_id, x0, y0, x1, y1) tuples (the older shape)."""
        rects = [tuple(r) for r in rects]
        return self.create_subcontents([r[0] for r in rects], [r[1:] for r in rects], labels)

    def delete_subimages(self, ids: Iterable[int]) -> Commit | None:
        """`delete_subcontents` (the older name)."""
        return self.delete_subcontents(ids)

    def cell_values(self, property_id: int, level: str | None = None,
                    ids: Iterable[int] | None = None) -> dict:
        """{row id: value} of one property at one level. Weighted cells are lists of
        (tag id, weight), multi_tags cells lists of tag ids."""
        with self.__reader() as r:
            return plugin_api.read_values(r, property_id, level, ids)

    def set_values(self, property_id: int, values: Mapping, *, level: str | None = None) -> Commit | None:
        """Write {row: value} for one property in one commit; None clears a cell.

        With `level`, rows are instance / file / subcontent ids. Without it, the legacy keys:
        sha1 for a sha1-mode property, instance id for an id-mode one (set_sha1_values /
        set_instance_values)."""
        if level is None:
            prop = self.get_properties(id=property_id)
            if not prop:
                raise KeyError(f'Property {property_id} does not exist')
            if prop[0].mode == PropertyMode.sha1.value:
                return self.set_sha1_values(property_id, values)
            return self.set_instance_values(property_id, values)
        return self.__commit_changes(lambda r, w: plugin_api.value_changes(r, property_id, values, level))

    def set_tags(self, property_id: int, tags: Mapping[int, Iterable[int]], *,
                 level: str | None = None) -> Commit | None:
        """Write {row id: [tag ids]} for a tag / multi_tags property (the whole cell)."""
        return self.__commit_changes(
            lambda r, w: plugin_api.value_changes(r, property_id, tags, level, plugin_api.TAG_ROW_DTYPES))

    def set_weighted_tags(self, property_id: int, tags: Mapping[int, Iterable[tuple]], *,
                          level: str | None = None) -> Commit | None:
        """Write {row id: [(tag id, weight)]} for a weighted_multi_tags property (whole cell)."""
        return self.__commit_changes(
            lambda r, w: plugin_api.value_changes(r, property_id, tags, level, {'weighted_multi_tags'}))

    def _fire_on_write(self) -> None:
        # Without the project's connections, the project is told here to check data.db.
        if self._on_write:
            try:
                self._on_write()
            except Exception:
                logging.exception('plugin interface: on_write failed')

    # ------------------------------------------------------------------
    # Vectors — vectors.db
    # ------------------------------------------------------------------

    def get_vector_types(self, source: str = None) -> List[VectorType]:
        with self.__vector_db() as mdb:
            return mdb.get_vector_types(source=source) if source else mdb.get_vector_types()

    def upsert_vector_type(self, vt: VectorType) -> VectorType:
        """Insert or update a vector type. If vt.id < 0 vectors.db allocates a new id."""
        with self.__vector_db() as mdb:
            if vt.id < 0:
                return mdb.add_vector_type(VectorType(id=-1, source=vt.source, params=vt.params))
            mdb.upsert_vector_type(vt)
        return vt

    def delete_vector_type(self, type_id: int) -> None:
        with self.__vector_db() as mdb:
            mdb.delete_vector_type(type_id)

    def get_vectors(self, type_id: int, content_ids: List[int] = None,
                    progress: Callable[[int, int], None] = None) -> List[Vector]:
        """The vectors of a type, all or those of `content_ids`. `progress(done, total)`, when
        given, is called while the vectors are read."""
        filters = {'type_id': type_id}
        if content_ids is not None:
            filters['content_id'] = list(content_ids)
        with self.__vector_db() as mdb:
            return mdb.get_vectors(progress=progress, **filters)

    def get_vector_matrix(self, type_id: int):
        """`(content ids int64, float32 matrix)` of every vector of a type, in id order:
        the fast read for a compute over all vectors."""
        with self.__vector_db() as mdb:
            return mdb.get_vector_matrix(type_id)

    def upsert_vectors(self, vectors: List[Vector]) -> None:
        """Insert or replace vectors, keyed (type_id, content_id)."""
        with self.__vector_db() as mdb:
            mdb.upsert_vectors(vectors)

    def get_vector_content_ids(self, type_id: int) -> set[int]:
        """Content ids that already have a vector of this type."""
        with self.__vector_db() as mdb:
            return set(mdb.get_vector_content_ids(type_id).tolist())

    def vector_exist(self, type_id: int, content_id: int) -> bool:
        with self.__vector_db() as mdb:
            return mdb.conn.execute("SELECT 1 FROM vectors WHERE type_id = ? AND content_id = ?",
                                    (type_id, content_id)).fetchone() is not None

    # ------------------------------------------------------------------
    # Stored images — media.db
    # ------------------------------------------------------------------

    def get_image_types(self) -> List[ImageType]:
        with self.__media_db() as mdb:
            return mdb.get_image_types()

    def pick_image_type(self, min_size: int | None = None) -> ImageType | None:
        """The stored rendition to read: the smallest whose longest side is at least
        min_size, else (or with no min_size) the largest. None if there is no image type."""
        types = self.get_image_types()
        sized = [t for t in types if t.width or t.height]
        if not sized:
            return types[0] if types else None
        def side(t: ImageType) -> tuple[int, int]:
            return max(t.width or 0, t.height or 0), t.id
        if min_size is not None:
            big_enough = [t for t in sized if side(t)[0] >= min_size]
            if big_enough:
                return min(big_enough, key=side)
        return max(sized, key=side)

    def get_image_bytes(self, type_id: int, content_ids: List[int]) -> dict[int, bytes]:
        """Stored image bytes of one rendition, {content id: bytes}. Contents without one are
        absent."""
        if not content_ids:
            return {}
        with self.__media_db() as mdb:
            return {img.content_id: img.data
                    for img in mdb.get_images(type_id=type_id, content_id=list(content_ids))}

    # ------------------------------------------------------------------
    # Maps — vectors.db
    # ------------------------------------------------------------------

    def get_maps(self, **filters) -> List[Map]:
        with self.__vector_db() as mdb:
            return mdb.get_maps(**filters)

    def upsert_map(self, map_: Map) -> Map:
        """Insert or update a map. If map_.id < 0 vectors.db allocates a new id."""
        with self.__vector_db() as mdb:
            if map_.id < 0:
                return mdb.add_map(map_)
            mdb.upsert_map(map_)
        return map_

    def delete_map(self, map_id: int) -> None:
        with self.__vector_db() as mdb:
            mdb.delete_map(map_id)

    # ------------------------------------------------------------------
    # Plugin params — project.db  (namespaced to plugin name automatically)
    # ------------------------------------------------------------------

    def load_params(self) -> dict | None:
        with self.__project_db() as db:
            row = db.get_user_defaults(user_id=f'plugin.{self._name}', key='params')
            return row.data if row else None

    def save_params(self, params: dict) -> None:
        with self.__project_db() as db:
            db.set_user_defaults(UserDefaults(
                user_id=f'plugin.{self._name}',
                key='params',
                data=params,
            ))

    # ------------------------------------------------------------------
    # Action registration  (used by APlugin — not called directly)
    # ------------------------------------------------------------------

    def register_action(self, fn: Callable, hooks: list[str] = None,
                        visible_if: dict[str, dict[str, list]] = None, run: str = 'now',
                        unique: bool = False, exclusive: str | None = None,
                        makes_task: bool = False) -> FunctionDescription:
        """Build a FunctionDescription and add fn to the project's actions. See
        `APlugin.add_action_easy` for the options."""
        desc = build_function_description(self._name, fn, hooks, visible_if, run, unique, exclusive)
        self._actions.add(fn, desc, owner=self._name, makes_task=makes_task)
        return desc

    def register_action_with_desc(self, fn: Callable, description: FunctionDescription) -> None:
        """Register fn with an explicit FunctionDescription."""
        self._actions.add(fn, description, owner=self._name)

    # ------------------------------------------------------------------
    # Tasks
    # ------------------------------------------------------------------

    def add_task(self, task: Task, high_priority: bool = False) -> Task:
        """Queue a task. It is stopped when the plugin is stopped."""
        task.owner = self._name
        group = current_group()
        start = task.start

        def start_in_group(*args, **kwargs):
            # queued during an action call: its writes join the call's group; queued
            # outside a call (a hook, another task's thread): the task run is its own unit
            scope = joined(group) if group is not None else write_group()
            with scope:
                return start(*args, **kwargs)
        task.start = start_in_group
        return self._tasks.add_task(task, high_priority=high_priority)

    def run_task(self, task: Task) -> Any:
        """Run a task now, on the calling thread, and return what its `start()` returns: for
        long work inside an action, so the user sees its steps and progress and can stop
        it. It does not wait behind queued tasks. Raises TaskCancelled when stopped."""
        task.owner = self._name
        return self._tasks.run_inline(task)

    # ------------------------------------------------------------------
    # CPU executor
    # ------------------------------------------------------------------

    def run_in_executor(self, fn: Callable, *args) -> Any:
        """Kept for compatibility with plugins written for the asyncio backend: just fn(*args).

        Routes and tasks already run in threads, so there is nothing to offload to.
        """
        return fn(*args)

    # ------------------------------------------------------------------
    # Events
    # ------------------------------------------------------------------

    def on_import_complete(self, callback: Callable[[int | None], None]) -> None:
        self._reg_import_complete(callback)

    def on_new_files(self, callback: Callable[[list[int]], None]) -> None:
        """callback(file_ids) after an import made new files (ids of the files that did not
        exist before it, ascending). Called after on_import_complete; not called when the
        import made no new file."""
        if self._reg_new_files:
            self._reg_new_files(callback)

    def on_folder_delete(self, callback: Callable[[List[Folder]], None]) -> None:
        """callback(folders) after folders are deleted through the project (the UI), alone or
        with their source: the deleted folders, subfolders included. Called in a queued task,
        after the commit; the vectors of the deleted images stay until they are erased. Not
        called for the plugin's own apply_delete_commit(), nor for an undo or a redo."""
        self._reg_delete(callback)

    def on_vector_type_delete(self, callback: Callable[[int], None]) -> None:
        """callback(type_id) after a vector type is deleted through the project (the UI).
        Not called for the plugin's own delete_vector_type()."""
        if self._reg_vector_type_delete:
            self._reg_vector_type_delete(callback)


def _tag_list(value: Any) -> list:
    """A tag cell value as a list: None → [], one id or label → [it]."""
    if value is None:
        return []
    if isinstance(value, (int, str)):
        return [value]
    return list(value)
