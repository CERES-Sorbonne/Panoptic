import json
import logging
import os
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator, List, Optional, Union

from panoptic.core.databases.layout3 import compaction, migrate, vacuum
from panoptic.core.databases.layout3.integrity import check_integrity
from panoptic.core.databases.layout3.adapter import Adapter, CommitCounts
from panoptic.core.databases.layout3.adapter_writes import ApiWriter
from panoptic.core.databases.layout3.errors import WriteError
from panoptic.core.databases.layout3.reader import DeltaFloor, Reader, erase_dead_cells
from panoptic.core.databases.layout3.migrate_source import KIND_LAYOUT3_V3
from panoptic.core.databases.layout3.schema import ensure_system_rows, open_data_db
from panoptic.core.databases.media.create import datastore_desc
from panoptic.core.databases.media.media_db import MediaDB
from panoptic.core.databases.vectors.create import vectors_desc
from panoptic.core.databases.vectors.vector_db import VectorDB
from panoptic.core.databases.media.models import ImageAtlas, ImageType, Image, Map, Vector, VectorType
from panoptic.core.databases.panoptic.models import PluginKey
from panoptic.core.databases.project.models import ProjectConfig, TabData, UserDefaults
from panoptic.core.databases.project.project_db import ProjectDB
from panoptic.core.databases.data.models import (
    Commit, DataCommit, DeleteCommit, File, FileSource, FileValue, Folder, Instance,
    InstanceTagValue, InstanceValue, Property, Sha1TagValue, Sha1Value, Tag, UpsertCommit,
)
from panoptic.core.file_source.processing import BROWSER_IMAGE_EXTENSIONS
from panoptic.core.project.load_progress import LoadProgress
from panoptic.core.project.write_group import WriteGroup, current_group, is_group_error, open_group_ids
from panoptic.core.plugin.action_registry import ActionRegistry
from panoptic.core.task.task import Task
from panoptic.core.task.task_manager import TaskManager
from panoptic.core.importer.importer import Importer
from panoptic.core.exporter import Exporter

logger = logging.getLogger(__name__)

#: 0.x thumbnail sizes by name, used when a migrated type has no size and no stored image
LEGACY_THUMBNAIL_SIZES = {'small': 128, 'medium': 256, 'large': 1024}

#: name of the empty local file source a new project starts with (as v2)
DEFAULT_LOCAL_SOURCE = 'local_filesystem'

#: seconds between two dead-cell erases below the clients' floor while the backend runs
DEAD_CELL_ERASE_INTERVAL = 60.0


