"""ProjectData: what a plugin sees of the project it runs for (``plugin.project``).

* reads go straight to the SQLite files (read-only connections; data.db layout 3 only),
* data.db writes follow 09 §5.3 / 01 §7 rule 10: the writes of a *write unit* (an action call,
  a hook, a task run, or one ``commit()`` made outside any unit) are one commit, opened
  inactive, whose ``entity_log`` rows are flushed in one transaction when the unit ends; the
  commit is then applied like a redo (by the backend when connected: ``commit.open`` /
  ``commit.close``; here otherwise). New property, tag and group ids are reserved in data.db
  when written (01 §7 rule 4, D14),
* media.db vectors and maps are written directly, followed by a coalesced ``db.changed``,
* vector types go through ``vector_type.upsert`` (the backend allocates, writes, refreshes UIs),
* vector type and map ids come from ``ids.allocate`` (project.db).

Without a backend connection (``bridge=None``: unit tests, scripts) the SDK opens and applies
the commits itself, with the backend's writer (copied in ``db/layout3``).
"""
from __future__ import annotations

import logging
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from . import models as m
from .db import schema as s
from .db.connection import ConnectionPool, ProjectVersionError  # noqa: F401 (re-exported)
from .db.layout3 import placeholders, plugin_api as l5
from .db.layout3.adapter import L3_MODE, Adapter
from .db.layout3.adapter_writes import ApiWriter, _Translation
from .db.layout3.writer import TagRow, Value, Writer
from .db.reader import ProjectReader
from .db.writer import MediaWriter, allocate_ids, assign_placeholder_ids

log = logging.getLogger('panoptic_plugin.project')

CHANGE_FLUSH_INTERVAL = 1.0


