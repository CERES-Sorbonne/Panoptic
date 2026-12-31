"""Open, create and upgrade SQLite files described by a `DbFile`.

`open_conn` refuses a file newer than the code, and a file at the current version that lacks a
table it must have: a lost table is never made again, empty."""
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path
from contextlib import contextmanager
from typing import Any, Callable, Iterator

CREATE = 'create'   # a missing or empty file is made
READ_WRITE = 'read-write'   # the file must exist; it may be upgraded
NO_UPGRADE = 'no-upgrade'   # can write, but open writes nothing: the file must be current
READ_ONLY = 'read-only'   # the file must be current

# Milliseconds a statement waits for a lock. Long: switching a large import off holds it for seconds.
BUSY_TIMEOUT_MS = 30000

# Set by every connection: SQLite does not store them. `busy_timeout` is first, so that the rest
# of the open waits for a lock instead of failing.
BASE_PRAGMAS = (
    f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}",
    "PRAGMA synchronous = NORMAL",
    "PRAGMA temp_store = MEMORY",
    # macOS: fsync does not flush the drive cache; a power cut after a checkpoint could lose pages
    "PRAGMA checkpoint_fullfsync = ON",
    # the -wal file is cut back to 64 MiB after a large write
    "PRAGMA journal_size_limit = 67108864",
)

WAL = "PRAGMA journal_mode = WAL"


class FileVersionError(RuntimeError):
    """The file is not at a version this code opens, or is empty and was opened without create."""


class DamagedFileError(Exception):
    """The file fails SQLite's `quick_check`, or lacks a table or index it must have."""

    def __init__(self, path, why: str):
        self.path, self.why = Path(path), why
        super().__init__(f"{self.path} is damaged: {why}")


class VersionScheme:
    """How a kind of file stores its version, and how an older file is upgraded."""

    current: int

    def read(self, conn: sqlite3.Connection) -> tuple[int, bool]:
        """(version, has objects). A file without objects is new."""
        raise NotImplementedError

    def write(self, conn: sqlite3.Connection, version: int) -> None:
        raise NotImplementedError

    def upgrade(self, conn: sqlite3.Connection, path: Path, version: int, owner) -> None:
        """Bring a file at `version` (< current) to `current`, or raise."""
        raise self.refuse(path, version, True)

    def refuse(self, path: Path, version: int, has_objects: bool) -> Exception:
        """The error for a file that cannot be opened at `version`."""
        if not has_objects:
            why = "it is empty and was opened without create"
        elif version > self.current:
            why = f"it is version {version}, newer than this code (version {self.current})"
        else:
            why = f"it is version {version} and was opened without upgrade"
        return FileVersionError(f"{path}: {why}")


class UserVersion(VersionScheme):
    """The version is the file's `user_version`; no upgrade step."""

    def __init__(self, current: int, refuse: Callable[[Path, int, bool], Exception] | None = None):
        self.current = current
        self._refuse = refuse

    def read(self, conn):
        version, objects = conn.execute(
            "SELECT (SELECT user_version FROM pragma_user_version), "
            "(SELECT count(*) FROM sqlite_master)").fetchone()
        return version, objects > 0

    def write(self, conn, version):
        conn.execute(f"PRAGMA user_version = {int(version)}")

    def refuse(self, path, version, has_objects):
        if self._refuse is not None:
            return self._refuse(path, version, has_objects)
        return super().refuse(path, version, has_objects)


class VersionTable(VersionScheme):
    """The version is the `db_version` row of a `_version` table; without that row it is 1.

    `migrations[v](conn, owner)` brings a file from v to v + 1."""

    TABLE = "_version"
    KEY = "db_version"
    TABLE_SQL = (f"CREATE TABLE IF NOT EXISTS {TABLE} "
                 "(key TEXT PRIMARY KEY NOT NULL, value INTEGER NOT NULL)")

    def __init__(self, current: int,
                 migrations: dict[int, Callable[[sqlite3.Connection, Any], None]] | None = None):
        self.current = current
        self.migrations = dict(migrations or {})

    def read(self, conn):
        objects = conn.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]
        has_table = conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                                 (self.TABLE,)).fetchone()
        row = conn.execute(f"SELECT value FROM {self.TABLE} WHERE key = ?",
                           (self.KEY,)).fetchone() if has_table else None
        return (row[0] if row else 1), objects > 0

    def write(self, conn, version):
        conn.execute(self.TABLE_SQL)
        conn.execute(f"INSERT OR REPLACE INTO {self.TABLE} (key, value) VALUES (?, ?)",
                     (self.KEY, int(version)))

    def upgrade(self, conn, path, version, owner):
        migrate(conn, self.migrations, version, owner, current=self.current,
                write=self.write, path=path)


