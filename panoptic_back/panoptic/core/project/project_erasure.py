"""What a project removes for good: its old history, and what is deleted.

data.db erases and gives the contents it erased; the other three files then drop what they keep for them. The
setting `erase_pending` is on in between, so that an erase stopped half way is finished at the next open."""
import logging
import threading
from contextlib import contextmanager
from typing import Iterable

from panoptic.core.errors import BusyError
from panoptic.core.project import data_queries
from panoptic.core.project.project_conns import ProjectConns
from panoptic.core.project.project_data import ProjectData
from panoptic.core.project.project_media import ProjectMedia
from panoptic.panoptic_databases.data import compaction
from panoptic.panoptic_databases.data.errors import WriteError
from panoptic.panoptic_databases.media.reader import Reader as MediaReader
from panoptic.panoptic_databases.media.writer import Writer as MediaWriter
from panoptic.panoptic_databases.project.reader import Reader as ProjectReader
from panoptic.panoptic_databases.project.writer import Writer as ProjectWriter
from panoptic.panoptic_databases.vectors.reader import Reader as VectorsReader
from panoptic.panoptic_databases.vectors.writer import Writer as VectorsWriter

logger = logging.getLogger(__name__)

SYSTEM = 'system'               # the owner of the settings of the application
ERASE_PENDING = 'erase_pending'
PURGE_PENDING = 'purge_sources'


