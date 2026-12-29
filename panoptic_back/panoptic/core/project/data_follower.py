"""Followers: tell subscribers when a project file changed, whoever wrote it.

A follower keeps its own connection to the file and a daemon thread that calls `check()` every
`POLL_INTERVAL` seconds, for the writes of other connections and processes (scripts, plugin
processes). `check()` reads the file's change state and emits one event when it moved since
the last check.

- `DataFollower` follows data.db: every in-process write also calls `check()` once its
  connection closed. The state is the last sequence and `erasure.count`, read in one snapshot;
  the event a `DataChange`. `erasure.horizon` is not followed: it says which clients must reload,
  by their own sequence, and `/delta` answers each one (`Reader.stale`).
- `VectorsFollower` follows vectors.db: the state is the `changes` counter that every write of
  vector types, vectors or maps moves (`vectors.create.CHANGES_TABLE_SQL`); the event a
  `VectorsChange`.
"""
import logging
import os
import sqlite3
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from panoptic_datadb.reader import Reader
from panoptic_datadb.schema import open_data_db
from panoptic_datadb.sqlite_file import READ_ONLY, open_conn

from panoptic.core.databases.vectors.create import vectors_desc

logger = logging.getLogger(__name__)

POLL_INTERVAL = 1.0


@dataclass(frozen=True)
class DataChange:
    """`sequence`: the last sequence handed out. `reset`: every client must reload (the file was
    replaced or went back). `rewritten`: an erase removed or rewrote log or commit rows (the
    history changed). An erase that changes what clients see takes a sequence: they ask for the
    delta, and `/delta` answers `reset`."""
    sequence: int
    reset: bool = False
    rewritten: bool = False


@dataclass(frozen=True)
class VectorsChange:
    """`count`: the `changes` counter of vectors.db."""
    count: int


class _Follower:
    """The subscribers, the poll thread and the connection of a follower. A subclass gives
    `_open` (sets `_conn`), `_read` (the change state) and `_compare` (the event or None)."""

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

    def _open(self) -> None:
        raise NotImplementedError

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
            try:
                change = self._compare()
            except Exception:   # a missing or unreadable file: reopened at the next check
                logger.exception('%s: cannot read %s', type(self).__name__, self.path)
                self._close()
                self._identity = None
                return
        if change is not None:
            self._emit(change)

    def _compare(self):
        raise NotImplementedError


class DataFollower(_Follower):
    """Follows data.db (`DataChange`)."""

    def _open(self) -> None:
        self._close()
        self._identity = self._file_identity()
        self._conn = open_data_db(self.path, create=False, upgrade=False, check_same_thread=False)

    def _read(self) -> tuple[int, int]:
        """(sequence, erasure count)."""
        reader = Reader(self._conn)
        with reader.snapshot() as seq:
            _horizon, count = reader.erasure()
        return (seq, count)

    def _compare(self) -> DataChange | None:
        replaced = self._conn is None or self._file_identity() != self._identity
        if replaced:
            self._open()
        seq, count = self._read()
        last_seq, last_count = self._state
        self._state = (seq, count)
        reset = replaced or seq < last_seq
        rewritten = count != last_count
        if not (reset or rewritten or seq > last_seq):
            return None
        return DataChange(sequence=seq, reset=reset, rewritten=rewritten)


class VectorsFollower(_Follower):
    """Follows vectors.db (`VectorsChange`)."""

    def _open(self) -> None:
        self._close()
        self._identity = self._file_identity()
        self._conn = open_conn(vectors_desc.file, self.path, READ_ONLY)

    def _read(self) -> int:
        return self._conn.execute("SELECT count FROM changes").fetchone()[0]

    def _compare(self) -> VectorsChange | None:
        if self._conn is None or self._file_identity() != self._identity:
            self._open()
        count = self._read()
        if count == self._state:
            return None
        self._state = count
        return VectorsChange(count=count)