def migrate(conn: sqlite3.Connection, steps: dict[int, Callable[[sqlite3.Connection, Any], None]],
            version: int, owner=None, *, current: int, write: Callable[[sqlite3.Connection, int], None],
            path=None) -> None:
    """Bring a file from `version` to `current`: `steps[v](conn, owner)` moves it from v to v + 1.

    A missing step raises `FileVersionError`."""
    while version < current:
        step = steps.get(version)
        if step is None:
            raise FileVersionError(
                f"{path}: it is version {version}: no migration step to version {version + 1}")
        step(conn, owner)
        version += 1
        write(conn, version)


@contextmanager
def write_transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """One write transaction, rolled back when the block raises.

    `BEGIN IMMEDIATE` takes the write lock at once, so two writers wait instead of deadlocking."""
    if conn.in_transaction:
        raise RuntimeError("a transaction is already open on this connection")
    try:
        conn.execute("BEGIN IMMEDIATE")   # inside: interrupted, it can leave the transaction open
        yield conn
        conn.execute("COMMIT")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


@dataclass(frozen=True)
class DbFile:
    """A kind of SQLite file, whatever its path.

    `create(conn)` makes a new file in one transaction, and must accept a file another connection
    just made. `missing(conn)` names the objects the file lacks; `added_in_place` are those that
    open may add to an existing file. `prepare` runs right after connecting, `after_open` at the end
    of an open that may write. `version=None`: a file of another program, only read, not checked."""
    name: str
    version: VersionScheme | None
    create: Callable[[sqlite3.Connection], None] | None = None
    file_pragmas: tuple[str, ...] = (WAL,)
    connection_pragmas: tuple[str, ...] = ()
    missing: Callable[[sqlite3.Connection], list[str]] = lambda conn: []
    add_missing: Callable[[sqlite3.Connection], None] = lambda conn: None
    added_in_place: frozenset[str] = frozenset()
    detect_types: int = 0
    prepare: Callable[[sqlite3.Connection], None] | None = None
    after_open: Callable[[sqlite3.Connection], None] | None = None


FOREIGN = DbFile(name='SQLite file', version=None, file_pragmas=())


def connect(file: DbFile, path, mode: str = CREATE, *, check_same_thread: bool = False,
            busy_timeout_ms: int = BUSY_TIMEOUT_MS) -> sqlite3.Connection:
    """A connection to `path` with its pragmas set. Nothing is checked."""
    path = Path(path)
    uri_mode = {CREATE: 'rwc', READ_WRITE: 'rw', NO_UPGRADE: 'rw', READ_ONLY: 'ro'}[mode]
    conn = sqlite3.connect(f"{path.absolute().as_uri()}?mode={uri_mode}", uri=True,
                           isolation_level=None, check_same_thread=check_same_thread,
                           detect_types=file.detect_types)
    try:
        if file.prepare is not None:
            file.prepare(conn)
        for pragma in BASE_PRAGMAS:
            conn.execute(pragma)
        if busy_timeout_ms != BUSY_TIMEOUT_MS:
            conn.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)}")
        for pragma in file.connection_pragmas:
            conn.execute(pragma)
    except BaseException:
        conn.close()
        raise
    return conn


