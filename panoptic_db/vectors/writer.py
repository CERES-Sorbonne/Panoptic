"""Writer of vectors.db. Each method is one transaction: it writes everything or nothing. `clean`
then rewrites the file.

Values are checked, never converted."""
import json
import math
from array import array
from contextlib import contextmanager
from typing import Iterable, Mapping

from panoptic_db.sqlite import write_transaction
from panoptic_db.vectors.errors import WriteError
from panoptic_db.vectors.reader import ids_json, is_whole_number

__all__ = ['Writer', 'WriteError']


class Writer:
    """Writes vectors.db on one connection opened by `schema.open_vectors_db`."""

    def __init__(self, conn):
        self.conn = conn

    @contextmanager
    def _write(self):
        """One write transaction: yields `(connection, sequence)`."""
        with write_transaction(self.conn) as tx:
            # fetchall: a RETURNING statement must be read to its end before anything else runs
            yield tx, tx.execute("UPDATE sequence SET id = id + 1 RETURNING id").fetchall()[0][0]

    # Vector types

    def add_type(self, source: str, params: dict) -> int:
        """A new vector type; returns its id."""
        _check_text(source, 'source')
        if not isinstance(params, dict):
            raise WriteError(f"params: expected a dict, got {params!r}")
        text = _json(params, 'params')
        with self._write() as (tx, seq):
            return tx.execute("INSERT INTO vector_types (source, params, sequence, replaced) "
                              "VALUES (?, ?, ?, ?)", (source, text, seq, seq)).lastrowid

    def delete_type(self, type_id: int) -> None:
        """Delete a type. Its vectors are hidden at once; `clean` removes them. Accepted when it is
        already deleted."""
        _check_id(type_id, 'vector type')
        with self._write() as (tx, _seq):
            tx.execute("DELETE FROM vector_types WHERE id = ?", (type_id,))

    def clean(self) -> None:
        """Remove the vectors of deleted types, then rewrite the file without its free space.

        Maintenance: every other write waits, and fails after 30 seconds. It needs free disk space,
        up to twice the size of the file. If it stops, nothing kept is lost; call it again. No read
        changes, so it has no sequence number."""
        with write_transaction(self.conn) as tx:
            known = {r[0] for r in tx.execute("SELECT id FROM vector_types")}
            for type_id in _types_with_vectors(tx):
                if type_id not in known:
                    tx.execute("DELETE FROM vectors WHERE type_id = ?", (type_id,))
        # VACUUM makes a temporary copy, which `temp_store = MEMORY` would keep in memory
        temp_store = self.conn.execute("PRAGMA temp_store").fetchone()[0]
        self.conn.execute("PRAGMA temp_store = FILE")
        try:
            self.conn.execute("VACUUM")
        finally:
            self.conn.execute(f"PRAGMA temp_store = {temp_store}")
        # the new content is in the -wal file: move it, so that the space is given back now
        self.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchall()

    # Vectors

    def put_vectors(self, type_id: int, vectors: Mapping[int, bytes]) -> None:
        """Write vectors, content id → little-endian float32. One already there is replaced."""
        _check_id(type_id, 'vector type')
        for content_id, data in vectors.items():
            _check_id(content_id, 'content')
            _check_vector(data, content_id)
        sizes = {len(data) // 4 for data in vectors.values()}
        if len(sizes) > 1:
            raise WriteError(f"vectors of several sizes: {sorted(sizes)}")
        if not sizes:
            return
        dim = sizes.pop()
        with self._write() as (tx, seq):
            row = tx.execute("SELECT dim FROM vector_types WHERE id = ?", (type_id,)).fetchone()
            if row is None:
                raise WriteError(f"no such vector type: {type_id}")
            if row[0] not in (None, dim):
                raise WriteError(f"vector type {type_id} has vectors of {row[0]} floats, got {dim}")
            replaced = tx.execute(
                "SELECT count(*) FROM vectors WHERE type_id = ? "
                "AND content_id IN (SELECT value FROM json_each(?))",
                (type_id, ids_json(vectors))).fetchone()[0]
            tx.executemany(
                "INSERT INTO vectors (type_id, content_id, data) VALUES (?, ?, ?) "
                "ON CONFLICT (type_id, content_id) DO UPDATE SET data = excluded.data",
                ((type_id, content_id, data) for content_id, data in vectors.items()))
            tx.execute("UPDATE vector_types SET dim = ?, vector_count = vector_count + ?, sequence = ? "
                       "WHERE id = ?", (dim, len(vectors) - replaced, seq, type_id))
            if replaced:
                tx.execute("UPDATE vector_types SET replaced = ? WHERE id = ?", (seq, type_id))

    def remove_contents(self, content_ids: Iterable[int]) -> None:
        """Remove the vectors of these contents, of every type. Contents that have nothing are accepted."""
        ids = _checked_ids(content_ids, 'content')
        if ids is None:
            return
        with self._write() as (tx, seq):
            # by type: the key starts with it. Deleted types included: their vectors may still be there
            for type_id in _types_with_vectors(tx):
                removed = tx.execute("DELETE FROM vectors WHERE type_id = ? "
                                     "AND content_id IN (SELECT value FROM json_each(?))",
                                     (type_id, ids)).rowcount
                if removed:
                    tx.execute("UPDATE vector_types SET vector_count = vector_count - ?, sequence = ?, "
                               "replaced = ? WHERE id = ?", (removed, seq, seq, type_id))


def _types_with_vectors(tx) -> list[int]:
    """The types that have rows in vectors, deleted ones included. One step in the index each."""
    found, last = [], 0
    while (last := tx.execute("SELECT min(type_id) FROM vectors WHERE type_id > ?",
                              (last,)).fetchone()[0]) is not None:
        found.append(last)
    return found


def _checked_ids(ids, what: str) -> str | None:
    """The ids for `json_each`, None when there is none."""
    ids = list(ids)
    for i in ids:
        _check_id(i, what)
    return ids_json(ids) if ids else None


def _json(value, what: str) -> str:
    """`value` as JSON. Refused when it would not come back the same."""
    try:
        text = json.dumps(value, allow_nan=False, ensure_ascii=False)
    except (TypeError, ValueError) as e:
        raise WriteError(f"{what}: not a JSON value: {e}") from None
    if json.loads(text) != value:
        raise WriteError(f"{what}: JSON would change it (a tuple, or a key that is not a text)")
    _check_characters(text, what)
    return text


def _check_vector(data, content_id: int) -> None:
    if not isinstance(data, bytes) or not data or len(data) % 4:
        raise WriteError(f"vector of content {content_id}: expected bytes of float32, not empty")
    # a sum of finite float32 is finite, and one NaN or infinity makes it NaN or infinite
    if not math.isfinite(sum(array('f', data))):
        raise WriteError(f"vector of content {content_id}: a value is not a finite number")


def _check_text(value, what: str) -> None:
    if not isinstance(value, str) or not value:
        raise WriteError(f"{what}: expected a text that is not empty, got {value!r}")
    _check_characters(value, what)


def _check_characters(text: str, what: str) -> None:
    try:
        text.encode()
    except UnicodeEncodeError:
        raise WriteError(f"{what}: it has characters that cannot be stored") from None


def _check_id(value, what: str) -> None:
    if not is_whole_number(value):
        raise WriteError(f"{what}: expected a whole number from 1, got {value!r}")
