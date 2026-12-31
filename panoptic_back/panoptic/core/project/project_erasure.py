"""What a project removes for good: its old history, and what is deleted.

data.db erases and gives the contents it erased; the other three files then drop what they keep for them. The
setting `erase_pending` is on in between, so that an erase stopped half way is finished at the next open."""
import logging
from contextlib import contextmanager

from panoptic.core.errors import BusyError
from panoptic.core.project import data_queries
from panoptic.core.project.project_conns import ProjectConns
from panoptic.core.project.project_data import ProjectData
from panoptic.core.project.project_media import ProjectMedia
from panoptic.panoptic_databases.data import compaction
from panoptic.panoptic_databases.media.reader import Reader as MediaReader
from panoptic.panoptic_databases.media.writer import Writer as MediaWriter
from panoptic.panoptic_databases.project.reader import Reader as ProjectReader
from panoptic.panoptic_databases.project.writer import Writer as ProjectWriter
from panoptic.panoptic_databases.vectors.reader import Reader as VectorsReader
from panoptic.panoptic_databases.vectors.writer import Writer as VectorsWriter

logger = logging.getLogger(__name__)

SYSTEM = 'system'               # the owner of the settings of the application
ERASE_PENDING = 'erase_pending'


class ProjectErasure:
    def __init__(self, conns: ProjectConns, data: ProjectData, media: ProjectMedia):
        self.conns = conns
        self.data = data
        self.media = media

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

    def finish_pending(self) -> None:
        """At the open: finish an erase that was stopped before the other files followed."""
        with self.conns.project() as conn:
            pending = ProjectReader(conn).settings(SYSTEM).get(ERASE_PENDING)
        if pending:
            with self._maintenance():
                self._drop_unheld()
                self._set_pending(False)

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
