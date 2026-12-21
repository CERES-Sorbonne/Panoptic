import json
import shutil
import sqlite3

from panoptic.core.databases.entity_schema import EntitySchema
from panoptic.core.databases.db_description import DbDescription
from panoptic.core.databases.media.models import ImageType, Image, ImageAtlas
from panoptic.core.databases.row_counts import count_table_sql
from panoptic.core.databases.vectors.create import VECTOR_SHEMA, vectors_desc

IMAGE_TYPE_SHEMA = EntitySchema(ImageType, 'image_types')
IMAGE_SHEMA = EntitySchema(Image, 'images')
IMAGE_ATLAS_SHEMA = EntitySchema(ImageAtlas, 'image_atlas')

# Vector types, vectors and maps were here up to v3; they are in vectors.db since v4.
ALL_SCHEMAS = [
    IMAGE_TYPE_SHEMA,
    IMAGE_SHEMA,
    IMAGE_ATLAS_SHEMA,
]

# Build the tables dictionary dynamically
tables_config = {}
for s in ALL_SCHEMAS:
    tables_config[s.table] = s.create_table_sql()
# After `images`: it is filled from it
tables_config['image_counts'] = count_table_sql('image_counts', 'images')


def _sha1_content_ids(db) -> dict[str, int]:
    """hex sha1 -> content id, read from the project's data.db next to media.db (alive or dead
    rows: undo may revive them; an alive row wins over a dead one of the same hash)."""
    ids = {}
    data_path = db.db_path.parent / 'data.db'
    if data_path.exists():
        src = sqlite3.connect(f'file:{data_path}?mode=ro', uri=True)
        try:
            for content_id, blob in src.execute(
                    "SELECT id, hash FROM contents WHERE length(hash) = 21 AND unicode(hash) = 1 "
                    "ORDER BY deleted DESC, id"):
                ids[bytes(blob)[1:].hex()] = content_id
        finally:
            src.close()
    return ids


def _has_column(conn, table: str, column: str) -> bool:
    """Whether `table` exists and has `column` (each upgrade step runs only on the old shape)."""
    return any(r[1] == column for r in conn.execute(f"PRAGMA table_info({table})"))


def _has_table(conn, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",
                        (name,)).fetchone() is not None


# Rows moved per transaction by `_move_rows` (thumbnails are ~10-50 KB: a batch is tens of MB)
MOVE_BATCH = 1000


def _move_rows(conn, table: str, ddl: str, select: str, join: str = '') -> None:
    """Rebuild `table` with `ddl` from `<table>_old`, in batches of `MOVE_BATCH` rows: each
    transaction copies a batch (`select` over `o`, the old row, with `join`) and deletes it
    from the old table. The pages a batch frees are reused by the next one, so the file grows
    by about one batch and the WAL stays small, where one `INSERT ... SELECT` doubles the file
    and writes it all to the WAL (110 GB of thumbnails on a large project). Resumable: an
    interrupted move continues from the rows left in `<table>_old` at the next open (the
    version moves only once every step is done)."""
    old = f"{table}_old"
    if not _has_table(conn, old):
        conn.execute("BEGIN")
        conn.execute(f"ALTER TABLE {table} RENAME TO {old}")
        conn.execute(ddl)
        conn.execute("COMMIT")
    while True:
        conn.execute("BEGIN")
        try:
            last = conn.execute(f"SELECT rowid FROM {old} ORDER BY rowid LIMIT 1 OFFSET ?",
                                (MOVE_BATCH - 1,)).fetchone()
            bound = last[0] if last else None
            where = "" if bound is None else f" WHERE o.rowid <= {int(bound)}"
            conn.execute(f"INSERT OR REPLACE INTO {table} SELECT {select} FROM {old} o {join}{where}")
            conn.execute(f"DELETE FROM {old}" + ("" if bound is None else f" WHERE rowid <= {int(bound)}"))
            if bound is None:
                conn.execute(f"DROP TABLE {old}")
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        if bound is None:
            return


def _vectors_by_content_id(db) -> None:
    """v1 -> v2: vectors keyed (type_id, content_id), sha1 kept as a column (batched move)."""
    conn = db.conn
    if not (_has_table(conn, 'vectors_old')
            or (_has_column(conn, 'vectors', 'sha1') and not _has_column(conn, 'vectors', 'content_id'))):
        return   # a new file (start() creates the tables), or already keyed by content id
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS sha1_ids "
                 "(sha1 TEXT PRIMARY KEY, content_id INTEGER NOT NULL)")
    conn.execute("DELETE FROM temp.sha1_ids")
    conn.executemany("INSERT INTO temp.sha1_ids VALUES (?, ?)", _sha1_content_ids(db).items())
    conn.execute("DROP INDEX IF EXISTS idx_vectors_sha1")
    _move_rows(conn, 'vectors',
               "CREATE TABLE vectors (type_id INTEGER NOT NULL, content_id INTEGER NOT NULL, "
               "sha1 TEXT, data ARRAY NOT NULL, PRIMARY KEY (type_id, content_id))",
               "o.type_id, m.content_id, o.sha1, o.data", "JOIN temp.sha1_ids m ON m.sha1 = o.sha1")
    conn.execute("DROP TABLE temp.sha1_ids")


