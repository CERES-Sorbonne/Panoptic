from panoptic.core.databases.media.create import (
    VECTOR_TYPE_SHEMA, VECTOR_SHEMA, IMAGE_TYPE_SHEMA,
    IMAGE_SHEMA, IMAGE_ATLAS_SHEMA, MAP_SHEMA
)
from panoptic.core.databases.media.models import VectorType, Vector, ImageType, Image, ImageAtlas, Map
from panoptic.core.databases.sqlite_db import SQLiteWriter

import re

import msgspec.structs
import numpy as np

_SHA1 = re.compile(r'[0-9a-f]{40}')


def resolve_vector_keys(vectors, reader) -> list[Vector]:
    """`vectors` with both keys: a missing content id comes from the sha1, a missing sha1
    from the content id (`reader`: a data.db read adapter). Vectors whose sha1 has no content
    row are dropped."""
    vectors = list(vectors)
    need_ids = [v.sha1 for v in vectors if v.content_id < 0 and v.sha1 and _SHA1.fullmatch(v.sha1)]
    need_sha1 = [v.content_id for v in vectors if v.content_id >= 0 and not v.sha1]
    ids = reader.content_ids(need_ids) if need_ids else {}
    hexes = reader.content_hashes(need_sha1) if need_sha1 else {}
    out = []
    for v in vectors:
        if v.content_id < 0:
            cid = ids.get(v.sha1) if v.sha1 else None
            if cid is None:
                continue
            v = msgspec.structs.replace(v, content_id=cid)
        elif not v.sha1 and v.content_id in hexes:
            v = msgspec.structs.replace(v, sha1=hexes[v.content_id])
        out.append(v)
    return out

