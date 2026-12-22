import json
import logging
import os
from pathlib import Path
from typing import Callable, List, Optional, Union

from panoptic.core.databases.datadb import compaction, migrate
from panoptic.core.dendro import cache as dendro_cache
from panoptic_datadb.reader import erase_dead_cells
from panoptic_datadb.schema import ensure_system_rows, open_data_db
from panoptic.core.databases.media.models import ImageAtlas, ImageType, Image, Map, Vector, VectorType
from panoptic.core.databases.panoptic.models import PluginKey
from panoptic.core.databases.project.models import ProjectConfig, TabData, UserDefaults
from panoptic.core.databases.data.models import (
    Commit, DataCommit, DeleteCommit, File, FileSource, Folder, Instance,
    InstanceTagValue, InstanceValue, Property, Sha1TagValue, Sha1Value, Tag, UpsertCommit,
)
from panoptic.core.file_source.processing import BROWSER_IMAGE_EXTENSIONS
from panoptic.core.project.data_actions import DataActionRun, DataActions
from panoptic.core.project.load_progress import LoadProgress
from panoptic.core.project.plugin_host import PluginHost
from panoptic.core.project.project_conns import ProjectConns
from panoptic.core.project.project_data import ProjectData
from panoptic.core.project.project_erasure import ProjectErasure
from panoptic.core.project.project_media import ProjectMedia
from panoptic.core.project.write_group import WriteGroup
from panoptic.core.actions.core_actions import add_core_actions
from panoptic.core.actions.panel import ActionPanel
from panoptic.core.task.task import Task
from panoptic.core.task.task_manager import TaskManager
from panoptic.core.importer.importer import Importer, ImportSessions
from panoptic.core.exporter import Exporter

logger = logging.getLogger(__name__)

#: name of the empty local file source a new project starts with (as v2)
DEFAULT_LOCAL_SOURCE = 'local_filesystem'


