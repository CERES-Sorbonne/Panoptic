"""PanopticServer — owns the Socket.IO server and all async wiring.

Responsibilities:
- Socket.IO event registration (connect, disconnect, load_project, close_project)
- Connection-state tracking: sid → connection_id → project_id
- data.db changes of each loaded project (its `DataFollower`) → socket db_update
- sync→async callback bridge for task updates
- Broadcasts: update_projects, update_plugins, update_users, connection_state, commits, tasks,
  project_progress (the steps of a project open or close, sent to every client)
- Opens and closes of one project run one at a time; clients asking for a project that is
  already opening wait for that same open
"""

import asyncio
import hashlib
import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Callable, Optional

import anyio
import msgspec

import socketio

from panoptic.core.databases.panoptic.models import User
from panoptic.core.databases.panoptic.panoptic_db import DEFAULT_USER_ID
from panoptic.core.actions.job import job_view
from panoptic.models.models import TaskState
from panoptic.core.panoptic.panoptic import Panoptic
from panoptic.core.project.load_progress import LoadProgress
from panoptic.config import get_config
from panoptic.core.plugin.plugin_watcher import PluginWatcher


# ---------------------------------------------------------------------------
# Connection state
# ---------------------------------------------------------------------------

@dataclass
class ConnectionState:
    connection_id: str
    user: User
    connected_project: Optional[str] = None
    loading_project: Optional[str] = None     # asked for, still opening
    connected_at: Optional[datetime] = None

    def __post_init__(self):
        if self.connected_at is None:
            self.connected_at = datetime.now()

    def to_dict(self) -> dict:
        return {
            'connection_id': self.connection_id,
            'user': {'id': self.user.id, 'name': self.user.name},
            'connected_project': self.connected_project,
            'loading_project': self.loading_project,
        }


# ---------------------------------------------------------------------------
# PanopticServer
# ---------------------------------------------------------------------------

