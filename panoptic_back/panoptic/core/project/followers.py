"""Followers: tell subscribers when data.db or vectors.db changed, whoever wrote it.

A follower has its own connection and a thread that calls `check()` every `POLL_INTERVAL` seconds, for the
writes of other processes. The project calls `check()` itself after each of its own writes to data.db."""
import logging
import os
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator

from panoptic.panoptic_databases.data.reader import Reader as DataReader
from panoptic.panoptic_databases.data.schema import open_data_db
from panoptic.panoptic_databases.vectors.reader import Reader as VectorsReader
from panoptic.panoptic_databases.vectors.schema import open_vectors_db

logger = logging.getLogger(__name__)

POLL_INTERVAL = 1.0


@dataclass(frozen=True)
class Change:
    """`sequence`: the last one of the file. `reset`: everything must be loaded again (compaction, erase, or
    another file in its place)."""
    sequence: int
    reset: bool = False


class _Follower:
    """A subclass gives `_connect` and `_read`: `(sequence, erasure)`."""

    def __init__(self, path):
        self.path = Path(path)
        self._lock = threading.Lock()            # the connection and the state
        self._subs_lock = threading.Lock()
        self._subscribers: list[Callable] = []
        self._conn: sqlite3.Connection | None = None
        self._identity: tuple[int, int] | None = None
        self._state = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._defer_lock = threading.Lock()
        self._deferred = 0                       # checks held back by `defer()`

    @contextmanager
    def defer(self) -> Iterator[None]:
        """Tell the writes of the block as one change, when it ends. The commits still happen and
        `check()` calls (from the project's writes or from the poll thread) are not wasted: the
        last exit checks once. For an operation whose intermediate commits are not a state
        anyone should see, such as a batched deletion."""
        with self._defer_lock:
            self._deferred += 1
        try:
            yield
        finally:
            with self._defer_lock:
                self._deferred -= 1
                last = self._deferred == 0
            if last:
                self.check()

    # --- subscribers ---------------------------------------------------------------------------

    def subscribe(self, fn: Callable) -> Callable[[], None]:
        """Call `fn(change)` on each change (from any thread). Returns the unsubscribe call."""
        with self._subs_lock:
            self._subscribers.append(fn)

        def unsubscribe() -> None:
            with self._subs_lock:
                if fn in self._subscribers:
                    self._subscribers.remove(fn)
        return unsubscribe

    def _emit(self, change) -> None:
        with self._subs_lock:
            subs = list(self._subscribers)
        for fn in subs:
            try:
                fn(change)
            except Exception:
                logger.exception('%s: subscriber failed', type(self).__name__)

    # --- lifecycle -----------------------------------------------------------------------------

    def start(self) -> None:
        """Record the current state (no event) and start the poll thread."""
        with self._lock:
            self._open()
            self._state = self._read()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name=f'{type(self).__name__} {self.path.parent.name}',
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        """Stop the poll thread and close the connection. `check()` is then a no-op."""
        self._stop.set()
        thread, self._thread = self._thread, None
        if thread is not None and thread is not threading.current_thread():
            thread.join()
        with self._lock:
            self._close()
            self._state = None

    def _run(self) -> None:
        while not self._stop.wait(POLL_INTERVAL):
            try:
                self.check()
            except Exception:
                logger.exception('%s: check failed for %s', type(self).__name__, self.path)

    # --- connection ----------------------------------------------------------------------------

    def _file_identity(self) -> tuple[int, int] | None:
        try:
            st = os.stat(self.path)
        except FileNotFoundError:
            return None
        return (st.st_dev, st.st_ino)

    def _connect(self) -> sqlite3.Connection:
        raise NotImplementedError

    def _read(self) -> tuple[int, int]:
        raise NotImplementedError

    def _open(self) -> None:
        self._close()
        self._identity = self._file_identity()
        self._conn = self._connect()

    def _close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
        self._conn = None

    # --- check ---------------------------------------------------------------------------------

    def check(self) -> None:
        """Emit one event when the file changed since the last check; nothing otherwise."""
        with self._lock:
            if self._state is None:   # not started, or stopped
                return
            with self._defer_lock:
                if self._deferred:   # held back until the deferred block ends
                    return
            try:
                change = self._compare()
            except Exception:   # a missing or unreadable file: reopened at the next check
                logger.exception('%s: cannot read %s', type(self).__name__, self.path)
                self._close()
                self._identity = None
                return
        if change is not None:
            self._emit(change)

    def _compare(self) -> Change | None:
        replaced = self._conn is None or self._file_identity() != self._identity
        if replaced:
            self._open()
        old, self._state = self._state, self._read()
        if self._state == old and not replaced:
            return None
        (sequence, erasure), (last, last_erasure) = self._state, old
        return Change(sequence, reset=replaced or erasure != last_erasure or sequence < last)


class DataFollower(_Follower):
    def _connect(self):
        return open_data_db(self.path, create=False, readonly=True)

    def _read(self):
        reader = DataReader(self._conn)
        with reader.snapshot() as sequence:
            return sequence, reader.erasure()


class VectorsFollower(_Follower):
    def _connect(self):
        return open_vectors_db(self.path, create=False, readonly=True)

    def _read(self):
        return VectorsReader(self._conn).sequence(), 0
