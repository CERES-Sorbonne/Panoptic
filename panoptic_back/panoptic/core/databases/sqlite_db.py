"""What the helpers over media.db, vectors.db, project.db and panoptic.db share.

Each helper (`MediaDB`, `VectorDB`, `ProjectDB`, `PanopticDB`) works on a connection its owner
opened (`sqlite_file.open_conn(desc.file, path, mode)`) and closes; it never opens or closes
one. Writes run in `DbHelper.write`; reads run on the connection as it is.
"""
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterator, TypeVar

from panoptic.core.databases.db_description import DbDescription
from panoptic_datadb.sqlite_file import CREATE, FileVersionError, opened, write_transaction
import panoptic.core.databases.sqlite_types  # noqa: F401  registers the datetime adapter/converter


def next_id(tx, table: str) -> int:
    """The id a new row of `table` gets: one past the highest held, from the file that holds the
    rows (call inside the insert's transaction). Starts at 1."""
    return tx.execute(f"SELECT COALESCE(MAX(id), 0) + 1 FROM {table}").fetchone()[0]


# The refusal of a file at a version this code does not open (newer, or no migration step)
SQLiteVersionError = FileVersionError


class DbHelper:
    """Typed reads and writes over one connection to a file of a `DbDescription`."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self._writing = threading.RLock()

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        """`with self.write() as tx`: one write transaction. Threads that share this helper wait
        for each other: a connection holds one transaction at a time."""
        with self._writing, write_transaction(self.conn) as tx:
            yield tx

    def _table_exists(self, table_name: str) -> bool:
        query = "SELECT name FROM sqlite_master WHERE type='table' AND name=?"
        return self.conn.execute(query, (table_name,)).fetchone() is not None


H = TypeVar('H', bound=DbHelper)


@contextmanager
def open_helper(make: Callable[[sqlite3.Connection], H], desc: DbDescription, path: str | Path,
                mode: str = CREATE, owner=None) -> Iterator[H]:
    """`with open_helper(MediaDB, datastore_desc, path) as db`: a helper on a connection for the
    block only, closed with a WAL checkpoint."""
    with opened(desc.file, path, mode, owner=owner) as conn:
        yield make(conn)
