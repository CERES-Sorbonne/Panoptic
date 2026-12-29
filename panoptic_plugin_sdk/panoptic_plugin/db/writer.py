"""Direct writers besides data.db (data.db is written by `project.WriteUnit` through the
data.db writer, `panoptic_datadb.writer`).

* :class:`VectorWriter` — vectors, vector types and maps in vectors.db.
  New vector types and maps get their id from vectors.db, in the insert's transaction.
  data.db ids (properties, tags, groups) are reserved in data.db (layout §7 rule 4).
* :func:`assign_placeholder_ids` — negative placeholders of a DataCommit to reserved ids.
"""
from __future__ import annotations

import copy
import json
from typing import Callable

from .. import models as m
from . import schema as s
from .reader import select_rows

Allocator = Callable[[str, int], int]   # (kind, count) -> first id of a contiguous range


# ---------------------------------------------------------------------------
# placeholder ids
# ---------------------------------------------------------------------------

def assign_placeholder_ids(commit: m.DataCommit, allocate: Allocator) -> tuple[m.DataCommit, dict]:
    """Replace negative ids of new properties / groups / tags by allocated ids and rewrite the
    references to them. Returns (new commit, {kind: {placeholder: id}}).

    A new property whose ``tag_list_id`` is None or equals its placeholder gets
    ``tag_list_id = id`` (what the reference ``add_property`` does).
    """
    commit = copy.deepcopy(commit)
    ids: dict[str, dict[int, int]] = {'properties': {}, 'property_groups': {}, 'tags': {}}

    def alloc(kind: str, rows: list):
        neg = sorted({r.id for r in rows if r.id is not None and r.id < 0}, reverse=True)
        if neg:
            first = allocate(kind, len(neg))
            for i, ph in enumerate(neg):
                ids[kind][ph] = first + i

    alloc('property_groups', commit.property_groups)
    alloc('properties', commit.properties)
    alloc('tags', commit.tags)
    pmap, gmap, tmap = ids['properties'], ids['property_groups'], ids['tags']

    for g in commit.property_groups:
        g.id = gmap.get(g.id, g.id)
    for p in commit.properties:
        placeholder = p.id
        p.id = pmap.get(p.id, p.id)
        if placeholder in pmap and (p.tag_list_id is None or p.tag_list_id == placeholder):
            p.tag_list_id = p.id
        elif p.tag_list_id is not None and p.tag_list_id < 0:
            p.tag_list_id = pmap.get(p.tag_list_id, p.tag_list_id)
        if p.property_group_id is not None and p.property_group_id < 0:
            p.property_group_id = gmap.get(p.property_group_id, p.property_group_id)
    for t in commit.tags:
        t.id = tmap.get(t.id, t.id)
        if t.list_id is not None and t.list_id < 0:
            t.list_id = pmap.get(t.list_id, t.list_id)
        if t.parents:
            t.parents = [tmap.get(x, x) for x in t.parents]
    for rows in (commit.instance_values, commit.sha1_values, commit.file_values):
        for v in rows:
            v.property_id = pmap.get(v.property_id, v.property_id)
            if isinstance(v.value, list) and tmap:
                v.value = [tmap.get(x, x) if isinstance(x, int) else x for x in v.value]

    for kind, rows in (('properties', commit.properties), ('property_groups', commit.property_groups),
                       ('tags', commit.tags)):
        if any(r.id is not None and r.id < 0 for r in rows):
            raise ValueError(f"unresolved placeholder id in {kind}")
    return commit, {k: v for k, v in ids.items() if v}


# ---------------------------------------------------------------------------
# VectorWriter
# ---------------------------------------------------------------------------

# Every write of vector types or vectors adds 1 to vectors.db's `changes` counter in its own
# transaction: the backend follows it to see writes of any process.
BUMP_CHANGES_SQL = "UPDATE changes SET count = count + 1"

# Before vectors of a type are written (type, type, JSON list of content ids): the cached trees
# of the type go when one of these contents already has a vector.
DROP_STALE_TREES_SQL = (
    "DELETE FROM trees WHERE vector_type_id = ? AND EXISTS (SELECT 1 FROM vectors "
    "WHERE type_id = ? AND content_id IN (SELECT value FROM json_each(?)))")


