"""The application: its users, projects and plugins (panoptic.db), and the projects that are open."""
import logging
import threading
import uuid
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Iterator

from panoptic.core.errors import NotFoundError
from panoptic.core.panoptic.models import ProjectState
from panoptic.core.panoptic.passwords import check_password, hash_password
from panoptic.core.plugin.plugin_installer import SOURCE_GIT, SOURCE_PATH, SOURCE_PIP, PluginInstaller, torch_version
from panoptic.core.project.load_progress import LoadProgress
from panoptic.core.project.project import Project, create_project
from panoptic.core.project.project_files import delete_databases, delete_project_files, held_databases
from panoptic.panoptic_databases.panoptic import reader as panoptic_reader
from panoptic.panoptic_databases.panoptic.reader import Plugin, User
from panoptic.panoptic_databases.panoptic.schema import open_panoptic_db
from panoptic.panoptic_databases.panoptic.writer import Writer
from panoptic.panoptic_databases.project.reader import Reader as ProjectReader
from panoptic.panoptic_databases.project.schema import open_project_db
from panoptic.panoptic_databases.project.writer import Writer as ProjectWriter
from panoptic.panoptic_databases.sqlite import close_conn

logger = logging.getLogger(__name__)

#: the user of a client that chose none. The application makes it, and never removes it
DEFAULT_USER_ID = 'default'


class ProjectKnownError(ValueError):
    """The project of a folder is already known in another one: `folder`."""

    def __init__(self, folder: str):
        super().__init__(f'This project is already known, in {folder}. It was moved, or this folder is a copy.')
        self.folder = folder


