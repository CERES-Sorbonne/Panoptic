"""ProjectErasure: what a project erases for good, over its three files.

data.db erases and returns the contents it erased; media.db and vectors.db then drop what they
keep for them. None of the three knows the others: project.db's `erase_pending` flag is set
around each erase, so an erase stopped before media.db and vectors.db followed is finished at
the next open (`drop_unheld_contents`).

The dead-cell erase while the backend runs (layout §7 readers rule 4) is here too: the lowest
sequence every connected client has caught up to (`DeltaFloor`) and how often to erase below it.
"""
import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Callable

import numpy as np

from panoptic.core.databases.datadb import compaction, vacuum
from panoptic_datadb.reader import erase_dead_cells, held_content_ids
from panoptic_datadb.table_ids import CONTENTS, FILES, FILE_SOURCES, FOLDERS, OP_CREATE
from panoptic.core.databases.media.media_db import MediaDB
from panoptic.core.databases.vectors.vector_db import VectorDB
from panoptic.core.project.data_writer import DataWriter
from panoptic.core.project.load_progress import LoadProgress
from panoptic.core.project.project_conns import ProjectConns
from panoptic.core.project.write_group import open_group_ids

logger = logging.getLogger(__name__)

#: seconds between two dead-cell erases below the clients' floor while the backend runs
DEAD_CELL_ERASE_INTERVAL = 60.0


class DeltaFloor:
    """The lowest sequence every front has caught up to. A front reports each `changes_since`
    answer it applied with `caught_up`; `erase_seen` erases the dead cells every known front has
    seen. `live()`, when given, says which fronts are on the project now: the others are dropped. Which clients must reload after it is in the file (`erasure.horizon`,
    `Reader.stale`). With no front known nothing is erased: the erase at project open
    (`erase_dead_cells(conn)`) handles that case."""

    def __init__(self, live: Callable[[], set[str]] | None = None):
        self.seen: dict = {}
        self.live = live

    def caught_up(self, client, sequence: int) -> None:
        self.seen[client] = max(self.seen.get(client, 0), sequence)

    def floor(self) -> int | None:
        if self.live is not None:
            live = self.live()
            for client in [c for c in list(self.seen) if c not in live]:
                self.seen.pop(client, None)
        return min(self.seen.values(), default=None)

    def erase_seen(self, conn) -> int:
        floor = self.floor()
        if floor is None:
            return 0
        return erase_dead_cells(conn, below=floor + 1)


def undone_imports(conn) -> list[int]:
    """The undone commits that added a source, a folder, a file or a picture, newest first."""
    return [r[0] for r in conn.execute(
        "SELECT id FROM commits WHERE active = 0 AND undoable = 1 AND EXISTS (SELECT 1 FROM entity_log e "
        "WHERE e.commit_id = commits.id AND e.op = ? AND e.table_id IN (?, ?, ?, ?)) ORDER BY id DESC",
        (OP_CREATE, FILE_SOURCES, FOLDERS, FILES, CONTENTS))]


