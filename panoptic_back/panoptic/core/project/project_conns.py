"""ProjectConns: the one owner of a project's database connections.

A project creates one and goes through it for every file:
- data.db: one kept connection per thread, shared by the readers and writers of that thread
  (`data`, `data_reader`, `data_writer`, `reader`); read-only connections for the call only
  (`data_readonly`); the `DataFollower`, on a connection of its own.
- media.db: one kept read connection per thread (`media_read`); the project's `MediaDB` and
  `VectorDB`, each on a connection of its own (`open_media`, `open_vectors`), closed with the
  rest.
- project.db and the media.db / vectors.db helpers of plugins: one connection per thread
  (`ThreadDbs`).

`close` closes everything, readers before writers so the last close can truncate the WAL.
After it, each use opens a connection for the call only.
"""
import logging
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator

from panoptic.core.databases.datadb.api import Adapter, ApiWriter
from panoptic_datadb.reader import Reader
from panoptic_datadb.schema import open_data_db
from panoptic.core.databases.media.create import MediaUpgrade, datastore_desc
from panoptic.core.databases.media.media_db import MediaDB
from panoptic.core.databases.project.project_db import ProjectDB, open_project_db
from panoptic_datadb.sqlite_file import CREATE, NO_UPGRADE, close_conn, open_conn
from panoptic.core.databases.thread_dbs import ThreadDbs
from panoptic.core.databases.vectors.create import vectors_desc
from panoptic.core.databases.vectors.vector_db import VectorDB
from panoptic.core.project.data_follower import DataFollower, VectorsFollower

logger = logging.getLogger(__name__)


class ThreadConns:
    """One kept sqlite3 connection per thread, made by `make` on first use.

    `use` yields this thread's connection, or a connection for the call only when the kept one
    is inside a transaction (an outer use on the same thread holds it), when `start` was not
    called yet, or after `close`. A use that leaves a transaction open has it rolled back."""

    def __init__(self, make: Callable[[], sqlite3.Connection]):
        self._make = make
        self._local = threading.local()
        self._all: list[sqlite3.Connection] = []
        self._lock = threading.Lock()
        self._open = False

    def start(self) -> None:
        with self._lock:
            self._open = True

    @contextmanager
    def use(self) -> Iterator[sqlite3.Connection]:
        conn = getattr(self._local, 'conn', None) if self._open else None
        if conn is None and self._open:
            conn = self._make()
            with self._lock:
                kept = self._open   # else closed while this one opened: used once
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
        with self._lock:
            self._open = False
            conns, self._all = self._all, []
        for conn in conns:
            try:
                conn.close()
            except Exception:
                pass
        self._local = threading.local()


