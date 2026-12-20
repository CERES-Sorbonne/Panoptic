"""SQLite connections for plugin processes.

Reads use read-only connections (`mode=ro` URI + `PRAGMA query_only`) in autocommit mode, so a
read transaction lasts one statement and never pins the WAL. Plugins never checkpoint and never
change the journal mode: the backend owns both.

Writes use their own connection: `BEGIN IMMEDIATE` (take the write lock up front, as the
reference does), short transactions, a busy timeout so the plugin waits for the backend writer
instead of failing.

data.db is opened as layout 3 only (`layout3.schema.open_data_db`): an older data.db is refused
with `ProjectVersionError` (open the project in Panoptic first, which converts it). Its writer
connection is handed out bare (`data_writer`): the layout 3 writer opens its own transactions.
"""
from __future__ import annotations

import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from .layout3.schema import LayoutVersionError, open_data_db

BUSY_TIMEOUT_S = 30.0


class ProjectVersionError(RuntimeError):
    """The project's data.db is not the layout this SDK reads (layout 3)."""


def connect_data(path: str | Path, readonly: bool, timeout: float = BUSY_TIMEOUT_S) -> sqlite3.Connection:
    """A layout 3 data.db connection (never creates the file); refuses other versions."""
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Database not found: {path}")
    try:
        try:
            conn = open_data_db(path, create=False, readonly=readonly)
        except sqlite3.OperationalError:
            if not readonly:
                raise
            # mode=ro cannot open a WAL file whose -shm is missing (SQLITE_READONLY_CANTINIT):
            # a normal connection that writes nothing at open and refuses writes after
            conn = open_data_db(path, create=False, upgrade=False)
    except LayoutVersionError as e:
        if e.found == 0 and e.has_tables:
            raise ProjectVersionError(
                f"{path.parent} was made by an older Panoptic version (data.db v2). Open the "
                "project in Panoptic first: it converts the project, then plugins can use it.") from None
        raise ProjectVersionError(f"{path} cannot be used by this plugin SDK: {e}") from None
    if readonly:
        conn.execute('PRAGMA query_only = ON')
    conn.execute(f'PRAGMA busy_timeout = {int(timeout * 1000)}')
    return conn


def connect_readonly(path: str | Path, timeout: float = BUSY_TIMEOUT_S) -> sqlite3.Connection:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Database not found: {path}")
    uri = path.resolve().as_uri() + '?mode=ro'
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=timeout, isolation_level=None,
                               check_same_thread=False)
        conn.execute('SELECT 1 FROM sqlite_master LIMIT 1').fetchall()
    except sqlite3.OperationalError:
        # A WAL database whose -shm cannot be created read-only (no other connection open and a
        # read-only folder is not expected; SQLITE_READONLY_CANTINIT): fall back to a normal
        # connection that refuses writes.
        conn = sqlite3.connect(str(path), timeout=timeout, isolation_level=None,
                               check_same_thread=False)
    conn.execute('PRAGMA query_only = ON')
    conn.execute(f'PRAGMA busy_timeout = {int(timeout * 1000)}')
    return conn


def connect_writer(path: str | Path, timeout: float = BUSY_TIMEOUT_S) -> sqlite3.Connection:
    path = Path(path)
    if not path.exists():
        raise FileNotFoundError(f"Database not found: {path}")
    conn = sqlite3.connect(str(path), timeout=timeout, isolation_level=None, check_same_thread=False)
    conn.execute(f'PRAGMA busy_timeout = {int(timeout * 1000)}')
    conn.execute('PRAGMA foreign_keys = 1')
    return conn


@contextmanager
def write_transaction(conn: sqlite3.Connection):
    """BEGIN IMMEDIATE ... COMMIT, rolled back on any exception (BaseException included, so an
    interrupted task releases the write lock)."""
    cur = conn.cursor()
    cur.execute('BEGIN IMMEDIATE')
    try:
        yield cur
        conn.execute('COMMIT')
    except BaseException:
        conn.execute('ROLLBACK')
        raise
    finally:
        cur.close()


class ConnectionPool:
    """One read-only connection per (thread, database); closed together."""

    def __init__(self, paths: dict[str, Path]):
        self.paths = {k: Path(v) for k, v in paths.items()}
        self._local = threading.local()
        self._all: list[sqlite3.Connection] = []
        self._lock = threading.Lock()
        self._writers: dict[str, sqlite3.Connection] = {}
        self._writer_locks: dict[str, threading.Lock] = {k: threading.Lock() for k in self.paths}

    def read(self, db: str) -> sqlite3.Connection:
        conns = getattr(self._local, 'conns', None)
        if conns is None:
            conns = self._local.conns = {}
        conn = conns.get(db)
        if conn is None:
            conn = connect_data(self.paths[db], True) if db == 'data' else connect_readonly(self.paths[db])
            conns[db] = conn
            with self._lock:
                self._all.append(conn)
        return conn

    @contextmanager
    def write(self, db: str):
        """A write transaction on `db` (media, project), serialized inside this process."""
        if db == 'data':
            raise ValueError("data.db is written through data_writer() (layout 3 writer)")
        with self._writer_locks[db]:
            conn = self._writers.get(db)
            if conn is None:
                conn = self._writers[db] = connect_writer(self.paths[db])
            with write_transaction(conn) as cur:
                yield cur

    @contextmanager
    def data_writer(self):
        """The data.db writer connection (layout 3), serialized inside this process. The
        caller's writer opens its own transactions."""
        with self._writer_locks['data']:
            conn = self._writers.get('data')
            if conn is None:
                conn = self._writers['data'] = connect_data(self.paths['data'], False)
            yield conn

    def close(self) -> None:
        with self._lock:
            conns, self._all = self._all, []
            writers, self._writers = list(self._writers.values()), {}
        for c in conns + writers:
            try:
                c.close()
            except Exception:
                pass
        self._local = threading.local()
