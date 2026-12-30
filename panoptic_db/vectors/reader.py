"""Reads of vectors.db: vector types, vectors and maps.

Vectors and arrays come out as stored: bytes of little-endian numbers, for `numpy.frombuffer(data, '<f4')`."""
import json
from array import array
from dataclasses import dataclass


@dataclass(frozen=True)
class VectorType:
    id: int
    source: str
    params: dict
    dim: int | None          # floats in a vector. None: no vector was ever written
    vector_count: int
    sequence: int            # the last write of the type or of its vectors
    replaced: int            # the last write that replaced or removed one of its vectors


@dataclass(frozen=True)
class Matrix:
    """Every vector of a type: the k-th one is that of the content `ids[k]`, ids ascending."""
    ids: array               # int64
    data: bytearray          # len(ids) x dim float32


@dataclass(frozen=True)
class Map:
    """A map or a tree. Its arrays are read apart: `Reader.map_array`."""
    id: int
    kind: str
    name: str
    info: dict
    type_id: int | None      # the vector type it was computed from
    out_of_date: bool | None  # its type is deleted, or vectors were replaced or removed since. None: no type
    arrays: dict[str, tuple[str, int]]   # name → (type, how many numbers)


def is_whole_number(value) -> bool:
    """True for an `int` from 1 that SQLite can store. Not for a bool nor a numpy number."""
    return type(value) is int and 1 <= value < 2 ** 63


def _check_id(value) -> None:
    if not is_whole_number(value):
        raise ValueError(f"id: expected a whole number from 1, got {value!r}")


def ids_json(ids) -> str:
    """A list of ids as one SQL parameter, read with `json_each`."""
    ids = list(ids)
    for i in ids:
        _check_id(i)
    return json.dumps(ids)


# The vectors of a deleted type stay in the file until `Writer.clean`: no read may show them.
_NOT_DELETED = "type_id IN (SELECT id FROM vector_types)"


class Reader:
    """Reads on one connection from `schema.open_vectors_db`. An invalid id raises `ValueError`."""

    def __init__(self, conn):
        self.conn = conn

    def sequence(self) -> int:
        """The number of the last write, by any process."""
        return self.conn.execute("SELECT id FROM sequence").fetchone()[0]

    def types(self) -> dict[int, VectorType]:
        """The vector types by id."""
        return {r[0]: VectorType(r[0], r[1], json.loads(r[2]), *r[3:]) for r in self.conn.execute(
            "SELECT id, source, params, dim, vector_count, sequence, replaced FROM vector_types ORDER BY id")}

    # Vectors

    def vectors(self, type_id: int, content_ids) -> dict[int, bytes]:
        """content id → vector, without the contents that have none."""
        _check_id(type_id)
        return dict(self.conn.execute(
            f"SELECT content_id, data FROM vectors WHERE type_id = ? AND {_NOT_DELETED} "
            "AND content_id IN (SELECT value FROM json_each(?))", (type_id, ids_json(content_ids))))

    def matrix(self, type_id: int) -> Matrix:
        """Every vector of a type, in one read."""
        _check_id(type_id)
        ids, data = array('q'), bytearray()
        for content_id, vector in self.conn.execute(
                f"SELECT content_id, data FROM vectors WHERE type_id = ? AND {_NOT_DELETED} "
                "ORDER BY content_id", (type_id,)):
            ids.append(content_id)
            data += vector
        return Matrix(ids, data)

    def vector_ids(self, type_id: int) -> array:
        """The contents that have a vector of this type, sorted. No vector is read."""
        _check_id(type_id)
        return array('q', (r[0] for r in self.conn.execute(
            f"SELECT content_id FROM vectors WHERE type_id = ? AND {_NOT_DELETED} ORDER BY content_id", (type_id,))))

    def content_ids(self) -> list[int]:
        """Every content that has a vector, sorted."""
        return [r[0] for r in self.conn.execute(
            f"SELECT DISTINCT content_id FROM vectors WHERE {_NOT_DELETED} ORDER BY 1")]

    # Maps

    def maps(self) -> dict[int, Map]:
        """The maps by id. No array is read."""
        found = {}
        for map_id, kind, name, info, type_id, out, array_name, array_type, length in self.conn.execute(
                "SELECT m.id, m.kind, m.name, m.info, m.type_id, "
                "CASE WHEN m.type_id IS NOT NULL THEN t.id IS NULL OR t.replaced > m.read_at END, "
                "a.name, a.type, a.length FROM maps m LEFT JOIN vector_types t ON t.id = m.type_id "
                "JOIN map_arrays a ON a.map_id = m.id ORDER BY m.id, a.name"):
            if map_id not in found:
                found[map_id] = Map(map_id, kind, name, json.loads(info), type_id, None if out is None else bool(out), {})
            found[map_id].arrays[array_name] = (array_type, length)
        return found

    def map_array(self, map_id: int, name: str) -> bytes | None:
        """One array of a map, None when it does not exist."""
        _check_id(map_id)
        # an array with no number has no part: the join gives it one empty row
        parts = [r[0] for r in self.conn.execute(
            "SELECT p.data FROM map_arrays a LEFT JOIN map_parts p ON p.map_id = a.map_id AND p.name = a.name "
            "WHERE a.map_id = ? AND a.name = ? ORDER BY p.part", (map_id, name))]
        return b''.join(p for p in parts if p is not None) if parts else None