class PanopticServer:
    def __init__(self, panoptic: Panoptic, sio: socketio.AsyncServer):
        self._panoptic = panoptic
        self._sio      = sio

        # Connection state
        self._sid_to_connection_id:   dict[str, str]             = {}
        self._connection_id_to_sids:  dict[str, list[str]]       = {}
        self._connection_states:      dict[str, ConnectionState] = {}
        self._connect_id_counter = 0

        # the unsubscribe call of each loaded project's db_update bridge (id → call)
        self._follower_unsubs: dict[str, Callable[[], None]] = {}

        # PluginWatcher per loaded project (only active with watch_plugins)
        self._plugin_watchers:      dict[str, PluginWatcher] = {}
        self._plugin_watcher_tasks: dict[str, asyncio.Task]  = {}

        # Opens and closes of one project run one at a time (id → lock); an open in flight is
        # shared by every connection that asks for that project (id → task, its progress)
        self._project_locks: dict[str, asyncio.Lock]   = {}
        self._opening:       dict[str, asyncio.Task]   = {}
        self._open_progress: dict[str, LoadProgress]   = {}

        # Last known project per user (user_id → project_id), in-memory only
        self._user_last_project: dict[str, str | None] = {}

        # asyncio loop — set in on_startup()
        self._loop: asyncio.AbstractEventLoop | None = None

        self._register_events()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def on_startup(self) -> None:
        """Call from FastAPI/uvicorn startup hook to capture the running event loop."""
        self._loop = asyncio.get_running_loop()
        self._start_legacy_scan()

    # ------------------------------------------------------------------
    # Legacy (0.x) project migration
    # ------------------------------------------------------------------

    def _start_legacy_scan(self) -> None:
        """Discover old-Panoptic projects off the startup path.

        Discovery must never block or crash startup, so it runs on its own
        thread and every exception dies here.
        """
        service = getattr(self._panoptic, 'legacy', None)
        if service is None:
            return
        service.on_migration_state = self._make_legacy_migration_callback()

        def _scan() -> None:
            try:
                scan = service.discover()
            except Exception:
                logging.exception("legacy project discovery failed")
                return
            try:
                self._loop.call_soon_threadsafe(
                    lambda: asyncio.ensure_future(self._emit_legacy_projects(scan)))
            except Exception:
                logging.exception("could not broadcast legacy_projects")

        threading.Thread(target=_scan, name='legacy-scan', daemon=True).start()

    async def _emit_legacy_projects(self, scan=None) -> None:
        from panoptic.routes.panoptic_routes import _legacy_scan_json
        if scan is None:
            service = getattr(self._panoptic, 'legacy', None)
            scan = service.scan if service else None
        await self._sio.emit('legacy_projects', _legacy_scan_json(scan))

    def _make_legacy_migration_callback(self):
        """sync (migration thread) -> async emit of `legacy_migration_state`."""
        from panoptic.routes.panoptic_routes import _legacy_run_json

        def on_state(run) -> None:
            payload = _legacy_run_json(run)
            finished = payload['status'] in ('done', 'failed')

            async def _emit() -> None:
                await self._sio.emit('legacy_migration_state', payload)
                if payload['status'] == 'done':
                    await self._emit_update_projects()
                if finished:
                    await self._emit_legacy_projects()

            loop = self._loop
            if loop is None:
                return
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(_emit()))

        return on_state

    async def shutdown(self) -> None:
        """Tear down all watchers and db_update bridges before the process exits, then
        checkpoint each data.db so SQLite leaves no -wal/-shm files behind."""
        for id_ in set(self._follower_unsubs) | set(self._plugin_watchers):
            self._unfollow(id_)
            await self._detach_plugin_watcher(id_)
        # a final TRUNCATE checkpoint of every still-loaded project's data.db
        await anyio.to_thread.run_sync(self._checkpoint_all_projects)

    def _checkpoint_all_projects(self) -> None:
        for project in self._panoptic._loaded_projects.values():
            try:
                project.conns.checkpoint_data()
            except Exception:
                logging.exception("WAL checkpoint failed for %s", project.data_db_path)

    # ------------------------------------------------------------------
    # Socket.IO event registration
    # ------------------------------------------------------------------

    def _register_events(self) -> None:
        sio = self._sio

        @sio.event
        async def connect(sid, environ, auth):
            client_connection_id = (auth or {}).get('connection_id')
            connection_id = client_connection_id or self._next_connection_id()

            if connection_id not in self._connection_states:
                default_user = self._get_default_user()
                self._connection_states[connection_id] = ConnectionState(
                    connection_id=connection_id,
                    user=default_user,
                )

            self._sid_to_connection_id[sid] = connection_id
            self._connection_id_to_sids.setdefault(connection_id, []).append(sid)

            logging.info(f"connect sid={sid} connection_id={connection_id}")
            await self._emit_update_projects(sids=[sid])
            await self._emit_update_plugins(sids=[sid])
            await self._emit_update_users(sids=[sid])

            # Restore last project for this user if one is remembered
            state = self._connection_states[connection_id]
            last_project = self._user_last_project.get(state.user.id)
            known_ids = {p.id for p in self._panoptic.db.get_projects()}
            if (last_project and last_project in known_ids and state.connected_project is None
                    and state.loading_project is None):
                try:
                    await self._load_project(last_project, connection_id)
                except Exception:
                    logging.exception(f"auto-restore project {last_project!r} failed")
                    await self._emit_connection_state(connection_id)
            else:
                await self._emit_connection_state(connection_id)

        @sio.event
        async def disconnect(sid):
            connection_id = self._sid_to_connection_id.pop(sid, None)
            if connection_id is None:
                return

            sids = self._connection_id_to_sids.get(connection_id, [])
            try:
                sids.remove(sid)
            except ValueError:
                pass

            if not sids:
                self._connection_id_to_sids.pop(connection_id, None)
                self._connection_states.pop(connection_id, None)
                # its floor no longer holds dead cells back (layout §7 readers rule 4)
                for project in list(self._panoptic._loaded_projects.values()):
                    project.forget_client(connection_id)
                logging.info(f"connection {connection_id} fully disconnected")
            else:
                logging.info(f"disconnect sid={sid}, {len(sids)} sids remain for {connection_id}")

        @sio.event
        async def load_project(sid, data: dict):
            id_ = data.get('id')
            connection_id = self._sid_to_connection_id.get(sid)
            if not id_ or not connection_id:
                return
            try:
                await self._load_project(id_, connection_id)
            except Exception as e:
                logging.exception(f"load_project failed for id={id_!r}: {e}")

        @sio.event
        async def close_project(sid, data: dict):
            id_ = data.get('id')
            connection_id = self._sid_to_connection_id.get(sid)
            if not id_ or not connection_id:
                return
            await self._close_project(id_, connection_id)

    # ------------------------------------------------------------------
    # Project wiring
    # ------------------------------------------------------------------

    def _project_lock(self, id_: str) -> asyncio.Lock:
        return self._project_locks.setdefault(id_, asyncio.Lock())

    def _project_name(self, id_: str) -> str | None:
        key = next((k for k in self._panoptic.db.get_projects() if k.id == id_), None)
        return key.name if key else None

    def _progress_emitter(self):
        """on_change for a LoadProgress: callable from any thread, keeps the order of snapshots."""
        loop = self._loop

        def on_change(snapshot: dict) -> None:
            loop.call_soon_threadsafe(
                lambda: asyncio.ensure_future(self._sio.emit('project_progress', snapshot)))

        return on_change

    async def _load_project(self, id_: str, connection_id: str) -> None:
        """Open project `id_` for the connection. The connection is told at once that it is
        loading (`connection_state.loading_project`), then follows the open's steps
        (`project_progress`). Raises when the open fails."""
        state = self._connection_states.get(connection_id)
        if state:
            state.loading_project = id_
            await self._emit_connection_state(connection_id)

        task = self._opening.get(id_)
        if task is None:
            task = asyncio.ensure_future(self._open_project(id_))
            self._opening[id_] = task
        elif id_ in self._open_progress:
            # joining an open in flight: catch up with its steps
            sids = self._connection_id_to_sids.get(connection_id) or []
            if sids:
                await self._sio.emit('project_progress', self._open_progress[id_].snapshot(), to=sids)

        try:
            await asyncio.shield(task)
        except Exception:
            if state and state.loading_project == id_:
                state.loading_project = None
                await self._emit_connection_state(connection_id)
            raise

        # the connection may have left the loading screen (close_project) meanwhile
        if state and state.loading_project == id_:
            state.loading_project = None
            state.connected_project = id_
            self._user_last_project[state.user.id] = id_
            await self._emit_connection_state(connection_id)
        await self._emit_update_projects()

    async def _open_project(self, id_: str):
        """The one open in flight for `id_`: after any close of it, with its progress."""
        progress = LoadProgress(id_, self._project_name(id_), on_change=self._progress_emitter())
        self._open_progress[id_] = progress
        progress.plan('check', 'project_db', 'migrate', 'upkeep', 'media', 'setup',
                      'watchers')
        try:
            lock = self._project_lock(id_)
            if lock.locked():
                progress.step('wait')
            async with lock:
                project = await anyio.to_thread.run_sync(
                    lambda: self._panoptic.load_project(
                        id_, progress, prepare=lambda p: self._wire_project(id_, p)))
                progress.step('watchers')
                # a project opened outside the server (legacy migration) is wired here
                self._wire_project(id_, project)
                if id_ not in self._follower_unsubs:
                    self._follow(id_, project)
                if get_config().watch_plugins and id_ not in self._plugin_watchers:
                    self._attach_plugin_watcher(id_, project)
            progress.done()
            return project
        except Exception as e:
            logging.exception(f"opening project {id_!r} failed")
            progress.fail(str(e) or type(e).__name__)
            raise
        finally:
            self._opening.pop(id_, None)
            self._open_progress.pop(id_, None)

    def _wire_project(self, id_: str, project) -> None:
        """Bridge the project's task, notification and plugin events to the clients (once)."""
        if project.task_manager._on_update is None:
            project.task_manager._on_update = self._make_task_callback(id_, project)
        if project._on_plugins_changed is None:
            project._on_plugins_changed = self._make_plugins_callback(id_)
        if project._on_notifs is None:
            project._on_notifs = self._make_notifs_callback(id_)

    async def _close_project(self, id_: str, connection_id: str) -> None:
        """Take the connection off project `id_` at once (also when it is still loading it),
        then close the project when no other connection uses it, with its progress."""
        state = self._connection_states.get(connection_id)
        if state:
            if state.connected_project == id_:
                state.connected_project = None
            if state.loading_project == id_:
                state.loading_project = None
            self._user_last_project[state.user.id] = None
        await self._emit_connection_state(connection_id)

        def in_use(loading_too: bool) -> bool:
            return any(s.connected_project == id_ or (loading_too and s.loading_project == id_)
                       for s in self._connection_states.values())

        if in_use(loading_too=True):
            return
        progress = LoadProgress(id_, self._project_name(id_), on_change=self._progress_emitter(),
                                kind='close')
        progress.plan('watchers', 'tasks', 'plugins', 'files')
        try:
            lock = self._project_lock(id_)
            if lock.locked():   # an open (or another close) of it is running: it ends first
                progress.step('wait_open')
            async with lock:
                # an open that held the lock may have connected someone meanwhile
                if in_use(loading_too=False):
                    progress.done()
                    return
                progress.step('watchers')
                self._unfollow(id_)
                await self._detach_plugin_watcher(id_)
                await anyio.to_thread.run_sync(
                    lambda: self._panoptic.close_project(id_, progress))
            progress.done()
        except Exception as e:
            logging.exception(f"closing project {id_!r} failed")
            progress.fail(str(e) or type(e).__name__)
        await self._emit_update_projects()

    # ------------------------------------------------------------------
    # Watcher management
    # ------------------------------------------------------------------

    def _follow(self, id_: str, project) -> None:
        """Send db_update to the project's clients on each change its follower sees."""
        unsub_data = project.follower.subscribe(self._make_data_change_callback(id_))
        unsub_vectors = project.vectors_follower.subscribe(self._make_vectors_change_callback(id_, project))

        def unsubscribe() -> None:
            unsub_data()
            unsub_vectors()
        self._follower_unsubs[id_] = unsubscribe

    def _unfollow(self, id_: str) -> None:
        unsubscribe = self._follower_unsubs.pop(id_, None)
        if unsubscribe is not None:
            unsubscribe()

    def _attach_plugin_watcher(self, id_: str, project) -> None:
        watcher = PluginWatcher(project)
        for key in project._plugin_keys:
            watcher.watch(key)
        if not watcher._watching:
            logging.info(f"plugin watcher: nothing to watch in project {id_!r}")
            return
        logging.info(f"plugin watcher: project {id_!r}, plugins {[k.id for k in project._plugin_keys]}")
        self._plugin_watchers[id_] = watcher
        task = asyncio.ensure_future(watcher.run())
        self._plugin_watcher_tasks[id_] = task

    async def _detach_plugin_watcher(self, id_: str) -> None:
        self._plugin_watchers.pop(id_, None)
        task = self._plugin_watcher_tasks.pop(id_, None)
        if task and not task.done():
            task.cancel()
            try:
                await task
            except (asyncio.CancelledError, Exception):
                pass

    # ------------------------------------------------------------------
    # Async broadcast helpers
    # ------------------------------------------------------------------

    async def _broadcast_update(self, id_: str, change) -> None:
        sids = self._get_project_sids(id_)
        if not sids:
            return
        await self._sio.emit('db_update', {'project_id': id_, 'sequence': change.sequence,
                                           'reset': change.reset, 'rewritten': change.rewritten},
                             to=sids)

    async def _emit_update_projects(self, sids: list[str] = None) -> None:
        await self._sio.emit('update_projects', to=sids)

    async def _emit_update_plugins(self, sids: list[str] = None) -> None:
        await self._sio.emit('update_plugins', to=sids)

    async def _emit_update_users(self, sids: list[str] = None) -> None:
        await self._sio.emit('update_users', to=sids)

    async def _emit_connection_state(self, connection_id: str) -> None:
        state = self._connection_states.get(connection_id)
        if state is None:
            return
        sids = self._connection_id_to_sids.get(connection_id)
        if not sids:
            return
        await self._sio.emit('connection_state', state.to_dict(), to=sids)

    def _get_default_user(self) -> User:
        users = self._panoptic.get_users()
        return next((u for u in users if u.id == DEFAULT_USER_ID), users[0])

    # ------------------------------------------------------------------
    # Task callback bridge  (sync thread → async event loop)
    # ------------------------------------------------------------------

    def _make_task_callback(self, id_: str, project):
        """Return a sync callable that bridges task updates into the event loop.

        Throttled to at most 4 socket emissions per second. A throttled update is sent
        when the interval ends, so the UI always ends up with the latest states.
        States with no running task bypass the throttle.
        """
        import time as _time

        loop   = self._loop
        sio    = self._sio
        server = self

        _INTERVAL  = 0.25          # seconds between emissions
        _last: list[float] = [0.0]
        _flush_scheduled: list[bool] = [False]
        _plugins_info_sent: set[str] = set()  # task IDs that already triggered plugins_info
        _atlas_sent: set[str] = set()         # task IDs that already triggered atlas event

        def send(states: list[TaskState]) -> None:
            _last[0] = _time.monotonic()

            # Only fire plugins_info once per LoadPluginTask instance (stale finished
            # tasks stay in get_states(), so we must deduplicate by task ID).
            new_plugin_done = [
                s for s in states
                if s.key == 'LoadPluginTask' and s.finished and s.id not in _plugins_info_sent
            ]
            plugin_task_finished = bool(new_plugin_done)
            _plugins_info_sent.update(s.id for s in new_plugin_done)

            new_atlas_done = [
                s for s in states
                if s.key == 'GenerateAtlasTask' and s.finished and s.id not in _atlas_sent
            ]
            atlas_task_finished = bool(new_atlas_done)
            _atlas_sent.update(s.id for s in new_atlas_done)

            payload = {
                'project_id': id_,
                'tasks': [s.model_dump(mode='json') for s in states],
            }
            jobs = {
                'project_id': id_,
                'jobs': [job_view(t) for t in project.task_manager.get_tasks() if t.job.listed],
            }

            async def _emit() -> None:
                sids = server._get_project_sids(id_)
                if sids:
                    await sio.emit('tasks', payload, to=sids)
                    await sio.emit('jobs', jobs, to=sids)
                    if plugin_task_finished:
                        await sio.emit('plugins_info', {'project_id': id_}, to=sids)
                    if atlas_task_finished:
                        await sio.emit('atlas', {'project_id': id_}, to=sids)

            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(_emit()))

        def flush() -> None:
            """Runs on the event loop at the end of a throttled interval."""
            _flush_scheduled[0] = False
            send(project.task_manager.get_states())

        def on_update(states: list[TaskState]) -> None:
            elapsed = _time.monotonic() - _last[0]
            terminal = not any(s.running for s in states)
            if terminal or elapsed >= _INTERVAL:
                send(states)
                return
            if not _flush_scheduled[0]:
                _flush_scheduled[0] = True
                delay = _INTERVAL - elapsed
                loop.call_soon_threadsafe(lambda: loop.call_later(delay, flush))

        return on_update

    def _make_notifs_callback(self, id_: str):
        """Return a sync callable that sends notifications (`Notif` list) to the project's clients."""
        loop = self._loop
        sio = self._sio

        def on_notifs(notifs: list) -> None:
            payload = [{'type': n.type.value, 'name': n.name, 'message': n.message, 'data': n.data}
                       for n in notifs]

            async def _emit() -> None:
                sids = self._get_project_sids(id_)
                if sids:
                    await sio.emit('notifs', payload, to=sids)
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(_emit()))

        return on_notifs

    def _make_plugins_callback(self, id_: str):
        """Return a sync callable that tells the project's clients to refetch plugins and actions."""
        loop = self._loop
        sio  = self._sio

        def on_plugins_changed() -> None:
            async def _emit() -> None:
                sids = self._get_project_sids(id_)
                if sids:
                    await sio.emit('plugins_info', {'project_id': id_}, to=sids)
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(_emit()))

        return on_plugins_changed

    def _make_vectors_change_callback(self, id_: str, project):
        """Return a callable (run from any thread) that sends the project's vector types
        (`vector_types`, the shape of GET /vector_types) on each `VectorsChange`."""
        loop = self._loop

        def on_change(_change) -> None:
            types = msgspec.to_builtins(project.get_vector_types())

            async def _emit() -> None:
                sids = self._get_project_sids(id_)
                if sids:
                    await self._sio.emit('vector_types', types, to=sids)
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(_emit()))

        return on_change

    def _make_data_change_callback(self, id_: str):
        """Return a callable (run from any thread) that schedules the db_update broadcast of a
        `DataChange` on the event loop."""
        loop = self._loop

        def on_change(change) -> None:
            loop.call_soon_threadsafe(
                lambda: asyncio.ensure_future(self._broadcast_update(id_, change)))

        return on_change

    # ------------------------------------------------------------------
    # Helpers
    # ------------------------------------------------------------------

    def _get_project_sids(self, id_: str) -> list[str]:
        result = []
        for conn_id, state in self._connection_states.items():
            if state.connected_project == id_:
                result.extend(self._connection_id_to_sids.get(conn_id, []))
        return result

    def _next_connection_id(self) -> str:
        self._connect_id_counter += 1
        raw = f"{time.time()}-{self._connect_id_counter}"
        return hashlib.sha1(raw.encode()).hexdigest()


