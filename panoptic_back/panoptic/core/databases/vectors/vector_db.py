import json
import time

import msgspec
import numpy as np

from panoptic.core.databases.row_counts import read_counts
from panoptic.core.databases.sqlite_db import DbHelper, next_id
from panoptic_datadb.sqlite_file import write_transaction
from panoptic.core.databases.vectors.create import (
    BUMP_CHANGES_SQL, DROP_STALE_TREES_SQL, MAP_SHEMA, TREE_SHEMA, VECTOR_SHEMA, VECTOR_TYPE_SHEMA,
)
from panoptic.core.databases.vectors.models import Map, Tree, Vector, VectorType


class VectorDB(DbHelper):
    """vectors.db: vector types, vectors, maps and trees (see `vectors.create`), over a
    connection opened with `vectors_desc.file`."""

    def change_count(self) -> int:
        """The `changes` counter: moves on every write of vector types or vectors, from any
        connection or process (`create.CHANGES_TABLE_SQL`)."""
        return self.conn.execute("SELECT count FROM changes").fetchone()[0]

    def content_ids(self) -> list[int]:
        """Every content id that has a vector, of any type, sorted."""
        ids = set()
        for (t,) in self.conn.execute("SELECT id FROM vector_types").fetchall():
            ids.update(self.get_vector_content_ids(t).tolist())
        return sorted(ids)

    def delete_contents(self, content_ids: list[int]) -> None:
        """Drop the vectors of the given contents. One delete per type on the
        (type_id, content_id) key: a filter on content_id alone would scan."""
        if not content_ids:
            return
        content_ids = list(content_ids)
        with write_transaction(self.conn) as tx:
            type_ids = [r[0] for r in tx.execute("SELECT id FROM vector_types")]
            tx.executemany("DELETE FROM vectors WHERE type_id = ? AND content_id = ?",
                           [(t, c) for t in type_ids for c in content_ids])
            tx.execute(BUMP_CHANGES_SQL)

    # ------------------------------------------------------------------
    # VectorType
    # ------------------------------------------------------------------

    def get_vector_types(self, **filters) -> list[VectorType]:
        return VECTOR_TYPE_SHEMA.get(self.conn, **filters)

    def upsert_vector_type(self, vector_type: VectorType) -> None:
        with write_transaction(self.conn) as tx:
            VECTOR_TYPE_SHEMA.upsert(tx, vector_type)
            tx.execute(BUMP_CHANGES_SQL)

    def add_vector_type(self, vector_type: VectorType) -> VectorType:
        """Insert a new vector type with an id this file allocates; returns it with that id."""
        with write_transaction(self.conn) as tx:
            vector_type = msgspec.structs.replace(vector_type, id=next_id(tx, 'vector_types'))
            VECTOR_TYPE_SHEMA.upsert(tx, vector_type)
            tx.execute(BUMP_CHANGES_SQL)
        return vector_type

    def delete_vector_type(self, vector_type_id: int) -> None:
        with write_transaction(self.conn) as tx:
            VECTOR_TYPE_SHEMA.delete(tx, id=vector_type_id)
            tx.execute("DELETE FROM vectors WHERE type_id = ?", (vector_type_id,))
            tx.execute("DELETE FROM trees WHERE vector_type_id = ?", (vector_type_id,))
            tx.execute(BUMP_CHANGES_SQL)

    # ------------------------------------------------------------------
    # Vector
    # ------------------------------------------------------------------

    def get_vector_stats(self) -> dict:
        count = read_counts(self.conn, 'vector_counts')
        return {'count': count, 'content_count': 0}  # content_count overridden by Project

    def get_vectors(self, progress=None, **filters) -> list[Vector]:
        """`progress(done, total)`, when given, is called while the vectors are read."""
        keys = set(filters) - {'type_id'}
        if 'type_id' in filters and len(keys) <= 1:
            key = next(iter(keys), None)
            wanted = filters[key] if key else None
            if key is None or (key == 'content_id' and isinstance(wanted, (list, tuple, set))):
                return self._vectors_of_type(filters['type_id'], key, wanted, progress)
        vectors = VECTOR_SHEMA.get(self.conn, **filters)
        if progress:
            progress(len(vectors), len(vectors))
        return vectors

    # Sorted key lookups cost ~1.7 us an id, a scan of the type ~1 us a row (1.44M vectors of
    # 512 floats: 0.84 s for 500k lookups, 1.5 s for the scan): scan past this share of the type
    _SCAN_SHARE = 0.6
    _SCAN_MIN = 20_000   # below this many ids, always look up
    _READ_BATCH = 20_000

    def _vectors_of_type(self, type_id: int, key: str | None, wanted, progress) -> list[Vector]:
        """The vectors of a type, all (`key` None) or those whose content id is in `wanted`.
        A list covering most of the type scans it once; a smaller one looks the sorted ids up
        on the primary key. Rows are built directly, without the generic decoder."""
        out: list[Vector] = []
        frombuffer, f32 = np.frombuffer, np.float32
        total = None
        if key is not None and len(wanted) >= self._SCAN_MIN:
            total = self.conn.execute("SELECT COUNT(*) FROM vectors WHERE type_id = ?",
                                      (type_id,)).fetchone()[0]
        if key is None or (total is not None and len(wanted) >= self._SCAN_SHARE * total):
            keep = None if key is None else set(wanted)
            if total is None:
                total = self.conn.execute("SELECT COUNT(*) FROM vectors WHERE type_id = ?",
                                          (type_id,)).fetchone()[0]
            cur = self.conn.execute("SELECT content_id, data FROM vectors WHERE type_id = ?",
                                    (type_id,))
            done = 0
            while rows := cur.fetchmany(self._READ_BATCH):
                out.extend(Vector(type_id, c, frombuffer(d, f32)) for c, d in rows
                           if keep is None or c in keep)
                done += len(rows)
                if progress:
                    progress(done, total)
            return out
        wanted = sorted(set(wanted))
        for i in range(0, len(wanted), self._READ_BATCH):
            chunk = wanted[i:i + self._READ_BATCH]
            rows = self.conn.execute(
                f"SELECT content_id, data FROM vectors "
                f"WHERE type_id = ? AND content_id IN ({','.join('?' * len(chunk))})",
                (type_id, *chunk)).fetchall()
            out.extend(Vector(type_id, c, frombuffer(d, f32)) for c, d in rows)
            if progress:
                progress(min(i + len(chunk), len(wanted)), len(wanted))
        return out

    def get_vector_matrix(self, type_id: int) -> tuple[np.ndarray, np.ndarray]:
        """All the vectors of a type as `(content ids int64, float32 matrix)`, one row per id in
        id order: one scan and one copy into a preallocated matrix, no per-row objects."""
        n = self.conn.execute("SELECT COUNT(*) FROM vectors WHERE type_id = ?",
                              (type_id,)).fetchone()[0]
        ids = np.empty(n, np.int64)
        matrix = None
        cur = self.conn.execute("SELECT content_id, data FROM vectors WHERE type_id = ? "
                                "ORDER BY content_id", (type_id,))
        i = 0
        while rows := cur.fetchmany(self._READ_BATCH):
            cs, ds = zip(*rows)
            if matrix is None:
                matrix = np.empty((n, len(ds[0]) // 4), np.float32)
            k = len(rows)
            ids[i:i + k] = cs
            matrix[i:i + k] = np.frombuffer(b''.join(ds), np.float32).reshape(k, -1)
            i += k
        if matrix is None:
            matrix = np.empty((0, 0), np.float32)
        return ids[:i], matrix[:i]

    def get_vector_content_ids(self, type_id: int) -> np.ndarray:
        """Content ids that have a vector of this type, sorted (int64), without reading the
        vectors."""
        rows = self.conn.execute(
            f"SELECT content_id FROM {VECTOR_SHEMA.table} WHERE type_id = ? ORDER BY content_id",
            (type_id,)).fetchall()
        return np.fromiter((r[0] for r in rows), np.int64, len(rows))

    def upsert_vectors(self, vectors: list[Vector]) -> None:
        """Insert or replace vectors (keyed by type and content id). The trees of a type whose
        vectors are replaced go: they were computed from the old ones."""
        ids: dict[int, list[int]] = {}
        for v in vectors:
            ids.setdefault(int(v.type_id), []).append(int(v.content_id))
        with write_transaction(self.conn) as tx:
            for type_id, content_ids in ids.items():
                tx.execute(DROP_STALE_TREES_SQL, (type_id, type_id, json.dumps(content_ids)))
            VECTOR_SHEMA.upsert(tx, vectors)
            tx.execute(BUMP_CHANGES_SQL)

    # ------------------------------------------------------------------
    # Map
    # ------------------------------------------------------------------

    def get_maps(self, **filters) -> list[Map]:
        return MAP_SHEMA.get(self.conn, **filters)

    def upsert_map(self, map_: Map) -> None:
        with write_transaction(self.conn) as tx:
            MAP_SHEMA.upsert(tx, map_)

    def add_map(self, map_: Map) -> Map:
        """Insert a new map with an id this file allocates; returns it with that id."""
        with write_transaction(self.conn) as tx:
            map_ = msgspec.structs.replace(map_, id=next_id(tx, 'maps'))
            MAP_SHEMA.upsert(tx, map_)
        return map_

    def delete_map(self, map_id: int) -> None:
        with write_transaction(self.conn) as tx:
            MAP_SHEMA.delete(tx, id=map_id)

    # ------------------------------------------------------------------
    # Tree
    # ------------------------------------------------------------------

    def get_tree(self, key: str) -> bytes | None:
        row = self.conn.execute("SELECT data FROM trees WHERE key = ?", (key,)).fetchone()
        return row[0] if row else None

    def has_tree(self, key: str) -> bool:
        return self.conn.execute("SELECT 1 FROM trees WHERE key = ?", (key,)).fetchone() is not None

    def put_tree(self, key: str, vector_type_id: int, data: bytes, keep: int | None = None) -> None:
        """Store a tree, then keep only the `keep` newest ones (all with None)."""
        with write_transaction(self.conn) as tx:
            TREE_SHEMA.upsert(tx, Tree(key, vector_type_id, time.time(), data))
            if keep is not None:
                tx.execute("DELETE FROM trees WHERE key NOT IN "
                           "(SELECT key FROM trees ORDER BY created DESC LIMIT ?)", (keep,))
