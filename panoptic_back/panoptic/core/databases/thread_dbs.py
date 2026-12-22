import sqlite3
import threading
from contextlib import contextmanager
from typing import Callable, Generic, Iterator, TypeVar

from panoptic_datadb.sqlite_file import close_conn

H = TypeVar('H')


class ThreadDbs(Generic[H]):
    """One kept connection per thread, with the helper built on it, until `close`.

    Opening a file costs its pragmas, the version check, a check of every table and, at close, a
    WAL checkpoint: a project keeps one per thread instead of one per call. Each thread has its
    own connection, so transactions of two threads never mix. `open()` makes a connection,
    `wrap(conn)` the helper over it. After `close`, `use` opens a connection for the call only."""

    def __init__(self, open: Callable[[], sqlite3.Connection], wrap: Callable[[sqlite3.Connection], H]):
        self._open = open
        self._wrap = wrap
        self._local = threading.local()
        self._all: list[sqlite3.Connection] = []
        self._lock = threading.Lock()
        self._closed = False

    @contextmanager
    def _once(self) -> Iterator[H]:
        conn = self._open()
        try:
            yield self._wrap(conn)
        finally:
            close_conn(conn)

    @contextmanager
    def use(self) -> Iterator[H]:
        if self._closed:
            with self._once() as db:
                yield db
            return
        db = getattr(self._local, 'db', None)
        if db is None:
            conn = self._open()
            with self._lock:
                kept = not self._closed   # else closed while this one opened: used once
                if kept:
                    self._all.append(conn)
            if not kept:
                try:
                    yield self._wrap(conn)
                finally:
                    close_conn(conn)
                return
            db = self._local.db = self._wrap(conn)
            self._local.conn = conn
        yield db

    def release_thread(self) -> None:
        """Close this thread's connection: called by a thread about to end."""
        db = self._local.__dict__.pop('db', None)
        conn = self._local.__dict__.pop('conn', None)
        if db is None or conn is None:
            return
        with self._lock:
            if conn not in self._all:   # `close` has it
                return
            self._all.remove(conn)
        close_conn(conn)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            conns, self._all = self._all, []
        for conn in conns:
            close_conn(conn)
        self._local = threading.local()
