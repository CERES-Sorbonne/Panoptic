"""media.db: image types, stored images (thumbnails) and atlases, keyed by content id.

media.db reads and writes no other file. Its old versions (1 to 3) were keyed by sha1 and held
the vectors; upgrading one needs two things only its opener has, passed as the `owner` of
`open_conn` (`MediaUpgrade`)."""
import json
from typing import Protocol

from panoptic.core.databases.entity_schema import EntitySchema
from panoptic.core.databases.db_description import DbDescription
from panoptic.core.databases.media.models import ImageType, Image, ImageAtlas
from panoptic.core.databases.row_counts import count_table_sql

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


class MediaUpgrade(Protocol):
    """What upgrading an old media.db needs from outside it."""

    def content_ids_by_sha1(self) -> dict[str, int]:
        """Hex sha1 -> content id of every content known (v1 to v3: rows were keyed by sha1;
        a row whose sha1 is not in it is dropped)."""

    def put_old_rows(self, table: str, columns: tuple[str, ...], rows: list[tuple]) -> None:
        """Keep rows of `vector_types`, `vectors` or `maps`, which leave media.db at v3 -> v4.
        Called again with the same rows after an interrupted upgrade: replace, do not add."""


class UpgradeNeeded(RuntimeError):
    """An old media.db opened with no `upgrade`."""


def _upgrade(conn, owner) -> MediaUpgrade:
    if owner is None:
        path = conn.execute("PRAGMA database_list").fetchone()[2]
        raise UpgradeNeeded(f"{path} is an old media.db: open it through its project to upgrade it")
    return owner


# The shape of `vectors` in media.db from v2 to v3, before it left the file
_OLD_VECTORS_DDL = ("CREATE TABLE vectors (type_id INTEGER NOT NULL, content_id INTEGER NOT NULL, "
                    "data ARRAY NOT NULL, PRIMARY KEY (type_id, content_id))")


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


def _vectors_by_content_id(conn, owner) -> None:
    """v1 -> v2: vectors keyed (type_id, content_id), sha1 kept as a column (batched move)."""
    if not (_has_table(conn, 'vectors_old')
            or (_has_column(conn, 'vectors', 'sha1') and not _has_column(conn, 'vectors', 'content_id'))):
        return   # a new file (the open creates the tables), or already keyed by content id
    conn.execute("CREATE TEMP TABLE IF NOT EXISTS sha1_ids "
                 "(sha1 TEXT PRIMARY KEY, content_id INTEGER NOT NULL)")
    conn.execute("DELETE FROM temp.sha1_ids")
    conn.executemany("INSERT INTO temp.sha1_ids VALUES (?, ?)", _upgrade(conn, owner).content_ids_by_sha1().items())
    conn.execute("DROP INDEX IF EXISTS idx_vectors_sha1")
    _move_rows(conn, 'vectors',
               "CREATE TABLE vectors (type_id INTEGER NOT NULL, content_id INTEGER NOT NULL, "
               "sha1 TEXT, data ARRAY NOT NULL, PRIMARY KEY (type_id, content_id))",
               "o.type_id, m.content_id, o.sha1, o.data", "JOIN temp.sha1_ids m ON m.sha1 = o.sha1")
    conn.execute("DROP TABLE temp.sha1_ids")


def _media_by_content_id(conn, owner) -> None:
    """v2 -> v3: everything keyed by content id. `images` re-keyed (type_id, content_id),
    `vectors` loses its sha1 column, the atlas maps content ids to cells. Rows whose sha1 has
    no content are dropped. The two big tables move in batches (`_move_rows`)."""
    images = _has_column(conn, 'images', 'sha1') or _has_table(conn, 'images_old')
    vectors = _has_column(conn, 'vectors', 'sha1') or _has_table(conn, 'vectors_old')
    atlas = _has_column(conn, 'image_atlas', 'sha1_mapping')
    if not (images or vectors or atlas):
        return
    ids = _upgrade(conn, owner).content_ids_by_sha1() if images or atlas else {}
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
        _move_rows(conn, 'vectors', _OLD_VECTORS_DDL, "o.type_id, o.content_id, o.data")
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


# Vector rows (2-5 KB) handed over per batch by `_vectors_to_own_file`
VECTOR_MOVE_BATCH = 5000


def _vectors_to_own_file(conn, owner) -> None:
    """v3 -> v4: vector types, vectors and maps leave media.db (they are in vectors.db now).

    Each batch is handed to `upgrade.put_old_rows`, then deleted here in a transaction of its
    own: a stop between the two leaves the batch in both places, never lost, and the next open
    hands it over again. The freed pages are reused by new thumbnails (no VACUUM: it would need
    a full copy of a file that can be 100+ GB)."""
    tables = [t for t in ('vector_types', 'maps', 'vectors') if _has_table(conn, t)]
    if not tables:
        return
    upgrade = _upgrade(conn, owner)
    for table in tables:
        columns = tuple(r[1] for r in conn.execute(f"PRAGMA table_info({table})"))
        select = ', '.join(columns)
        while rows := conn.execute(f"SELECT rowid, {select} FROM {table} ORDER BY rowid LIMIT ?",
                                   (VECTOR_MOVE_BATCH,)).fetchall():
            upgrade.put_old_rows(table, columns, [r[1:] for r in rows])
            conn.execute("BEGIN")
            try:
                conn.execute(f"DELETE FROM {table} WHERE rowid <= ?", (rows[-1][0],))
                conn.execute("COMMIT")
            except BaseException:
                conn.execute("ROLLBACK")
                raise
        conn.execute(f"DROP TABLE {table}")


datastore_desc = DbDescription(
    version=4,
    tables=tables_config,
    migrations={1: _vectors_by_content_id, 2: _media_by_content_id, 3: _vectors_to_own_file},
    name='media.db',
    # derived from `images` (rebuilt from it when missing)
    added_in_place=frozenset({'image_counts'}),
)