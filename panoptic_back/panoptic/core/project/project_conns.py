"""The connections of a project to its four databases: one per thread and per file, kept.

A streamed answer, which can go on in another thread, uses `readonly_data`, a connection of its own.
After `close`, each use opens a connection for the call only.
"""
import logging
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

from panoptic.core.project.followers import DataFollower, VectorsFollower
from panoptic.panoptic_databases.data.schema import open_data_db
from panoptic.panoptic_databases.media.schema import open_media_db
from panoptic.panoptic_databases.project.schema import create_project_db, open_project_db
from panoptic.panoptic_databases.sqlite import close_conn
from panoptic.panoptic_databases.vectors.schema import open_vectors_db

logger = logging.getLogger(__name__)


class ThreadConns:
    """One kept connection per thread, made by `make` on first use.

    `use` gives this thread's connection, or one for the call only when the kept one is inside a
    transaction (an outer use on the same thread holds it), or after `close`. A use that leaves a
    transaction open has it rolled back."""

    def __init__(self, make: Callable[[], sqlite3.Connection]):
        self._make = make
        self._local = threading.local()
        self._all: list[sqlite3.Connection] = []
        self._lock = threading.Lock()
        self._open = True

    @contextmanager
    def use(self) -> Iterator[sqlite3.Connection]:
        conn = getattr(self._local, 'conn', None) if self._open else None
        if conn is None and self._open:
            conn = self._make()
            with self._lock:
                kept = self._open   # else closed while this one opened
                if kept:
                    self._all.append(conn)
            if kept:
                self._local.conn = conn
            else:
                conn.close()
                conn = None
        if conn is None or conn.in_transaction:
            once = self._make()
            try:
                yield once
            finally:
                once.close()
            return
        try:
            yield conn
        finally:
            if conn.in_transaction:
                logger.warning('a use of %r left a transaction open: rolled back', conn)
                try:
                    conn.rollback()
                except sqlite3.Error:
                    logger.exception('rollback failed')

    def release_thread(self) -> None:
        """Close this thread's connection: called by a thread about to end."""
        conn = self._local.__dict__.pop('conn', None)
        if conn is None:
            return
        with self._lock:
            if conn not in self._all:   # `close` has it
                return
            self._all.remove(conn)
        conn.close()

    def close(self) -> None:
        """Close every connection; the last one empties the WAL."""
        with self._lock:
            self._open = False
            conns, self._all = self._all, []
        for i, conn in enumerate(conns, start=1):
            try:
                close_conn(conn, checkpoint=i == len(conns))
            except sqlite3.Error:
                logger.exception('could not close %r', conn)
        self._local = threading.local()


def create_databases(folder: Path, name: str) -> None:
    """Make the four files of a new project. `project.db` comes last: a folder has a project when it has one."""
    folder.mkdir(parents=True, exist_ok=True)
    for make in (open_data_db, open_media_db, open_vectors_db):
        close_conn(make(folder / _FILES[make]))
    close_conn(create_project_db(folder / 'project.db', name))


_FILES = {open_data_db: 'data.db', open_media_db: 'media.db', open_vectors_db: 'vectors.db'}


class ProjectConns:
    """`with conns.data() as conn`, and the same for `media`, `vectors` and `project`."""

    def __init__(self, folder: Path):
        self.folder = folder = Path(folder)
        # data.db and project.db are never made here: without them, there is no project. The images and
        # vectors can be computed again.
        self._data = ThreadConns(lambda: open_data_db(folder / 'data.db', create=False))
        self._media = ThreadConns(lambda: open_media_db(folder / 'media.db'))
        self._vectors = ThreadConns(lambda: open_vectors_db(folder / 'vectors.db'))
        self._project = ThreadConns(lambda: open_project_db(folder / 'project.db'))
        self.data, self.media = self._data.use, self._media.use
        self.vectors, self.project = self._vectors.use, self._project.use
        self.data_follower = DataFollower(folder / 'data.db')
        self.vectors_follower = VectorsFollower(folder / 'vectors.db')

    def start(self) -> None:
        """Open each file once, so that a damaged or foreign one is refused now, then follow the changes."""
        for use in (self.project, self.data, self.media, self.vectors):
            with use():
                pass
        self.data_follower.start()
        self.vectors_follower.start()

    @contextmanager
    def readonly_data(self) -> Iterator[sqlite3.Connection]:
        conn = open_data_db(self.folder / 'data.db', create=False, readonly=True)
        try:
            yield conn
        finally:
            conn.close()

    def release_thread(self) -> None:
        """Close the connections of this thread. A thread that ends while the project stays open calls it."""
        for kept in (self._data, self._media, self._vectors, self._project):
            try:
                kept.release_thread()
            except sqlite3.Error:
                logger.exception('could not close a connection of an ending thread')

    def checkpoint(self) -> None:
        """Move the WAL of data.db into the file."""
        with self.data() as conn:
            conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')

    def close(self) -> None:
        self.data_follower.stop()
        self.vectors_follower.stop()
        for kept in (self._media, self._vectors, self._data, self._project):
            kept.close()