class ProjectData(ProjectReader):
    def __init__(self, plugin_name: str, project_path: str | Path, data_dir: str | Path | None = None,
                 bridge=None, direct_data_writes: bool = False, project_id: str | None = None):
        self.base_path = Path(project_path)
        self.project_id = project_id
        self.plugin_name = plugin_name
        self.data_dir = Path(data_dir) if data_dir else self.base_path / 'plugin_data' / plugin_slug(plugin_name)
        self.pool = ConnectionPool({
            'data': self.base_path / 'data.db',
            'media': self.base_path / 'media.db',
            'project': self.base_path / 'project.db',
        })
        super().__init__(self.pool)
        self._adapter().get_max_commit_id()   # refuses a data.db that is not layout 3, now
        self._bridge = bridge
        self.direct_data_writes = direct_data_writes
        self._units = threading.local()
        self._media_writer = MediaWriter(lambda: self.pool.write('media'))
        self._pending_media: dict[str, set] = {}
        self._pending_lock = threading.Lock()
        self._flush_timer: threading.Timer | None = None
        self._last_flush = 0.0

    @property
    def connected(self) -> bool:
        return self._bridge is not None

    # ------------------------------------------------------------------
    # ids
    # ------------------------------------------------------------------

    def allocate_ids(self, kind: str, count: int = 1) -> int:
        """Reserve ``count`` consecutive ids of ``kind`` (properties, tags, property_groups,
        vector_types, maps); returns the first one. data.db ids are reserved in data.db (01 §7
        rule 4, D14), vector type and map ids in project.db (by the backend when connected)."""
        if kind not in s.PLUGIN_ID_KINDS:
            raise ValueError(f"plugins cannot allocate {kind!r} ids")
        if count < 1:
            raise ValueError("count must be >= 1")
        if kind in DATA_ID_KINDS:
            with self.pool.data_writer() as conn:
                return ApiWriter(conn, show_hidden=True).allocate(kind, count)[0]
        if self._bridge is not None:
            return int(self._bridge.call('ids.allocate', {'kind': kind, 'count': count})['start'])
        with self.pool.write('project') as cur:
            return allocate_ids(cur, kind, count)

    # ------------------------------------------------------------------
    # data.db writes
    # ------------------------------------------------------------------

    @contextmanager
    def write_unit(self, author: str | None = None, group_id: int | None = None):
        """Make the data.db writes of this thread one commit until the block ends (09 §5.3).

        The runtime opens one per action call (author = the call's user), hook and task run.
        Nested blocks share the outer unit. Inside a unit ``commit()`` returns the real ids at
        once but no commit row (``CommitResult.pending``): the writes are checked and flushed
        when the block ends, then the commit is applied; an exception in the block (or a
        refused flush) writes nothing and is raised.
        """
        outer = getattr(self._units, 'unit', None)
        if outer is not None:
            yield outer
            return
        unit = WriteUnit(self, author, group_id)
        self._units.unit = unit
        try:
            yield unit
        except BaseException:
            self._units.unit = None
            unit.drop()
            raise
        self._units.unit = None
        unit.close()

    def _unit_overlay(self):
        return getattr(self._units, 'unit', None)

    def commit(self, commit: m.DataCommit, group_id: int | None = None, author: str | None = None,
               direct: bool | None = None) -> m.CommitResult:
        """Write a DataCommit (source = this plugin). Negative ids are placeholders: the result
        maps them to the ids reserved for them.

        Inside a write unit the writes join the unit's commit (``pending`` result; ``group_id``
        and ``author`` are the unit's). Outside, the call is a unit of its own and returns the
        applied commit (None when nothing changed). ``direct`` is kept for compatibility: a
        connected plugin always writes the log itself and lets the backend apply it.
        """
        _validate_commit(commit)
        if commit.is_empty():
            return m.CommitResult(commit=None)
        unit = getattr(self._units, 'unit', None)
        if unit is not None:
            return unit.add(commit)
        with self.write_unit(author=author, group_id=group_id) as unit:
            res = unit.add(commit)
        return m.CommitResult(commit=unit.result_commit, ids=res.ids, sequence=unit.result_sequence)

    # names of the old PluginProjectInterface
    apply_commit = commit

    def add_property(self, name: str, dtype: str, mode: str = 'sha1', readonly: bool = False,
                     property_group_id: int | None = None) -> m.Property:
        """Create a property owned by this plugin; returns it with its real id.
        ``readonly=True`` stores access='read': the UI cannot edit it, the plugin still can."""
        if mode == 'file':
            raise ValueError("file-mode properties no longer exist (layout 3): use mode 'id'")
        prop = m.Property(id=-1, dtype=dtype, mode=mode, name=name, access='read' if readonly else 'write',
                          tag_list_id=None, property_group_id=property_group_id)
        res = self.commit(m.DataCommit(properties=[prop]))
        new_id = res.real_id('properties', -1)
        return self.property(new_id) or m.Property(
            id=new_id, dtype=dtype, mode=mode, name=name, access=prop.access, tag_list_id=new_id,
            property_group_id=property_group_id, operation=s.OP_CREATE)

    def add_property_group(self, name: str) -> m.PropertyGroup:
        res = self.commit(m.DataCommit(property_groups=[m.PropertyGroup(id=-1, name=name)]))
        new_id = res.real_id('property_groups', -1)
        rows = self.get_property_groups(id=new_id)
        return rows[0] if rows else m.PropertyGroup(id=new_id, name=name, operation=s.OP_CREATE)

    def get_or_create_property(self, name: str, dtype: str, mode: str = 'sha1', readonly: bool = False,
                               property_group_id: int | None = None) -> m.Property:
        existing = self.find_property(name, dtype=dtype, mode=mode)
        return existing or self.add_property(name, dtype, mode, readonly, property_group_id)

    def add_tag(self, property_id: int, value: str, parents: list[int] | None = None,
                color: int | None = None) -> m.Tag:
        prop = self.property(property_id)
        if prop is None:
            raise KeyError(f"Property {property_id} not found")
        tag = m.Tag(id=-1, list_id=prop.tag_list_id, parents=parents or [], value=value, color=color)
        res = self.commit(m.DataCommit(tags=[tag]))
        new_id = res.real_id('tags', -1)
        rows = self.get_tags(id=new_id)
        return rows[0] if rows else m.Tag(id=new_id, list_id=prop.id, parents=tag.parents, value=value,
                                          color=color, operation=s.OP_CREATE)

    def set_values(self, property_id: int, values: dict, group_id: int | None = None,
                   level: str | None = None) -> m.CommitResult:
        """Set the values of one property: ``{instance_id | sha1 | file_id: value}`` depending
        on the property mode. For tag properties a value is the full list of tag ids.
        With ``level`` ('instance' | 'file' | 'subimage'; 'image' = 'file') rows are layout ids
        of that level."""
        if level is not None:
            return self._layout_write(lambda unit, r: unit.add_values(
                l5.value_changes(r, property_id, values, level, pending=unit.pending_properties())),
                group_id)
        prop = self.property(property_id)
        if prop is None:
            raise KeyError(f"Property {property_id} not found")
        c = m.DataCommit()
        if prop.mode == 'id':
            c.instance_values = [m.InstanceValue(property_id=prop.id, instance_id=k, value=v) for k, v in values.items()]
        elif prop.mode == 'sha1':
            c.sha1_values = [m.Sha1Value(property_id=prop.id, sha1=k, value=v) for k, v in values.items()]
        else:
            raise ValueError(f"Property {property_id} has mode {prop.mode!r}")
        return self.commit(c, group_id=group_id)

    def set_file_values(self, property_id: int, values: dict, group_id: int | None = None) -> m.CommitResult:
        """Write {file id: value} for a file (mode 'sha1') property, in the current write unit
        (one commit). None clears a cell; a tag cell is the full list of tag ids. Raises
        KeyError for an unknown file id."""
        sha1s = self.file_sha1s(list(values)) if values else {}
        missing = set(values) - set(sha1s)
        if missing:
            raise KeyError(f"Unknown file ids: {sorted(missing)}")
        prop = self.property(property_id)
        if prop is None:
            raise KeyError(f"Property {property_id} not found")
        if prop.mode != 'sha1':
            raise ValueError(f"Property {property_id} has mode {prop.mode!r}, not 'sha1'")
        return self.set_values(property_id, {sha1s[f]: v for f, v in values.items()}, group_id=group_id)

    # ------------------------------------------------------------------
    # data.db writes — layout 5 (09 §5.2, `layout3.plugin_api`): subimages, tags by row id,
    # weighted tags, sets. Same names and arguments as the backend's plugin interface.
    # ------------------------------------------------------------------

    def _layout_write(self, fn, group_id: int | None = None) -> m.CommitResult:
        """``fn(unit, reader)`` adds writer changes to the unit open on this thread, or to a
        unit of its own (one commit)."""
        unit = self._unit_overlay()
        if unit is not None:
            fn(unit, self._reader())
            return m.CommitResult(commit=None, pending=True)
        with self.write_unit(group_id=group_id) as unit:
            fn(unit, self._reader())
        return m.CommitResult(commit=unit.result_commit, sequence=unit.result_sequence)

    def _reserve(self, table: str, n: int) -> list[int]:
        with self.pool.data_writer() as conn:
            return list(Writer(conn).reserve_ids(table, n))

    def create_subimages(self, rects) -> list[int]:
        """Create subimages from (image_id, x0, y0, x1, y1), coordinates as fractions 0..1 of
        the EXIF-rotated frame (rounded to 1/10000). Returns the new ids, in order."""
        rects = list(rects)
        if not rects:
            return []
        for rect in rects:
            l5.rect(*rect[1:])   # refuse bad coordinates before reserving ids
        ids = self._reserve('subimages', len(rects))
        self._layout_write(lambda unit, r: unit.add_rows(l5.subimage_rows(ids, rects)))
        return ids

    def delete_subimages(self, ids) -> m.CommitResult:
        """Delete subimages with their values and memberships (undoable)."""
        ids = l5.check_row_ids(ids)
        return self._layout_write(lambda unit, r: unit.add_rows(l5.subimage_deletes(ids)))

    def set_tags(self, property_id: int, tags: dict, level: str | None = None) -> m.CommitResult:
        """Write {row id: [tag ids]} for a tag / multi_tags property (the whole cell)."""
        return self._layout_write(lambda unit, r: unit.add_values(
            l5.value_changes(r, property_id, tags, level, l5.TAG_ROW_DTYPES, unit.pending_properties())))

    def set_weighted_tags(self, property_id: int, tags: dict, level: str | None = None) -> m.CommitResult:
        """Write {row id: [(tag id, weight)]} for a weighted_multi_tags property (whole cell)."""
        return self._layout_write(lambda unit, r: unit.add_values(
            l5.value_changes(r, property_id, tags, level, {'weighted_multi_tags'},
                             unit.pending_properties())))

    def ensure_set(self, kind: str, name: str, parent: int | None = None) -> int:
        """The id of set `name` of `kind`, created (undoably) when missing, under set `parent`
        if given (a found set keeps its parent)."""
        unit = self._unit_overlay()
        if unit is not None and (kind, name) in unit.new_sets:
            return unit.new_sets[(kind, name)]
        found = self.sets(kind).get(name)
        if found is not None:
            return found
        (tag_id,) = self._reserve('tags', 1)

        def add(unit, r):
            unit.add_rows([l5.set_tag_row(r, kind, tag_id, name, parent)])
            unit.new_sets[(kind, name)] = tag_id
        self._layout_write(add)
        return tag_id

    def add_to_set(self, kind: str, set_id: int, row_ids) -> m.CommitResult:
        """Put rows (ids of `kind`) in a set. Rows already in it are skipped."""
        rows = l5.check_row_ids(row_ids)
        return self._layout_write(lambda unit, r: unit.add_values(l5.membership_changes(
            r, kind, set_id, rows, True, set(unit.new_sets.values()))))

    def remove_from_set(self, kind: str, set_id: int, row_ids) -> m.CommitResult:
        rows = l5.check_row_ids(row_ids)
        return self._layout_write(lambda unit, r: unit.add_values(l5.membership_changes(
            r, kind, set_id, rows, False, set(unit.new_sets.values()))))

    # ------------------------------------------------------------------
    # media.db writes
    # ------------------------------------------------------------------

    def upsert_vectors(self, vectors: list[m.Vector]) -> None:
        """Write vectors directly (INSERT OR REPLACE, short transactions)."""
        if not vectors:
            return
        self._media_writer.upsert_vectors(vectors)
        self._media_changed('vectors', {v.type_id for v in vectors})

    def delete_vectors(self, type_id: int, sha1s: list[str] | None = None) -> None:
        self._own_vector_type(type_id)
        self._media_writer.delete_vectors(type_id, sha1s)
        self._media_changed('vectors', {type_id})

    def upsert_vector_type(self, vt: m.VectorType) -> m.VectorType:
        """Create (``id < 0``) or update one of this plugin's vector types."""
        vt = m.VectorType(id=vt.id, source=self.plugin_name, params=dict(vt.params or {}))
        if self._bridge is not None:
            res = self._bridge.call('vector_type.upsert', {'vector_type': vt})
            return m.from_dict(m.VectorType, res['vector_type'])
        if vt.id < 0:
            vt = m.VectorType(id=self.allocate_ids('vector_types'), source=vt.source, params=vt.params)
        else:
            self._own_vector_type(vt.id)
        self._media_writer.upsert_vector_type(vt)
        return vt

    def delete_vector_type(self, type_id: int) -> None:
        if self._bridge is not None:
            self._bridge.call('vector_type.delete', {'id': type_id})
            return
        self._own_vector_type(type_id)
        self._media_writer.delete_vector_type(type_id)

    def upsert_map(self, map_: m.Map) -> m.Map:
        """Create (``id < 0``) or update one of this plugin's maps. Written directly (map data
        can be far larger than an RPC message), then announced with ``db.changed``."""
        if map_.id < 0:
            map_ = m.Map(id=self.allocate_ids('maps'), source=self.plugin_name, name=map_.name,
                         key=map_.key, count=map_.count, data=map_.data)
        else:
            existing = self.get_maps(id=map_.id)
            if existing and existing[0].source != self.plugin_name:
                raise PermissionError(f"map {map_.id} belongs to {existing[0].source!r}")
            map_ = m.Map(id=map_.id, source=self.plugin_name, name=map_.name, key=map_.key,
                         count=map_.count, data=map_.data)
        self._media_writer.upsert_map(map_)
        self._media_changed('maps', {map_.id}, flush=True)
        return map_

    def delete_map(self, map_id: int) -> None:
        if self._bridge is not None:
            self._bridge.call('map.delete', {'id': map_id})
            return
        self._media_writer.delete_map(map_id)

    def _own_vector_type(self, type_id: int) -> None:
        vt = self.vector_type(type_id)
        if vt is not None and vt.source != self.plugin_name:
            raise PermissionError(f"vector type {type_id} belongs to {vt.source!r}")

    # -- db.changed coalescing (media) ----------------------------------------------------
    def _media_changed(self, table: str, ids: set, flush: bool = False) -> None:
        if self._bridge is None:
            return
        with self._pending_lock:
            self._pending_media.setdefault(table, set()).update(ids)
            due = flush or time.monotonic() - self._last_flush >= CHANGE_FLUSH_INTERVAL
            if not due and self._flush_timer is None:
                self._flush_timer = threading.Timer(CHANGE_FLUSH_INTERVAL, self.flush_changes)
                self._flush_timer.daemon = True
                self._flush_timer.start()
        if due:
            self.flush_changes()

    def flush_changes(self) -> None:
        """Send the pending ``db.changed`` for media writes now."""
        with self._pending_lock:
            pending, self._pending_media = self._pending_media, {}
            if self._flush_timer is not None:
                self._flush_timer.cancel()
                self._flush_timer = None
            self._last_flush = time.monotonic()
        if not pending or self._bridge is None:
            return
        params: dict[str, Any] = {'db': 'media', 'tables': sorted(pending)}
        if 'vectors' in pending:
            params['vector_type_ids'] = sorted(pending['vectors'])
        if 'maps' in pending:
            params['map_ids'] = sorted(pending['maps'])
        self._bridge.notify('db.changed', params)

    def close(self) -> None:
        try:
            self.flush_changes()
        finally:
            self.pool.close()