def _media_by_content_id(db) -> None:
    """v2 -> v3: everything keyed by content id. `images` re-keyed (type_id, content_id),
    `vectors` loses its sha1 column, the atlas maps content ids to cells. Rows whose sha1 has
    no content are dropped. The two big tables move in batches (`_move_rows`)."""
    conn = db.conn
    images = _has_column(conn, 'images', 'sha1') or _has_table(conn, 'images_old')
    vectors = _has_column(conn, 'vectors', 'sha1') or _has_table(conn, 'vectors_old')
    atlas = _has_column(conn, 'image_atlas', 'sha1_mapping')
    if not (images or vectors or atlas):
        return
    ids = _sha1_content_ids(db) if images or atlas else {}
    if images:
        conn.execute("CREATE TEMP TABLE IF NOT EXISTS sha1_ids "
                     "(sha1 TEXT PRIMARY KEY, content_id INTEGER NOT NULL)")
        conn.execute("DELETE FROM temp.sha1_ids")
        conn.executemany("INSERT INTO temp.sha1_ids VALUES (?, ?)", ids.items())
        _move_rows(conn, 'images', IMAGE_SHEMA.create_table_sql().strip().rstrip(';'),
                   "o.type_id, m.content_id, o.data", "JOIN temp.sha1_ids m ON m.sha1 = o.sha1")
        conn.execute("DROP TABLE temp.sha1_ids")
    if vectors:
        conn.execute("DROP INDEX IF EXISTS idx_vectors_sha1")
        _move_rows(conn, 'vectors', VECTOR_SHEMA.create_table_sql().strip().rstrip(';'),
                   "o.type_id, o.content_id, o.data")
    if atlas:
        conn.execute("BEGIN")
        try:
            rows = conn.execute("SELECT id, sha1_mapping FROM image_atlas").fetchall()
            conn.execute("ALTER TABLE image_atlas RENAME COLUMN sha1_mapping TO mapping")
            for atlas_id, raw in rows:
                old = json.loads(raw) if raw else {}
                new = {ids[k]: v for k, v in old.items() if k in ids}
                conn.execute("UPDATE image_atlas SET mapping = ? WHERE id = ?",
                             (json.dumps(new), atlas_id))
            conn.execute("COMMIT")
        except BaseException:
            conn.execute("ROLLBACK")
            raise


# Vector rows (2-5 KB) moved per transaction by `_vectors_to_own_file`
VECTOR_MOVE_BATCH = 5000


def _vectors_to_own_file(db) -> None:
    """v3 -> v4: vector types, vectors and maps move to vectors.db (`vectors.create`).

    The file is attached; each batch is copied in one transaction (INSERT OR REPLACE) and
    deleted from media.db in a second one: a commit over two WAL files is not atomic, so a
    crash between them leaves a copy behind, never a loss, and the next open resumes. The
    pages freed in media.db are reused by new thumbnails (no VACUUM: it would need a full copy
    of a file that can be 100+ GB). The old dendro .npz cache is dropped: trees are kept in
    vectors.db now."""
    from panoptic.core.databases.vectors.vector_db import VectorDB
    conn = db.conn
    shutil.rmtree(db.db_path.parent / 'dendro', ignore_errors=True)
    tables = [t for t in ('vector_types', 'maps', 'vectors') if _has_table(conn, t)]
    if not tables:
        return
    path = db.db_path.parent / 'vectors.db'
    with VectorDB(path, vectors_desc):
        pass   # created with its page size and tables
    conn.execute("ATTACH DATABASE ? AS vdb", (str(path),))
    try:
        for table in tables:
            cols = ', '.join(r[1] for r in conn.execute(f"PRAGMA vdb.table_info({table})"))
            while True:
                last = conn.execute(f"SELECT rowid FROM main.{table} ORDER BY rowid "
                                    f"LIMIT 1 OFFSET ?", (VECTOR_MOVE_BATCH - 1,)).fetchone()
                where = "" if last is None else f" WHERE rowid <= {int(last[0])}"
                for sql in (f"INSERT OR REPLACE INTO vdb.{table} ({cols}) "
                            f"SELECT {cols} FROM main.{table}{where}",
                            f"DELETE FROM main.{table}{where}"):
                    conn.execute("BEGIN")
                    try:
                        conn.execute(sql)
                        conn.execute("COMMIT")
                    except BaseException:
                        conn.execute("ROLLBACK")
                        raise
                if last is None:
                    break
            conn.execute(f"DROP TABLE main.{table}")
    finally:
        conn.execute("DETACH DATABASE vdb")


datastore_desc = DbDescription(
    version=4,
    tables=tables_config,
    migrations={1: _vectors_by_content_id, 2: _media_by_content_id, 3: _vectors_to_own_file}
)