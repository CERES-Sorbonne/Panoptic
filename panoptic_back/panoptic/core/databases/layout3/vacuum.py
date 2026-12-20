"""Vacuum of data.db: remove the hidden rows of dead tags (layout §3, hidden rows).

A tag that dies keeps its `*_tag_values` rows and the `tag` cells holding it: readers hide them
(`table_ids.visible_cells`), so deleting a tag, a tag list or thousands of tags, and undoing
it, writes no cell. They take disk space until `vacuum` removes them. Each tag whose rows it
removed is put in `vacuumed_tags`: if the tag comes back (an undo, a redo), the resolver
rebuilds its rows from the log then (`Resolver._tags_changed`).

Readers see no change, so a vacuum takes no sequence and writes no dead row. It runs in one
write transaction, on demand or at the end of a compaction (`compaction.compact`).
"""
import json

from panoptic.core.databases.layout3 import codec
from panoptic.core.databases.layout3.resolver import kind_matches
from panoptic.core.databases.layout3.table_ids import TABLES, TAG_TABLE_IDS, VALUE_TABLE_IDS, hidden_cells


def vacuum(conn) -> dict:
    """Remove the hidden rows of every dead tag. Returns `{'tags': n, 'rows': n}`: the dead
    tags that had rows, and the rows removed."""
    if conn.in_transaction:
        raise RuntimeError("vacuum: a transaction is already open on this connection")
    cur = conn.cursor()
    cur.execute("BEGIN IMMEDIATE")
    try:
        out = vacuum_in(cur)
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")
    finally:
        cur.close()
    return out


def vacuum_in(cur) -> dict:
    """`vacuum` inside the caller's write transaction."""
    props = cur.execute("SELECT id, dtype, mode FROM properties WHERE deleted = 0").fetchall()
    dead: set[int] = set()
    for table_id in TAG_TABLE_IDS:
        # the `_tag` index: one entry per distinct tag
        hidden = hidden_cells(table_id, None).lstrip('+')   # here the index is the point
        dead.update(r[0] for r in cur.execute(
            f"SELECT DISTINCT tag_id FROM {TABLES[table_id].table} WHERE {hidden} AND deleted = 0"))
    tag_cells = [(table_id, pid) for table_id in VALUE_TABLE_IDS for pid, dtype, mode in props
                 if dtype == codec.TAG and kind_matches(table_id, dtype, mode)]
    for table_id, pid in tag_cells:
        dead.update(r[0] for r in cur.execute(
            f"SELECT DISTINCT value FROM {TABLES[table_id].table} WHERE property_id = ? "
            f"AND {hidden_cells(table_id, codec.TAG)} AND deleted = 0", (pid,)))
    if not dead:
        return {'tags': 0, 'rows': 0}
    ids = json.dumps(sorted(dead))
    rows = 0
    for table_id in TAG_TABLE_IDS:
        table = TABLES[table_id].table
        # one primary key range per property (key order: much faster than through the
        # `tag_id` index, `+` keeps SQLite off it), then whatever is left through the index
        for pid, dtype, mode in props:
            if kind_matches(table_id, dtype, mode):
                rows += cur.execute(f"DELETE FROM {table} WHERE property_id = ? AND +tag_id IN "
                                    "(SELECT value FROM json_each(?))", (pid, ids)).rowcount
        rows += cur.execute(f"DELETE FROM {table} WHERE tag_id IN (SELECT value FROM json_each(?)) "
                            "AND deleted = 0",   # the `_tag` index is partial on it
                            (ids,)).rowcount
    for table_id, pid in tag_cells:
        rows += cur.execute(f"DELETE FROM {TABLES[table_id].table} WHERE property_id = ? AND "
                            "value IN (SELECT value FROM json_each(?))", (pid, ids)).rowcount
    cur.executemany("INSERT OR IGNORE INTO vacuumed_tags (tag_id) VALUES (?)", [(t,) for t in dead])
    return {'tags': len(dead), 'rows': rows}
