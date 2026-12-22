"""What a project gives media.db to upgrade an old file (`media.create.MediaUpgrade`).

media.db reads no other file. Its versions 1 to 3 were keyed by sha1 and held the vectors, so
upgrading one needs the project's other files: the content ids come from data.db, and the old
vector rows go to vectors.db. This module is where the three meet.
"""
import shutil
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Callable

from panoptic_datadb.reader import content_ids_by_hash
from panoptic_datadb.schema import open_data_db
from panoptic_datadb.sqlite_file import write_transaction
from panoptic.core.databases.vectors.create import BUMP_CHANGES_SQL
from panoptic.core.databases.vectors.vector_db import VectorDB


class ProjectMediaUpgrade:
    """The `MediaUpgrade` of one project folder (the `owner` of media.db's open). `vectors` is
    the project's open vectors.db. `read_data` opens a
    read-only data.db connection (`with read_data() as conn`); by default one from the path."""

    def __init__(self, data_db_path: Path, vectors: VectorDB,
                 read_data: Callable[[], AbstractContextManager] | None = None):
        self._data_db_path = Path(data_db_path)
        self._read_data = read_data
        self._vectors = vectors
        self._ids: dict[str, int] | None = None
        self._moved = False

    def content_ids_by_sha1(self) -> dict[str, int]:
        """Hex sha1 -> content id of every content in data.db, alive or dead (undo may bring a
        dead one back). Read once."""
        if self._ids is None:
            if self._read_data is not None:
                with self._read_data() as conn:
                    self._ids = content_ids_by_hash(conn)
                return self._ids
            conn = open_data_db(self._data_db_path, create=False, readonly=True)
            try:
                self._ids = content_ids_by_hash(conn)
            finally:
                conn.close()
        return self._ids

    def put_old_rows(self, table: str, columns: tuple[str, ...], rows: list[tuple]) -> None:
        """Old vector types, vectors and maps into vectors.db. INSERT OR REPLACE: a batch handed
        over again after a stop replaces itself."""
        if not self._moved:
            # the old dendro cache (.npz files): trees are kept in vectors.db now
            shutil.rmtree(self._data_db_path.parent / 'dendro', ignore_errors=True)
            self._moved = True
        names = ', '.join(columns)
        marks = ', '.join('?' * len(columns))
        with write_transaction(self._vectors.conn) as tx:
            tx.executemany(f"INSERT OR REPLACE INTO {table} ({names}) VALUES ({marks})", rows)
            tx.execute(BUMP_CHANGES_SQL)
