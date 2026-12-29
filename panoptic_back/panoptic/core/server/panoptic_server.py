"""PanopticServer — owns the Socket.IO server and all async wiring.

Responsibilities:
- sessions: who each client is and its project (`sessions.py`)
- the events: `changed` (a store has something new, below), `connection_state`, `jobs`, `notifs`,
  `project_progress` (the steps of a project open or close, sent to every client), and the two of
  the legacy migration
- opens and closes of one project run one at a time; clients asking for a project that is
  already opening wait for that same open

`changed` is `{project_id, store}`: the client reads the store again. Stores of a project, told to
its clients: `data` (data.db; with `sequence`, `reset`, `rewritten`: ask `/delta`), `vectors` (vector
types, vectors, maps), `media` (image types, atlas), `plugins` (its plugins and their actions),
`settings` (what every user of the project shares). Of the application, `project_id` null, told to
everyone: `projects`, `plugins`, `users`.
"""

import asyncio
import logging
import threading
import time
from typing import Callable

import anyio
import socketio

from panoptic.core.databases.panoptic.models import User
from panoptic.core.databases.panoptic.panoptic_db import DEFAULT_USER_ID
from panoptic.core.actions.job import job_view
from panoptic.models.models import TaskState
from panoptic.core.panoptic.panoptic import Panoptic
from panoptic.core.project.load_progress import LoadProgress
from panoptic.config import get_config
from panoptic_datadb.errors import NotFoundError
from panoptic.core.plugin.plugin_watcher import PluginWatcher
from panoptic.core.server.sessions import Session, Sessions


# ---------------------------------------------------------------------------
# PanopticServer
# ---------------------------------------------------------------------------

#: seconds between two looks at the jobs of a project nobody is on
IDLE_CHECK = 5.0