class Panoptic:
    def __init__(self, db_path: str | Path):
        self.db_path = Path(db_path)
        self._installer = PluginInstaller(self.db_path.parent / 'plugins')
        self._conn = None
        self._db_lock = threading.RLock()   # one connection, for every thread
        self._projects: dict[str, Project] = {}
        self._tokens: dict[str, str] = {}   # token → user id, lost at the end
        self._lock = threading.Lock()
        # one lock per project: its open and its close never overlap
        self._project_locks: dict[str, threading.Lock] = {}

    # --- Open and close

    def start(self) -> None:
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = open_panoptic_db(self.db_path, check_same_thread=False)
        with self._db() as (reader, writer):
            if reader.user(DEFAULT_USER_ID) is None:
                writer.add_user(DEFAULT_USER_ID, DEFAULT_USER_ID, '')

    def close(self) -> None:
        with self._lock:
            projects, self._projects = list(self._projects.values()), {}
        for project in projects:
            try:
                project.close()
            except Exception:
                logger.exception('closing %s failed', project.folder)
        if self._conn is not None:
            close_conn(self._conn)
            self._conn = None

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_):
        self.close()

    @contextmanager
    def _db(self) -> Iterator[tuple[panoptic_reader.Reader, Writer]]:
        with self._db_lock:
            yield panoptic_reader.Reader(self._conn), Writer(self._conn)

    # --- Projects

    def projects_state(self) -> list[ProjectState]:
        with self._lock:
            loaded = set(self._projects)
        return [ProjectState(p.id, p.folder, p.name, p.excluded_plugins, p.id in loaded,
                             p.id not in loaded and not (Path(p.folder) / 'project.db').is_file())
                for p in self.projects()]

    def projects(self) -> list[panoptic_reader.Project]:
        with self._db() as (reader, _writer):
            return reader.projects()

    def project_row(self, project_id: str) -> panoptic_reader.Project:
        with self._db() as (reader, _writer):
            found = reader.project(project_id)
        if found is None:
            raise NotFoundError('project', [project_id])
        return found

    def loaded(self) -> list[Project]:
        with self._lock:
            return list(self._projects.values())

    def get_project(self, project_id: str) -> Project | None:
        """The project when it is open."""
        with self._lock:
            return self._projects.get(project_id)

    def create_project(self, name: str, folder: str | Path) -> str:
        """Make a project in a folder, made when missing, and register it. Returns its id. The other files of the
        folder are left alone; a folder that holds a project is refused."""
        folder = Path(folder)
        if folder.exists() and not folder.is_dir():
            raise ValueError(f'{str(folder)!r} is not a folder')
        found = held_databases(folder)
        if found:
            raise ValueError(f'{str(folder)!r} already holds a project ({", ".join(found)}): import it, or choose '
                             'another folder')
        self._check_folder_free(folder)
        try:
            create_project(folder, name)
            project = _read_project(folder)
            with self._db() as (_reader, writer):
                writer.add_project(project.id, str(folder), project.name, [])
        except BaseException:
            delete_databases(folder)   # a half-made project would refuse the next try
            raise
        return project.id

    def import_project(self, folder: str | Path, moved: bool = False) -> str:
        """Register the project of a folder. Returns its id. A project that is known elsewhere raises
        `ProjectKnownError`, unless the user said that it `moved` here."""
        folder = Path(folder)
        if not (folder / 'project.db').is_file():
            raise ValueError(f'{str(folder)!r} has no project.db: it is not the folder of a project')
        self._check_folder_free(folder)
        project = _read_project(folder)
        with self._db() as (reader, writer):
            known = reader.project(project.id)
            if known is None:
                writer.add_project(project.id, str(folder), project.name, [])
            elif not moved:
                raise ProjectKnownError(known.folder)
            elif self.get_project(project.id) is not None:
                raise ValueError(f'{known.name!r} is open: close it first')
            else:
                writer.set_project(project.id, str(folder), project.name, known.excluded_plugins)
        return project.id

    def _check_folder_free(self, folder: Path) -> None:
        if any(p.folder == str(folder) for p in self.projects()):
            raise ValueError(f'{str(folder)!r} is already registered')

    def load_project(self, project_id: str, progress: LoadProgress | None = None,
                     prepare: Callable[[Project], None] | None = None) -> Project:
        """Open a project, or give the one that is open. `prepare(project)` runs before it starts, to wire its
        callbacks. An open that fails closes what it opened."""
        lock = self._project_lock(project_id)
        if not lock.acquire(blocking=False):
            if progress:
                progress.step('wait')
            lock.acquire()
        try:
            project = self.get_project(project_id)
            return project if project is not None else self._open_project(project_id, progress, prepare)
        finally:
            lock.release()

    def _project_lock(self, project_id: str) -> threading.Lock:
        with self._lock:
            return self._project_locks.setdefault(project_id, threading.Lock())

    def _open_project(self, project_id: str, progress, prepare) -> Project:
        if progress:
            progress.step('check')
        row = self.project_row(project_id)
        folder = Path(row.folder)
        if not (folder / 'project.db').is_file():
            raise ValueError(f'{row.name!r} cannot be opened: there is no project in {row.folder}')
        found = _read_project(folder)
        if found.id != project_id:
            raise ValueError(f'{row.name!r} cannot be opened: {row.folder} holds another project now')
        if found.name != row.name:   # renamed from another computer
            with self._db() as (_reader, writer):
                writer.set_project(project_id, row.folder, found.name, row.excluded_plugins)
        project = Project(folder, [p for p in self.plugins() if p.name not in row.excluded_plugins])
        try:
            if prepare:
                prepare(project)
            project.start(progress)
        except BaseException:
            try:
                project.close()
            except Exception:
                logger.exception('closing %s after a failed open', folder)
            raise
        with self._lock:
            self._projects[project_id] = project
        return project

    def close_project(self, project_id: str, progress: LoadProgress | None = None) -> None:
        with self._project_lock(project_id):
            with self._lock:
                project = self._projects.pop(project_id, None)
            if project is not None:
                project.close(progress)

    def delete_project(self, project_id: str, delete_files: bool = False) -> None:
        """Forget a project. `delete_files` also deletes what Panoptic wrote in its folder."""
        row = self.project_row(project_id)
        self.close_project(project_id)
        with self._db() as (_reader, writer):
            writer.remove_project(project_id)
        if delete_files:
            delete_project_files(row.folder)

    def rename_project(self, project_id: str, name: str) -> None:
        """project.db has the name, which goes with the folder; panoptic.db a copy, for the list."""
        row = self.project_row(project_id)
        project = self.get_project(project_id)
        if project is not None:
            project.interface.set_name(name)
        else:
            if not (Path(row.folder) / 'project.db').is_file():
                raise ValueError(f'{row.name!r} cannot be renamed: its folder cannot be read')
            conn = open_project_db(Path(row.folder) / 'project.db')
            try:
                ProjectWriter(conn).set_project(name, ProjectReader(conn).project().description)
            finally:
                close_conn(conn)
        with self._db() as (_reader, writer):
            writer.set_project(project_id, row.folder, name, row.excluded_plugins)

    def set_excluded_plugins(self, project_id: str, excluded: list[str]) -> None:
        row = self.project_row(project_id)
        with self._db() as (_reader, writer):
            writer.set_project(project_id, row.folder, row.name, excluded)
        project = self.get_project(project_id)
        if project is not None:
            project.plugin_host.set_plugins([p for p in self.plugins() if p.name not in excluded])

    # --- Users

    def users(self) -> list[User]:
        with self._db() as (reader, _writer):
            return reader.users()

    def user(self, user_id: str) -> User:
        with self._db() as (reader, _writer):
            found = reader.user(user_id)
        if found is None:
            raise NotFoundError('user', [user_id])
        return found

    def create_user(self, name: str, description: str = '', password: str | None = None) -> User:
        user_id = str(uuid.uuid4())
        with self._db() as (_reader, writer):
            writer.add_user(user_id, name, description)
            if password:
                writer.set_password(user_id, hash_password(password))
        return self.user(user_id)

    def delete_user(self, user_id: str) -> None:
        if user_id == DEFAULT_USER_ID:
            raise ValueError('The default user cannot be deleted')
        self.user(user_id)
        with self._db() as (_reader, writer):
            writer.remove_user(user_id)
        with self._lock:
            self._tokens = {t: u for t, u in self._tokens.items() if u != user_id}

    def login(self, name: str, password: str) -> str:
        with self._db() as (reader, _writer):
            user = next((u for u in reader.users() if u.name == name), None)
            stored = reader.password_hash(user.id) if user else None
        if not check_password(password, stored):
            raise ValueError('Invalid credentials')
        token = str(uuid.uuid4())
        with self._lock:
            self._tokens[token] = user.id
        return token

    def logout(self, token: str) -> None:
        with self._lock:
            self._tokens.pop(token, None)

    def user_of_token(self, token: str) -> User | None:
        with self._lock:
            user_id = self._tokens.get(token)
        return self.user(user_id) if user_id else None

    # --- Settings: those of a user, whatever the project

    def settings(self, owner: str) -> dict[str, Any]:
        with self._db() as (reader, _writer):
            return reader.settings(owner)

    def set_settings(self, owner: str, values: dict[str, Any]) -> None:
        with self._db() as (_reader, writer):
            writer.set_settings(owner, values)

    # --- Plugins

    def plugins(self) -> list[Plugin]:
        with self._db() as (reader, _writer):
            return reader.plugins()

    def plugin(self, name: str) -> Plugin:
        with self._db() as (reader, _writer):
            found = reader.plugin(name)
        if found is None:
            raise NotFoundError('plugin', [name])
        return found

    def add_plugin(self, name: str, location: str, kind: str) -> Plugin:
        if any(p.name == name for p in self.plugins()):
            raise ValueError(f'Plugin {name!r} is already registered')
        if kind == SOURCE_PIP:
            folder = self._installer.install_from_pip(location)
        elif kind == SOURCE_GIT:
            folder = self._installer.install_from_git(location, name=name)
        elif kind == SOURCE_PATH:
            folder = self._installer.install_from_path(location)
        else:
            raise ValueError(f'Unknown kind of plugin {kind!r}')
        with self._db() as (_reader, writer):
            writer.add_plugin(name, folder, kind, location)
        return self.plugin(name)

    def find_plugin(self, name: str, location: str, kind: str) -> Plugin | None:
        """The plugin with this name, or the one from the same place under another name."""
        return next((p for p in self.plugins() if p.name == name or (p.kind, p.location) == (kind, location)), None)

    def reinstall_plugin(self, name: str) -> bool:
        """Returns whether torch changed: this process still uses the old one."""
        plugin = self.plugin(name)
        before = torch_version()
        folder = self._installer.reinstall(plugin)
        with self._db() as (_reader, writer):
            writer.set_plugin(name, folder, plugin.kind, plugin.location)
        return torch_version() != before

    def delete_plugin(self, name: str) -> None:
        plugin = self.plugin(name)
        with self._db() as (_reader, writer):   # first: a crash leaves a folder, not a plugin without its files
            writer.remove_plugin(name)
        self._installer.uninstall_files(plugin)


def _read_project(folder: Path):
    conn = open_project_db(folder / 'project.db')
    try:
        return ProjectReader(conn).project()
    finally:
        close_conn(conn)
