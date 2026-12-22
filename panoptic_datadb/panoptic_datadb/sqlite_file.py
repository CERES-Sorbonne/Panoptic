"""One way to open the SQLite files of Panoptic (data.db, media.db, vectors.db, project.db,
panoptic.db).

A `DbFile` describes a kind of file, whatever its path: the pragmas set once at its creation,
the pragmas of its connections, its version scheme, how a new file is made, which objects it
must hold and which of them open may add in place. `open_conn(file, path, mode)` opens a
connection to one file by that description. Every connection of every file gets
`BASE_PRAGMAS` first, then the file's own.

Open, in order:
1. connect (`mode=ro` URI for `READ_ONLY`), autocommit (`isolation_level=None`);
2. `BASE_PRAGMAS`, then `file.connection_pragmas`;
3. `check=True`: `PRAGMA quick_check`, `DamagedFileError` when it fails;
4. the version: a file with no schema object is new and is made (`CREATE` only); a file newer
   than the code is refused; an older one is upgraded step by step (`CREATE`, `READ_WRITE`)
   or refused (`NO_UPGRADE`, `READ_ONLY`);
5. the objects: a file that was at the current version when opened and lacks an object that
   is not in `file.added_in_place` raises `DamagedFileError`: open never makes a lost table
   again, empty. Missing objects are then made, unless the connection writes nothing at open
   (`NO_UPGRADE`, `READ_ONLY`). A new or just upgraded file gets every object it lacks.

This module imports nothing else from Panoptic.
"""
import sqlite3
import time
from dataclasses import dataclass, field
from pathlib import Path
from contextlib import contextmanager
from typing import Any, Callable, Iterator

# Open modes
CREATE = 'create'          # read-write; a missing or empty file is made
READ_WRITE = 'read-write'  # read-write; the file must exist (it may be upgraded)
NO_UPGRADE = 'no-upgrade'  # can write, but open writes nothing: the file must be current
READ_ONLY = 'read-only'    # `mode=ro`: the file must be current

# Milliseconds a statement waits for a lock held by another connection. 30 s: the longest
# writes (undo or redo of a large import, a media upgrade step) hold the lock for seconds, and
# a write sent meanwhile must wait for them, not fail.
BUSY_TIMEOUT_MS = 30000

# Set by every connection of every file (SQLite does not store them). `busy_timeout` comes
# first so that the rest of the open already waits for a lock instead of failing.
BASE_PRAGMAS = (
    f"PRAGMA busy_timeout = {BUSY_TIMEOUT_MS}",
    "PRAGMA synchronous = NORMAL",
    "PRAGMA temp_store = MEMORY",
    # macOS: fsync does not flush the drive cache; without this a power cut right after a
    # checkpoint can lose pages already moved out of the WAL
    "PRAGMA checkpoint_fullfsync = ON",
    # after a large write the -wal file is truncated back to 64 MiB, not kept at its peak
    "PRAGMA journal_size_limit = 67108864",
)

WAL = "PRAGMA journal_mode = WAL"


class FileVersionError(RuntimeError):
    """The file is not at a version this code opens: newer than the code, older with no
    upgrade allowed or no step to the next version, or empty and opened without create."""


class DamagedFileError(Exception):
    """The file fails SQLite's `quick_check`, or lacks a table, index or trigger it must have."""

    def __init__(self, path, why: str):
        self.path, self.why = Path(path), why
        super().__init__(f"{self.path} is damaged: {why}")