def plugin_slug(name: str) -> str:
    """Folder name of a plugin's data dir (APlugin: '_'.join(name.split()).lower())."""
    return '_'.join(name.split()).lower()


def _validate_commit(commit: m.DataCommit) -> None:
    for p in commit.properties:
        if p.system_key:
            raise ValueError("plugins cannot create or change system properties")
        if p.id is None:
            raise ValueError("property id is required (use a negative placeholder for a new one)")
    for t in commit.tags:
        if t.id is None:
            raise ValueError("tag id is required (use a negative placeholder for a new one)")


def _commit_result(res: dict) -> m.CommitResult:
    row = res.get('commit')
    commit = None
    if row:
        commit = m.from_dict(m.Commit, row)
        if isinstance(commit.timestamp, str):
            try:
                commit.timestamp = s.parse_timestamp(commit.timestamp)
            except Exception:
                pass
    ids = {kind: {int(k): int(v) for k, v in mapping.items()} for kind, mapping in (res.get('ids') or {}).items()}
    return m.CommitResult(commit=commit, ids=ids, sequence=res.get('sequence'))


DATA_ID_KINDS = ('properties', 'tags', 'property_groups')


class WriteUnit:
    """The buffered data.db writes of one unit, one commit (01 §7 rule 10, 09 §5.3).

    The commit is opened inactive at the first write (by the backend when connected), the
    writes are translated by the backend's own translation (`adapter_writes._Translation`, the
    v2 DataCommit rules) into one list of writer changes, flushed as `entity_log` rows when the
    unit ends, and the commit is applied like a redo. ``properties`` / ``tags`` hold what the
    unit wrote, for the reads that answer from the buffer.
    """

    def __init__(self, data: ProjectData, author: str | None, group_id: int | None):
        self.data = data
        self.author = author
        self.group_id = group_id
        self.commit_id: int | None = None
        self.translation: _Translation | None = None
        self.properties: dict[int, m.Property | None] = {}
        self.tags: dict[int, m.Tag | None] = {}
        self.rows: list = []           # layout 5 writer rows / deletes (subimages, sets)
        self.cells: dict = {}          # (property id, level, row id) -> writer Value
        self.tag_rows: dict = {}       # (property id, level, row id, tag id) -> writer TagRow
        self.new_sets: dict = {}       # (kind, name) -> set id created in this unit
        self.result_commit: m.Commit | None = None
        self.result_sequence: int | None = None
        self._remote = data._bridge is not None and not data.direct_data_writes

    def add(self, commit: m.DataCommit) -> m.CommitResult:
        resolved, ids = assign_placeholder_ids(commit, self.data.allocate_ids)
        if self.translation is None:
            self.translation = _Translation(Adapter(self.data._data(), show_hidden=True))
        self.translation.data_commit(resolved)
        if self.commit_id is None:
            self._open()
        self._remember(resolved)
        return m.CommitResult(commit=None, ids=ids, pending=True)

    def add_rows(self, rows: list) -> None:
        """Writer `Create` / `Update` / `Delete` changes (the layout 5 API)."""
        if self.commit_id is None:
            self._open()
        self.rows.extend(rows)

    def add_values(self, values: list) -> None:
        """Writer `Value` changes; a later value of the same cell replaces the earlier one."""
        if not values:
            return
        if self.commit_id is None:
            self._open()
        for v in values:
            key = (v.property_id, v.level, v.row_id)
            if isinstance(v, TagRow):
                cell = self.cells.get(key)
                if cell is None:   # decided by the writer at flush
                    self.tag_rows[(*key, v.tag_id)] = v
                else:              # edits the whole cell written earlier in the unit
                    cur = set(cell.value or ())
                    new = cur | {v.tag_id} if v.add else cur - {v.tag_id}
                    self.cells[key] = Value(v.property_id, v.row_id, sorted(new) or None, level=v.level)
            else:
                if self.tag_rows:   # a whole-cell write replaces earlier row edits
                    self.tag_rows = {k: t for k, t in self.tag_rows.items() if k[:3] != key}
                self.cells[key] = v

    def pending_properties(self) -> dict:
        """Properties written in this unit, as `{id: {id, dtype, mode}}` (layout modes)."""
        return {pid: {'id': pid, 'dtype': p.dtype, 'mode': L3_MODE.get(p.mode, p.mode)}
                for pid, p in self.properties.items() if p is not None}

    def pending_cells(self) -> dict:
        return {k: v.value for k, v in self.cells.items()}

    def _remember(self, c: m.DataCommit) -> None:
        for p in c.properties:
            if p.operation == s.OP_DELETE:
                self.properties[p.id] = None
                continue
            base = self.properties.get(p.id) or self.data.get_properties(id=p.id) or None
            if isinstance(base, list):
                base = base[0]
            fields = {f: getattr(p, f) for f in ('dtype', 'mode', 'name', 'access', 'property_group_id')
                      if getattr(p, f) is not None or base is None}
            merged = m.Property(**{**(base.__dict__ if base else {'id': p.id}), **fields})
            merged.tag_list_id, merged.operation = p.id, s.OP_CREATE
            merged.dtype = merged.dtype or 'text'
            merged.mode = merged.mode or 'sha1'
            self.properties[p.id] = merged
        for t in c.tags:
            if t.operation == s.OP_DELETE:
                self.tags[t.id] = None
            else:
                self.tags[t.id] = m.Tag(id=t.id, list_id=t.list_id, parents=list(t.parents or []),
                                        value=t.value, color=t.color, operation=s.OP_CREATE)

    def _open(self) -> None:
        if self._remote:
            res = self.data._bridge.call('commit.open', {'author': self.author})
            self.commit_id = int(res['commit_id'])
            return
        with self.data.pool.data_writer() as conn:
            self.commit_id = Writer(conn).open_plugin_commit(self.data.plugin_name, self.author)

    def close(self) -> None:
        """Flush the log, then apply the commit (a refused flush drops it and raises)."""
        if self.commit_id is None:
            return
        try:
            changes = self.translation.changes() if self.translation is not None else []
            changes += [*self.rows, *self.cells.values(), *self.tag_rows.values()]
            with self.data.pool.data_writer() as conn:
                writer = Writer(conn)
                # the translation's own placeholders (the tag list of a new tag property)
                changes, _ids = placeholders.resolve(conn, writer.reserve_ids, changes)
                writer.flush_plugin_commit(self.commit_id, changes)
        except BaseException:
            self.drop()
            raise
        if self._remote:
            res = self.data._bridge.call('commit.close', {'commit_id': self.commit_id,
                                                          'group_id': self.group_id})
            out = _commit_result(res)
            self.result_commit, self.result_sequence = out.commit, out.sequence
            return
        with self.data.pool.data_writer() as conn:
            applied = Writer(conn).apply_plugin_commit(self.commit_id, self.group_id)
            if applied is not None:
                adapter = Adapter(conn, show_hidden=True)
                self.result_commit = adapter.get_commit_by_id(applied.id)
                self.result_sequence = adapter.get_next_sequence()
        if applied is not None and self.data._bridge is not None:
            self.data._bridge.notify('db.changed', {'db': 'data', 'sequence': self.result_sequence,
                                                    'commit_ids': [applied.id]})

    def drop(self) -> None:
        """Forget the unit: its open commit and any flushed log rows are deleted."""
        if self.commit_id is None:
            return
        cid, self.commit_id = self.commit_id, None
        try:
            if self._remote:
                self.data._bridge.call('commit.close', {'commit_id': cid, 'drop': True})
            else:
                with self.data.pool.data_writer() as conn:
                    Writer(conn).drop_plugin_commit(cid)
        except Exception:
            log.exception(f'could not drop plugin commit {cid}')