def open_conn(file: DbFile, path, mode: str = CREATE, *, check: bool = False, owner=None,
              check_same_thread: bool = False,
              busy_timeout_ms: int = BUSY_TIMEOUT_MS) -> sqlite3.Connection:
    """Open `path` as a `file`: check it, then create or upgrade it as `mode` allows.

    `check` runs `quick_check`, a full read of the file. `owner` is handed to the upgrade steps.
    Raises `FileVersionError` or `DamagedFileError`."""
    path = Path(path)
    if file.version is None and mode != READ_ONLY:
        raise ValueError(f"{file.name} without a version scheme opens read-only only")
    if mode == NO_UPGRADE and not path.exists():
        # refused like an empty file, without making one
        raise file.version.refuse(path, 0, False)
    conn = connect(file, path, mode, check_same_thread=check_same_thread,
                   busy_timeout_ms=busy_timeout_ms)
    try:
        if check:
            problems = [r[0] for r in conn.execute("PRAGMA quick_check(5)")]
            if problems != ['ok']:
                raise DamagedFileError(path, '; '.join(problems))
        if file.version is None:
            return conn
        frozen = mode in (NO_UPGRADE, READ_ONLY)
        scheme = file.version
        version, has_objects = scheme.read(conn)
        was_current = has_objects and version == scheme.current
        if not has_objects and mode == CREATE:
            for pragma in file.file_pragmas:
                execute_retrying(conn, pragma)
            file.create(conn)
            version, has_objects = scheme.read(conn)
        if not has_objects or version > scheme.current:
            raise scheme.refuse(path, version, has_objects)
        if version < scheme.current:
            if frozen:
                raise scheme.refuse(path, version, has_objects)
            scheme.upgrade(conn, path, version, owner)
        if was_current:
            lost = [name for name in file.missing(conn) if name not in file.added_in_place]
            if lost:
                raise DamagedFileError(path, f"missing {', '.join(lost)}")
        if not frozen:
            if conn.execute("PRAGMA journal_mode").fetchone()[0] != 'wal' and WAL in file.file_pragmas:
                execute_retrying(conn, WAL)
            file.add_missing(conn)
            if file.after_open is not None:
                file.after_open(conn)
    except BaseException:
        conn.close()
        raise
    return conn


def close_conn(conn: sqlite3.Connection | None, checkpoint: bool = True) -> None:
    """Close `conn`; with `checkpoint`, first move the WAL into the file and truncate it."""
    if conn is None:
        return
    try:
        if checkpoint:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    except sqlite3.Error:
        pass
    finally:
        conn.close()


@contextmanager
def opened(file: DbFile, path, mode: str = CREATE, *, owner=None) -> Iterator[sqlite3.Connection]:
    """A connection for the block only. With `CREATE`, the folder is made too."""
    path = Path(path)
    if mode == CREATE:
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = open_conn(file, path, mode, owner=owner)
    try:
        yield conn
    finally:
        close_conn(conn)


def execute_retrying(conn: sqlite3.Connection, sql: str, timeout: float = 5.0) -> None:
    """Run a statement, retried for up to `timeout` seconds while the file is locked.

    Switching to WAL fails at once on a locked file: SQLite does not apply the busy timeout to it."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            conn.execute(sql)
            return
        except sqlite3.OperationalError as e:
            if 'locked' not in str(e) or time.monotonic() > deadline:
                raise
            time.sleep(0.005)


# Files described by a list of tables

def run_script(conn: sqlite3.Connection, script: str) -> None:
    """Run `script`, which holds no transaction control, in one write transaction."""
    try:
        conn.executescript(f"BEGIN IMMEDIATE;\n{script};\nCOMMIT;")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def table_file(name: str, version: VersionScheme, tables: dict[str, str], *,
               page_size: int | None = None, added_in_place=(), detect_types: int = 0,
               connection_pragmas: tuple[str, ...] = ()) -> DbFile:
    """A `DbFile` made of `tables`: name -> script with `IF NOT EXISTS`, without transaction control.

    Only the table names are checked at open."""
    tables = dict(tables)

    def missing(conn):
        have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        return [t for t in tables if t not in have]

    def add_missing(conn):
        lacking = missing(conn)
        if lacking:
            run_script(conn, ';\n'.join(tables[t] for t in lacking))

    def create(conn):
        # idempotent: another connection may have made the file meanwhile
        version_sql = (f"{VersionTable.TABLE_SQL};\nINSERT OR IGNORE INTO {VersionTable.TABLE} "
                       f"(key, value) VALUES ('{VersionTable.KEY}', {int(version.current)});"
                       if isinstance(version, VersionTable) else
                       f"PRAGMA user_version = {int(version.current)};")
        run_script(conn, ';\n'.join([*tables.values(), version_sql]))

    pragmas = ((f"PRAGMA page_size = {int(page_size)}",) if page_size else ()) + (WAL,)
    return DbFile(name=name, version=version, create=create, file_pragmas=pragmas,
                  connection_pragmas=connection_pragmas, missing=missing,
                  add_missing=add_missing, added_in_place=frozenset(added_in_place),
                  detect_types=detect_types)
