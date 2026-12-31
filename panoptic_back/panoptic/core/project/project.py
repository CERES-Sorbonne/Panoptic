"""One open project. Each part does its own work and is called directly:

- `data`: data.db, its commits, its reads, undo (`ProjectData`)
- `media`: the images and the vectors (`ProjectMedia`)
- `erasure`: compaction and erase (`ProjectErasure`)
- `interface`: the tabs and settings of the users (`ProjectInterface`)
- `plugin_host`: the plugins and their events (`PluginHost`)
- `actions`: what a user can start (`ActionPanel`), on top of the others; `task_manager` runs the jobs."""
import logging
import os
from pathlib import Path
from typing import Callable

from panoptic.core.actions.core_actions import add_core_actions
from panoptic.core.actions.panel import ActionPanel
from panoptic.core.dendro import cache as dendro_cache
from panoptic.core.errors import NotFoundError
from panoptic.core.exporter import Exporter
from panoptic.core.file_source.base import FileSourceReader, is_under
from panoptic.core.file_source.iiif_config import IIIFSourceConfig
from panoptic.core.file_source.iiif_reader import IIIFFileSourceReader
from panoptic.core.file_source.local_reader import LocalFileSourceReader
from panoptic.core.importer.importer import Uploads
from panoptic.core.project.gate import Gate
from panoptic.core.project.load_progress import LoadProgress
from panoptic.core.project.plugin_host import PluginHost
from panoptic.core.project.project_conns import ProjectConns, create_databases
from panoptic.core.project.project_data import ProjectData
from panoptic.core.project.project_erasure import SYSTEM, ProjectErasure
from panoptic.core.project.project_interface import ProjectInterface
from panoptic.core.project.project_media import THUMBNAILS_DIRTY, ProjectMedia
from panoptic.core.task.generate_thumbnails_task import GenerateThumbnailsTask
from panoptic.core.task.import_source_task import ImportSourceTask
from panoptic.core.task.task_manager import TaskManager
from panoptic.models.action_models import Notif
from panoptic.panoptic_databases.media.schema import open_media_db
from panoptic.panoptic_databases.media.writer import Writer as MediaWriter
from panoptic.panoptic_databases.panoptic.reader import Plugin
from panoptic.panoptic_databases.sqlite import close_conn

logger = logging.getLogger(__name__)


def create_project(folder: Path, name: str) -> None:
    """The files of a new project. Its images are kept at 1024 px, and in the small sizes media.db always has."""
    create_databases(folder, name)
    conn = open_media_db(folder / 'media.db')
    MediaWriter(conn).add_type('large', 'jpeg', 1024, 1024, True)
    close_conn(conn)


class Project:
    def __init__(self, folder: Path, plugins: list[Plugin] = ()):
        self.folder = Path(folder)
        self.conns = ProjectConns(self.folder)
        gate = Gate()
        self.data = ProjectData(self.conns, gate)
        self.media = ProjectMedia(self.conns, gate)
        self.erasure = ProjectErasure(self.conns, self.data, self.media)
        self.interface = ProjectInterface(self.conns)
        self.task_manager = TaskManager(on_thread_end=self.conns.release_thread)
        self.plugin_host = PluginHost(self, plugins)
        self.media.on_vector_type_deleted = self.plugin_host.trigger_vector_type_delete
        self.uploads = Uploads(self)
        self.exporter = Exporter(self)
        self.actions = ActionPanel(self)
        add_core_actions(self.actions, self)
        self.on_notifs: Callable[[list[Notif]], None] | None = None   # set by the server

    # --- Open and close

    def start(self, progress: LoadProgress | None = None) -> None:
        """Open the files of the project; each step is told to `progress`."""
        p = progress or LoadProgress(str(self.folder))
        p.plan('files', 'setup')
        p.step('files')
        self.conns.start()
        self.erasure.finish_pending()
        self.media.open()
        p.step('setup')
        self.plugin_host.load_enabled()
        if self.interface.settings(SYSTEM).get(THUMBNAILS_DIRTY):
            self.task_manager.add_task(GenerateThumbnailsTask(self))

    def close(self, progress: LoadProgress | None = None) -> None:
        p = progress or LoadProgress(str(self.folder), kind='close')
        p.plan('tasks', 'plugins', 'files')
        p.step('tasks')
        self.task_manager.close()
        p.step('plugins')
        self.plugin_host.stop_all(p.update)
        p.step('files')
        self.conns.close()
        dendro_cache.forget(self)

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_):
        self.close()

    # --- The change of a user

    def user_commit(self, payload: dict, user_id: str) -> dict:
        """`ProjectData.user_commit`, then the plugins are told the folders it deleted."""
        delete = payload.get('delete') or {}
        folders = self._subfolders(delete.get('folders') or [], delete.get('sources') or [])
        done = self.data.user_commit(payload, user_id)
        self.plugin_host.trigger_folder_delete(folders)
        return done

    def _subfolders(self, folder_ids: list[int], source_ids: list[int]) -> list[int]:
        """These folders and all those of these sources, with their subfolders."""
        if not folder_ids and not source_ids:
            return []
        with self.data.reader() as reader:
            folders = reader.folders()
        out = {i for i, f in folders.items() if i in folder_ids or f['source_id'] in source_ids}
        while more := {i for i, f in folders.items() if f['parent'] in out} - out:
            out |= more
        return sorted(out)

    # --- Sources and original files

    def import_task(self, reader: FileSourceReader) -> ImportSourceTask:
        return ImportSourceTask(self, reader)

    def source_reader(self, source_id: int, config: IIIFSourceConfig | None = None) -> FileSourceReader:
        """What reads a known source."""
        with self.data.reader() as reader:
            source = reader.file_sources().get(source_id)
        if source is None:
            raise NotFoundError('file source', [source_id])
        if source['dtype'] == 'iiif':
            return IIIFFileSourceReader(self, source['root_url'], config)
        return LocalFileSourceReader(self, source['root_url'])

    def original(self, content_id: int) -> dict | None:
        """Where the original of a content is: `{kind: 'local', path}` for a file of this computer that exists, else
        `{kind: 'iiif', source_id, url}`, None when there is none. For a subcontent, that of its image."""
        with self.data.reader() as reader:
            zone = reader.subcontents(ids=[content_id])
            files = reader.files(content_ids=[zone[0]['parent_id'] if zone else content_id])
            paths, sources, folders = reader.file_paths(files), reader.file_sources(), reader.folders()
        remote = None
        for f in files:
            source, path = sources[folders[f['folder_id']]['source_id']], paths[f['id']]
            if path is None:
                continue
            if source['dtype'] == 'iiif':
                remote = remote or {'kind': 'iiif', 'source_id': source['id'], 'url': path}
            elif (path := _inside(path, source['root_url'])) and os.path.isfile(path):
                return {'kind': 'local', 'path': path}
        return remote

    def local_paths(self) -> dict[int, str]:
        """Content → the path of one of its local files, whether it exists or not."""
        with self.data.reader() as reader:
            sources, folders, files = reader.file_sources(), reader.folders(), reader.files()
            paths = reader.file_paths(files)
        out = {}
        for f in files:
            source = sources[folders[f['folder_id']]['source_id']]
            if source['dtype'] == 'local' and f['content_id'] not in out and paths[f['id']]:
                path = _inside(paths[f['id']], source['root_url'])
                if path:
                    out[f['content_id']] = path
        return out


def _inside(path: str, root: str) -> str | None:
    """The path, None when it is outside of `root`: on Windows, a name with a `\\` can lead there."""
    path = os.path.normpath(path)
    return path if is_under(path, os.path.normpath(root)) else None
