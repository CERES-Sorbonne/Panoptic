import hashlib
import logging
import threading
import uuid
from pathlib import Path
from typing import Callable, Optional

from panoptic.core.databases.panoptic.models import PluginKey, ProjectKey, User
from panoptic.core.databases.panoptic.panoptic_db import PanopticDB, open_panoptic_db
from panoptic.core.databases.project.project_db import project_db
from panoptic_datadb.sqlite_file import close_conn
from panoptic.core.panoptic.models import ProjectState
from panoptic.core.plugin.plugin_installer import (
    SOURCE_GIT, SOURCE_PATH, SOURCE_PIP, PluginInstaller, torch_version,
)
from panoptic.core.panoptic.legacy_migration import LegacyMigrationService
from panoptic.core.project.conversion import (
    STATUS_OK, MigrationError, check_project, convert_project,
)
from panoptic.core.project.load_progress import LoadProgress
from panoptic.core.project.project import Project
from panoptic.core.project.project_files import (
    delete_databases, delete_project_files, held_databases,
)


class Panoptic:
    def __init__(self, db_path: str | Path):
        self.db_path     = Path(db_path)
        self.plugins_dir = self.db_path.parent / 'plugins'

        self.db:         PanopticDB | None       = None
        self._installer: PluginInstaller | None  = None
        self.legacy:     LegacyMigrationService | None = None

        self._loaded_projects: dict[str, Project] = {}
        self._sessions:        dict[str, str]       = {}  # token → user_id
        self._lock = threading.Lock()
        self._converting: set[str] = set()  # project ids with a conversion running
        # one lock per project id: its open, close and conversion never overlap
        self._project_locks: dict[str, threading.Lock] = {}

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.db         = PanopticDB(open_panoptic_db(self.db_path))
        self._installer = PluginInstaller(self.plugins_dir)
        self.legacy     = LegacyMigrationService(self)

    def close(self):
        with self._lock:
            for project in list(self._loaded_projects.values()):
                try:
                    project.close()
                except Exception:
                    pass
            self._loaded_projects.clear()
        if self.db:
            close_conn(self.db.conn)   # the app owns panoptic.db's connection
            self.db = None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_):
        self.close()

    # ------------------------------------------------------------------
    # State
    # ------------------------------------------------------------------

    def get_projects_state(self) -> list[ProjectState]:
        with self._lock:
            loaded = dict(self._loaded_projects)
        states = []
        for k in self.db.get_projects():
            # a loaded project was checked when it was opened; its `problem` then tells about a
            # migration done at that open (backup and report paths), the only channel the front
            # already shows for a project
            compat = check_project(k.path) if k.id not in loaded else None
            problem = compat.reason if compat else _migration_note(loaded[k.id])
            states.append(ProjectState(
                id=k.id,
                path=k.path,
                name=k.name,
                excluded_plugins=k.excluded_plugins,
                loaded=k.id in loaded,
                status=compat.status if compat else STATUS_OK,
                problem=problem,
            ))
        return states

    # ------------------------------------------------------------------
    # Project management
    # ------------------------------------------------------------------

    def get_projects(self) -> list[ProjectKey]:
        return self.db.get_projects()

    def create_project(self, name: str, path: str | Path) -> ProjectKey:
        """Create a new project in the folder (made when missing) and register it. Other files of
        the folder are left alone; a folder that already holds a project is refused."""
        p = Path(path)
        if any(k.path == str(p) for k in self.db.get_projects()):
            raise ValueError(f"Path {str(p)!r} is already registered")
        if p.exists() and not p.is_dir():
            raise ValueError(f"{str(p)!r} is not a folder")
        found = held_databases(p)
        if found:
            raise ValueError(f"{str(p)!r} already holds a project ({', '.join(found)}): "
                             f"import it, or choose another folder")
        # Project.start() creates the folder and seeds the DBs
        project = Project(p)
        try:
            project.start()
            project.set_name(name)   # project.db owns the name; panoptic.db keeps a copy for the list
            id_ = project.config.id
        except BaseException:
            try:
                project.close()
            except Exception:
                logging.exception("closing %s after a failed creation", p)
            delete_databases(p)   # a half-made project would refuse the next try
            raise
        project.close()
        return self.db.add_project(id_=id_, path=str(p), name=name)

    def import_project(self, path: str | Path) -> ProjectKey:
        """Register an existing project folder that already has a project.db."""
        p = Path(path)
        if not (p / 'project.db').exists():
            raise ValueError(f"{str(p)!r} has no project.db — not a Panoptic project folder")
        if any(k.path == str(p) for k in self.db.get_projects()):
            raise ValueError(f"Path {str(p)!r} is already registered")
        with project_db(p / 'project.db') as db:
            id_ = db.config.id
            name = db.config.name or p.name   # the name the project carries
        return self.db.add_project(id_=id_, path=str(p), name=name)

    def project_lock(self, id_: str) -> threading.Lock:
        """The lock held while project `id_` opens, closes or converts."""
        with self._lock:
            return self._project_locks.setdefault(id_, threading.Lock())

    def load_project(self, id_: str, progress: LoadProgress | None = None,
                     prepare: Callable[[Project], None] | None = None) -> Project:
        """Start a Project instance for the given id and keep it in memory.

        Two calls for one id never open it twice: the second waits for the first (or for a
        close or conversion of that project) and returns the same Project. `progress` is told
        each step; `prepare(project)` runs before the project starts (to wire its callbacks).
        A failed open closes what it opened."""
        lock = self.project_lock(id_)
        if not lock.acquire(blocking=False):
            if progress:
                progress.step('wait')
            lock.acquire()
        try:
            with self._lock:
                if id_ in self._loaded_projects:
                    return self._loaded_projects[id_]
            return self._open_project(id_, progress, prepare)
        finally:
            lock.release()

    def _open_project(self, id_: str, progress: LoadProgress | None,
                      prepare: Callable[[Project], None] | None) -> Project:
        if progress:
            progress.step('check')
        key = next((k for k in self.db.get_projects() if k.id == id_), None)
        if not key:
            raise ValueError(f"Project {id_!r} is not registered")

        # Opening an old-layout data DB would crash or silently drop data on the first edit
        compat = check_project(key.path)
        if compat.status != STATUS_OK:
            raise ValueError(f"Project {key.name!r} cannot be opened ({compat.status}): {compat.reason}")

        # Integrity check — detect copied/moved project folders
        with project_db(Path(key.path) / 'project.db') as db:
            actual_id = db.config.id
        if actual_id != id_:
            raise ValueError(
                f"ID mismatch: registered as {id_!r} but project.db contains "
                f"{actual_id!r}. Re-import the project to fix the registration."
            )

        all_plugins = self.db.get_plugins()
        project_plugins = [p for p in all_plugins if p.id not in key.excluded_plugins]
        project = Project(Path(key.path), plugin_keys=project_plugins)
        try:
            if prepare:
                prepare(project)
            project.start(progress)
        except BaseException as exc:
            # stop the task thread and close whatever start() opened
            try:
                project.close()
            except Exception:
                logging.exception("closing %s after a failed open", key.path)
            if isinstance(exc, MigrationError):
                # the original data.db is untouched (migrate_project's contract)
                raise ValueError(f"Project {key.name!r} cannot be opened: its data could not "
                                 f"be migrated to the new layout ({exc}). The project files "
                                 f"were not changed.") from exc
            raise

        with self._lock:
            self._loaded_projects[id_] = project
        return project

    def convert_project(self, id_: str) -> Path:
        """Migrate a project's data DB to the current layout in place. Returns the backup path."""
        key = next((k for k in self.db.get_projects() if k.id == id_), None)
        if not key:
            raise ValueError(f"Project {id_!r} is not registered")
        lock = self.project_lock(id_)
        if not lock.acquire(blocking=False):
            raise ValueError(f"Project {key.name!r} is opening, closing or converting")
        try:
            with self._lock:
                if id_ in self._loaded_projects:
                    raise ValueError(f"Project {key.name!r} is open")
                self._converting.add(id_)
            try:
                return convert_project(key.path)
            except MigrationError as exc:
                raise ValueError(f"Project {key.name!r} could not be migrated ({exc}). The "
                                 f"project files were not changed.") from exc
            finally:
                with self._lock:
                    self._converting.discard(id_)
        finally:
            lock.release()

    def close_project(self, id_: str, progress: LoadProgress | None = None):
        """Close project `id_` if it is open; waits for an open or conversion of it to end."""
        with self.project_lock(id_):
            with self._lock:
                project = self._loaded_projects.pop(id_, None)
            if project:
                project.close(progress)

    def get_project(self, id_: str) -> Optional[Project]:
        with self._lock:
            return self._loaded_projects.get(id_)

    def delete_project(self, id_: str, delete_files: bool = False):
        """Unregister a project. `delete_files` also deletes what Panoptic wrote in its folder;
        other files stay, and the folder with them (see `delete_project_files`)."""
        key = next((k for k in self.db.get_projects() if k.id == id_), None)
        if not key:
            raise ValueError(f"Project {id_!r} is not registered")
        self.close_project(id_)
        self.db.delete_project(id_)
        if delete_files:
            delete_project_files(key.path)

    def update_project(self, id_: str, name: str = None, excluded_plugins: list[str] = None) -> ProjectKey:
        key = next((k for k in self.db.get_projects() if k.id == id_), None)
        if not key:
            raise ValueError(f"Project {id_!r} is not registered")
        updated = ProjectKey(
            id=key.id,
            path=key.path,
            name=name if name is not None else key.name,
            excluded_plugins=excluded_plugins if excluded_plugins is not None else key.excluded_plugins,
        )
        project = self.get_project(id_)
        if name is not None:
            # project.db owns the name (it travels with the folder); panoptic.db keeps a copy
            if project is not None:
                project.set_name(name)
            elif (Path(key.path) / 'project.db').is_file():   # never create a missing folder
                with project_db(Path(key.path) / 'project.db') as db:
                    db.set_name(name)
        result = self.db.update_project(updated)
        if project is not None and excluded_plugins is not None:
            # Apply to the open project too: stop newly excluded plugins, load re-included ones
            project.set_plugin_keys([p for p in self.db.get_plugins() if p.id not in excluded_plugins])
        return result

    # ------------------------------------------------------------------
    # User management
    # ------------------------------------------------------------------

    def get_users(self) -> list[User]:
        return self.db.get_users()

    def create_user(self, name: str, description: str = '', password: str = None) -> User:
        if self.get_user_by_name(name):
            raise ValueError(f"User {name!r} already exists")
        return self.db.add_user(
            id_=str(uuid.uuid4()),
            name=name,
            description=description,
            password_hash=_hash_password(password) if password else None,
        )

    def update_user(self, user: User) -> None:
        self.db.update_user(user)

    def delete_user(self, user_id: str) -> None:
        self.db.delete_user(user_id)

    def get_user_by_name(self, name: str) -> Optional[User]:
        return next((u for u in self.db.get_users() if u.name == name), None)

    # ------------------------------------------------------------------
    # Session management  (in-memory, cleared on restart)
    # ------------------------------------------------------------------

    def login(self, username: str, password: str) -> str:
        user = self.get_user_by_name(username)
        if not user or not _verify_password(password, user.password_hash or ''):
            raise ValueError("Invalid credentials")
        token = str(uuid.uuid4())
        with self._lock:
            self._sessions[token] = user.id
        return token

    def logout(self, token: str) -> None:
        with self._lock:
            self._sessions.pop(token, None)

    def get_user_from_token(self, token: str) -> Optional[User]:
        with self._lock:
            user_id = self._sessions.get(token)
        if not user_id:
            return None
        return next((u for u in self.db.get_users() if u.id == user_id), None)

    # ------------------------------------------------------------------
    # Plugin management
    # ------------------------------------------------------------------

    def get_plugins(self) -> list[PluginKey]:
        return self.db.get_plugins()

    def add_plugin(self, name: str, source_path: str, source_type: str) -> PluginKey:
        if any(p.id == name for p in self.db.get_plugins()):
            raise ValueError(f"Plugin {name!r} is already registered")

        if source_type == SOURCE_PIP:
            install_path = self._installer.install_from_pip(source_path)
        elif source_type == SOURCE_GIT:
            install_path = self._installer.install_from_git(source_path, name=name)
        elif source_type == SOURCE_PATH:
            install_path = self._installer.install_from_path(source_path)
        else:
            raise ValueError(f"Unknown source_type {source_type!r}")

        return self.db.add_plugin(
            id_=name,
            install_path=install_path,
            source_type=source_type,
            source_path=source_path,
        )

    def find_plugin(self, name: str, source_path: str, source_type: str) -> PluginKey | None:
        # also matches the same source under another name (e.g. imported from an old database)
        return next((p for p in self.db.get_plugins()
                     if p.id == name or (p.source_type == source_type and p.source_path == source_path)), None)

    def reinstall_plugin(self, plugin_id: str) -> bool:
        """Returns True when torch changed: the running process still uses the old one."""
        plugin = next((p for p in self.db.get_plugins() if p.id == plugin_id), None)
        if not plugin:
            raise ValueError(f"Plugin {plugin_id!r} is not registered")
        torch_before = torch_version()
        install_path = self._installer.reinstall(plugin)
        self.db.update_plugin(PluginKey(
            id=plugin.id,
            install_path=install_path,
            source_type=plugin.source_type,
            source_path=plugin.source_path,
        ))
        return torch_version() != torch_before

    def delete_plugin(self, plugin_id: str) -> None:
        plugin = next((p for p in self.db.get_plugins() if p.id == plugin_id), None)
        if not plugin:
            return
        # Remove DB record first — a crash during filesystem cleanup leaves an
        # orphaned directory, not a broken DB reference.
        self.db.delete_plugin(plugin_id)
        self._installer.uninstall_files(plugin)


# ---------------------------------------------------------------------------
# Password helpers  (sha256 — sufficient for a local-first app)
# ---------------------------------------------------------------------------

def _hash_password(password: str) -> str:
    return hashlib.sha256(password.encode()).hexdigest()


def _verify_password(password: str, stored_hash: str) -> bool:
    return _hash_password(password) == stored_hash


def _migration_note(project: Project) -> str | None:
    m = project.migration
    if not m:
        return None
    return (f"data migrated to the new layout when opened ({m['seconds']} s); "
            f"backup: {m['backup']}; report: {m['report']}")
