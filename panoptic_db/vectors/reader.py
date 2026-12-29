"""Reads of vectors.db: vector types, vectors, maps and trees.

Vectors come out as stored: bytes of little-endian float32, for `numpy.frombuffer(data, '<f4')`."""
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


@dataclass(frozen=True)
class Matrix:
    """Every vector of a type: the k-th one is that of the content `ids[k]`, ids ascending."""
    ids: array               # int64
    data: bytearray          # len(ids) x dim float32


@dataclass(frozen=True)
class Map:
    id: int
    source: str
    name: str
    level: str
    point_count: int


def ids_json(ids) -> str:
    """A list of ids as one SQL parameter, read with `json_each`."""
    return json.dumps([int(i) for i in ids])


class Reader:
    """Reads on one connection from `schema.open_vectors_db`."""

    def __init__(self, conn):
        self.conn = conn

    def sequence(self) -> int:
        """The number of the last write, by any process. Trees do not count."""
        return self.conn.execute("SELECT id FROM sequence").fetchone()[0]

    def types(self) -> dict[int, VectorType]:
        """The vector types by id."""
        return {r[0]: VectorType(r[0], r[1], json.loads(r[2]), *r[3:]) for r in self.conn.execute(
            "SELECT id, source, params, dim, vector_count, sequence FROM vector_types ORDER BY id")}

    # Vectors

    def vectors(self, type_id: int, content_ids) -> dict[int, bytes]:
        """content id → vector, without the contents that have none."""
        return dict(self.conn.execute(
            "SELECT content_id, data FROM vectors WHERE type_id = ? "
            "AND content_id IN (SELECT value FROM json_each(?))", (type_id, ids_json(content_ids))))

    def matrix(self, type_id: int) -> Matrix:
        """Every vector of a type, in one read."""
        ids, data = array('q'), bytearray()
        for content_id, vector in self.conn.execute(
                "SELECT content_id, data FROM vectors WHERE type_id = ? ORDER BY content_id", (type_id,)):
            ids.append(content_id)
            data += vector
        return Matrix(ids, data)

    def vector_ids(self, type_id: int) -> array:
        """The contents that have a vector of this type, sorted. No vector is read."""
        return array('q', (r[0] for r in self.conn.execute(
            "SELECT content_id FROM vectors WHERE type_id = ? ORDER BY content_id", (type_id,))))

    def content_ids(self) -> list[int]:
        """Every content that has a vector or a point on a map, sorted."""
        return [r[0] for r in self.conn.execute(
            "SELECT content_id FROM vectors UNION SELECT p.row_id FROM maps m "
            "JOIN map_points p ON p.map_id = m.id WHERE m.level = 'content' ORDER BY 1")]

    # Maps

    def maps(self) -> dict[int, Map]:
        """The maps by id, without their points."""
        return {r[0]: Map(*r) for r in self.conn.execute(
            "SELECT id, source, name, level, "
            "(SELECT count(*) FROM map_points WHERE map_id = maps.id) FROM maps ORDER BY id")}

    def points(self, map_id: int) -> dict[int, tuple[float, float]]:
        """content or instance id → (x, y). Empty when the map does not exist."""
        return {r[0]: (r[1], r[2]) for r in self.conn.execute(
            "SELECT row_id, x, y FROM map_points WHERE map_id = ? ORDER BY row_id", (map_id,))}

    # Trees

    def tree(self, key: str) -> bytes | None:
        row = self.conn.execute("SELECT data FROM trees WHERE key = ?", (key,)).fetchone()
        return None if row is None else row[0]