class Project:
    """One open project: the facade the routes, tasks and plugins call.

    It opens and closes the project's files (`start`, `close`) and hands each call to the part
    that owns it: `data` (data.db reads and writes, `ProjectData`), `erasure` (compaction and
    erases, `ProjectErasure`), `media` (media.db and vectors.db, `ProjectMedia`), `plugin_host`
    (plugins and their events, `PluginHost`), `data_actions` (Settings › Data, `DataActions`).
    `actions` (`ActionPanel`) is on top: what a user can start, each action calls the project.
    Every connection belongs to `conns` (`ProjectConns`)."""

    def __init__(self, folder: Path, plugin_keys: list[PluginKey] = None, on_update: Callable = None):
        self.folder           = Path(folder)
        self.project_db_path  = self.folder / 'project.db'
        self.data_db_path     = self.folder / 'data.db'
        self.media_db_path    = self.folder / 'media.db'
        self.vector_db_path   = self.folder / 'vectors.db'

        self.config: ProjectConfig = ProjectConfig()
        # every connection to the project's files, closed together (`ProjectConns`)
        self.conns = ProjectConns(self.folder)
        self.task_manager = TaskManager(on_update=on_update, on_thread_end=self.conns.release_thread)
        self.import_sessions = ImportSessions(self)
        self.exporter     = Exporter(self)

        # announces every data.db change (this process or another); started once data.db is open
        self.follower = self.conns.follower
        self.vectors_follower = self.conns.vectors_follower
        self.data = ProjectData(self.conns)
        self.media = ProjectMedia(self.conns)
        self.erasure = ProjectErasure(self.conns, self.data.writer,
                                      lambda: (self.media.media, self.media.vectors))
        self.plugin_host = PluginHost(self, plugin_keys)
        self.data.on_folders_deleted = self.plugin_host.trigger_folder_delete
        self.data_actions = DataActions(self)
        self.actions = ActionPanel(self)
        add_core_actions(self.actions, self)
        # notifications for the project's clients (`Notif` list), set by the server
        self._on_notifs: Optional[Callable[[list], None]] = None

        self._local_fs_id: int | None = None
        # Set by start() when it migrated data.db: {'report', 'backup', 'seconds'}
        self.migration: dict | None = None

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self, progress: LoadProgress | None = None):
        """Open the project's files. `progress` is told each step (`LoadProgress` keys:
        project_db, migrate, upkeep, media, setup)."""
        p = progress or LoadProgress(str(self.folder))
        p.plan('project_db', 'migrate', 'upkeep', 'media', 'setup')
        p.step('project_db')
        self.folder.mkdir(parents=True, exist_ok=True)
        with self._project_db() as db:
            self.config = db.config
            flags = db.get_flags()
        thumbnails_dirty = flags.thumbnails_dirty
        erased = self._open_data_db(p)
        self.conns.start_data()
        with self._project_db() as db:
            db.drop_id_registry()   # data.db is current: nothing reads the old registry now
        p.step('media')
        self.media.open(self.config.id)   # a media.db or vectors.db copied from another project is remapped
        if flags.erase_pending:   # an erase stopped before media.db and vectors.db followed
            self.erasure.drop_unheld_contents()
            self.erasure.set_erase_pending(False)
        elif erased is not None:   # a compaction left half done, finished by the open
            self.erasure.drop_contents(erased)
            self.erasure.set_erase_pending(False)
        self.media.setup_image_types()
        p.step('setup')
        self._ensure_system_properties()   # with the default local source of a new project
        self.ensure_local_file_source()
        self.plugin_host.load_enabled()
        if getattr(self, '_unclean_close', False):
            from panoptic.core.task.integrity_check_task import IntegrityCheckTask
            self.task_manager.add_task(IntegrityCheckTask(self))
        if thumbnails_dirty:
            # e.g. a converted legacy project: backfill the missing renditions
            # from the original files instead of asking for a re-import.
            from panoptic.core.task.generate_thumbnails_task import GenerateThumbnailsTask
            self.task_manager.add_task(GenerateThumbnailsTask(self))

    def _open_data_db(self, progress: LoadProgress):
        """Bring data.db to the current layout before anything reads it, then the open-time upkeep.

        - A v2, v1 or older data.db is migrated in place (`migrate.migrate_project`): the
          original is kept as `data.db.backup-<ts>`, the report written next to it. A
          `MigrationError` stops the open and leaves the original file untouched.
        - A missing data.db is created.
        - A compaction a crash left half done is finished (layout §7 rule 11), and every dead value
          or tag cell is erased: no client has caught up to anything yet (layout §7 readers rule 4).
        """
        if migrate.needs_migration(self.folder):
            progress.step('migrate')
            report = migrate.migrate_project(self.folder, progress=progress.sub())
            report_name = f"{report.backup.replace('.backup-', '.migration-')}.json"
            self.migration = {
                'backup': str(self.folder / report.backup),
                'report': str(self.folder / report_name),
                'seconds': round(report.seconds, 2),
                'source_kind': report.source_kind,
            }
            logger.info('data.db of %s migrated in %.1f s: backup %s, report %s',
                        self.folder, report.seconds, self.migration['backup'],
                        self.migration['report'])
        else:
            progress.skip('migrate')
        # No quick_check here: it reads the whole file (minutes on a big project) and a killed
        # process cannot damage a WAL file. With no clean-close stamp (crash, kill), the check
        # runs in the background once the project is open (`IntegrityCheckTask`).
        stamp = self._read_sound_stamp()
        self._unclean_close = not (stamp is not None and stamp == self._data_db_stamp())
        self._sound_stamp_path.unlink(missing_ok=True)
        conn = open_data_db(self.data_db_path)
        erased: tuple[int, ...] | None = None
        try:
            progress.step('upkeep')
            added = ensure_system_rows(conn)   # system rows a newer version defines
            if added:
                logger.info('added system properties %s to %s', added, self.data_db_path)
            if compaction.baseline(conn)[1] is not None:   # left by the old batched compaction
                self.erasure.set_erase_pending(True)
                done = compaction.compact(conn, 0, keep_content_ids=self.erasure.pending_old_content_ids())
                erased = done.content_ids if done else ()
                logger.info('finished a pending compaction of %s', self.data_db_path)
            with self._project_db() as db:
                if not db.get_flag('tag_cells_checked'):
                    lost = compaction.clear_lost_tag_cells(conn)
                    if lost:
                        logger.warning('cleared %d values naming an erased tag in %s', lost,
                                       self.data_db_path)
                    db.set_flag('tag_cells_checked', True)
            erase_dead_cells(conn)   # stores the horizon: a client from before this open reloads
        finally:
            conn.close()
        self._data_db_sound = True
        return erased   # the contents the compaction erased, None when none ran

    def _ensure_system_properties(self):
        """Write the empty default local file source of a project that has no source yet, in
        one `system` commit. The system properties themselves are created with the file at
        their fixed ids (`schema.create_system_rows`), never by a commit."""
        if not self.get_file_sources():
            commit = UpsertCommit()
            commit.file_sources[-1] = FileSource(
                id=-1, dtype='local', name=DEFAULT_LOCAL_SOURCE, root_url=None, metadata=None)
            self.apply_upsert_commit('system', commit)

    def ensure_local_file_source(self) -> int:
        """Id of the project's first local file source, creating the empty default one when
        there is none. Imports pick their own source per root (`local_source_for`)."""
        sources = [s for s in self.get_file_sources() if s.dtype == 'local']
        if not sources:
            commit = UpsertCommit()
            commit.file_sources[-1] = FileSource(
                id=-1, dtype='local', name=DEFAULT_LOCAL_SOURCE, root_url=None, metadata=None)
            self.apply_upsert_commit('system', commit)
            sources = [s for s in self.get_file_sources() if s.dtype == 'local']
        self._local_fs_id = min(s.id for s in sources)
        return self._local_fs_id

    def local_source_for(self, root: str) -> int:
        """The local file source an import of the folder `root` writes to (one source per
        root). A source whose root is `root` or one of its ancestors is reused (the import adds
        the folders in between); else the empty default source takes this root; else a new
        source is made, with `root` as its root_url."""
        root = os.path.normpath(root)
        local = [s for s in self.get_file_sources() if s.dtype == 'local']
        owners = [s for s in local if s.root_url and _is_under(root, s.root_url)]
        if owners:
            return max(owners, key=lambda s: len(s.root_url)).id
        used = {f.source_id for f in self.get_folders()}
        empty = [s for s in local if not s.root_url and s.id not in used]
        if empty:
            return min(s.id for s in empty)
        sid = self.allocate_file_sources(1)
        commit = UpsertCommit()
        commit.file_sources[sid] = FileSource(id=sid, dtype='local',
                                              name=os.path.basename(root) or root,
                                              root_url=root, metadata=None)
        self.apply_upsert_commit('import', commit)
        return sid

    @property
    def importer(self) -> Importer:
        """The CSV import session of no user in particular (`ImportSessions`)."""
        return self.import_sessions.of(None)

    @property
    def local_fs_id(self) -> int:
        return self._local_fs_id

    def close(self, progress: LoadProgress | None = None):
        """Stop the tasks and plugins and close the files. `progress` is told each step
        (tasks, plugins, files)."""
        p = progress or LoadProgress(str(self.folder), kind='close')
        p.plan('tasks', 'plugins', 'files')
        p.step('tasks')
        self.task_manager.close()
        p.step('plugins')
        self.plugin_host.stop_all(p.update)
        p.step('files')
        self.conns.close()
        self.media.closed()
        dendro_cache.forget(self)
        self._write_sound_stamp()


    # data.db and its WAL as a clean close left them: lets the next open skip quick_check

    @property
    def _sound_stamp_path(self) -> Path:
        return self.folder / 'data.db.sound'

    def _data_db_stamp(self) -> list | None:
        stamp = []
        for path in (self.data_db_path, self.data_db_path.with_name('data.db-wal')):
            try:
                st = path.stat()
            except FileNotFoundError:
                st = None
            # an empty WAL (any connection makes one) holds nothing: as good as none
            stamp += [st.st_size, st.st_mtime_ns] if st and st.st_size else [None, None]
        return stamp if stamp[0] is not None else None

    def _read_sound_stamp(self) -> list | None:
        try:
            return json.loads(self._sound_stamp_path.read_text())
        except (OSError, ValueError):
            return None

    def _write_sound_stamp(self) -> None:
        if not getattr(self, '_data_db_sound', False):   # never opened, or failed its check
            return
        stamp = self._data_db_stamp()
        if stamp is None:
            return
        try:
            self._sound_stamp_path.write_text(json.dumps(stamp))
        except OSError:
            logger.warning('could not write %s', self._sound_stamp_path)

    def integrity_checked(self, problems: list[str]) -> None:
        """The result of an integrity check: a damaged file gets no clean-close stamp (checked
        again at the next open) and the clients are told."""
        if not problems:
            logger.info('data.db of %s passed its integrity check', self.folder)
            return
        logger.error('data.db of %s is damaged: %s', self.folder, '; '.join(problems))
        self._data_db_sound = False
        if self._on_notifs:
            from panoptic.models.action_models import Notif, NotifType
            try:
                self._on_notifs([Notif(NotifType.ERROR, name='data.db',
                                       message='integrity_damaged', data={'problems': problems})])
            except Exception:
                logger.exception('could not send the integrity notification')

    def __enter__(self):
        self.start()
        return self

    def __exit__(self, *_):
        self.close()

    # ------------------------------------------------------------------
    # The parts, as the code that predates them reaches them
    # ------------------------------------------------------------------

    @property
    def _media(self):
        return self.media.media

    @property
    def _vectors(self):
        return self.media.vectors

    @property
    def _image_types(self) -> list[ImageType]:
        return self.media.image_types

    @property
    def plugins(self) -> list:
        return self.plugin_host.plugins

    @property
    def _plugin_keys(self) -> list[PluginKey]:
        return self.plugin_host.plugin_keys

    @property
    def _on_plugins_changed(self) -> Optional[Callable[[], None]]:
        return self.plugin_host.on_plugins_changed

    @_on_plugins_changed.setter
    def _on_plugins_changed(self, callback: Optional[Callable[[], None]]) -> None:
        self.plugin_host.on_plugins_changed = callback

    @property
    def delta_floor(self):
        return self.erasure.delta_floor

    @property
    def data_action(self) -> DataActionRun | None:
        """The last data action (Settings › Data)."""
        return self.data_actions.last

    @property
    def action(self) -> ActionPanel:
        return self.actions

    def _project_db(self):
        """`with self._project_db() as db`: this thread's kept project.db."""
        return self.conns.project.use()

    def _data_reader(self):
        """`with self._data_reader() as r`: the read API of data.db (the adapter's API shapes)."""
        return self.data.reader()

    def _data_writer(self):
        """`with self._data_writer() as w`: the write API of data.db (the writer behind the API
        payloads); the follower checks data.db once the block is over."""
        return self.data.writer.writer()

    def _media_db(self):
        """`with self._media_db() as db`: media.db on a connection for the block only."""
        from panoptic.core.databases.media.create import datastore_desc
        from panoptic.core.databases.media.media_db import MediaDB
        from panoptic.core.databases.sqlite_db import open_helper
        return open_helper(MediaDB, datastore_desc, self.media_db_path)

    def _set_erase_pending(self, on: bool) -> None:
        self.erasure.set_erase_pending(on)

    # ------------------------------------------------------------------
    # Project config
    # ------------------------------------------------------------------

    def set_name(self, name: str):
        with self._project_db() as db:
            db.set_name(name)
            self.config = db.config

    # ------------------------------------------------------------------
    # data.db (`ProjectData`)
    # ------------------------------------------------------------------

    def held_locations(self, folders=(), files=()) -> tuple[set, set]:
        return self.data.held_locations(folders, files)

    def content_ids(self, sha1s) -> dict[str, int]:
        return self.data.content_ids(sha1s)

    def dead_contents(self, sha1s) -> set[str]:
        return self.data.dead_contents(sha1s)

    def allocate_file_sources(self, val: Union[List[FileSource], int] = 1):
        return self.data.allocate('file_sources', val)

    def allocate_folders(self, val: Union[List[Folder], int] = 1):
        return self.data.allocate('folders', val)

    def allocate_files(self, val: Union[List[File], int] = 1):
        return self.data.allocate('files', val)

    def allocate_instances(self, val: Union[List[Instance], int] = 1):
        return self.data.allocate('instances', val)

    def allocate_properties(self, val: Union[List[Property], int] = 1):
        return self.data.allocate('properties', val)

    def allocate_property_groups(self, val: int = 1):
        return self.data.allocate('property_groups', val)

    def allocate_tags(self, val: Union[List[Tag], int] = 1):
        return self.data.allocate('tags', val)

    def get_commits(self, **filters) -> List[Commit]:
        return self.data.get_commits(**filters)

    def get_commit_stats(self, commit_ids: List[int]) -> dict:
        return self.data.get_commit_stats(commit_ids)

    def get_undo_redo(self, author: str = None,
                      all_authors: bool = False) -> tuple[List[Commit], List[Commit]]:
        return self.data.get_undo_redo(author=author, all_authors=all_authors)

    def get_file_sources(self, **filters) -> List[FileSource]:
        return self.data.get_file_sources(**filters)

    def get_folders(self, **filters) -> List[Folder]:
        return self.data.get_folders(**filters)

    def get_files(self, **filters) -> List[File]:
        return self.data.get_files(**filters)

    def get_instances(self, **filters) -> List[Instance]:
        return self.data.get_instances(**filters)

    def get_properties(self, **filters) -> List[Property]:
        return self.data.get_properties(**filters)

    def get_property_groups(self, **filters):
        return self.data.get_property_groups(**filters)

    def get_tags(self, **filters) -> List[Tag]:
        return self.data.get_tags(**filters)

    def get_instance_values(self, **filters) -> List[InstanceValue]:
        return self.data.get_instance_values(**filters)

    def get_sha1_values(self, **filters) -> List[Sha1Value]:
        return self.data.get_sha1_values(**filters)

    def get_instance_tag_values(self, **filters) -> List[InstanceTagValue]:
        return self.data.get_instance_tag_values(**filters)

    def get_sha1_tag_values(self, **filters) -> List[Sha1TagValue]:
        return self.data.get_sha1_tag_values(**filters)

    def get_sequence(self) -> int:
        return self.data.get_sequence()

    def get_tag_counts(self, property_id: int | None = None) -> list[dict]:
        return self.data.get_tag_counts(property_id)

    def count_instances_per_folder(self) -> dict[int, int]:
        return self.data.count_instances_per_folder()

    def get_file_path(self, content_id: int) -> str | None:
        return self.data.get_file_path(content_id)

    def get_local_paths(self) -> dict:
        return self.data.get_local_paths()

    def resolve_image_ref(self, content_id: int) -> dict | None:
        return self.data.resolve_image_ref(content_id)

    def apply_commit(self, source: str, commit: DataCommit, group_id: int = None,
                     author: str = None, group: WriteGroup | None = None) -> Commit | None:
        return self.data.apply_commit(source, commit, group_id, author, group)

    def apply_upsert_commit(self, source: str, commit: UpsertCommit, group_id: int = None,
                            author: str = None, group: WriteGroup | None = None,
                            sizes: dict | None = None) -> Commit | None:
        return self.data.apply_upsert_commit(source, commit, group_id, author, group, sizes)

    def apply_delete_commit(self, source: str, commit: DeleteCommit, group_id: int = None,
                            author: str = None, group: WriteGroup | None = None) -> Commit | None:
        return self.data.apply_delete_commit(source, commit, group_id, author, group)

    def commit_changes(self, build, source: str = 'ui', author: str = None,
                       group_id: int = None) -> Commit | None:
        return self.data.commit_changes(build, source, author, group_id)

    def delete_instances(self, instance_ids: list[int], source: str = 'ui', author: str = None) -> dict:
        return self.data.delete_instances(instance_ids, source, author)

    def delete_files(self, file_ids: list[int], source: str = 'ui', author: str = None) -> dict:
        return self.data.delete_files(file_ids, source, author)

    def delete_folders(self, folder_ids: list[int], source: str = 'ui', author: str = None) -> dict:
        return self.data.delete_folders(folder_ids, source, author)

    def delete_file_sources(self, source_ids: list[int], source: str = 'ui', author: str = None) -> dict:
        return self.data.delete_file_sources(source_ids, source, author)

    def observe(self, files=None, folders=None) -> int | None:
        return self.data.observe(files, folders)

    def set_commit_active(self, commit_id: int, active: bool):
        self.data.set_commit_active(commit_id, active)

    def undo(self, author: str = None) -> Commit | None:
        return self.data.undo(author)

    def redo(self, author: str = None) -> Commit | None:
        return self.data.redo(author)

    # ------------------------------------------------------------------
    # Erase (`ProjectErasure`)
    # ------------------------------------------------------------------

    def compact(self, horizon_commit_id: int) -> int | None:
        return self.erasure.compact(horizon_commit_id)

    def erase_deleted(self, keys=None, progress: LoadProgress | None = None) -> int:
        return self.erasure.erase_deleted(keys, progress)

    def erase_commit(self, commit_id: int) -> bool:
        return self.erasure.erase_commit(commit_id)

    def vacuum(self) -> dict:
        return self.erasure.vacuum()

    def client_caught_up(self, client: str | None, sequence: int) -> None:
        self.erasure.client_caught_up(client, sequence)

    def forget_client(self, client: str | None) -> None:
        self.erasure.forget_client(client)

    def erase_seen_dead_cells(self) -> int:
        return self.erasure.erase_seen_dead_cells()

    def run_data_action(self, kind: str, author: str = None) -> dict:
        return self.data_actions.run(kind, author)

    # ------------------------------------------------------------------
    # media.db and vectors.db (`ProjectMedia`)
    # ------------------------------------------------------------------

    def make_media_exportable(self) -> dict:
        return self.media.make_exportable(self.config.id)

    def get_image_types(self, **filters) -> List[ImageType]:
        return self.media.get_image_types(**filters)

    def get_image_stats(self) -> dict:
        return {'counts': self._media.get_image_stats(),
                'content_count': self.data.count_image_files()}

    def add_image_type(self, image_type: ImageType) -> ImageType:
        return self.media.add_image_type(image_type)

    def upsert_image_type(self, image_type: ImageType):
        self.media.upsert_image_type(image_type)

    def delete_image_type(self, image_type_id: int):
        self.media.delete_image_type(image_type_id)

    def get_images(self, **filters) -> List[Image]:
        return self._media.get_images(**filters)

    def get_best_image_bytes(self, content_id: int, size: int | None) -> bytes | None:
        """Thumbnail bytes of a content (`ProjectMedia.get_image_for_size`)."""
        return self.get_image_for_size(content_id, size)[0]

    def get_image_for_size(self, content_id: int, size: int | None) -> tuple[bytes | None, bool]:
        return self.media.get_image_for_size(content_id, size)

    def get_local_original_path(self, content_id: int) -> str | None:
        """Path of the original file when it is local, exists and a browser can show it."""
        ref = self.resolve_image_ref(content_id)
        if not ref or ref['kind'] != 'local':
            return None
        path = Path(ref['path'])
        if path.suffix.lower() not in BROWSER_IMAGE_EXTENSIONS or not path.exists():
            return None
        return str(path)

    def get_image_keys(self, content_ids: List[int]) -> set:
        return self._media.get_image_keys(content_ids)

    def upsert_images(self, images: List[Image]):
        self._media.upsert_images(images)

    def delete_image(self, type_id: int, content_id: int):
        self._media.delete_image(type_id, content_id)

    def get_image_atlases(self, **filters) -> List[ImageAtlas]:
        return self._media.get_image_atlases(**filters)

    def upsert_image_atlas(self, atlas: ImageAtlas):
        self._media.upsert_image_atlas(atlas)

    def get_vector_types(self, **filters) -> List[VectorType]:
        return self._vectors.get_vector_types(**filters)

    def add_vector_type(self, vector_type: VectorType) -> VectorType:
        """A new vector type, its id allocated by vectors.db."""
        return self._vectors.add_vector_type(vector_type)

    def upsert_vector_type(self, vector_type: VectorType):
        self._vectors.upsert_vector_type(vector_type)

    def delete_vector_type(self, vector_type_id: int):
        self._vectors.delete_vector_type(vector_type_id)
        self._trigger_vector_type_delete(vector_type_id)

    def get_vector_stats(self) -> dict:
        stats = self._vectors.get_vector_stats()
        stats['content_count'] = self.data.count_image_files()
        return stats

    def get_vectors(self, **filters) -> List[Vector]:
        return self._vectors.get_vectors(**filters)

    def get_vector_signature(self, type_id: int) -> int:
        """Moves whenever the vectors of vectors.db change, whoever wrote them (`VectorDB.change_count`)."""
        return self._vectors.change_count()

    def get_vector_content_ids(self, type_id: int):
        """Sorted int64 array of the content ids that have a vector of this type."""
        return self._vectors.get_vector_content_ids(type_id)

    def get_vector_matrix(self, type_id: int):
        """`(content ids, float32 matrix)` of every vector of a type (`VectorDB.get_vector_matrix`)."""
        return self._vectors.get_vector_matrix(type_id)

    def upsert_vectors(self, vectors: List[Vector]):
        self._vectors.upsert_vectors(vectors)

    def get_maps(self, **filters) -> List[Map]:
        return self._vectors.get_maps(**filters)

    def add_map(self, map_: Map) -> Map:
        """A new map, its id allocated by vectors.db."""
        return self._vectors.add_map(map_)

    def upsert_map(self, map_: Map):
        self._vectors.upsert_map(map_)

    def delete_map(self, map_id: int):
        self._vectors.delete_map(map_id)

    def get_tree(self, key: str) -> bytes | None:
        return self._vectors.get_tree(key)

    def has_tree(self, key: str) -> bool:
        return self._vectors.has_tree(key)

    def put_tree(self, key: str, vector_type_id: int, data: bytes, keep: int | None = None):
        self._vectors.put_tree(key, vector_type_id, data, keep)

    # ------------------------------------------------------------------
    # UI state  (project.db)
    # ------------------------------------------------------------------

    def get_tab_data(self, tab_id: str) -> Optional[TabData]:
        with self._project_db() as db:
            return db.get_tab_data(tab_id)

    def set_tab_data(self, tab: TabData):
        with self._project_db() as db:
            db.set_tab_data(tab)

    def get_user_tabs(self, user_id: str) -> List[TabData]:
        with self._project_db() as db:
            return db.get_user_tabs(user_id)

    def delete_tab_data(self, tab_id: str):
        with self._project_db() as db:
            db.delete_tab_data(tab_id)

    def get_user_defaults(self, user_id: str, key: str) -> Optional[UserDefaults]:
        with self._project_db() as db:
            return db.get_user_defaults(user_id, key)

    def get_all_user_defaults(self, user_id: str) -> list[UserDefaults]:
        with self._project_db() as db:
            return db.get_all_user_defaults(user_id)

    def set_user_defaults(self, defaults: UserDefaults):
        with self._project_db() as db:
            db.set_user_defaults(defaults)

    def set_user_defaults_bulk(self, items: list[UserDefaults]):
        with self._project_db() as db:
            db.set_user_defaults_bulk(items)

    # ------------------------------------------------------------------
    # Tasks
    # ------------------------------------------------------------------

    def import_folder(self, path: str) -> Task:
        return self.add_task(self.folder_import_task(path))

    def folder_import_task(self, path: str) -> Task:
        """The task that imports a folder, not queued yet."""
        from panoptic.core.file_source.local_reader import LocalFileSourceReader
        from panoptic.core.task.import_source_task import ImportSourceTask
        reader = LocalFileSourceReader(self, path)
        return ImportSourceTask(self, reader, commit_source='import')

    def import_iiif(self, manifest_url: str) -> Task:
        return self.import_iiif_with_config(manifest_url)

    def import_iiif_with_config(self, manifest_url: str, config=None) -> Task:
        return self.add_task(self.iiif_import_task(manifest_url, config))

    def iiif_import_task(self, manifest_url: str, config=None) -> Task:
        """The task that imports a IIIF collection or manifest, not queued yet."""
        from panoptic.core.file_source.iiif_config import IIIFSourceConfig
        from panoptic.core.file_source.iiif_reader import IIIFFileSourceReader
        from panoptic.core.task.import_source_task import ImportSourceTask
        if config is None:
            config = IIIFSourceConfig()
        elif not isinstance(config, IIIFSourceConfig):
            config = IIIFSourceConfig.from_dict(config)
        reader = IIIFFileSourceReader(self, manifest_url, config=config)
        return ImportSourceTask(self, reader, commit_source='iiif_import')

    def get_file_source_reader(self, file_source_id: int):
        """Reader bound to an existing FileSource row — for fetching bytes outside
        an import (e.g. the /image/raw serve proxy)."""
        from panoptic.core.file_source.registry import get_reader_for_source
        source = next((s for s in self.get_file_sources() if s.id == file_source_id), None)
        if source is None:
            return None
        return get_reader_for_source(self, source)

    def resync_file_source(self, source_id: int) -> list[Task]:
        """Queue `resync_task`. Safe to call repeatedly: the import reuses the FileSource row
        and reconciles added/removed files (`ImportSourceTask`)."""
        task = self.resync_task(source_id)
        return [self.add_task(task)] if task else []

    def resync_task(self, source_id: int) -> Task | None:
        """The task that imports the root of a FileSource again, not queued yet. None when the
        source does not exist or never imported anything."""
        source = next((s for s in self.get_file_sources() if s.id == source_id), None)
        if source is None:
            return None
        if source.dtype == 'local':
            root = next((f.path for f in self.get_folders(source_id=source_id)
                         if f.parent is None and f.path), None)
            return self.folder_import_task(root) if root else None
        if source.dtype == 'iiif':
            # no config: the reader uses the one the source has when the task runs
            return self.iiif_import_task(source.root_url)
        return []

    def add_task(self, task: Task, high_priority: bool = False) -> Task:
        return self.task_manager.add_task(task, high_priority=high_priority)

    def stop_task(self, task_id: str) -> bool:
        return self.task_manager.stop_task(task_id)

    def dismiss_task(self, task_id: str) -> bool:
        return self.task_manager.dismiss_task(task_id)

    def dismiss_finished_tasks(self) -> None:
        self.task_manager.dismiss_finished()

    def get_task_states(self):
        return self.task_manager.get_states()


    # ------------------------------------------------------------------
    # Plugins and their events (`PluginHost`)
    # ------------------------------------------------------------------

    def add_plugin(self, plugin) -> None:
        self.plugin_host.add_plugin(plugin)

    def get_plugin_keys(self) -> list[PluginKey]:
        """Plugins enabled for this project, running or not."""
        return list(self.plugin_host.plugin_keys)

    def get_plugin_descriptions(self) -> list:
        return self.plugin_host.get_plugin_descriptions()

    def is_plugin_loaded(self, name: str) -> bool:
        return self.plugin_host.is_plugin_loaded(name)

    def load_plugin(self, name: str) -> Task | None:
        return self.plugin_host.load_plugin(name)

    def unload_plugin(self, name: str) -> bool:
        return self.plugin_host.unload_plugin(name)

    def set_plugin_keys(self, keys: list[PluginKey]) -> None:
        self.plugin_host.set_plugin_keys(keys)

    def make_plugin_interface(self, plugin_name: str):
        return self.plugin_host.make_plugin_interface(plugin_name)

    def update_plugin_params(self, plugin_name: str, params: dict) -> None:
        self.plugin_host.update_plugin_params(plugin_name, params)

    def on_import_complete(self, callback: Callable, owner: str | None = None) -> None:
        self.plugin_host.on_import_complete(callback, owner)

    def on_new_files(self, callback: Callable, owner: str | None = None) -> None:
        self.plugin_host.on_new_files(callback, owner)

    def on_folder_delete(self, callback: Callable, owner: str | None = None) -> None:
        self.plugin_host.on_folder_delete(callback, owner)

    def on_vector_type_delete(self, callback: Callable, owner: str | None = None) -> None:
        self.plugin_host.on_vector_type_delete(callback, owner)

    def max_content_id(self) -> int:
        """The highest content id (0 with none); see _trigger_new_files."""
        return self.data.max_content_id()

    def _trigger_new_files(self, after_content_id: int) -> None:
        self.plugin_host.trigger_new_files(after_content_id)

    def _trigger_import_complete(self, root_folder_id: int | None = None) -> None:
        self.plugin_host.trigger_import_complete(root_folder_id)

    def _trigger_folder_delete(self, folders: list) -> None:
        self.plugin_host.trigger_folder_delete(folders)

    def _trigger_vector_type_delete(self, vector_type_id: int) -> None:
        self.plugin_host.trigger_vector_type_delete(vector_type_id)


def _is_under(path: str, root: str) -> bool:
    """`path` is `root` or inside it (normalized paths)."""
    root = os.path.normpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)