class ProjectErasure:
    def __init__(self, conns: ProjectConns, data: ProjectData, media: ProjectMedia):
        self.conns = conns
        self.data = data
        self.media = media
        self._pending_lock = threading.Lock()

    @contextmanager
    def _maintenance(self):
        """Nothing else writes. Refused while an action made of several commits is still being written."""
        with self.data.gate.maintenance():
            if self.data.open_groups():
                raise BusyError('An action is still being written: wait for its end, or stop it')
            try:
                yield
            finally:
                self.data.forget_compacted()
                self.conns.data_follower.check()

    def compact(self, commit_id: int) -> int | None:
        """Forget the history up to a commit: it can no longer be undone. Returns the last commit compacted,
        None when there was nothing to do."""
        self.data.require_commit(commit_id)
        with self._maintenance(), self.conns.data() as conn:
            return compaction.compact(conn, commit_id)

    def erase_deleted(self) -> int:
        """Erase everything that is deleted now, for good. Returns the number of objects."""
        with self._maintenance():
            self._set_pending(True)
            with self.conns.data() as conn:
                done = compaction.erase(conn)
            self._drop_unheld()
            self._set_pending(False)
        return done.count

    def purge_source(self, source_id: int, content_ids: Iterable[int] | None = None) -> compaction.Erased:
        """Erase a deleted source with its folders/files and the deleted contents only it had, for good;
        then drop what media.db, vectors.db and project.db keep for them. `content_ids`: the root contents
        captured before the deletion, None to derive them from the source's files. Idempotent when the
        source is already gone from data.db."""
        with self._maintenance():
            pending = self._purge_pending()
            if content_ids is None and source_id in pending:
                content_ids = pending[source_id]
            with self.conns.data() as conn:
                row = conn.execute("SELECT deleted FROM file_sources WHERE id = ?", (source_id,)).fetchone()
            if row is not None and row[0] != 1:
                raise WriteError(f"erase_source: source {source_id} is not deleted")
            if row is None:
                if source_id in pending:
                    self._drop_unheld()
                    self._clear_purge_pending(source_id)
                else:
                    self._cleanup_source(source_id, compaction.Erased(0))
                return compaction.Erased(0)
            self.set_purge_pending(source_id, content_ids)
            return self._purge_locked(source_id, content_ids)

    def finish_pending(self) -> None:
        """At the open: finish an erase or a source purge that was stopped before the other files followed."""
        with self.conns.project() as conn:
            settings = ProjectReader(conn).settings(SYSTEM)
        erase_pending = settings.get(ERASE_PENDING)
        pending = self._parse_purge(settings.get(PURGE_PENDING))
        if not erase_pending and not pending:
            return
        with self._maintenance():
            if erase_pending:
                self._drop_unheld()
                self._set_pending(False)
            for source_id, content_ids in pending.items():
                with self.conns.data() as conn:
                    row = conn.execute("SELECT deleted FROM file_sources WHERE id = ?", (source_id,)).fetchone()
                if row is None:
                    # data.db already erased it: finish what the other files still hold
                    self._drop_unheld()
                    self._clear_purge_pending(source_id)
                elif row[0] != 1:
                    # the delete was never committed
                    self._clear_purge_pending(source_id)
                else:
                    self._purge_locked(source_id, content_ids)

    def set_purge_pending(self, source_id: int, content_ids: Iterable[int] | None) -> None:
        """Record the source purge to finish after a crash, before its soft-delete commits."""
        ids = None if content_ids is None else sorted({int(i) for i in content_ids})
        with self._pending_lock:
            pending = self._purge_pending()
            pending[int(source_id)] = ids
            self._write_purge_pending(pending)

    def clear_purge_pending(self, source_id: int) -> None:
        self._clear_purge_pending(source_id)

    def _parse_purge(self, value) -> dict[int, list[int] | None]:
        if not value:
            return {}
        return {int(k): None if v is None else [int(i) for i in v] for k, v in value.items()}

    def _purge_pending(self) -> dict[int, list[int] | None]:
        with self.conns.project() as conn:
            return self._parse_purge(ProjectReader(conn).settings(SYSTEM).get(PURGE_PENDING))

    def _write_purge_pending(self, pending: dict[int, list[int] | None]) -> None:
        value = {str(k): v for k, v in sorted(pending.items())} if pending else None
        with self.conns.project() as conn:
            ProjectWriter(conn).set_settings(SYSTEM, {PURGE_PENDING: value})

    def _clear_purge_pending(self, source_id: int) -> None:
        with self._pending_lock:
            pending = self._purge_pending()
            if source_id in pending:
                del pending[source_id]
                self._write_purge_pending(pending)

    def _purge_locked(self, source_id: int, content_ids: Iterable[int] | None) -> compaction.Erased:
        """`purge_source` inside `_maintenance`."""
        self.set_purge_pending(source_id, content_ids)
        with self.conns.data() as conn:
            erased = compaction.erase_source(conn, source_id, content_ids)
        self._cleanup_source(source_id, erased)
        self._clear_purge_pending(source_id)
        return erased

    def _cleanup_source(self, source_id: int, erased: compaction.Erased) -> None:
        """Drop what the other files keep for an erased source and its contents."""
        if erased.content_ids:
            with self.conns.media() as conn:
                MediaWriter(conn).remove_contents(erased.content_ids)
            with self.conns.vectors() as conn:
                VectorsWriter(conn).remove_contents(erased.content_ids)
        with self.conns.project() as conn:
            writer = ProjectWriter(conn)
            writer.remove_source(source_id)
            if erased.file_ids:
                writer.remove_files(erased.file_ids)

    def clean(self) -> None:
        with self._maintenance():
            self.media.clean()

    def _set_pending(self, on: bool) -> None:
        with self.conns.project() as conn:
            ProjectWriter(conn).set_settings(SYSTEM, {ERASE_PENDING: True if on else None})

    def _drop_unheld(self) -> None:
        """Remove from the other files what data.db has no more."""
        with self.conns.data() as conn:
            contents, files, sources = (data_queries.known(conn, t) for t in ('contents', 'files', 'file_sources'))
        for use, reader, writer in ((self.conns.media, MediaReader, MediaWriter),
                                    (self.conns.vectors, VectorsReader, VectorsWriter)):
            with use() as conn:
                gone = [i for i in reader(conn).content_ids() if i not in contents]
                if gone:
                    writer(conn).remove_contents(gone)
        with self.conns.project() as conn:
            reader, writer = ProjectReader(conn), ProjectWriter(conn)
            known = data_queries.sources_of_project_db(conn)
            for source_id in known - sources:
                writer.remove_source(source_id)
            missing = {f for s in known & sources for f in reader.missing_files(s)}
            if missing - files:
                writer.remove_files(missing - files)
