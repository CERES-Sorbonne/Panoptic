"""vectors.db: vector types, vectors, maps and trees (computed data, keyed by content id).

Apart from media.db (thumbnails) for its page size: a vector row is a few KB (512 floats are
2 KB, 1152 are 4.6 KB), so with 4 KB pages most rows take a page of their own and the larger
ones spill into an overflow page. 64 KB pages pack them, which halves the file and speeds up
the full scans that computes do."""
from panoptic.core.databases.db_description import DbDescription
from panoptic.core.databases.entity_schema import EntitySchema
from panoptic.core.databases.row_counts import count_table_sql
from panoptic.core.databases.vectors.models import Map, Tree, Vector, VectorType

PAGE_SIZE = 65536

VECTOR_TYPE_SHEMA = EntitySchema(VectorType, 'vector_types')
VECTOR_SHEMA = EntitySchema(Vector, 'vectors')
MAP_SHEMA = EntitySchema(Map, 'maps')
TREE_SHEMA = EntitySchema(Tree, 'trees')

ALL_SCHEMAS = [VECTOR_TYPE_SHEMA, VECTOR_SHEMA, MAP_SHEMA, TREE_SHEMA]

# One row: a counter that every write of vector types or vectors adds 1 to, in its own
# transaction (`VectorDB`, the plugin SDK's `VectorWriter`, `export_keys.remap_vectors`, the media
# upgrade). It tells any connection, of any process, that the vectors changed
# (`VectorsFollower`, the dendro cache).
CHANGES_TABLE_SQL = """
CREATE TABLE IF NOT EXISTS changes (
    count INTEGER NOT NULL
);
INSERT INTO changes SELECT 0 WHERE NOT EXISTS (SELECT 1 FROM changes);
"""
BUMP_CHANGES_SQL = "UPDATE changes SET count = count + 1"

vectors_desc = DbDescription(
    version=1,
    tables={**{s.table: s.create_table_sql() for s in ALL_SCHEMAS},
            'vector_counts': count_table_sql('vector_counts', 'vectors'),
            'changes': CHANGES_TABLE_SQL},
    page_size=PAGE_SIZE,
    name='vectors.db',
    # derived from `vectors` (rebuilt from it when missing); `changes` starts at 0
    added_in_place=frozenset({'vector_counts', 'changes'}),
)