class VersionScheme:
    """How a kind of file stores its version, and how an older file is upgraded."""

    current: int

    def read(self, conn: sqlite3.Connection) -> tuple[int, bool]:
        """(version, has objects), in one snapshot. A file without objects is new."""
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
    """The version is the `db_version` row of a `_version` (key, value) table. A file with
    objects but no such row is version 1. `migrations[v](conn, owner)` brings a file from v to
    v + 1 (`migrate`); `owner` is what the opener passed to `open_conn`."""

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
    """Bring a file at `version` to `current`: `steps[v](conn, owner)` moves it from v to v + 1,
    then `write(conn, v + 1)` stores the new version. A missing step raises `FileVersionError`."""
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
    """`with write_transaction(conn) as tx`: one write transaction (`BEGIN IMMEDIATE`: the write
    lock is taken at once, so two writers wait instead of deadlocking), committed at the end of
    the block, rolled back when it raises (any exception: a stopped task must release the lock)."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    conn.execute("COMMIT")


@dataclass(frozen=True)
class DbFile:
    """A kind of SQLite file (see the module doc).

    `create(conn)` makes the objects of a new file and writes its version, in one transaction;
    it finds the file already made when another connection made it first. `missing(conn)`
    names the objects the file must hold and lacks; `add_missing(conn)` makes them, and writes
    nothing when none is missing.
    `prepare(conn)` runs right after connecting; `after_open(conn)` at the end of an open
    that may write. `version=None`: a file of another program, opened as it is (no version,
    no object checked; `READ_ONLY` only)."""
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


# A file of another program (an old Panoptic project), only read
FOREIGN = DbFile(name='SQLite file', version=None, file_pragmas=())


def connect(file: DbFile, path, mode: str = CREATE, *, check_same_thread: bool = False,
            busy_timeout_ms: int = BUSY_TIMEOUT_MS) -> sqlite3.Connection:
    """A connection to `path` with the base and `file`'s pragmas, nothing checked."""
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
    """Open `path` as a `file` (see the module doc). `owner` is handed to upgrade steps."""
    path = Path(path)
    if file.version is None and mode != READ_ONLY:
        raise ValueError(f"{file.name} without a version scheme opens read-only only")
    if mode == NO_UPGRADE and not path.exists():
        # refused as an empty file is, without making one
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
    """Close `conn`; with `checkpoint`, first move the WAL into the file and truncate it (a
    no-op while another connection still reads the file)."""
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
    """`with opened(file, path) as conn`: a connection for the block only (`open_conn`; with
    `CREATE`, the folder is made), closed with a WAL checkpoint."""
    path = Path(path)
    if mode == CREATE:
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = open_conn(file, path, mode, owner=owner)
    try:
        yield conn
    finally:
        close_conn(conn)


def execute_retrying(conn: sqlite3.Connection, sql: str, timeout: float = 5.0) -> None:
    """Run a statement that SQLite answers with "database is locked" without calling the busy
    handler: switching to WAL needs an exclusive lock, and fails at once while another
    connection opens the same new file. Retried for up to `timeout` seconds."""
    deadline = time.monotonic() + timeout
    while True:
        try:
            conn.execute(sql)
            return
        except sqlite3.OperationalError as e:
            if 'locked' not in str(e) or time.monotonic() > deadline:
                raise
            time.sleep(0.005)


# ----------------------------------------------------------------------------------------------
# Files described by a table list (media.db, vectors.db, project.db, panoptic.db)
# ----------------------------------------------------------------------------------------------

def run_script(conn: sqlite3.Connection, script: str) -> None:
    """Run `script` (statements without transaction control) in one write transaction."""
    try:
        conn.executescript(f"BEGIN IMMEDIATE;\n{script};\nCOMMIT;")
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


def table_file(name: str, version: VersionScheme, tables: dict[str, str], *,
               page_size: int | None = None, added_in_place=(), detect_types: int = 0,
               connection_pragmas: tuple[str, ...] = ()) -> DbFile:
    """A `DbFile` whose objects are `tables` (name -> idempotent script, `IF NOT EXISTS`,
    without transaction control); only the table names are checked."""
    tables = dict(tables)

    def missing(conn):
        have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        return [t for t in tables if t not in have]

    def add_missing(conn):
        lacking = missing(conn)
        if lacking:
            run_script(conn, ';\n'.join(tables[t] for t in lacking))

    def create(conn):
        # Idempotent: a file made meanwhile by another connection is left as it is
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