class ProjectConns:
    """The connections of the project in `folder` (see the module doc)."""

    def __init__(self, folder: Path):
        folder = Path(folder)
        self.data_db_path = folder / 'data.db'
        self.media_db_path = folder / 'media.db'
        self.vector_db_path = folder / 'vectors.db'
        self.project_db_path = folder / 'project.db'
        self._data = ThreadConns(self._open_data)
        self._media_read = ThreadConns(self._open_media_read)
        self.project = ThreadDbs(lambda: open_project_db(self.project_db_path), ProjectDB)
        self.plugin_media = ThreadDbs(
            lambda: open_conn(datastore_desc.file, self.media_db_path, CREATE), MediaDB)
        self.plugin_vectors = ThreadDbs(
            lambda: open_conn(vectors_desc.file, self.vector_db_path, CREATE), VectorDB)
        # the connections of the project's MediaDB and VectorDB, closed after their readers
        self._owned: list[sqlite3.Connection] = []
        # announces every data.db change (this process or another)
        self.follower = DataFollower(self.data_db_path)
        # announces every vectors.db change of vector types or vectors (any process)
        self.vectors_follower = VectorsFollower(self.vector_db_path)

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start_data(self) -> None:
        """data.db is open and current (opened and upgraded by the project): keep connections
        and start following it."""
        self._data.start()
        self.follower.start()

    def start_media(self) -> None:
        """media.db is open and current: keep read connections to it."""
        self._media_read.start()

    def open_vectors(self) -> VectorDB:
        """The project's vectors.db (made when missing), on a connection closed with the rest."""
        conn = open_conn(vectors_desc.file, self.vector_db_path, CREATE)
        self._owned.append(conn)
        if self.vectors_follower._thread is None:
            self.vectors_follower.start()
        return VectorDB(conn)

    def open_media(self, upgrade: MediaUpgrade | None = None) -> MediaDB:
        """The project's media.db (made when missing; an old file is upgraded with `upgrade`), on
        a connection closed with the rest."""
        conn = open_conn(datastore_desc.file, self.media_db_path, CREATE, owner=upgrade)
        self._owned.append(conn)
        return MediaDB(conn)

    def close(self) -> None:
        self.follower.stop()
        self.vectors_follower.stop()
        self.plugin_media.close()
        self.plugin_vectors.close()
        self._media_read.close()
        owned, self._owned = self._owned, []
        for conn in owned:
            close_conn(conn)
        self._data.close()
        self.project.close()

    def release_thread(self) -> None:
        """Close the connections kept for this thread. A thread that ends while the project
        stays open calls it (a job's thread): they would stay open until `close`."""
        for kept in (self.plugin_media, self.plugin_vectors, self._media_read, self._data,
                     self.project):
            try:
                kept.release_thread()
            except sqlite3.Error:
                logger.exception('could not close a connection of an ending thread')

    def checkpoint_data(self) -> None:
        """Move the WAL of data.db into the file and truncate it."""
        with self.data() as conn:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")

    # ------------------------------------------------------------------
    # data.db
    # ------------------------------------------------------------------

    def _open_data(self) -> sqlite3.Connection:
        return open_data_db(self.data_db_path, create=False, upgrade=False, check_same_thread=False)

    def data(self):
        """`with conns.data() as conn`: this thread's data.db connection, left with no open
        transaction (writes use `write_transaction`, snapshot reads `read_transaction`)."""
        return self._data.use()

    @contextmanager
    def data_write(self) -> Iterator[sqlite3.Connection]:
        """`data` for a write: the follower checks data.db once the write is over."""
        try:
            with self._data.use() as conn:
                yield conn
        finally:
            self.follower.check()   # the one trigger of every in-process write

    @contextmanager
    def data_readonly(self) -> Iterator[sqlite3.Connection]:
        """A read-only data.db connection for the call only, usable from any thread."""
        conn = open_data_db(self.data_db_path, create=False, readonly=True, check_same_thread=False)
        try:
            yield conn
        finally:
            conn.close()

    @contextmanager
    def data_reader(self, show_hidden: bool = False) -> Iterator[Adapter]:
        """The read API of data.db (the adapter's API shapes)."""
        with self.data() as conn:
            yield Adapter(conn, show_hidden=show_hidden)

    @contextmanager
    def data_writer(self, show_hidden: bool = False) -> Iterator[ApiWriter]:
        """The write API of data.db (the writer behind the API payloads)."""
        with self.data_write() as conn:
            yield ApiWriter(conn, show_hidden=show_hidden)

    @contextmanager
    def reader(self) -> Iterator[Reader]:
        with self.data() as conn:
            yield Reader(conn)

    # ------------------------------------------------------------------
    # media.db
    # ------------------------------------------------------------------

    def _open_media_read(self) -> sqlite3.Connection:
        # The file is current (`start_media`): this connection writes nothing at open
        return open_conn(datastore_desc.file, self.media_db_path, NO_UPGRADE)

    def media_read(self):
        """`with conns.media_read() as conn`: this thread's read connection to media.db."""
        return self._media_read.use()
