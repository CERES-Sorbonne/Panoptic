"""Writer of vectors.db. Each method is one transaction: it writes everything or nothing. `clean`
then rewrites the file.

Values are checked, never converted."""
import json
import math
from array import array
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Iterable, Mapping

from panoptic.panoptic_databases.sqlite import write_transaction
from panoptic.panoptic_databases.vectors.errors import WriteError
from panoptic.panoptic_databases.vectors.reader import ids_json, is_whole_number

__all__ = ['Array', 'Writer', 'WriteError']

# bytes in one row of map_parts
PART_SIZE = 4 << 20


@dataclass(frozen=True)
class Array:
    """A list of numbers of a map, as bytes."""
    type: str                # int32 or float32
    data: bytes              # little-endian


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
        """Delete a type. Its vectors are hidden at once; `clean` removes them. Its maps stay, out of
        date. Accepted when it is already deleted."""
        _check_id(type_id, 'vector type')
        with self._write() as (tx, _seq):
            tx.execute("DELETE FROM vector_types WHERE id = ?", (type_id,))

    def clean(self) -> None:
        """Remove the vectors of deleted types, then rewrite the file without its free space, that of
        deleted maps included.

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


    # Maps

    def add_map(self, kind: str, name: str, info: dict, arrays: Mapping[str, Array],
                type_id: int | None = None, read_at: int | None = None) -> int:
        """Write a map or a tree; returns its id.

        When it was computed from a vector type, `read_at` is the `Reader.sequence()` read before its
        vectors: a change made during the computation is then seen."""
        _check_text(kind, 'kind')
        _check_text(name, 'name')
        if not isinstance(info, dict):
            raise WriteError(f"info: expected a dict, got {info!r}")
        text = _json(info, 'info')
        if not arrays:
            raise WriteError("a map has at least one array")
        for array_name, values in arrays.items():
            _check_text(array_name, 'array')
            _check_array(values, array_name)
        if (type_id is None) != (read_at is None):
            raise WriteError("give both type_id and read_at, or none")
        if type_id is not None:
            _check_id(type_id, 'vector type')
            _check_id(read_at, 'read_at')
        with self._write() as (tx, seq):
            if type_id is not None:
                if tx.execute("SELECT 1 FROM vector_types WHERE id = ?", (type_id,)).fetchone() is None:
                    raise WriteError(f"no such vector type: {type_id}")
                if read_at >= seq:
                    raise WriteError(f"read_at: {read_at} is not a number already given")
            map_id = tx.execute("INSERT INTO maps (kind, name, info, type_id, read_at) VALUES (?, ?, ?, ?, ?)",
                                (kind, name, text, type_id, read_at)).lastrowid
            for array_name, values in arrays.items():
                tx.execute("INSERT INTO map_arrays (map_id, name, type, length) VALUES (?, ?, ?, ?)",
                           (map_id, array_name, values.type, len(values.data) // 4))
                view = memoryview(values.data)
                tx.executemany("INSERT INTO map_parts (map_id, name, part, data) VALUES (?, ?, ?, ?)",
                               ((map_id, array_name, part, view[start:start + PART_SIZE])
                                for part, start in enumerate(range(0, len(view), PART_SIZE))))
            return map_id

    def delete_map(self, map_id: int) -> None:
        """Delete a map and its arrays. Accepted when it is already deleted. `clean` gives the space back."""
        _check_id(map_id, 'map')
        with self._write() as (tx, _seq):
            for table, key in (('map_parts', 'map_id'), ('map_arrays', 'map_id'), ('maps', 'id')):
                tx.execute(f"DELETE FROM {table} WHERE {key} = ?", (map_id,))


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
    if not _is_finite(data):
        raise WriteError(f"vector of content {content_id}: a value is not a finite number")


def _check_array(values, name: str) -> None:
    if not isinstance(values, Array) or values.type not in ('int32', 'float32'):
        raise WriteError(f"array {name}: expected an Array of int32 or float32")
    if not isinstance(values.data, bytes) or len(values.data) % 4:
        raise WriteError(f"array {name}: expected bytes, 4 for each number")
    if values.type == 'float32' and not _is_finite(values.data):
        raise WriteError(f"array {name}: a value is not a finite number")


def _is_finite(data: bytes) -> bool:
    # a sum of finite float32 is finite, and one NaN or infinity makes it NaN or infinite
    return math.isfinite(sum(array('f', data)))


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
