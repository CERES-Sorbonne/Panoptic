"""Writer of vectors.db. Each method is one transaction: it writes everything or nothing.

Values are checked, never converted."""
import json
import math
from array import array
from contextlib import contextmanager
from typing import Iterable, Mapping

from panoptic_db.sqlite import write_transaction
from panoptic_db.vectors.errors import WriteError
from panoptic_db.vectors.reader import ids_json

__all__ = ['Writer', 'WriteError']

CONTENT, INSTANCE = 'content', 'instance'   # levels of a map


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
        """Delete a type, its vectors and its trees. Accepted when it is already deleted."""
        _check_id(type_id, 'vector type')
        with self._write() as (tx, _seq):
            tx.execute("DELETE FROM vectors WHERE type_id = ?", (type_id,))
            tx.execute("DELETE FROM trees WHERE type_id = ?", (type_id,))
            tx.execute("DELETE FROM vector_types WHERE id = ?", (type_id,))

    # Vectors

    def put_vectors(self, type_id: int, vectors: Mapping[int, bytes]) -> None:
        """Write vectors, content id → little-endian float32. One already there is replaced, and the
        trees of the type are then dropped."""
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
                _drop_trees(tx, type_id, seq)

    def remove_contents(self, content_ids: Iterable[int]) -> None:
        """Remove the vectors of these contents and their points on the maps. The trees of the types
        that lose a vector are dropped. Contents that have nothing are accepted."""
        ids = _checked_ids(content_ids, 'content')
        if ids is None:
            return
        with self._write() as (tx, seq):
            # by type: the key starts with it
            for (type_id,) in tx.execute("SELECT id FROM vector_types").fetchall():
                removed = tx.execute("DELETE FROM vectors WHERE type_id = ? "
                                     "AND content_id IN (SELECT value FROM json_each(?))",
                                     (type_id, ids)).rowcount
                if removed:
                    tx.execute("UPDATE vector_types SET vector_count = vector_count - ?, sequence = ? "
                               "WHERE id = ?", (removed, seq, type_id))
                    _drop_trees(tx, type_id, seq)
            _remove_points(tx, CONTENT, ids, seq)

    def remove_instances(self, instance_ids: Iterable[int]) -> None:
        """Remove the points of these instances on the maps."""
        ids = _checked_ids(instance_ids, 'instance')
        if ids is None:
            return
        with self._write() as (tx, seq):
            _remove_points(tx, INSTANCE, ids, seq)

    # Maps

    def add_map(self, source: str, name: str, level: str,
                points: Mapping[int, tuple[float, float]]) -> int:
        """A new map, content or instance id → (x, y); returns its id."""
        _check_text(source, 'source')
        _check_text(name, 'name')
        if level not in (CONTENT, INSTANCE):
            raise WriteError(f"level: expected 'content' or 'instance', got {level!r}")
        for row_id, point in points.items():
            _check_id(row_id, level)
            if not isinstance(point, tuple) or len(point) != 2 or \
                    not all(type(v) in (int, float) and math.isfinite(v) for v in point):
                raise WriteError(f"point of {level} {row_id}: expected two finite numbers, got {point!r}")
        with self._write() as (tx, seq):
            map_id = tx.execute("INSERT INTO maps (source, name, level, sequence) VALUES (?, ?, ?, ?)",
                                (source, name, level, seq)).lastrowid
            tx.executemany("INSERT INTO map_points (map_id, row_id, x, y) VALUES (?, ?, ?, ?)",
                           ((map_id, row_id, x, y) for row_id, (x, y) in points.items()))
            return map_id

    def rename_map(self, map_id: int, name: str) -> None:
        _check_id(map_id, 'map')
        _check_text(name, 'name')
        with self._write() as (tx, seq):
            if not tx.execute("UPDATE maps SET name = ?, sequence = ? WHERE id = ?",
                              (name, seq, map_id)).rowcount:
                raise WriteError(f"no such map: {map_id}")

    def delete_map(self, map_id: int) -> None:
        """Accepted when it is already deleted."""
        _check_id(map_id, 'map')
        with self._write() as (tx, _seq):
            tx.execute("DELETE FROM map_points WHERE map_id = ?", (map_id,))
            tx.execute("DELETE FROM maps WHERE id = ?", (map_id,))

    # Trees

    def put_tree(self, type_id: int, key: str, data: bytes, sequence: int, keep: int) -> bool:
        """Store a tree in place of the one with this key, then keep only the `keep` newest.

        `sequence` is `Reader.sequence()` read before the vectors. When a vector of the type was
        replaced or removed since, or the type deleted, the tree is out of date: it is not stored,
        and the result is False."""
        _check_id(type_id, 'vector type')
        _check_text(key, 'key')
        _check_int(sequence, 'sequence', 0)
        _check_int(keep, 'keep', 1)
        if not isinstance(data, bytes) or not data:
            raise WriteError("tree: expected bytes, not empty")
        with write_transaction(self.conn) as tx:
            if tx.execute("SELECT 1 FROM vector_types WHERE id = ? AND replaced <= ?",
                          (type_id, sequence)).fetchone() is None:
                return False
            tx.execute("DELETE FROM trees WHERE key = ?", (key,))
            tx.execute("INSERT INTO trees (type_id, key, data) VALUES (?, ?, ?)", (type_id, key, data))
            tx.execute("DELETE FROM trees WHERE id NOT IN "
                       "(SELECT id FROM trees ORDER BY id DESC LIMIT ?)", (keep,))
            return True


def _drop_trees(tx, type_id: int, seq: int) -> None:
    """Vectors of the type were replaced or removed."""
    tx.execute("DELETE FROM trees WHERE type_id = ?", (type_id,))
    tx.execute("UPDATE vector_types SET replaced = ? WHERE id = ?", (seq, type_id))


def _remove_points(tx, level: str, ids: str, seq: int) -> None:
    for (map_id,) in tx.execute("SELECT id FROM maps WHERE level = ?", (level,)).fetchall():
        if tx.execute("DELETE FROM map_points WHERE map_id = ? "
                      "AND row_id IN (SELECT value FROM json_each(?))", (map_id, ids)).rowcount:
            tx.execute("UPDATE maps SET sequence = ? WHERE id = ?", (seq, map_id))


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


def _check_id(value, what: str) -> None:
    _check_int(value, what, 1)


def _check_int(value, what: str, least: int) -> None:
    if type(value) is not int or not least <= value < 2 ** 63:
        raise WriteError(f"{what}: expected a whole number from {least}, got {value!r}")
