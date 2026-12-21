import sqlite3

from panoptic.core.databases.entity_schema import EntitySchema
from panoptic.core.databases.db_description import DbDescription
from panoptic.core.databases.media.models import VectorType, Vector, ImageType, Image, ImageAtlas, Map

VECTOR_TYPE_SHEMA = EntitySchema(VectorType, 'vector_types')
VECTOR_SHEMA = EntitySchema(Vector, 'vectors')
IMAGE_TYPE_SHEMA = EntitySchema(ImageType, 'image_types')
IMAGE_SHEMA = EntitySchema(Image, 'images')
IMAGE_ATLAS_SHEMA = EntitySchema(ImageAtlas, 'image_atlas')
MAP_SHEMA = EntitySchema(Map, 'maps')

ALL_SCHEMAS = [
    VECTOR_TYPE_SHEMA,
    VECTOR_SHEMA,
    IMAGE_TYPE_SHEMA,
    IMAGE_SHEMA,
    IMAGE_ATLAS_SHEMA,
    MAP_SHEMA
]

# Build the tables dictionary dynamically
tables_config = {}
for s in ALL_SCHEMAS:
    tables_config[s.table] = s.create_table_sql()


def _vectors_by_content_id(db) -> None:
    """v1 → v2: vectors are keyed by content id instead of sha1. Each sha1 is matched to the
    content row holding its hash in the project's data.db (alive or dead: undo may revive it);
    a vector whose sha1 has no content row is dropped."""
    conn = db.conn
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='vectors'").fetchone():
        return   # a new file: start() creates the table
    ids = {}
    data_path = db.db_path.parent / 'data.db'
    if data_path.exists():
        src = sqlite3.connect(f'file:{data_path}?mode=ro', uri=True)
        try:
            for content_id, blob in src.execute(
                    "SELECT id, hash FROM contents WHERE length(hash) = 21 AND unicode(hash) = 1"):
                ids[bytes(blob)[1:].hex()] = content_id
        finally:
            src.close()
    conn.execute("BEGIN")
    try:
        conn.execute("ALTER TABLE vectors RENAME TO vectors_v1")
        conn.execute("DROP INDEX IF EXISTS idx_vectors_sha1")
        for stmt in VECTOR_SHEMA.create_table_sql().split(';'):   # not executescript: it commits
            if stmt.strip():
                conn.execute(stmt)
        conn.execute("CREATE TEMP TABLE sha1_ids (sha1 TEXT PRIMARY KEY, content_id INTEGER NOT NULL)")
        conn.executemany("INSERT INTO sha1_ids VALUES (?, ?)", ids.items())
        conn.execute("INSERT INTO vectors (type_id, content_id, sha1, data) "
                     "SELECT v.type_id, m.content_id, v.sha1, v.data FROM vectors_v1 v "
                     "JOIN sha1_ids m ON m.sha1 = v.sha1")
        conn.execute("DROP TABLE vectors_v1")
        conn.execute("DROP TABLE sha1_ids")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise


datastore_desc = DbDescription(
    version=2,
    tables=tables_config,
    migrations={1: _vectors_by_content_id}
)