class PanopticServer:
    def __init__(self, panoptic: Panoptic, sio: socketio.AsyncServer):
        self._panoptic = panoptic
        self._sio      = sio

        self.sessions = Sessions()

        # the unsubscribe call of each loaded project's `changed` bridge (id → call)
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

        # Ends of sessions left without a socket (session id → task)
        self._releases: dict[str, asyncio.Task] = {}
        self._background: set[asyncio.Task] = set()   # kept until they end, stopped at shutdown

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
                    await self.changed('projects')
                if finished:
                    await self._emit_legacy_projects()

            loop = self._loop
            if loop is None:
                return
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(_emit()))

        return on_state

    async def shutdown(self) -> None:
        """Tear down all watchers and bridges before the process exits, then
        checkpoint each data.db so SQLite leaves no -wal/-shm files behind."""
        for task in list(self._background):
            task.cancel()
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
            session, new = self.sessions.connect(sid, (auth or {}).get('connection_id'), self.default_user())
            release = self._releases.pop(session.id, None)
            if release is not None:
                release.cancel()
            logging.info(f"connect sid={sid} connection_id={session.id}")
            # back after its project was released, or a new client of a user who had one open
            project = session.resume or (self._user_last_project.get(session.user.id) if new else None)
            await self.resume(session, project)

        @sio.event
        async def disconnect(sid):
            session = self.sessions.disconnect(sid)
            logging.info(f"disconnect sid={sid}")
            if session is not None and session.on_any():
                self._releases[session.id] = self._spawn(self._release_later(session))

    def _spawn(self, coro) -> asyncio.Task:
        task = asyncio.ensure_future(coro)
        self._background.add(task)
        task.add_done_callback(self._background.discard)
        return task

    # ------------------------------------------------------------------
    # Sessions
    # ------------------------------------------------------------------

    def default_user(self) -> User:
        users = self._panoptic.get_users()
        return next((u for u in users if u.id == DEFAULT_USER_ID), users[0])

    async def resume(self, session: Session, project_id: str | None) -> None:
        """Open `project_id` for a session on no project, when it still exists. The client is
        told where it is in any case."""
        session.resume = None
        if project_id and not session.on_any() and self._project_name(project_id) is not None:
            try:
                await self.load_project(project_id, session)
                return
            except Exception:
                logging.exception(f"opening project {project_id!r} again failed")
        await self._emit_connection_state(session)

    async def set_user(self, session: Session, user: User, follow: bool = True) -> None:
        """The session is `user`'s from now on. `follow`: on the project they had open last."""
        session.user = user
        last = self._user_last_project.get(user.id) if follow else None
        if last and not session.on(last) and self._project_name(last) is not None:
            await self.load_project(last, session)
        else:
            await self._emit_connection_state(session)

    async def user_deleted(self, user_id: str) -> None:
        """The sessions of a deleted user are the default user's."""
        self._user_last_project.pop(user_id, None)
        for session in self.sessions:
            if session.user.id == user_id:
                session.user = self.default_user()
                await self._emit_connection_state(session)
        await self.changed('users')

    async def _release_later(self, session: Session) -> None:
        """Take a session off its project when no socket of it comes back soon enough."""
        await asyncio.sleep(get_config().idle_close_seconds)
        self._releases.pop(session.id, None)
        id_ = session.project or session.loading
        if id_ is not None:
            logging.info(f"session {session.id} left project {id_!r}")
            session.project = session.loading = None
            session.resume = id_
            await self._close_when_idle(id_)

    async def _close_when_idle(self, id_: str) -> None:
        """Close a project nobody asked to close, when no session is on it and once its jobs are
        over: its users left them working."""
        while not self.sessions.on(id_):
            project = self._panoptic.get_project(id_)
            if project is None or not project.task_manager.busy():
                await self._close_if_unused(id_)
                return
            await asyncio.sleep(IDLE_CHECK)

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

    async def load_project(self, id_: str, session: Session | None) -> None:
        """Open project `id_` for the session (None: for a script, on no session). The client is
        told at once that it is loading (`connection_state.loading_project`), then follows the
        open's steps (`project_progress`). Raises when the open fails."""
        if session:
            session.loading = id_
            await self._emit_connection_state(session)

        task = self._opening.get(id_)
        if task is None:
            task = asyncio.ensure_future(self._open_project(id_))
            self._opening[id_] = task
        elif id_ in self._open_progress:
            # joining an open in flight: catch up with its steps
            if session and session.sids:
                await self._sio.emit('project_progress', self._open_progress[id_].snapshot(), to=session.sids)

        try:
            await asyncio.shield(task)
        except Exception:
            if session and session.loading == id_:
                session.loading = None
                await self._emit_connection_state(session)
            raise

        # the client may have left the loading screen (close_project) meanwhile
        if session and session.loading == id_:
            left = session.project if session.project != id_ else None
            session.loading, session.project = None, id_
            self._user_last_project[session.user.id] = id_
            await self._emit_connection_state(session)
            if left is not None:   # it went straight from one project to another
                self._spawn(self._close_when_idle(left))
        await self.changed('projects')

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
        """Bridge the project's task, notification and plugin events to the clients (once), and
        tell it which clients it has: only these hold its dead cells back (layout §7 readers
        rule 4)."""
        project.delta_floor.live = lambda: {s.id for s in self.sessions.on(id_)}
        if project.task_manager._on_update is None:
            project.task_manager._on_update = self._make_task_callback(id_, project)
        if project._on_plugins_changed is None:
            project._on_plugins_changed = lambda: self.changed_soon('plugins', id_)
        if project.media.on_changed is None:
            project.media.on_changed = lambda: self.changed_soon('media', id_)
        if project._on_notifs is None:
            project._on_notifs = self._make_notifs_callback(id_)

    async def close_project(self, id_: str, session: Session) -> None:
        """Take the session off project `id_` at once (also when it is still loading it), then
        close the project when no other session uses it."""
        if session.project == id_:
            session.project = None
        if session.loading == id_:
            session.loading = None
        self._user_last_project[session.user.id] = session.resume = None
        await self._emit_connection_state(session)
        await self._close_if_unused(id_)

    async def _close_if_unused(self, id_: str) -> None:
        """Close project `id_`, with its progress, when no session is on it or opening it."""
        if self.sessions.on(id_) or self._panoptic.get_project(id_) is None and id_ not in self._opening:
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
                if any(s.project == id_ for s in self.sessions):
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
        await self.changed('projects')

    async def delete_project(self, id_: str, delete_files: bool = False) -> None:
        """Unregister project `id_`: every session on it is taken off and told, then it is
        closed and deleted. Raises `NotFoundError` for an unknown one."""
        if self._project_name(id_) is None:
            raise NotFoundError('project', [id_])
        async with self._project_lock(id_):   # after an open or a close of it
            for session in self.sessions:
                if session.resume == id_:
                    session.resume = None
                if session.on(id_):
                    session.project = session.loading = None
                    await self._emit_connection_state(session)
            self._user_last_project = {u: p for u, p in self._user_last_project.items() if p != id_}
            self._unfollow(id_)
            await self._detach_plugin_watcher(id_)
            try:
                await anyio.to_thread.run_sync(
                    lambda: self._panoptic.delete_project(id_, delete_files=delete_files))
            finally:   # it is unregistered even when its files cannot be deleted
                await self.changed('projects')

    # ------------------------------------------------------------------
    # Watcher management
    # ------------------------------------------------------------------

    def _follow(self, id_: str, project) -> None:
        """Tell the project's clients each change of data.db and vectors.db, whoever wrote it."""
        unsub_data = project.follower.subscribe(lambda change: self.changed_soon(
            'data', id_, sequence=change.sequence, reset=change.reset, rewritten=change.rewritten))
        unsub_vectors = project.vectors_follower.subscribe(lambda _change: self.changed_soon('vectors', id_))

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
    # Events
    # ------------------------------------------------------------------

    async def changed(self, store: str, project_id: str | None = None, **more) -> None:
        """Tell the clients that `store` changed: those of the project, else everyone."""
        sids = None
        if project_id is not None:
            sids = self.sessions.sids_on(project_id)
            if not sids:
                return
        await self._sio.emit('changed', {'project_id': project_id, 'store': store, **more}, to=sids)

    def changed_soon(self, store: str, project_id: str | None = None, **more) -> None:
        """`changed`, from any thread. Events leave in the order of the calls."""
        self._loop.call_soon_threadsafe(
            lambda: asyncio.ensure_future(self.changed(store, project_id, **more)))

    async def _emit_connection_state(self, session: Session) -> None:
        if session.sids:
            await self._sio.emit('connection_state', session.view(), to=session.sids)

    # ------------------------------------------------------------------
    # Task callback bridge  (sync thread → async event loop)
    # ------------------------------------------------------------------

    def _make_task_callback(self, id_: str, project):
        """Return a sync callable that bridges task updates into the event loop.

        Throttled to at most 4 socket emissions per second. A throttled update is sent
        when the interval ends, so the UI always ends up with the latest states.
        States with no running task bypass the throttle.
        """
        loop   = self._loop
        sio    = self._sio
        server = self

        _INTERVAL  = 0.25          # seconds between emissions
        _last: list[float] = [0.0]
        _flush_scheduled: list[bool] = [False]

        def send() -> None:
            _last[0] = time.monotonic()

            jobs = {
                'project_id': id_,
                'jobs': [job_view(t) for t in project.task_manager.get_tasks() if t.job.listed],
            }

            async def _emit() -> None:
                sids = server.sessions.sids_on(id_)
                if sids:
                    await sio.emit('jobs', jobs, to=sids)

            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(_emit()))

        def flush() -> None:
            """Runs on the event loop at the end of a throttled interval."""
            _flush_scheduled[0] = False
            send()

        def on_update(states: list[TaskState]) -> None:
            elapsed = time.monotonic() - _last[0]
            terminal = not any(s.running for s in states)
            if terminal or elapsed >= _INTERVAL:
                send()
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
                sids = self.sessions.sids_on(id_)
                if sids:
                    await sio.emit('notifs', payload, to=sids)
            loop.call_soon_threadsafe(lambda: asyncio.ensure_future(_emit()))

        return on_notifs