class ProjectErasure:
    """Erases of one project. `stores()` gives its open (MediaDB, VectorDB), (None, None) before
    they are open."""

    def __init__(self, conns: ProjectConns, writer: DataWriter,
                 stores: Callable[[], tuple[MediaDB | None, VectorDB | None]]):
        self.conns = conns
        self.writer = writer
        self._stores = stores
        self.delta_floor = DeltaFloor()
        self._dead_cells_erased_at = 0.0
        self._dead_cell_lock = threading.Lock()

    # ------------------------------------------------------------------
    # The erase_pending flag and what media.db and vectors.db drop
    # ------------------------------------------------------------------

    def set_erase_pending(self, on: bool) -> None:
        with self.conns.project.use() as db:
            db.set_flag('erase_pending', on)

    def pending_old_content_ids(self) -> set[int]:
        """The old files of the pending changes (project.db), decided or not: compaction keeps them."""
        with self.conns.project.use() as db:
            return db.get_pending_old_content_ids()

    @contextmanager
    def _erasing(self):
        """Around an erase: `erase_pending` is set until media.db and vectors.db have dropped the
        erased contents. An erase that raises leaves it set: the next open checks."""
        self.set_erase_pending(True)
        yield
        self.set_erase_pending(False)

    def drop_contents(self, content_ids, progress=None) -> None:
        """Drop the images and vectors of contents data.db erased, in batches so `progress`
        gets a fraction."""
        content_ids = list(content_ids)
        media, vectors = self._stores()
        if not content_ids or not media:
            return
        batch = 20_000
        for i in range(0, len(content_ids), batch):
            chunk = content_ids[i:i + batch]
            media.delete_contents(chunk)
            if vectors:
                vectors.delete_contents(chunk)
            if progress:
                progress(None, min(1.0, (i + batch) / len(content_ids)))

    def drop_unheld_contents(self) -> None:
        """Drop the images and vectors of every content data.db no longer holds (no row, alive or
        dead): what an erase stopped before it reached media.db and vectors.db left behind."""
        with self.conns.data_readonly() as conn:
            held = np.array(held_content_ids(conn), np.int64)
        media, vectors = self._stores()
        for name, store in (('media.db', media), ('vectors.db', vectors)):
            gone = np.setdiff1d(np.array(store.content_ids(), np.int64), held, assume_unique=True)
            if gone.size:
                store.delete_contents(gone.tolist())
                logger.info('dropped %d erased contents from %s', gone.size, name)

    # ------------------------------------------------------------------
    # Erases
    # ------------------------------------------------------------------

    def compact(self, horizon_commit_id: int) -> int | None:
        """Fold all commits up to ``horizon_commit_id`` (lowered so no group is split, layout §7
        rule 11) into the baseline. Irreversible: those commits leave the history and can no
        longer be undone. What they deleted is kept, as deleted (`erase_deleted` erases it);
        only the files nothing uses or remembers are erased, with their media. Returns the
        horizon folded, None when there was nothing to fold."""
        with self._erasing():
            with self.writer.writer() as w:
                done = compaction.compact(w.conn, horizon_commit_id, open_commits=open_group_ids,
                                          keep_content_ids=self.pending_old_content_ids())
            if done is not None:
                self.drop_contents(done.content_ids)
        return None if done is None else done.horizon

    def erase_deleted(self, keys=None, progress: LoadProgress | None = None) -> int:
        """Delete permanently every object deleted now (all of them, or those of `keys`), with
        what it owns and the media of its images, whether the delete was compacted or is still
        undoable, and every undone commit that added files (an import): their places and pictures
        are free, so they can be imported again. Not undoable. When alive rows go with it (cascade), clients behind it reload
        (`erasure.horizon`). `progress` is told each phase. Returns the number of objects erased."""
        with self._erasing():
            with self.writer.writer() as w:
                done = compaction.erase_deleted(w.conn, keys,
                                                on_step=progress.step if progress else None)
                if keys is None:
                    for commit_id in undone_imports(w.conn):
                        undone = compaction.erase_commit(w.conn, commit_id)
                        done = compaction.Erased(done.count + undone.count,
                                                 (*done.content_ids, *undone.content_ids))
            sub = None
            if done.content_ids and progress is not None:
                progress.step('media')
                sub = progress.sub()
            self.drop_contents(done.content_ids, sub)
        return done.count

    def erase_commit(self, commit_id: int) -> bool:
        """Delete permanently one commit (not its group), as if it had never been written. An
        active one changes what readers see. False for commit 0 or a frozen commit."""
        with self._erasing():
            with self.writer.writer() as w:
                done = compaction.erase_commit(w.conn, commit_id)
            if done is not None:
                self.drop_contents(done.content_ids)
        return done is not None

    def vacuum(self) -> dict:
        """Remove the hidden rows of dead tags (layout §3, hidden rows) to free disk space. Readers
        see no change and the history keeps every undo: a vacuumed tag that comes back gets its
        rows rebuilt from the log. Compaction runs one too. Returns `{'tags': n, 'rows': n}`."""
        with self.writer.writer() as w:
            return vacuum.vacuum(w.conn)

    # ------------------------------------------------------------------
    # Dead-cell erase while the backend runs
    # ------------------------------------------------------------------

    def client_caught_up(self, client: str | None, sequence: int) -> None:
        """A client has applied everything up to `sequence` (it asked `/state`, or
        `/delta?since=sequence`). At most every DEAD_CELL_ERASE_INTERVAL seconds, the
        dead cells every known client has seen are erased. Only the connections on the project
        (`DeltaFloor.live`, given by the server) hold the erase back; any other caller that falls
        behind an erase is told by `/delta` to `reset`."""
        if not client:
            return
        with self.conns.reader() as r:
            stale = r.stale(sequence)
        if stale:
            return   # it reloads (`/delta` answers `reset`): its old floor holds nothing back
        self.delta_floor.caught_up(client, sequence)
        now = time.monotonic()
        if now - self._dead_cells_erased_at < DEAD_CELL_ERASE_INTERVAL:
            return
        with self._dead_cell_lock:
            if now - self._dead_cells_erased_at < DEAD_CELL_ERASE_INTERVAL:
                return
            self._dead_cells_erased_at = now
            self.erase_seen_dead_cells()

    def erase_seen_dead_cells(self) -> int:
        """Erase the dead cells every known client has caught up to (none with no client)."""
        try:
            with self.conns.data_write() as conn:
                return self.delta_floor.erase_seen(conn)
        except sqlite3.OperationalError:
            logger.exception('dead-cell erase failed for %s', self.conns.data_db_path)
            return 0