class VectorWriter:
    """Direct writes to vectors.db (vectors, vector types, maps)."""

    # rows per transaction: keep each write lock short so the backend writer is not starved
    VECTOR_BATCH = 2000

    def __init__(self, write_tx):
        self._write_tx = write_tx

    def upsert_vectors(self, vectors: list[m.Vector]) -> None:
        table = s.VECTORS
        per_stmt = max(1, s.MAX_VARS // len(table.row_columns))
        for batch in s.chunks(list(vectors), self.VECTOR_BATCH):
            ids: dict[int, list[int]] = {}
            for v in batch:
                ids.setdefault(int(v.type_id), []).append(int(v.content_id))
            with self._write_tx() as tx:
                for type_id, content_ids in ids.items():
                    tx.execute(DROP_STALE_TREES_SQL, (type_id, type_id, json.dumps(content_ids)))
                for sub in s.chunks(batch, per_stmt):
                    tx.execute(table.upsert_sql(len(sub)), [v for r in sub for v in table.encode(r)])
                tx.execute(BUMP_CHANGES_SQL)

    def delete_vectors(self, type_id: int, content_ids: list[int] | None = None) -> None:
        with self._write_tx() as tx:
            tx.execute("DELETE FROM trees WHERE vector_type_id = ?", (type_id,))
            if content_ids is None:
                tx.execute("DELETE FROM vectors WHERE type_id = ?", (type_id,))
            else:
                for chunk in s.chunks(list(content_ids), s.MAX_VARS - 1):
                    tx.execute(f"DELETE FROM vectors WHERE type_id = ? AND {s.where_in('content_id', len(chunk))}",
                               [type_id, *chunk])
            tx.execute(BUMP_CHANGES_SQL)

    def upsert_vector_type(self, vt: m.VectorType) -> None:
        with self._write_tx() as tx:
            tx.execute(s.VECTOR_TYPES.upsert_sql(1), s.VECTOR_TYPES.encode(vt))
            tx.execute(BUMP_CHANGES_SQL)

    def delete_vector_type(self, type_id: int) -> None:
        with self._write_tx() as tx:
            tx.execute("DELETE FROM vector_types WHERE id = ?", (type_id,))
            tx.execute("DELETE FROM vectors WHERE type_id = ?", (type_id,))
            tx.execute("DELETE FROM trees WHERE vector_type_id = ?", (type_id,))
            tx.execute(BUMP_CHANGES_SQL)

    def add_vector_type(self, vt: m.VectorType) -> m.VectorType:
        """Insert a new vector type with an id vectors.db allocates; returns it with that id."""
        with self._write_tx() as tx:
            vt = m.VectorType(id=_next_id(tx, 'vector_types'), source=vt.source, params=vt.params)
            tx.execute(s.VECTOR_TYPES.upsert_sql(1), s.VECTOR_TYPES.encode(vt))
            tx.execute(BUMP_CHANGES_SQL)
        return vt

    def add_map(self, map_: m.Map) -> m.Map:
        """Insert a new map with an id vectors.db allocates; returns it with that id."""
        with self._write_tx() as tx:
            map_ = m.Map(id=_next_id(tx, 'maps'), source=map_.source, name=map_.name,
                         key=map_.key, count=map_.count, data=map_.data)
            tx.execute(s.MAPS.upsert_sql(1), s.MAPS.encode(map_))
            tx.execute(BUMP_CHANGES_SQL)
        return map_

    def upsert_map(self, map_: m.Map) -> None:
        with self._write_tx() as tx:
            tx.execute(s.MAPS.upsert_sql(1), s.MAPS.encode(map_))
            tx.execute(BUMP_CHANGES_SQL)

    def delete_map(self, map_id: int) -> None:
        with self._write_tx() as tx:
            tx.execute("DELETE FROM maps WHERE id = ?", (map_id,))
            tx.execute(BUMP_CHANGES_SQL)


def _next_id(tx, table: str) -> int:
    """One past the highest id held in `table` (the backend's `sqlite_db.next_id`)."""
    return tx.execute(f"SELECT COALESCE(MAX(id), 0) + 1 FROM {table}").fetchone()[0]


def read_vector_type(conn, type_id: int) -> m.VectorType | None:
    rows = select_rows(conn, s.VECTOR_TYPES, s.VECTOR_TYPES.model_columns, id=type_id)
    return s.VECTOR_TYPES.decode(rows[0]) if rows else None