class MediaDB(SQLiteWriter):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._own_writes = 0   # vector writes on this connection (`vector_signature`)

    def vector_signature(self) -> tuple[int, int]:
        """Changes whenever the vectors may have changed: `data_version` moves on commits of
        other connections (plugins write media.db directly), the counter on this one's."""
        return self.conn.execute("PRAGMA data_version").fetchone()[0], self._own_writes

    # ------------------------------------------------------------------
    # ImageType
    # ------------------------------------------------------------------

    def get_image_types(self, **filters) -> list[ImageType]:
        return IMAGE_TYPE_SHEMA.get(self.conn, **filters)

    def upsert_image_type(self, image_type: ImageType) -> None:
        with self.transaction() as tx:
            IMAGE_TYPE_SHEMA.upsert(tx, image_type)

    def delete_image_type(self, image_type_id: int) -> None:
        with self.transaction() as tx:
            IMAGE_TYPE_SHEMA.delete(tx, id=image_type_id)

    # ------------------------------------------------------------------
    # Image
    # ------------------------------------------------------------------

    def get_image_stats(self) -> dict[int, int]:
        rows = self.conn.execute(
            "SELECT type_id, COUNT(DISTINCT sha1) FROM images GROUP BY type_id"
        ).fetchall()
        return {r[0]: r[1] for r in rows}

    def get_images(self, **filters) -> list[Image]:
        return IMAGE_SHEMA.get(self.conn, **filters)

    def get_image_keys(self, sha1s: list[str]) -> set[tuple[int, str]]:
        """(type_id, sha1) pairs that already have a stored blob, without reading it."""
        if not sha1s:
            return set()
        marks = ','.join('?' * len(sha1s))
        rows = self.conn.execute(
            f"SELECT type_id, sha1 FROM images WHERE sha1 IN ({marks})", list(sha1s)
        ).fetchall()
        return {(r[0], r[1]) for r in rows}

    def upsert_images(self, images: list[Image]) -> None:
        with self.transaction() as tx:
            IMAGE_SHEMA.upsert(tx, images)

    def delete_image(self, type_id: int, sha1: str) -> None:
        with self.transaction() as tx:
            IMAGE_SHEMA.delete(tx, type_id=type_id, sha1=sha1)

    def delete_media_for_sha1s(self, sha1s: list[str]) -> None:
        """Drop every stored image and vector for the given (now orphaned) sha1s.

        Best-effort cleanup invoked after structural deletes in the data DB; a leftover
        blob is only wasted disk, not a correctness issue.
        """
        if not sha1s:
            return
        with self.transaction() as tx:
            IMAGE_SHEMA.delete(tx, sha1=list(sha1s))
            VECTOR_SHEMA.delete(tx, sha1=list(sha1s))
        self._own_writes += 1

    # ------------------------------------------------------------------
    # VectorType
    # ------------------------------------------------------------------

    def get_vector_types(self, **filters) -> list[VectorType]:
        return VECTOR_TYPE_SHEMA.get(self.conn, **filters)

    def upsert_vector_type(self, vector_type: VectorType) -> None:
        with self.transaction() as tx:
            VECTOR_TYPE_SHEMA.upsert(tx, vector_type)

    def delete_vector_type(self, vector_type_id: int) -> None:
        with self.transaction() as tx:
            VECTOR_TYPE_SHEMA.delete(tx, id=vector_type_id)
        self._own_writes += 1

    # ------------------------------------------------------------------
    # Vector
    # ------------------------------------------------------------------

    def get_vector_stats(self) -> dict:
        rows = self.conn.execute(
            "SELECT type_id, COUNT(*) FROM vectors GROUP BY type_id"
        ).fetchall()
        count = {r[0]: r[1] for r in rows} if rows else {}
        return {'count': count, 'sha1_count': 0}  # sha1_count overridden by Project

    def get_vectors(self, progress=None, **filters) -> list[Vector]:
        """`progress(done, total)`, when given, is called while the vectors are read."""
        keys = set(filters) - {'type_id'}
        if 'type_id' in filters and len(keys) <= 1:
            key = next(iter(keys), None)
            wanted = filters[key] if key else None
            if key is None or (key in ('sha1', 'content_id') and isinstance(wanted, (list, tuple, set))):
                return self._vectors_of_type(filters['type_id'], key, wanted, progress)
        vectors = VECTOR_SHEMA.get(self.conn, **filters)
        if progress:
            progress(len(vectors), len(vectors))
        return vectors

    # Above this many keys, one scan of the type beats index lookups
    _SCAN_MIN = 20_000
    _READ_BATCH = 20_000

    def _vectors_of_type(self, type_id: int, key: str | None, wanted, progress) -> list[Vector]:
        """The vectors of a type, all (`key` None) or those whose `key` column is in `wanted`.
        A large list scans the type once; a small one looks each key up. For `sha1` the index
        is forced: media.db has no ANALYZE stats, and SQLite would pick the primary key and
        scan the whole type for each chunk of the IN list (1 h for 1.4M vectors)."""
        decode = VECTOR_SHEMA._decode_row
        table = VECTOR_SHEMA.table
        out: list[Vector] = []
        if key is None or len(wanted) >= self._SCAN_MIN:
            keep = None if key is None else set(wanted)
            total = self.conn.execute(f"SELECT COUNT(*) FROM {table} WHERE type_id = ?",
                                      (type_id,)).fetchone()[0]
            cur = self.conn.execute(f"SELECT * FROM {table} WHERE type_id = ?", (type_id,))
            col = None if key is None else [d[0] for d in cur.description].index(key)
            done = 0
            while rows := cur.fetchmany(self._READ_BATCH):
                out.extend(decode(r) for r in rows if keep is None or r[col] in keep)
                done += len(rows)
                if progress:
                    progress(done, total)
            return out
        hint = " INDEXED BY idx_vectors_sha1" if key == 'sha1' else ""
        wanted = list(wanted)
        for i in range(0, len(wanted), self._READ_BATCH):
            chunk = wanted[i:i + self._READ_BATCH]
            rows = self.conn.execute(
                f"SELECT * FROM {table}{hint} "
                f"WHERE {key} IN ({','.join('?' * len(chunk))}) AND type_id = ?",
                (*chunk, type_id)).fetchall()
            out.extend(decode(r) for r in rows)
            if progress:
                progress(min(i + len(chunk), len(wanted)), len(wanted))
        return out
        sha1s = list(sha1s)
        for i in range(0, len(sha1s), self._READ_BATCH):
            chunk = sha1s[i:i + self._READ_BATCH]
            rows = self.conn.execute(
                f"SELECT * FROM {VECTOR_SHEMA.table} INDEXED BY idx_vectors_sha1 "
                f"WHERE sha1 IN ({','.join('?' * len(chunk))}) AND type_id = ?",
                (*chunk, type_id)).fetchall()
            out.extend(decode(r) for r in rows)
            if progress:
                progress(min(i + len(chunk), len(sha1s)), len(sha1s))
        return out

    def get_vector_sha1s(self, type_id: int) -> set[str]:
        """sha1s that have a vector of this type, without reading the vectors."""
        rows = self.conn.execute(
            f"SELECT sha1 FROM {VECTOR_SHEMA.table} WHERE type_id = ? AND sha1 IS NOT NULL", (type_id,)
        ).fetchall()
        return {r[0] for r in rows}

    def get_vector_content_ids(self, type_id: int) -> np.ndarray:
        """Content ids that have a vector of this type, sorted (int64), without reading the
        vectors."""
        rows = self.conn.execute(
            f"SELECT content_id FROM {VECTOR_SHEMA.table} WHERE type_id = ? ORDER BY content_id",
            (type_id,)).fetchall()
        return np.fromiter((r[0] for r in rows), np.int64, len(rows))

    def upsert_vectors(self, vectors: list[Vector]) -> None:
        """Vectors with their content id set (`resolve_vector_keys`)."""
        with self.transaction() as tx:
            VECTOR_SHEMA.upsert(tx, vectors)
        self._own_writes += 1

    # ------------------------------------------------------------------
    # ImageAtlas
    # ------------------------------------------------------------------

    def get_image_atlases(self, **filters) -> list[ImageAtlas]:
        return IMAGE_ATLAS_SHEMA.get(self.conn, **filters)

    def upsert_image_atlas(self, atlas: ImageAtlas) -> None:
        with self.transaction() as tx:
            IMAGE_ATLAS_SHEMA.upsert(tx, atlas)

    # ------------------------------------------------------------------
    # Map
    # ------------------------------------------------------------------

    def get_maps(self, **filters) -> list[Map]:
        return MAP_SHEMA.get(self.conn, **filters)

    def upsert_map(self, map_: Map) -> None:
        with self.transaction() as tx:
            MAP_SHEMA.upsert(tx, map_)

    def delete_map(self, map_id: int) -> None:
        with self.transaction() as tx:
            MAP_SHEMA.delete(tx, id=map_id)