class Project:
    def __init__(self, folder: Path, plugin_keys: list[PluginKey] = None, on_update: Callable = None):
        self.folder           = Path(folder)
        self.project_db_path  = self.folder / 'project.db'
        self.data_db_path     = self.folder / 'data.db'
        self.media_db_path    = self.folder / 'media.db'
        self.vector_db_path   = self.folder / 'vectors.db'

        self.config: ProjectConfig = ProjectConfig()
        self.task_manager = TaskManager(on_update=on_update)
        self.action       = ActionRegistry()
        self.plugins: list = []   # list[APlugin] — typed loosely to avoid circular import
        self.importer     = Importer(self)
        self.exporter     = Exporter(self)

        self._plugin_keys = plugin_keys or []

        # Persistent media DB — opened once in start(), closed in close()
        # Used for writes; reads use thread-local connections via _media_read_conn()
        self._media: MediaDB | None = None
        # Persistent vectors.db connection (vector types, vectors, maps, trees)
        self._vectors: VectorDB | None = None
        # Thread-local lightweight read connections for hot-path image reads
        self._media_read_local = threading.local()
        # Thread-local data.db connections for the per-request sha1 -> content id lookup
        # (`content_ids`): opening one costs ~20 ms, the lookup a few microseconds.
        self._lookup_local = threading.local()
        self._lookup_conns: list[sqlite3.Connection] = []
        self._lookup_lock = threading.Lock()
        # In-memory image type cache — loaded on start(), refreshed on every write
        self._image_types: list[ImageType] = []

        # Event callbacks, each with the plugin that registered it (None for core)
        self._on_import_complete_callbacks: list[tuple[str | None, Callable]] = []
        self._on_new_files_callbacks: list[tuple[str | None, Callable]] = []
        self._on_folder_delete_callbacks:   list[tuple[str | None, Callable]] = []
        self._on_vector_type_delete_callbacks: list[tuple[str | None, Callable]] = []
        self._on_commit: Optional[Callable[[], None]] = None
        # Called after a plugin is stopped, so clients refetch plugins and actions
        self._on_plugins_changed: Optional[Callable[[], None]] = None
        # notifications for the project's clients (`Notif` list), set by the server
        self._on_notifs: Optional[Callable[[list], None]] = None

        self._local_fs_id: int | None = None

        # Set by start() when it migrated / upgraded data.db to layout 5: {'report', 'backup', 'seconds'}
        self.migration: dict | None = None
        # Dead-cell erase while the backend runs (layout §7 readers rule 4): the lowest sequence
        # every connected client has caught up to
        self.delta_floor = DeltaFloor()
        self._dead_cells_erased_at = 0.0
        self._dead_cell_lock = threading.Lock()
        self._commit_counts = CommitCounts()   # /history; cleared by every compaction and erase
        self.data_action: LoadProgress | None = None   # the last data action (Settings › Data)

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
        with ProjectDB(self.project_db_path) as db:
            self.config = db.config
            thumbnails_dirty = db.get_flag('thumbnails_dirty')
        erased = self._open_data_db(p)
        p.step('media')
        self._media = MediaDB(str(self.media_db_path), datastore_desc)
        self._media.start()   # moves the vectors of a media.db older than v4 to vectors.db
        self._vectors = VectorDB(str(self.vector_db_path), vectors_desc)
        self._vectors.start()
        if erased:   # media of images a resumed compaction erased (layout §7 rule 11)
            self._media.delete_media(erased)
            self._vectors.delete_contents(erased)
        self._ensure_default_image_types()
        self._image_types = self._media.get_image_types()
        p.step('setup')
        self._ensure_system_properties()   # with the default local source of a new project
        self.ensure_local_file_source()
        if self._plugin_keys:
            from panoptic.core.plugin.load_plugin_task import LoadPluginTask
            self.task_manager.add_task(LoadPluginTask(self, self._plugin_keys))
        if getattr(self, '_unclean_close', False):
            from panoptic.core.task.integrity_check_task import IntegrityCheckTask
            self.task_manager.add_task(IntegrityCheckTask(self))
        if thumbnails_dirty:
            # e.g. a converted legacy project: backfill the missing renditions
            # from the original files instead of asking for a re-import.
            from panoptic.core.task.generate_thumbnails_task import GenerateThumbnailsTask
            self.task_manager.add_task(GenerateThumbnailsTask(self))

    def _open_data_db(self, progress: LoadProgress):
        """Bring data.db to layout 5 before anything reads it, then the open-time upkeep.

        - A layout 3 data.db is upgraded in place (`upgrade.upgrade_project`); a v2, v1 or
          older data.db is migrated in place (`migrate.migrate_project`): the
          original is kept as `data.db.backup-<ts>`, the report written next to it. A
          `MigrationError` stops the open and leaves the original file untouched.
        - A missing data.db is created as layout 5.
        - A compaction a crash left half done is finished (layout §7 rule 11), and every dead value
          or tag cell is erased: no client has caught up to anything yet (layout §7 readers rule 4).
        """
        if migrate.needs_migration(self.folder):
            from panoptic.core.project.conversion import assert_migration_available
            progress.step('migrate')
            assert_migration_available(self.folder)
            report = migrate.migrate_project(self.folder, progress=progress.sub())
            report_name = f"{report.backup.replace('.backup-', '.migration-')}.json"
            self.migration = {
                'backup': str(self.folder / report.backup),
                'report': str(self.folder / report_name),
                'seconds': round(report.seconds, 2),
                'source_kind': report.source_kind,
            }
            done = ('upgraded from layout 3' if report.source_kind == KIND_LAYOUT3_V3
                    else 'migrated to layout 5')
            logger.info('data.db of %s %s in %.1f s: backup %s, report %s',
                        self.folder, done, report.seconds, self.migration['backup'],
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
        erased: list[int] = []
        try:
            progress.step('upkeep')
            added = ensure_system_rows(conn)   # system rows a newer version defines
            if added:
                logger.info('added system properties %s to %s', added, self.data_db_path)
            if compaction.baseline(conn)[1] is not None:   # left by the old batched compaction
                compaction.compact(conn, 0, on_erased=erased.extend,
                                   keep_content_ids=self._pending_old_content_ids())
                logger.info('finished a pending compaction of %s', self.data_db_path)
            erase_dead_cells(conn)
            # every dead cell is gone: a client from before this open must reload
            self.delta_floor.horizon = conn.execute("SELECT id FROM sequence").fetchone()[0]
        finally:
            conn.close()
        self._data_db_sound = True
        return erased

    def _ensure_default_image_types(self):
        existing = self._media.get_image_types()
        if not existing:
            # New project: create defaults through the allocator so the counter
            # advances to the correct value automatically.
            defaults = [
                ImageType(id=0, name='small', format='jpeg', width=256,  height=256,  auto_gen=True),
                ImageType(id=0, name='large', format='jpeg', width=1024, height=1024, auto_gen=True),
            ]
            self.allocate_image_types(defaults)
            for t in defaults:
                self._media.upsert_image_type(t)
        else:
            # Existing project: sync the counter past the highest existing ID so
            # future allocations never collide with already-used IDs.
            max_id = max(t.id for t in existing)
            with ProjectDB(self.project_db_path) as db:
                current = db.allocate('image_types', 0)  # peek without advancing
                if current <= max_id:
                    db.allocate('image_types', max_id + 1 - current)
            self._fill_legacy_image_type_sizes(existing)

    def _fill_legacy_image_type_sizes(self, types: list[ImageType]):
        """Give a size to the thumbnail types a 0.x migration left without one.

        Legacy projects that did not record their thumbnail sizes are migrated with
        `small`/`medium`/`large` types that have no width and no height. Without a
        size, the image server cannot tell them apart (it always served `small`),
        and new imports would store full-size images under these names. The size
        is read from the stored thumbnails; the 0.x default is used when the type
        has none. Types with other names are left alone: there, no size means
        "full size" on purpose.
        """
        from collections import Counter
        from io import BytesIO
        from PIL import Image as PilImage

        conn = self._media_read_conn()
        for t in types:
            if t.width or t.height or t.name not in LEGACY_THUMBNAIL_SIZES:
                continue
            # Every image bigger than the thumbnail size comes out at exactly that size,
            # so the most common long side is the size. Taking the max instead would be
            # thrown off by the odd full-size image stored while the type had no size.
            sides = Counter()
            rows = conn.execute(
                "SELECT data FROM images WHERE type_id=? LIMIT 200", (t.id,)).fetchall()
            for (data,) in rows:
                try:
                    with PilImage.open(BytesIO(data)) as img:  # reads the header only
                        sides[max(img.size)] += 1
                except Exception:
                    continue
            size = sides.most_common(1)[0][0] if sides else LEGACY_THUMBNAIL_SIZES[t.name]
            self._media.upsert_image_type(ImageType(
                id=t.id, name=t.name, format=t.format, width=size, height=size,
                auto_gen=t.auto_gen))
            logger.info('Image type %r had no size, set to %dpx', t.name, size)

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
        for i, plugin in enumerate(self.plugins):
            p.update(getattr(plugin, 'name', None), i / len(self.plugins))
            _stop_plugin(plugin)
        p.step('files')
        if self._media:
            self._media.close()
            self._media = None
        if self._vectors:
            self._vectors.close()
            self._vectors = None
        self._close_lookup_conns()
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
    # Internal helpers
    # ------------------------------------------------------------------

    def _project_db(self) -> ProjectDB:
        return ProjectDB(self.project_db_path)

    def _pending_old_content_ids(self) -> set[int]:
        """The old files of the pending changes (project.db), decided or not: compaction keeps them."""
        with self._project_db() as db:
            return db.get_pending_old_content_ids()

    @contextmanager
    def _data_reader(self) -> Iterator[Adapter]:
        """The read API of data.db (the adapter's API shapes) on a fresh connection."""
        conn = open_data_db(self.data_db_path, create=False)
        try:
            yield Adapter(conn)
        finally:
            conn.close()

    def held_locations(self, folders=(), files=()) -> tuple[set, set]:
        """The folder keys (`(parent, name)`, `('root', source_id)`) and file keys
        (`(folder_id, name)`) held by a row, alive or dead, or by a rename undo can revert:
        a scan skips them (`writer.held_keys`)."""
        from panoptic.core.databases.layout3.table_ids import FILES, FOLDERS
        from panoptic.core.databases.layout3.writer import held_keys
        conn = open_data_db(self.data_db_path, create=False)
        try:
            return held_keys(conn, FOLDERS, folders), held_keys(conn, FILES, files)
        finally:
            conn.close()

    def content_ids(self, sha1s) -> dict[str, int]:
        """Hex sha1 -> id of the alive content holding that hash (identity lookup: media and
        vectors are keyed by the id). Called for each image request: on a kept connection."""
        return Reader(self._lookup_conn()).content_ids(sha1s)

    def _lookup_conn(self) -> sqlite3.Connection:
        """This thread's kept data.db connection, for short reads outside a snapshot (each
        statement sees the last commit). data.db is only swapped for a new file before the
        project opens (`migrate`), so a kept connection never reads a stale file."""
        conn = getattr(self._lookup_local, 'conn', None)
        if conn is None:
            conn = open_data_db(self.data_db_path, create=False, upgrade=False)
            self._lookup_local.conn = conn
            with self._lookup_lock:
                self._lookup_conns.append(conn)
        return conn

    def _close_lookup_conns(self) -> None:
        with self._lookup_lock:
            conns, self._lookup_conns = self._lookup_conns, []
        for conn in conns:
            try:
                conn.close()
            except Exception:
                pass
        self._lookup_local = threading.local()

    def dead_contents(self, sha1s) -> set[str]:
        """The hex sha1s of `sha1s` whose picture is dead in Panoptic (deleted, or its import
        undone): a scan leaves them out, since only undo or redo brings them back."""
        with self._data_reader() as r:
            return r.reader.dead_hashes(sha1s)

    @contextmanager
    def _data_writer(self) -> Iterator[ApiWriter]:
        """The write API of data.db (the writer behind the API payloads)."""
        conn = open_data_db(self.data_db_path, create=False)
        try:
            yield ApiWriter(conn)
        finally:
            conn.close()

    def _media_db(self) -> MediaDB:
        return MediaDB(str(self.media_db_path), datastore_desc)

    def _media_read_conn(self) -> sqlite3.Connection:
        """Return a thread-local read connection to media.db.

        Created once per thread on first use — just connect() + two PRAGMAs.
        No migration or schema setup needed since _media.start() already did that.
        """
        local = self._media_read_local
        if not hasattr(local, 'conn'):
            conn = sqlite3.connect(str(self.media_db_path), check_same_thread=False)
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            local.conn = conn
        return local.conn

    # ------------------------------------------------------------------
    # Project config
    # ------------------------------------------------------------------

    def set_name(self, name: str):
        with self._project_db() as db:
            db.set_name(name)
            self.config = db.config

    # ------------------------------------------------------------------
    # ID allocation. Data ids are reserved in data.db (layout §7 rule 4); maps, vector
    # types and image types still come from project.db.
    # ------------------------------------------------------------------

    def _allocate_data(self, table: str, val):
        """v2's allocation shape: one id → an int, n ids → a range, a list of structs → the
        same list with their `id` set."""
        items = None if isinstance(val, int) else val
        n = val if items is None else len(items)
        if n == 0:
            return items if items is not None else range(0)
        with self._data_writer() as w:
            ids = w.allocate(table, n)
        if items is not None:
            for obj, i in zip(items, ids):
                obj.id = i
            return items
        return ids[0] if n == 1 else range(ids[0], ids[-1] + 1)

    def allocate_file_sources(self, val: Union[List[FileSource], int] = 1):
        return self._allocate_data('file_sources', val)

    def allocate_folders(self, val: Union[List[Folder], int] = 1):
        return self._allocate_data('folders', val)

    def allocate_files(self, val: Union[List[File], int] = 1):
        return self._allocate_data('files', val)

    def allocate_instances(self, val: Union[List[Instance], int] = 1):
        return self._allocate_data('instances', val)

    def allocate_properties(self, val: Union[List[Property], int] = 1):
        return self._allocate_data('properties', val)

    def allocate_property_groups(self, val: int = 1):
        return self._allocate_data('property_groups', val)

    def allocate_tags(self, val: Union[List[Tag], int] = 1):
        return self._allocate_data('tags', val)

    def allocate_maps(self, val: Union[List[Map], int] = 1):
        with self._project_db() as db:
            return db.allocate_maps(val)

    def allocate_vector_types(self, val: Union[List[VectorType], int] = 1):
        with self._project_db() as db:
            return db.allocate_vector_types(val)

    def allocate_image_types(self, val: Union[List[ImageType], int] = 1):
        with self._project_db() as db:
            return db.allocate_image_types(val)

    # ------------------------------------------------------------------
    # Reads  (layout 3 adapter, one connection per call)
    # ------------------------------------------------------------------

    def get_commits(self, **filters) -> List[Commit]:
        with self._data_reader() as r:
            return r.get_commits(**filters)

    def get_commit_stats(self, commit_ids: List[int]) -> dict:
        with self._data_reader() as r:
            return r.get_commit_stats(commit_ids, self._commit_counts)

    def get_undo_redo(self, author: str = None,
                      all_authors: bool = False) -> tuple[List[Commit], List[Commit]]:
        with self._data_reader() as r:
            return r.get_undo_redo(author=author, all_authors=all_authors)

    def get_file_sources(self, **filters) -> List[FileSource]:
        with self._data_reader() as r:
            return r.get_file_sources(**filters)

    def get_folders(self, **filters) -> List[Folder]:
        with self._data_reader() as r:
            return r.get_folders(**filters)

    def get_files(self, **filters) -> List[File]:
        with self._data_reader() as r:
            return r.get_files(**filters)

    def get_instances(self, **filters) -> List[Instance]:
        with self._data_reader() as r:
            return r.get_instances(**filters)

    def get_properties(self, **filters) -> List[Property]:
        with self._data_reader() as r:
            return r.get_properties(**filters)

    def get_property_groups(self, **filters):
        with self._data_reader() as r:
            return r.get_property_groups(**filters)

    def get_tags(self, **filters) -> List[Tag]:
        with self._data_reader() as r:
            return r.get_tags(**filters)

    def get_instance_values(self, **filters) -> List[InstanceValue]:
        with self._data_reader() as r:
            return r.get_instance_values(**filters)

    def get_sha1_values(self, **filters) -> List[Sha1Value]:
        with self._data_reader() as r:
            return r.get_sha1_values(**filters)

    def get_file_values(self, **filters) -> List[FileValue]:
        """Always empty: file values became instance values."""
        with self._data_reader() as r:
            return r.get_file_values(**filters)

    def get_instance_tag_values(self, **filters) -> List[InstanceTagValue]:
        with self._data_reader() as r:
            return r.get_instance_tag_values(**filters)

    def get_sha1_tag_values(self, **filters) -> List[Sha1TagValue]:
        with self._data_reader() as r:
            return r.get_sha1_tag_values(**filters)

    def get_next_sequence(self) -> int:
        with self._data_reader() as r:
            return r.get_next_sequence()

    def get_tag_counts(self, property_id: int | None = None) -> list[dict]:
        with self._data_reader() as r:
            return r.get_tag_counts(property_id=property_id)

    def count_instances_per_folder(self) -> dict[int, int]:
        with self._data_reader() as r:
            return r.count_instances_per_folder()

    # ------------------------------------------------------------------
    # Writes (the writer behind the API payloads)
    # ------------------------------------------------------------------

    def _write(self, fn, group_id: int | None = None, group: WriteGroup | None = None):
        """Run `fn(writer, group_id)`. With no explicit `group_id`, the write joins the unit of
        `group` or of the thread (`write_group`): the first commit of the unit heads
        the group. A unit whose first commit was undone meanwhile starts a new group."""
        group = None if group_id is not None else (group or current_group())
        with self._data_writer() as w:
            if group is None:
                return fn(w, group_id)
            # one thread at a time writes a unit's first commit (threads that joined it would
            # each start a group), and compaction sees it as open before it commits
            try:
                with group.first_write(w.conn):
                    result = fn(w, group.id)
                    group.take(_commit_id(result))
            except WriteError as e:
                if not is_group_error(e):
                    raise
                group.drop()   # its first commit was undone or compacted: a new group
                with group.first_write(w.conn):
                    result = fn(w, group.id)
                    group.take(_commit_id(result))
        return result

    def apply_commit(self, source: str, commit: DataCommit, group_id: int = None,
                     author: str = None, group: WriteGroup | None = None) -> Commit | None:
        """Unified create/update/delete for the logged (revertable) entities.

        ``author`` (optional) tags the commit for per-user, non-sequential selective undo.
        Returns None when the payload logs nothing (no commit is written). A write that sets
        what is already stored still logs it (the writer logs intent, not a diff).
        """
        result = self._write(lambda w, gid: w.apply_commit(source, commit, group_id=gid, author=author),
                             group_id, group)
        self._fire_on_commit()
        return result

    def apply_upsert_commit(self, source: str, commit: UpsertCommit, group_id: int = None,
                            author: str = None, group: WriteGroup | None = None,
                            sizes: dict | None = None) -> Commit | None:
        """An UpsertCommit: its structural rows (sources, folders, files, instances) and the rest
        in one commit. `sizes`: bytes of each new file, read from disk."""
        result = self._write(
            lambda w, gid: w.apply_upsert_commit(source, commit, group_id=gid, author=author,
                                                 sizes=sizes),
            group_id, group)
        self._fire_on_commit()
        return result

    def commit_changes(self, build, source: str = 'ui', author: str = None,
                       group_id: int = None) -> Commit | None:
        """One commit of the writer changes `build(reader)` returns (layout 3 `Value`, `Create`, `Update`…),
        joining the unit as the other writes. None: nothing to write."""
        from panoptic.core.databases.layout3.reader import Reader

        def fn(w, gid):
            changes = build(Reader(w.conn))
            if not changes:
                return None
            return w._api_commit(w.writer.commit(source, author, changes, group_id=gid))
        result = self._write(fn, group_id)
        self._fire_on_commit()
        return result

    def apply_delete_commit(self, source: str, commit: DeleteCommit, group_id: int = None,
                            author: str = None, group: WriteGroup | None = None) -> Commit | None:
        """Every delete of `commit` in one undoable commit: the structural rows (with what
        follows them, `Writer.remove`) and the schema rows. The media of deleted
        images stays until `erase_deleted`, as for the other structural deletes."""
        result = self._write(
            lambda w, gid: w.apply_delete_commit(source, commit, group_id=gid, author=author),
            group_id, group)
        self._fire_on_commit()
        return result

    # ------------------------------------------------------------------
    # Structural deletes: each one undoable commit, never refused. Contents left with no file
    # are deleted, they leave every instance list, and an instance left empty is deleted
    # (`Writer.remove`). Their media stays until `erase_deleted` erases them.
    # ------------------------------------------------------------------

    def delete_instances(self, instance_ids: list[int], source: str = 'ui', author: str = None) -> dict:
        return self._structural_delete(
            lambda w, gid: w.delete_instances(instance_ids, source=source, author=author, group_id=gid))

    def delete_files(self, file_ids: list[int], source: str = 'ui', author: str = None) -> dict:
        return self._structural_delete(
            lambda w, gid: w.delete_files(file_ids, source=source, author=author, group_id=gid))

    def observe(self, files=None, folders=None) -> int | None:
        """Write observed state (`Writer.observe`): `files` / `folders` map a row id to the
        fields to set (`status`: 0 present, 1 missing on disk; files also `size`, `mtime`). No
        commit, nothing to undo; a resync marks what it no longer finds instead of deleting it.
        Returns the sequence, None when nothing changed."""
        with self._data_writer() as w:
            seq = w.writer.observe(files=files, folders=folders)
        if seq is not None:
            self._fire_on_commit()
        return seq

    def delete_folders(self, folder_ids: list[int], source: str = 'ui', author: str = None) -> dict:
        return self._structural_delete(
            lambda w, gid: w.delete_folders(folder_ids, source=source, author=author, group_id=gid))

    def delete_file_sources(self, source_ids: list[int], source: str = 'ui', author: str = None) -> dict:
        return self._structural_delete(
            lambda w, gid: w.delete_file_sources(source_ids, source=source, author=author, group_id=gid))

    def _structural_delete(self, fn) -> dict:
        result = self._write(fn)
        self._fire_on_commit()
        return result

    def set_commit_active(self, commit_id: int, active: bool):
        """Raises `ConflictError` when the flip would break the structure (nothing changes)."""
        with self._data_writer() as w:
            w.set_commit_active(commit_id, active)
        self._fire_on_commit()

    def undo(self, author: str = None) -> Commit | None:
        """Undo ``author``'s most recent commit (with its group). Returns it, or None when there
        is nothing. Raises `ConflictError` when the undo would break the structure."""
        with self._data_writer() as w:
            commit = w.undo(author)
        if commit is not None:
            self._fire_on_commit()
        return commit

    def redo(self, author: str = None) -> Commit | None:
        """Redo ``author``'s oldest undone commit. Returns it, or None when there is nothing."""
        with self._data_writer() as w:
            commit = w.redo(author)
        if commit is not None:
            self._fire_on_commit()
        return commit

    def _erase_media(self, content_ids, progress=None) -> None:
        """Drop the media of erased contents, in batches so `progress` gets a fraction."""
        if not self._media:
            return
        content_ids = list(content_ids)
        batch = 20_000
        for i in range(0, len(content_ids), batch):
            self._media.delete_media(content_ids[i:i + batch])
            if self._vectors:
                self._vectors.delete_contents(content_ids[i:i + batch])
            if progress:
                progress(None, min(1.0, (i + batch) / len(content_ids)))

    def _erase_reset(self, seq: int) -> None:
        """An erase removed or rewrote rows clients see, with no dead row for the delta
        (`compaction._reset`): every client behind `seq` reloads (`/delta` answers `reset`)."""
        self.delta_floor.horizon = max(self.delta_floor.horizon, seq)

    def compact(self, horizon_commit_id: int) -> int | None:
        """Fold all commits up to ``horizon_commit_id`` (lowered so no group is split, layout §7
        rule 11) into the baseline. Irreversible: those commits leave the history and can no
        longer be undone. What they deleted is kept, as deleted (`erase_deleted` erases it);
        only the files nothing uses or remembers are erased, with their media. Returns the
        horizon folded, None when there was nothing to fold."""
        with self._data_writer() as w:
            folded = compaction.compact(w.conn, horizon_commit_id, open_commits=open_group_ids,
                                        on_erased=self._erase_media,
                                        keep_content_ids=self._pending_old_content_ids(),
                                        on_reset=self._erase_reset)
        self._commit_counts.clear()   # after the commit: a reader before it is not kept
        self._fire_on_commit()
        return folded

    def erase_deleted(self, keys=None, progress: LoadProgress | None = None) -> int:
        """Delete permanently every object deleted now (all of them, or those of `keys`), with
        what it owns and the media of its images, whether the delete was compacted or is still
        undoable. Not undoable. When alive rows go with it (cascade), clients behind it reload
        (`_erase_reset`). `progress` is told each phase. Returns the number of objects erased."""
        on_erased = self._erase_media
        if progress is not None:
            on_erased = lambda ids: self._erase_media(ids, progress.sub())
        with self._data_writer() as w:
            n = compaction.erase_deleted(w.conn, keys, on_erased=on_erased,
                                         on_reset=self._erase_reset,
                                         on_step=progress.step if progress else None)
        self._commit_counts.clear()
        if n:
            self._fire_on_commit()
        return n

    # ------------------------------------------------------------------
    # Data actions (Settings › Data): one at a time, their steps read by `/data/action_progress`
    # ------------------------------------------------------------------

    def run_data_action(self, kind: str, author: str = None) -> dict:
        """Run the data action `kind` (`deleteAll`, `eraseDeleted`, `vacuum`) and keep its
        steps in `data_action` for the client to poll. Returns `{'count', 'reload'}`."""
        if self.data_action is not None and self.data_action.status == 'running':
            raise RuntimeError('a data action is already running')
        p = LoadProgress(str(self.folder), kind=kind)
        self.data_action = p
        try:
            if kind == 'deleteAll':
                p.plan('list', 'delete')
                p.step('list')
                ids = [i.id for i in self.get_instances()]
                p.step('delete', None)
                if ids:
                    self.delete_instances(ids, author=author)
                result = {'count': len(ids), 'reload': bool(ids)}
            elif kind == 'eraseDeleted':
                p.plan('find', 'erase', 'vacuum', 'media')
                n = self.erase_deleted(progress=p)
                result = {'count': n, 'reload': bool(n)}
            elif kind == 'integrity':
                p.plan('integrity')
                p.step('integrity')
                conn = open_data_db(self.data_db_path, readonly=True)
                try:
                    problems = check_integrity(conn, p.sub())
                finally:
                    conn.close()
                self.integrity_checked(problems)
                result = {'count': len(problems), 'reload': False, 'problems': problems}
            elif kind == 'vacuum':
                p.plan('vacuum')
                p.step('vacuum')
                result = {'count': self.vacuum()['rows'], 'reload': False}
            else:
                raise ValueError(f'unknown data action {kind}')
        except Exception as e:
            p.fail(str(e))
            raise
        p.result = result
        p.done()
        return result

    def erase_commit(self, commit_id: int) -> bool:
        """Delete permanently one commit (not its group), as if it had never been written. An
        active one changes what readers see. False for commit 0 or a frozen commit."""
        with self._data_writer() as w:
            erased = compaction.erase_commit(w.conn, commit_id, on_erased=self._erase_media,
                                             on_reset=self._erase_reset)
        self._commit_counts.clear()
        if erased:
            self._fire_on_commit()
        return erased

    def vacuum(self) -> dict:
        """Remove the hidden rows of dead tags (layout §3, hidden rows) to free disk space. Readers
        see no change and the history keeps every undo: a vacuumed tag that comes back gets its
        rows rebuilt from the log. Compaction runs one too. Returns `{'tags': n, 'rows': n}`."""
        with self._data_writer() as w:
            return vacuum.vacuum(w.conn)

    # ------------------------------------------------------------------
    # Dead-cell erase while the backend runs (layout §7 readers rule 4)
    # ------------------------------------------------------------------

    def client_caught_up(self, client: str | None, sequence: int) -> None:
        """A client has applied everything up to `sequence` (it asked `/init_state`, or
        `/delta?since=sequence`). At most every DEAD_CELL_ERASE_INTERVAL seconds, the
        dead cells every known client has seen are erased."""
        if self.delta_floor.stale(sequence):
            return   # it reloads (`/delta` answers `reset`): its old floor holds nothing back
        self.delta_floor.caught_up(client or '', sequence)
        now = time.monotonic()
        if now - self._dead_cells_erased_at < DEAD_CELL_ERASE_INTERVAL:
            return
        with self._dead_cell_lock:
            if now - self._dead_cells_erased_at < DEAD_CELL_ERASE_INTERVAL:
                return
            self._dead_cells_erased_at = now
            self.erase_seen_dead_cells()

    def forget_client(self, client: str | None) -> None:
        """A client left: its floor no longer holds dead cells back."""
        self.delta_floor.forget(client or '')

    def erase_seen_dead_cells(self) -> int:
        """Erase the dead cells every known client has caught up to (none with no client)."""
        conn = open_data_db(self.data_db_path, create=False)
        try:
            return self.delta_floor.erase_seen(conn)
        except sqlite3.OperationalError:
            logger.exception('dead-cell erase failed for %s', self.data_db_path)
            return 0
        finally:
            conn.close()

    def _fire_on_commit(self) -> None:
        if self._on_commit:
            try:
                self._on_commit()
            except Exception:
                logging.exception("Project: error in _on_commit")

    # ------------------------------------------------------------------
    # Media  (all use the persistent self._media connection)
    # ------------------------------------------------------------------

    def get_image_types(self, **filters) -> List[ImageType]:
        if not filters:
            return self._image_types
        return self._media.get_image_types(**filters)

    def get_image_stats(self) -> dict:
        counts = self._media.get_image_stats()
        with self._data_reader() as r:
            content_count = r.count_image_files()
        return {'counts': counts, 'content_count': content_count}

    def upsert_image_type(self, image_type: ImageType):
        self._media.upsert_image_type(image_type)
        self._image_types = self._media.get_image_types()

    def delete_image_type(self, image_type_id: int):
        self._media.delete_image_type(image_type_id)
        self._image_types = self._media.get_image_types()

    def get_file_path(self, content_id: int) -> str | None:
        with self._data_reader() as r:
            return r.get_file_path(content_id)

    def get_local_paths(self) -> dict:
        with self._data_reader() as r:
            return r.get_local_paths()

    def resolve_image_ref(self, content_id: int) -> dict | None:
        """Resolve a content id to a fetchable image ref ({'kind': 'local'|'iiif', ...})."""
        with self._data_reader() as r:
            return r.resolve_image_ref(content_id)

    def get_images(self, **filters) -> List[Image]:
        return self._media.get_images(**filters)

    def get_best_image_bytes(self, content_id: int, size: int | None) -> bytes | None:
        """Return thumbnail bytes of a content using cached type selection.

        size=None → largest stored type.
        size=N   → smallest type whose max dimension >= N; falls back to largest.
        """
        return self.get_image_for_size(content_id, size)[0]

    def get_image_for_size(self, content_id: int, size: int | None) -> tuple[bytes | None, bool]:
        """Like get_best_image_bytes, plus whether the chosen type is at least `size` big.

        False means no stored type reaches `size`, so the largest one was used.
        """
        type_id, covers = self._pick_image_type(size)
        if type_id is None:
            return None, False
        row = self._media_read_conn().execute(
            "SELECT data FROM images WHERE type_id=? AND content_id=?", (type_id, content_id)
        ).fetchone()
        return (row[0] if row else None), covers

    # A stored thumbnail at least 1/UPSCALE_OK of the asked size is served (slightly
    # upscaled) rather than the original: an original is a full file read and decode per cell.
    UPSCALE_OK = 2

    def _pick_image_type(self, size: int | None) -> tuple[int | None, bool]:
        """(type id, whether it reaches `size`, give or take UPSCALE_OK). A type with no
        width and no height is full size, so it reaches any size."""
        types = self._image_types
        if not types:
            return None, False

        def bound(t: ImageType) -> float:
            return max(t.width or 0, t.height or 0) or float('inf')

        if size is None:
            return max(types, key=bound).id, True
        candidates = [t for t in types if bound(t) >= size]
        if candidates:
            return min(candidates, key=bound).id, True
        largest = max(types, key=bound)
        return largest.id, bound(largest) * self.UPSCALE_OK >= size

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

    # ------------------------------------------------------------------
    # Vectors, maps, trees  (the persistent self._vectors connection)
    # ------------------------------------------------------------------

    def get_vector_types(self, **filters) -> List[VectorType]:
        return self._vectors.get_vector_types(**filters)

    def upsert_vector_type(self, vector_type: VectorType):
        self._vectors.upsert_vector_type(vector_type)

    def delete_vector_type(self, vector_type_id: int):
        self._vectors.delete_vector_type(vector_type_id)
        self._trigger_vector_type_delete(vector_type_id)

    def get_vector_stats(self) -> dict:
        stats = self._vectors.get_vector_stats()
        with self._data_reader() as r:
            stats['content_count'] = r.count_image_files()
        return stats

    def get_vectors(self, **filters) -> List[Vector]:
        return self._vectors.get_vectors(**filters)

    def get_vector_signature(self, type_id: int):
        """Changes whenever the vectors of vectors.db may have changed (`VectorDB.vector_signature`)."""
        return self._vectors.vector_signature()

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
    # UI state  (ProjectDB open/close per call)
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
        from panoptic.core.file_source.local_reader import LocalFileSourceReader
        from panoptic.core.task.import_source_task import ImportSourceTask
        reader = LocalFileSourceReader(self, path)
        return self.add_task(ImportSourceTask(self, reader, commit_source='import'))

    def import_iiif(self, manifest_url: str) -> Task:
        return self.import_iiif_with_config(manifest_url)

    def import_iiif_with_config(self, manifest_url: str, config=None) -> Task:
        from panoptic.core.file_source.iiif_config import IIIFSourceConfig
        from panoptic.core.file_source.iiif_reader import IIIFFileSourceReader
        from panoptic.core.task.import_source_task import ImportSourceTask
        if config is None:
            config = IIIFSourceConfig()
        elif not isinstance(config, IIIFSourceConfig):
            config = IIIFSourceConfig.from_dict(config)
        reader = IIIFFileSourceReader(self, manifest_url, config=config)
        return self.add_task(ImportSourceTask(self, reader, commit_source='iiif_import'))

    def get_file_source_reader(self, file_source_id: int):
        """Reader bound to an existing FileSource row — for fetching bytes outside
        an import (e.g. the /image/raw serve proxy)."""
        from panoptic.core.file_source.registry import get_reader_for_source
        source = next((s for s in self.get_file_sources() if s.id == file_source_id), None)
        if source is None:
            return None
        return get_reader_for_source(self, source)

    def resync_file_source(self, source_id: int) -> list[Task]:
        """Re-run import for every root of an existing FileSource. Safe to call
        repeatedly — import_folder/import_iiif_with_config reuse the existing
        FileSource row and ImportSourceTask reconciles added/removed files."""
        source = next((s for s in self.get_file_sources() if s.id == source_id), None)
        if source is None:
            return []
        if source.dtype == 'local':
            roots = [f for f in self.get_folders(source_id=source_id) if f.parent is None]
            return [self.import_folder(f.path) for f in roots if f.path]
        if source.dtype == 'iiif':
            from panoptic.core.file_source.iiif_config import IIIFSourceConfig
            config = IIIFSourceConfig.from_dict(source.metadata or {})
            return [self.import_iiif_with_config(source.root_url, config)]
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
    # Plugins
    # ------------------------------------------------------------------

    def add_plugin(self, plugin) -> None:
        self.plugins.append(plugin)

    def get_plugin_keys(self) -> list[PluginKey]:
        """Plugins enabled for this project, running or not."""
        return list(self._plugin_keys)

    def get_plugin_descriptions(self) -> list:
        """Descriptions of the enabled plugins, stopped ones included with running=False."""
        from panoptic.models.action_models import PluginBaseParamsDescription, PluginDescription
        loaded = {p.name: p for p in self.plugins}
        result = []
        for key in self._plugin_keys:
            plugin = loaded.pop(key.id, None)
            if plugin is not None:
                result.append(plugin.get_description())
            else:
                result.append(PluginDescription(
                    name=key.id, path=key.install_path,
                    base_params=PluginBaseParamsDescription(), running=False,
                ))
        # Plugins loaded without a key (none in practice) still show
        result.extend(p.get_description() for p in loaded.values())
        return result

    def is_plugin_loaded(self, name: str) -> bool:
        return any(p.name == name for p in self.plugins)

    def load_plugin(self, name: str) -> Task | None:
        """Queue the load of a stopped plugin. Returns None if it is already loaded."""
        key = next((k for k in self._plugin_keys if k.id == name), None)
        if key is None:
            raise KeyError(f'Plugin {name!r} is not enabled for this project')
        if self.is_plugin_loaded(name):
            return None
        from panoptic.core.plugin.load_plugin_task import LoadPluginTask
        return self.task_manager.add_task(LoadPluginTask(self, [key]), high_priority=True)

    def unload_plugin(self, name: str) -> bool:
        """Stop a plugin: stop its tasks, remove its actions and callbacks, call its stop().

        Its running task, if any, keeps finishing in the background (see TaskManager.stop_task).
        The plugin stays enabled and can be loaded again with load_plugin().
        Returns False if the plugin was not loaded.
        """
        plugin = next((p for p in self.plugins if p.name == name), None)
        self.task_manager.stop_owner_tasks(name)
        self.action.remove_owner(name)
        self._on_import_complete_callbacks = [c for c in self._on_import_complete_callbacks if c[0] != name]
        self._on_new_files_callbacks = [c for c in self._on_new_files_callbacks if c[0] != name]
        self._on_folder_delete_callbacks = [c for c in self._on_folder_delete_callbacks if c[0] != name]
        self._on_vector_type_delete_callbacks = [
            c for c in self._on_vector_type_delete_callbacks if c[0] != name]
        self.plugins = [p for p in self.plugins if p.name != name]
        if plugin is None:
            return False
        _stop_plugin(plugin)
        self._fire_plugins_changed()
        return True

    def _fire_plugins_changed(self) -> None:
        if self._on_plugins_changed:
            try:
                self._on_plugins_changed()
            except Exception:
                logging.exception('on_plugins_changed callback failed')

    def set_plugin_keys(self, keys: list[PluginKey]) -> None:
        """Change the plugins enabled for this project: stop the removed ones, load the new ones."""
        names = {k.id for k in keys}
        removed = [k for k in self._plugin_keys if k.id not in names]
        added = [k for k in keys if k.id not in {old.id for old in self._plugin_keys}]
        for key in removed:
            self.unload_plugin(key.id)
        self._plugin_keys = list(keys)
        for key in added:
            self.load_plugin(key.id)
        if removed:
            # A removed plugin that was already stopped fired nothing yet
            self._fire_plugins_changed()

    def make_plugin_interface(self, plugin_name: str):
        from panoptic.core.plugin.plugin_interface import PluginProjectInterface
        return PluginProjectInterface(
            plugin_name=plugin_name,
            base_path=self.folder,
            data_db_path=self.data_db_path,
            media_db_path=self.media_db_path,
            vector_db_path=self.vector_db_path,
            project_db_path=self.project_db_path,
            task_manager=self.task_manager,
            action_registry=self.action,
            register_import_complete=lambda cb: self.on_import_complete(cb, owner=plugin_name),
            register_folder_delete=lambda cb: self.on_folder_delete(cb, owner=plugin_name),
            register_vector_type_delete=lambda cb: self.on_vector_type_delete(cb, owner=plugin_name),
            register_new_files=lambda cb: self.on_new_files(cb, owner=plugin_name),
            on_commit=self._fire_on_commit,
        )

    def update_plugin_params(self, plugin_name: str, params: dict) -> None:
        plugin = next((p for p in self.plugins if p.name == plugin_name), None)
        if plugin is None:
            raise KeyError(f'Plugin {plugin_name!r} is not loaded')
        plugin.update_params(params)

    # ------------------------------------------------------------------
    # Events  (triggered by Project write methods)
    # ------------------------------------------------------------------

    def on_import_complete(self, callback: Callable, owner: str | None = None) -> None:
        self._on_import_complete_callbacks.append((owner, callback))

    def on_new_files(self, callback: Callable, owner: str | None = None) -> None:
        self._on_new_files_callbacks.append((owner, callback))

    def max_content_id(self) -> int:
        """The highest content id (0 with none); see _trigger_new_files."""
        from panoptic.core.databases.layout3 import plugin_api as l5
        with self._data_reader() as r:
            return l5.max_content_id(r.reader)

    def _trigger_new_files(self, after_content_id: int) -> None:
        """Tell plugins the ids of the contents (the plugin API's files) made after `after_content_id`
        (none: no call)."""
        if not self._on_new_files_callbacks:
            return
        from panoptic.core.databases.layout3 import plugin_api as l5
        with self._data_reader() as r:
            ids = l5.contents_after(r.reader, after_content_id)
        if not ids:
            return
        for _, cb in list(self._on_new_files_callbacks):
            try:
                cb(ids)
            except Exception:
                import logging
                logging.exception('on_new_files callback failed')

    def on_folder_delete(self, callback: Callable, owner: str | None = None) -> None:
        self._on_folder_delete_callbacks.append((owner, callback))

    def on_vector_type_delete(self, callback: Callable, owner: str | None = None) -> None:
        self._on_vector_type_delete_callbacks.append((owner, callback))

    def _trigger_import_complete(self, root_folder_id: int | None = None) -> None:
        for _, cb in list(self._on_import_complete_callbacks):
            try:
                cb(root_folder_id)
            except Exception:
                import logging
                logging.exception('on_import_complete callback failed')

    def _trigger_folder_delete(self, folders: list) -> None:
        for _, cb in list(self._on_folder_delete_callbacks):
            try:
                cb(folders)
            except Exception:
                import logging
                logging.exception('on_folder_delete callback failed')

    def _trigger_vector_type_delete(self, vector_type_id: int) -> None:
        for _, cb in list(self._on_vector_type_delete_callbacks):
            try:
                cb(vector_type_id)
            except Exception:
                logging.exception('on_vector_type_delete callback failed')


def _commit_id(result) -> int | None:
    """The commit a write made: a Commit, or the dict of a structural delete (`commit_id`)."""
    if result is None:
        return None
    if isinstance(result, dict):
        return result.get('commit_id')
    return getattr(result, 'id', None)


def _stop_plugin(plugin) -> None:
    try:
        plugin.stop()
    except Exception:
        logging.exception(f'Plugin {plugin.name!r} stop() failed')


def _is_under(path: str, root: str) -> bool:
    """`path` is `root` or inside it (normalized paths)."""
    root = os.path.normpath(root)
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)
