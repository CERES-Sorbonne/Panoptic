"""Export keys of media.db and vectors.db: what lets another project reuse the file.

Rows of both files are keyed by content id, which only means something in the project that made
them. A file made exportable (a project's Settings › Data action) also holds:

- `export_contents (content_id, sha1)`: the sha1 of each content the file has rows for, when the
  action ran. No index on sha1: it is only read whole, by `remap`.
- `export_meta`: the id of the project that wrote it (`owner`).

A project that opens a file owned by another one remaps it (`remap`): content ids are matched by
sha1 to its own, and rows whose content it does not have are dropped. Rows added after the action
ran have no sha1 here and are dropped as well: run the action again before copying the file.

The module reads and writes one connection only: the caller gives the sha1s (from data.db).
"""
import json

from panoptic.core.databases.vectors.create import BUMP_CHANGES_SQL

CONTENTS = 'export_contents'
META = 'export_meta'


def _has_table(conn, name: str) -> bool:
    return conn.execute("SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
                        (name,)).fetchone() is not None


def owner(conn) -> str | None:
    """Id of the project that made the file exportable, None when it never was."""
    if not _has_table(conn, META):
        return None
    row = conn.execute(f"SELECT value FROM {META} WHERE key = 'owner'").fetchone()
    return row[0] if row else None


def write_keys(conn, project_id: str, sha1_by_id: dict[int, bytes]) -> int:
    """Make the file exportable: replace its export keys with `sha1_by_id` (content id -> 20-byte
    sha1, for the contents it has rows for). One transaction. Returns the number of keys."""
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute(f"CREATE TABLE IF NOT EXISTS {CONTENTS} "
                     "(content_id INTEGER PRIMARY KEY NOT NULL, sha1 BLOB NOT NULL)")
        conn.execute(f"CREATE TABLE IF NOT EXISTS {META} "
                     "(key TEXT PRIMARY KEY NOT NULL, value TEXT NOT NULL)")
        conn.execute(f"DELETE FROM {CONTENTS}")
        conn.executemany(f"INSERT INTO {CONTENTS} VALUES (?, ?)", sha1_by_id.items())
        conn.execute(f"INSERT OR REPLACE INTO {META} VALUES ('owner', ?)", (project_id,))
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return len(sha1_by_id)


def remap(conn, project_id: str, ids_by_sha1: dict[bytes, int], tables: list[str],
          on_mapping=None) -> dict:
    """Move a file made by another project to this one, in one transaction.

    `ids_by_sha1`: this project's content ids by 20-byte sha1. Each of `tables` (keyed
    (type_id, content_id)) gets its content ids changed, and loses the rows with no match.
    `on_mapping(old -> new)`, when given, is called inside the transaction for what else the
    file keys by content id. The export keys are rewritten with the new ids and owner.

    The ids change in place, in two passes through negative ids (new ids may be old ones of
    other rows): no row is copied, and the row-count triggers (insert/delete) stay exact.
    Returns `{'kept': n, 'dropped': n}` (contents)."""
    old_keys = conn.execute(f"SELECT content_id, sha1 FROM {CONTENTS}").fetchall()
    mapping = {}
    for old, sha1 in old_keys:
        new = ids_by_sha1.get(bytes(sha1))
        if new is not None:
            mapping[old] = new
    conn.execute("BEGIN IMMEDIATE")
    try:
        conn.execute("CREATE TEMP TABLE IF NOT EXISTS export_remap "
                     "(old INTEGER PRIMARY KEY NOT NULL, new INTEGER NOT NULL)")
        conn.execute("DELETE FROM temp.export_remap")
        conn.executemany("INSERT INTO temp.export_remap VALUES (?, ?)", mapping.items())
        for t in tables:
            conn.execute(f"DELETE FROM {t} WHERE content_id NOT IN (SELECT old FROM temp.export_remap)")
            conn.execute(f"UPDATE {t} SET content_id = -1 - (SELECT new FROM temp.export_remap "
                         f"WHERE old = {t}.content_id)")
            conn.execute(f"UPDATE {t} SET content_id = -1 - content_id")
        if on_mapping is not None:
            on_mapping(mapping)
        conn.execute(f"DELETE FROM {CONTENTS}")
        conn.executemany(f"INSERT INTO {CONTENTS} VALUES (?, ?)",
                         [(mapping[o], bytes(s)) for o, s in old_keys if o in mapping])
        conn.execute(f"INSERT OR REPLACE INTO {META} VALUES ('owner', ?)", (project_id,))
        conn.execute("DROP TABLE temp.export_remap")
        conn.execute("COMMIT")
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    return {'kept': len(mapping), 'dropped': len(old_keys) - len(mapping)}


def remap_media(conn, project_id: str, ids_by_sha1: dict[bytes, int]) -> dict:
    """`remap` of a media.db: images, and the content ids of the atlas mappings."""
    def atlases(mapping):
        for atlas_id, raw in conn.execute("SELECT id, mapping FROM image_atlas").fetchall():
            old = json.loads(raw) if raw else {}
            new = {mapping[int(k)]: v for k, v in old.items() if int(k) in mapping}
            conn.execute("UPDATE image_atlas SET mapping = ? WHERE id = ?",
                         (json.dumps(new), atlas_id))
    return remap(conn, project_id, ids_by_sha1, ['images'], atlases)


def remap_vectors(conn, project_id: str, ids_by_sha1: dict[bytes, int]) -> dict:
    """`remap` of a vectors.db: vectors. Trees (a cache, with content ids inside) are dropped, and
    so are maps keyed by instance (instance ids are another project's). Maps keyed by sha1 stay."""
    def others(_mapping):
        conn.execute("DELETE FROM trees")
        conn.execute("DELETE FROM maps WHERE key = 'instance'")
        conn.execute(BUMP_CHANGES_SQL)
    return remap(conn, project_id, ids_by_sha1, ['vectors'], others)
