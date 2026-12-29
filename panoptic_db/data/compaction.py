"""Compaction and erases of data.db.

`compact` folds the log up to a horizon H into at most one row per entity; no entity changes state.
It only shortens the history: a deleted object, or one whose creation is switched off, stays hidden and
its id and its name or hash stay taken.
`erase` removes the rows and log rows of deleted objects for good, outside any commit."""
import json
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import groupby

from panoptic_db.data import codec
from panoptic_db.data.errors import WriteError
from panoptic_db.data.resolver import PROPERTY_ROW_TABLES, ROW_OWNER, _to_column, fold, fold_object, kind_matches
from panoptic_db.data.schema import plain_transaction
from panoptic_db.data.table_ids import (
    FILES, FILE_SOURCES, FOLDERS, CONTENTS, CONTENT_TAG_VALUES,
    CONTENT_VALUES, INSTANCES, INSTANCE_TAG_VALUES, INSTANCE_VALUES, LogKind, OP_CREATE, OP_DELETE, OP_RESTORE,
    OP_UPDATE,
    PROPERTIES, PROPERTY_GROUPS, TABLES, TAGS, TAG_LISTS, TAG_TABLE_IDS, VALUE_TABLE_IDS,
    hidden_cells,
)

# Owned rows first, then their owners.
FOLD_ORDER = (INSTANCE_TAG_VALUES, CONTENT_TAG_VALUES, INSTANCE_VALUES, CONTENT_VALUES,
              INSTANCES, FILES, FOLDERS, FILE_SOURCES, CONTENTS,
              TAGS, PROPERTIES, PROPERTY_GROUPS, TAG_LISTS)

BATCH = 5000   # entities folded at once

_KEYS_DDL = ("CREATE TEMP TABLE IF NOT EXISTS compact_keys (table_id INTEGER NOT NULL, "
             "k1 INTEGER NOT NULL, k2 INTEGER NOT NULL, k3 INTEGER NOT NULL, "
             "PRIMARY KEY (table_id, k1, k2, k3)) WITHOUT ROWID")
_BATCH_DDL = _KEYS_DDL.replace('compact_keys', 'compact_batch')
_DEAD_DDL = "CREATE TEMP TABLE IF NOT EXISTS compact_dead (id INTEGER PRIMARY KEY)"
# The keys of the objects an erase removes, and of what they own: every log row of theirs is erased.
_GONE_DDL = _KEYS_DDL.replace('compact_keys', 'compact_gone')
# What a delta can no longer tell a client after an erase (read by `_reset`), one row per case:
# - NULL: a row readers see was removed or rewritten, so every older client must reload;
# - S: a dead row stamped S was removed, so only the clients below S must reload.
_VISIBLE_DDL = "CREATE TEMP TABLE IF NOT EXISTS erase_visible (sequence INTEGER)"


@contextmanager
def _transaction(conn):
    """A write transaction that takes no sequence (`_reset` takes one if readers see a change)."""
    conn.execute(_VISIBLE_DDL)
    with plain_transaction(conn) as cur:
        cur.execute("DELETE FROM temp.erase_visible")
        yield cur


def _visible(cur) -> None:
    """Record that a row readers see was removed or rewritten."""
    cur.execute(_VISIBLE_DDL)
    cur.execute("INSERT INTO temp.erase_visible VALUES (NULL)")


def _unseen(cur, sequence: int | None) -> None:
    """Record that the trace of a delete stamped `sequence` was removed."""
    if sequence is not None:
        cur.execute(_VISIBLE_DDL)
        cur.execute("INSERT INTO temp.erase_visible VALUES (?)", (sequence,))


def _reset(cur) -> int | None:
    """Raise `erasure.horizon` to what the delta can no longer tell (`_VISIBLE_DDL`).

    Must run in the erase's transaction, else a client could catch up past the erase without
    reloading. Returns the sequence taken when readers see a change, else None."""
    cur.execute(_VISIBLE_DDL)
    rows, visible, dead = cur.execute(
        "SELECT COUNT(*), COUNT(*) - COUNT(sequence), MAX(sequence) FROM temp.erase_visible").fetchone()
    if not rows:
        return None
    cur.execute("DELETE FROM temp.erase_visible")
    if not visible:
        cur.execute("UPDATE erasure SET horizon = MAX(horizon, ?)", (dead,))
        return None
    seq = cur.execute("UPDATE sequence SET id = id + 1 RETURNING id").fetchall()[0][0]
    cur.execute("UPDATE erasure SET horizon = MAX(horizon, ?)", (seq,))
    return seq


def _rewrote(cur) -> None:
    """Record that `entity_log` or `commits` rows were removed or rewritten."""
    cur.execute("UPDATE erasure SET count = count + 1")


def baseline(conn) -> int:
    """The last commit compacted."""
    return conn.execute("SELECT horizon FROM baseline").fetchone()[0]


def effective_horizon(conn, horizon: int) -> int:
    """The horizon to fold up to: at most the last commit, and never in the middle of a group."""
    last = conn.execute("SELECT COALESCE(MAX(id), 0) FROM commits").fetchone()[0]
    h = min(horizon, last)
    while h > 0:
        first = conn.execute(
            "SELECT MIN(id) FROM commits WHERE group_id IN ("
            "  SELECT group_id FROM commits WHERE group_id IS NOT NULL AND id > 0 AND id <= ? "
            "  INTERSECT SELECT group_id FROM commits WHERE id > ?)", (h, h)).fetchone()[0]
        if first is None:
            break
        h = first - 1
    return max(h, 0)


@dataclass(frozen=True)
class Erased:
    """The number of objects (or commits) erased, and the ids of the contents erased, sorted."""
    count: int
    content_ids: tuple[int, ...] = ()


def compact(conn, horizon: int, batch_size: int = BATCH) -> int | None:
    """Fold the history up to `horizon`, lowered by `effective_horizon`. Returns the horizon folded up
    to, or None when there is nothing to fold.

    It is one write transaction: an error rolls it all back."""
    for ddl in (_KEYS_DDL, _BATCH_DDL):
        conn.execute(ddl)
    with _transaction(conn) as cur:
        base = baseline(cur)
        h = effective_horizon(conn, horizon)
        if h <= base:
            return None
        active = dict(conn.execute("SELECT id, active FROM commits WHERE id <= ?", (h,)))
        _fold_all(conn, cur, h, base, active, batch_size)
        left = cur.execute("SELECT 1 FROM commits c CROSS JOIN entity_log e ON e.commit_id = c.id "
                           "WHERE c.id > ? AND c.id <= ? AND c.active = 0 LIMIT 1",
                           (base, h)).fetchone()
        if left is not None:
            raise RuntimeError("compaction: log rows of inactive commits are left below the horizon")
        _end_window(cur, base, h)
        cur.execute("UPDATE baseline SET horizon = ?", (h,))
        _vacuum(cur)
        _rewrote(cur)
        _reset(cur)
    return h


def _end_window(cur, base: int, h: int) -> None:
    """Delete the commits up to H left with no log row, those of an earlier compaction too. The others hold
    rows `_fold_all` left in place: they stay active, and are never switched."""
    cur.execute("DELETE FROM commits WHERE id <= ? AND id > 0 "
                "AND NOT EXISTS (SELECT 1 FROM entity_log WHERE commit_id = commits.id)", (h,))
    cur.execute("UPDATE commits SET group_id = NULL "
                "WHERE id > ? AND id <= ? AND id > 0", (base, h))


def _fold_all(conn, cur, h: int, base: int, active: dict, batch_size: int) -> None:
    """Fold every entity with log rows in (base, H], inside the transaction of `compact`."""
    # the cells of tags set as a whole: every tag of theirs is folded, then the sets are no longer needed
    tag_tables = ', '.join(str(t) for t in TAG_TABLE_IDS)
    cur.execute(_SETS_DDL)
    cur.execute("DELETE FROM temp.compact_sets")
    cur.execute(f"INSERT OR IGNORE INTO temp.compact_sets SELECT table_id, k1, k2 FROM entity_log "
                f"WHERE table_id IN ({tag_tables}) AND k3 = 0 AND commit_id > ? AND commit_id <= ?", (base, h))
    # Not in `compact_keys`: the entities whose only row up to H is an active create. That row stays where it
    # is, as their baseline row (`_end_window` freezes its commit). An empty cell is folded.
    # One pass of the log, in key order. A bare column of a group of one row is that row's.
    values = ', '.join(str(t) for t in VALUE_TABLE_IDS)
    cur.execute("DELETE FROM temp.compact_keys")
    cur.execute(
        "INSERT INTO temp.compact_keys SELECT table_id, k1, k2, k3 FROM entity_log "
        f"WHERE commit_id <= ? AND NOT (table_id IN ({tag_tables}) AND k3 = 0) GROUP BY table_id, k1, k2, k3 "
        "HAVING (table_id, k1, k2) IN (SELECT table_id, k1, k2 FROM temp.compact_sets) "
        "OR (MAX(commit_id) > ? AND NOT (COUNT(*) = 1 AND op = ? "
        f"AND (table_id NOT IN ({values}) OR value IS NOT NULL) "
        "AND (SELECT active FROM commits WHERE id = commit_id) = 1))", (h, base, OP_CREATE))
    _complete_creates(cur, base, h)
    for table_id in FOLD_ORDER:
        after = (-1, -1, -1)   # keyset paging: `_fold` adds no key to `compact_keys`
        while True:
            keys = conn.execute("SELECT k1, k2, k3 FROM temp.compact_keys WHERE table_id = ? "
                                "AND (k1, k2, k3) > (?, ?, ?) ORDER BY k1, k2, k3 LIMIT ?",
                                (table_id, *after, batch_size)).fetchall()
            if not keys:
                break
            _fold(cur, table_id, keys, h, active)
            after = keys[-1]
    cur.execute("DELETE FROM entity_log WHERE k3 = 0 AND (table_id, k1, k2) IN "
                "(SELECT table_id, k1, k2 FROM temp.compact_sets) AND commit_id <= ?", (h,))


_SETS_DDL = ("CREATE TEMP TABLE IF NOT EXISTS compact_sets (table_id INTEGER NOT NULL, k1 INTEGER NOT NULL, "
             "k2 INTEGER NOT NULL, PRIMARY KEY (table_id, k1, k2)) WITHOUT ROWID")


def _complete_creates(cur, base: int, h: int) -> None:
    """Complete the object creates that stay in place to every logged field, as `_fold` would write them."""
    for table_id, info in TABLES.items():
        if info.log is LogKind.CHANGES:
            # `->` and not `->>`: json_object then keeps a list as a list
            state = "json_object(" + ", ".join(f"'{f}', changes -> '$.\"{f}\"'" for f in info.fields) + ")"
            cur.execute(f"UPDATE entity_log AS e SET changes = {state} WHERE table_id = ? AND commit_id > ? "
                        "AND commit_id <= ? AND NOT EXISTS (SELECT 1 FROM temp.compact_keys k WHERE "
                        "k.table_id = e.table_id AND k.k1 = e.k1 AND k.k2 = e.k2 AND k.k3 = e.k3) "
                        f"AND changes IS NOT {state}",
                        (table_id, base, h))


def _add_owned(conn, owners: dict) -> set[int]:
    """Mark `owners` ({table_id: [(k1, k2, k3)]}) in `compact_gone`, then, from every commit of the
    log, all they own, down the tree. Returns the ids of the tags marked.

    A `tag` cell holding a marked tag is not marked: `_erase_objects` clears it."""
    pids = [r[0] for r in conn.execute(
        f"SELECT id FROM properties UNION SELECT k1 FROM entity_log WHERE table_id = {PROPERTIES}"
        "  -- any row")]

    def add(where: str, params=()) -> None:
        conn.execute("INSERT OR IGNORE INTO temp.compact_gone SELECT DISTINCT table_id, k1, k2, k3 "
                     f"FROM entity_log WHERE {where}", params)

    def mark(table_id, keys) -> None:
        conn.executemany("INSERT OR IGNORE INTO temp.compact_gone VALUES (?, ?, ?, ?)",
                         [(table_id, *k) for k in keys])

    for t, ks in owners.items():
        mark(t, ks)

    def add_rows_of(dead_ids, table_ids) -> None:
        """The value and tag rows of these instances or contents (k2)."""
        _fill_dead(conn, dead_ids)
        if len(dead_ids) > SCAN_ROWS_OVER:
            for t in table_ids:
                add("table_id = ? AND k2 IN (SELECT id FROM temp.compact_dead)", (t,))
            return
        for pid in pids:
            for t in table_ids:
                add("table_id = ? AND k1 = ? AND k2 IN (SELECT id FROM temp.compact_dead)", (t, pid))

    lists = [k[0] for k in owners.get(TAG_LISTS, ())]
    mark(TAG_LISTS, [(i, 0, 0) for i in lists])
    tags = {k[0] for k in owners.get(TAGS, ())}
    if lists:   # any log row will do: a tag never changes list
        _fill_dead(conn, lists)
        of_lists = f"table_id = {TAGS} AND json_extract(changes, '$.list_id') IN (SELECT id FROM temp.compact_dead)"
        tags.update(r[0] for r in conn.execute(f"SELECT DISTINCT k1 FROM entity_log WHERE {of_lists}"))
    mark(TAGS, [(i, 0, 0) for i in tags])
    if tags:
        _fill_dead(conn, tags)
        add("k3 IN (SELECT id FROM temp.compact_dead) AND k3 > 0")   # `k3 > 0`: for the index entity_log_tag
    props = [k for k in owners.get(PROPERTIES, ())]
    mark(PROPERTIES, props)
    for k in props:
        for t in PROPERTY_ROW_TABLES:
            add("table_id = ? AND k1 = ?", (t, k[0]))
    contents = set(k[0] for k in owners.get(CONTENTS, ()))
    if contents:   # with their subcontents
        _fill_dead(conn, contents)
        contents |= {r[0] for r in conn.execute(
            "SELECT content_id FROM content_zones WHERE parent_id IN (SELECT id FROM temp.compact_dead)")}
    mark(CONTENTS, [(i, 0, 0) for i in sorted(contents)])
    if contents:
        add_rows_of(contents, (CONTENT_VALUES, CONTENT_TAG_VALUES))
    instances = list(owners.get(INSTANCES, ()))
    mark(INSTANCES, instances)
    add_rows_of([k[0] for k in instances], (INSTANCE_VALUES, INSTANCE_TAG_VALUES))
    return tags


# --- references to an erased object ---

# What happens to an object that names an erased target, in its row or in any log row:
# - 'erase': it is erased too (the field never changes);
# - 'soft': it stays, the reference is cleared.
# `contents.parent_id` is followed by `_add_owned`; `tags.parents` and `instances.contents` are
# handled apart.
_REF_RULES = (
    (FOLDERS, 'source_id', FILE_SOURCES, 'erase'),
    (TAGS, 'list_id', TAG_LISTS, 'erase'),
    (PROPERTIES, 'tag_list_id', TAG_LISTS, 'erase'),
    (FOLDERS, 'parent', FOLDERS, 'erase'),
    (FILES, 'folder_id', FOLDERS, 'erase'),
    (FILES, 'content_id', CONTENTS, 'erase'),
    (PROPERTIES, 'property_group_id', PROPERTY_GROUPS, 'soft'),
)


def _add_gone(conn, owners: dict) -> set[int]:
    """`_add_owned`, repeated with the objects that must go with the erased ones (`_dependents`)
    until there is no new one. Returns the ids of the tags marked."""
    tags = set()
    while owners:
        tags |= _add_owned(conn, owners)
        owners = _dependents(conn)
    return tags


def _gone_ids(conn) -> dict[int, set]:
    gone = {t: set() for t in _OBJECT_TABLES}
    for t, i in conn.execute("SELECT table_id, k1 FROM temp.compact_gone"):
        if t in gone:
            gone[t].add(i)
    return gone


def _holders(conn, holder: int, field: str, ids) -> set[int]:
    """The ids of `holder` whose row or any log row names one of `ids` in `field`."""
    ref = json.dumps(sorted(ids))
    table = TABLES[holder].table
    out = {r[0] for r in conn.execute(
        f"SELECT id FROM {table} WHERE {field} IN (SELECT value FROM json_each(?))  -- any row", (ref,))}
    out.update(r[0] for r in conn.execute(
        f"SELECT DISTINCT k1 FROM entity_log WHERE table_id = ? AND changes IS NOT NULL "
        f"AND json_extract(changes, '$.{field}') IN (SELECT value FROM json_each(?))", (holder, ref)))
    return out


def _instance_holders(conn, contents) -> set[int]:
    """The instances whose list, stored or logged, names one of `contents`."""
    ref = json.dumps(sorted(contents))
    out = {r[0] for r in conn.execute(
        "SELECT instance_id FROM instance_contents WHERE content_id IN (SELECT value FROM json_each(?))", (ref,))}
    out.update(r[0] for r in conn.execute(
        "SELECT DISTINCT e.k1 FROM entity_log e, json_each(e.changes, '$.contents') j "
        "WHERE e.table_id = ? AND e.changes IS NOT NULL AND j.value IN (SELECT value FROM json_each(?))",
        (INSTANCES, ref)))
    return out


def _log_rows(conn, table_id: int, k1: int) -> list[tuple]:
    return conn.execute("SELECT commit_id, op, changes FROM entity_log WHERE table_id = ? AND k1 = ? "
                        "AND k2 = 0 AND k3 = 0 ORDER BY commit_id", (table_id, k1)).fetchall()


def _dependents(conn) -> dict:
    """The objects that must be erased with the ones already marked (`_REF_RULES`). An
    instance is never one: it only loses the contents erased."""
    gone = _gone_ids(conn)
    new = {}
    for holder, field, target, rule in _REF_RULES:
        if rule == 'soft' or not gone[target]:
            continue
        ids = _holders(conn, holder, field, gone[target]) - gone[holder]
        new.setdefault(holder, set()).update(ids)
    return {t: sorted((i, 0, 0) for i in ids) for t, ids in new.items() if ids}


def _strip_references(cur) -> None:
    """Remove the erased objects from the rows and log rows of the survivors, so that no switch
    brings a reference back.

    - 'soft': the field becomes NULL, in the row and in every log row.
    - `tags.parents`: the erased tags leave every list.
    - the zones of a `zones` cell: the labels of the erased tags leave them.
    - `instances.contents`: the erased contents leave every list."""
    gone = _gone_ids(cur)
    emptied = set()   # commits that lost a log row

    def write(table_id, i, cid, op, changes) -> None:
        if op == OP_UPDATE and not changes:
            cur.execute("DELETE FROM entity_log WHERE table_id = ? AND k1 = ? AND k2 = 0 AND k3 = 0 "
                        "AND commit_id = ?", (table_id, i, cid))
            emptied.add(cid)
        else:
            cur.execute("UPDATE entity_log SET changes = ? WHERE table_id = ? AND k1 = ? AND k2 = 0 "
                        "AND k3 = 0 AND commit_id = ?", (codec.dump_json(changes), table_id, i, cid))

    for holder, field, target, rule in _REF_RULES:
        targets = gone[target]
        if rule == 'erase' or not targets:
            continue
        table = TABLES[holder].table
        for i in sorted(_holders(cur, holder, field, targets) - gone[holder]):
            rows = [(cid, op, json.loads(c)) for cid, op, c in _log_rows(cur, holder, i) if c]
            for cid, op, c in rows:
                if field not in c or c[field] not in targets:
                    continue
                c[field] = None   # also in an update: without it, an older reference would come back
                write(holder, i, cid, op, c)
            if cur.execute(
                    f"UPDATE {table} SET {field} = NULL WHERE id = ? AND {field} IN "
                    "(SELECT value FROM json_each(?)) RETURNING deleted", (i, json.dumps(sorted(targets)))
            ).fetchall() == [(0,)]:
                _visible(cur)
    if gone[TAGS]:
        tags, ref = gone[TAGS], json.dumps(sorted(gone[TAGS]))
        holders = {r[0] for r in cur.execute(
            "SELECT DISTINCT t.id FROM tags t, json_each(t.parents) j "
            "WHERE t.parents IS NOT NULL AND j.value IN (SELECT value FROM json_each(?))  -- any row", (ref,))}
        holders.update(r[0] for r in cur.execute(
            "SELECT DISTINCT e.k1 FROM entity_log e, json_each(e.changes, '$.parents') j "
            "WHERE e.table_id = ? AND e.changes IS NOT NULL AND j.value IN (SELECT value FROM json_each(?))",
            (TAGS, ref)))
        for i in sorted(holders - tags):
            for cid, op, c in _log_rows(cur, TAGS, i):
                c = json.loads(c) if c else {}
                if any(p in tags for p in c.get('parents') or ()):
                    write(TAGS, i, cid, op, {**c, 'parents': [p for p in c['parents'] if p not in tags]})
            row = cur.execute("SELECT parents, deleted FROM tags WHERE id = ?", (i,)).fetchone()
            if row and row[0]:
                if row[1] == 0:
                    _visible(cur)
                cur.execute("UPDATE tags SET parents = ? WHERE id = ?",
                            (_to_column(TAGS, 'parents', [p for p in json.loads(row[0]) if p not in tags]), i))
        _strip_labels(cur, tags)
    contents = gone[CONTENTS]
    if contents:
        def strip(content_ids):
            return [c for c in content_ids if c not in contents]
        for i in sorted(_instance_holders(cur, contents) - gone[INSTANCES]):
            for cid, op, c in _log_rows(cur, INSTANCES, i):
                c = json.loads(c) if c else {}
                if c.get('contents') and strip(c['contents']) != c['contents']:
                    write(INSTANCES, i, cid, op, {**c, 'contents': strip(c['contents'])})
    _drop_empty_commits(cur, emptied)


def _strip_labels(cur, tags: set) -> None:
    """Remove the labels of the erased `tags` from the zones. No reader sees them: their tags were hidden."""
    pids = [r[0] for r in cur.execute("SELECT id FROM properties WHERE dtype = ?  -- any row", (codec.ZONES,))]
    for pid in pids:
        for source, where in (('entity_log', f"table_id = {CONTENT_VALUES} AND k1 = ? AND value IS NOT NULL"),
                              ('content_values', "property_id = ? AND deleted = 0")):
            keys = 'k2, commit_id' if source == 'entity_log' else 'content_id, 0'
            changed = []
            for content_id, commit_id, text in cur.execute(
                    f"SELECT {keys}, value FROM {source} WHERE {where}  -- any row", (pid,)):
                zones = json.loads(text)
                if not tags.isdisjoint(codec.zone_tags(zones)):
                    zones = codec.dump_json(codec.without_labels(zones, tags))
                    changed.append((zones, pid, content_id, commit_id))
            if source == 'entity_log':
                cur.executemany(f"UPDATE entity_log SET value = ? WHERE table_id = {CONTENT_VALUES} AND k1 = ? "
                                "AND k2 = ? AND k3 = 0 AND commit_id = ?", changed)
            else:
                cur.executemany("UPDATE content_values SET value = ? WHERE property_id = ? AND content_id = ?",
                                [c[:3] for c in changed])


def _tag_cell_properties(conn) -> list[int]:
    """The `tag` properties whose cells may hold the tags of `compact_dead`: those of their lists,
    by row or by log."""
    lists = (f"SELECT json_extract(changes, '$.list_id') FROM entity_log WHERE table_id = {TAGS} "
             "AND k1 IN (SELECT id FROM temp.compact_dead) AND changes IS NOT NULL "
             "UNION SELECT list_id FROM tags WHERE id IN (SELECT id FROM temp.compact_dead)")
    return [r[0] for r in conn.execute(
        f"SELECT id FROM properties WHERE tag_list_id IN ({lists}) UNION "
        f"SELECT k1 FROM entity_log WHERE table_id = {PROPERTIES} AND "
        f"json_extract(changes, '$.tag_list_id') IN ({lists})  -- any row")]


def _forgotten_cells(cur, table_id: int, keys) -> None:
    """The log forgets these cells. If a dead property, row or tag of theirs comes back, the delta
    cannot tell that the cell is empty: the clients that did not see it die must reload."""
    mode_table = ROW_OWNER[table_id]
    for owner, ids in ((PROPERTIES, {k[0] for k in keys}), (mode_table, {k[1] for k in keys}),
                       (TAGS, {k[2] for k in keys if k[2]})):
        if ids:
            _unseen(cur, cur.execute(
                f"SELECT MAX(sequence) FROM {TABLES[owner].table} WHERE deleted = 1 AND id IN "
                "(SELECT value FROM json_each(?))  -- any row", (json.dumps(sorted(ids)),)).fetchone()[0])


def _fill_dead(conn, ids) -> None:
    conn.execute("DELETE FROM temp.compact_dead")
    conn.executemany("INSERT OR IGNORE INTO temp.compact_dead VALUES (?)", [(i,) for i in ids])


def _fold(cur, table_id: int, keys, h: int, active: dict) -> None:
    """Replace the log rows of `keys` at or below H by at most one row in commit 0: a create holding
    the state, or for an object not alive a delete holding its last state (its marker). An empty cell
    leaves nothing.

    A restore above H of an object whose creation is off at H is removed: it can do nothing any more, and
    must not bring back the marker. Its commit stays."""
    info = TABLES[table_id]
    cur.execute("DELETE FROM temp.compact_batch")
    cur.executemany("INSERT INTO temp.compact_batch VALUES (?, ?, ?, ?)", [(table_id, *k) for k in keys])
    rows = cur.execute(
        "SELECT b.k1, b.k2, b.k3, e.commit_id, e.op, e.value, e.changes FROM temp.compact_batch b "
        "CROSS JOIN entity_log e ON e.table_id = b.table_id AND e.k1 = b.k1 AND e.k2 = b.k2 "
        "AND e.k3 = b.k3 WHERE e.commit_id <= ? ORDER BY b.k1, b.k2, b.k3, e.commit_id", (h,)).fetchall()
    if table_id in TAG_TABLE_IDS:   # what comes before the last active set of the cell does not count
        sets = {}
        for k1, k2, cid in cur.execute(
                "SELECT s.k1, s.k2, e.commit_id FROM (SELECT DISTINCT table_id, k1, k2 FROM temp.compact_batch) s "
                "CROSS JOIN entity_log e ON e.table_id = s.table_id AND e.k1 = s.k1 AND e.k2 = s.k2 AND e.k3 = 0 "
                "WHERE e.commit_id <= ?", (h,)):
            if active.get(cid):
                sets[(k1, k2)] = max(cid, sets.get((k1, k2), 0))
        rows = [r for r in rows if r[3] >= sets.get(r[:2], 0)]
    out = []   # (key, op, state)
    never = []   # the ids of the objects whose creation is switched off
    for key, group in groupby(rows, key=lambda r: r[:3]):
        group = [(active.get(cid), (op, v, c)) for _k1, _k2, _k3, cid, op, v, c in group]
        rows_on = [row for on, row in group if on]
        if info.log is LogKind.CHANGES:
            fields, alive = fold_object(info, rows_on)
            if fields is None:   # its fields as if every commit were on
                never.append(key[0])
                fields, _alive = fold_object(info, [row for _on, row in group])
            out.append((key, OP_CREATE if alive else OP_DELETE, fields))
        else:
            state = fold(info, rows_on)
            if state is not None:
                out.append((key, OP_CREATE, state))
    cur.execute("DELETE FROM entity_log WHERE (table_id, k1, k2, k3) IN "
                "(SELECT table_id, k1, k2, k3 FROM temp.compact_batch) AND commit_id <= ?", (h,))
    if never:
        cur.execute("DELETE FROM entity_log WHERE table_id = ? AND k1 IN (SELECT value FROM json_each(?)) "
                    "AND commit_id > ? AND op = ?", (table_id, json.dumps(never), h, OP_RESTORE))
    if table_id in VALUE_TABLE_IDS or table_id in TAG_TABLE_IDS:
        dropped = set(keys) - {k for k, _op, _s in out}
        _drop_hidden(cur, table_id, dropped)
        _forgotten_cells(cur, table_id, dropped)
    cur.executemany("INSERT INTO entity_log (table_id, k1, k2, k3, commit_id, op, value, changes) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [_baseline_row(table_id, info, *r) for r in out])


def _baseline_row(table_id: int, info, key, op: int, state) -> tuple:
    if info.log is LogKind.VALUE:
        return (table_id, *key, 0, op, state, None)
    if info.log is LogKind.TAG_ROW:   # the weight, NULL for `multi_tags`
        return (table_id, *key, 0, op, state[0], None)
    return (table_id, *key, 0, op, None, codec.dump_json(state))


def _drop_empty_commits(cur, commits) -> None:
    cur.executemany(
        "DELETE FROM commits WHERE id = ? AND id > 0 "
        "AND NOT EXISTS (SELECT 1 FROM entity_log WHERE commit_id = ?)",
        [(c, c) for c in commits])


def _drop_hidden(cur, table_id: int, erased) -> None:
    """Remove the hidden rows (of a dead tag) of the cells the fold erased: with no log row left,
    they must not show again if their tag comes back. Visible rows stay."""
    if not erased:
        return
    info = TABLES[table_id]
    where = ' AND '.join(f"{c} = ?" for c in info.keys)
    n = len(info.keys)
    tag_col = 'tag_id' if table_id in TAG_TABLE_IDS else 'value'
    if table_id in TAG_TABLE_IDS:
        hidden, keys = hidden_cells(table_id, None), [k[:n] for k in erased]
    else:
        tag_pids = {r[0] for r in cur.execute("SELECT id FROM properties WHERE dtype = ?  -- any row",
                                              (codec.TAG,))}
        hidden, keys = hidden_cells(table_id, codec.TAG), [k[:n] for k in erased if k[0] in tag_pids]
    # like a vacuum: the resolver rebuilds the rows of a tag in `vacuumed_tags` when it comes back
    for key in keys:
        row = cur.execute(f"DELETE FROM {info.table} WHERE {where} AND {hidden} RETURNING {tag_col}",
                          key).fetchone()
        if row is not None:
            cur.execute("INSERT OR IGNORE INTO vacuumed_tags (tag_id) VALUES (?)", row)


def erase(conn, objects=None) -> Erased:
    """Erase the objects whose row is deleted, with what they own and what refers to them
    (`_REF_RULES`). An object that is not deleted always stays. It is not a commit and cannot be switched off. A `tag`
    cell that held an erased tag is cleared.

    `objects`: the `(table_id, id)` to erase, default every deleted object; those that are not
    deleted are ignored. The leftovers no reader sees are removed too, whatever `objects` says: `_vacuum`,
    `_erase_dead_cells`.
    With `objects`, `Erased.count` does not include what was erased along with them."""
    if objects is not None:
        objects = [tuple(o) if isinstance(o, (list, tuple)) else o for o in objects]
        for o in objects:
            if not (isinstance(o, tuple) and len(o) == 2 and o[0] in _OBJECT_TABLES and type(o[1]) is int):
                raise WriteError(f"erase: expected (table id, object id), got {o!r}")
    for ddl in (_DEAD_DDL, _GONE_DDL):
        conn.execute(ddl)
    with _transaction(conn) as cur:
        markers = _deleted_objects(cur)
        if objects is not None:
            wanted = {(*o, 0, 0) for o in objects}
            markers = [m for m in markers if m in wanted]
        content_ids = []
        if markers:
            content_ids = _erase_objects(cur, markers)
            _rewrote(cur)
        _vacuum(cur)
        _erase_dead_cells(cur)
        _reset(cur)
    return Erased(len(markers), tuple(content_ids))


def _deleted_objects(cur) -> list[tuple]:
    """The keys of the objects whose row is deleted, whatever hid them: a delete, a creation switched
    off, or a deleted owner. The resolver has decided: the log is not read again."""
    return [(t, i, 0, 0) for t in _OBJECT_TABLES
            for i, in cur.execute(f"SELECT id FROM {TABLES[t].table} WHERE deleted = 1 ORDER BY id").fetchall()]


def _erase_objects(cur, objects) -> list[int]:
    """Erase `objects`, what they own and what refers to them: log rows, rows, and the references left
    in the survivors. Returns the ids of the contents erased, sorted."""
    cur.execute("DELETE FROM temp.compact_gone")
    cur.executemany("INSERT OR IGNORE INTO temp.compact_gone VALUES (?, ?, ?, ?)", objects)
    owners = {}
    for t, *k in objects:
        owners.setdefault(t, []).append(tuple(k))
    tags = _add_gone(cur, owners)
    erased_files = [r[0] for r in cur.execute(
        f"SELECT k1 FROM temp.compact_gone WHERE table_id = {CONTENTS}")]
    cleared = set()   # commits that lost a log row
    if tags:   # clear the `tag` cells holding them; below the horizon a cleared cell has no row
        _fill_dead(cur, tags)
        for pid in _tag_cell_properties(cur):
            for t in VALUE_TABLE_IDS:
                held = "table_id = ? AND k1 = ? AND value IN (SELECT id FROM temp.compact_dead)"
                cleared.update(r[0] for r in cur.execute(
                    f"DELETE FROM entity_log WHERE {held} AND commit_id <= (SELECT horizon FROM baseline) "
                    "RETURNING commit_id", (t, pid)).fetchall())
                cur.execute(f"UPDATE entity_log SET op = ?, value = NULL WHERE {held}", (OP_DELETE, t, pid))
    _strip_references(cur)   # after the `tag` cells: they are found by `tag_list_id`
    gone_rows = ("FROM entity_log WHERE (table_id, k1, k2, k3) IN "
                 "(SELECT table_id, k1, k2, k3 FROM temp.compact_gone)")
    if _gone_share(cur) > REBUILD_LOG_OVER:
        commits = [r[0] for r in cur.execute(
            "SELECT DISTINCT commit_id FROM entity_log INDEXED BY entity_log_commit")]
        _rebuild_log_without_gone(cur)
    else:
        commits = {r[0] for r in cur.execute(f"SELECT DISTINCT commit_id {gone_rows}")}
        cur.execute(f"DELETE {gone_rows}")
    _drop_empty_commits(cur, cleared.union(commits))
    _remove_erased(cur)
    return sorted(set(erased_files))


# Above this many owners, their rows are found with one pass per table instead of one probe each.
SCAN_ROWS_OVER = 50_000
# Above this share of `entity_log` (and this many keys), an erase copies the rows it keeps into a
# new table: deleting that many one by one is slower.
REBUILD_LOG_OVER = 0.25
REBUILD_LOG_MIN_KEYS = 100_000


def _gone_share(cur) -> float:
    """About the share of `entity_log` the erase removes, counting one log row per key. 0 below
    `REBUILD_LOG_MIN_KEYS`."""
    keys = cur.execute("SELECT COUNT(*) FROM temp.compact_gone").fetchone()[0]
    if keys < REBUILD_LOG_MIN_KEYS:
        return 0.0
    total = cur.execute("SELECT COUNT(*) FROM entity_log INDEXED BY entity_log_commit").fetchone()[0]
    return keys / total if total else 0.0


def _rebuild_log_without_gone(cur) -> None:
    """Replace `entity_log` by a copy without the keys of `compact_gone`. Its indexes are made
    again."""
    table_sql, = cur.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'entity_log'").fetchone()
    index_sql = [r[0] for r in cur.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'index' AND tbl_name = 'entity_log' "
        "AND sql IS NOT NULL")]
    cur.execute("DROP TABLE IF EXISTS entity_log_rebuild")
    cur.execute(table_sql.replace("entity_log", "entity_log_rebuild", 1))
    cur.execute("INSERT INTO entity_log_rebuild SELECT * FROM entity_log e WHERE NOT EXISTS "
                "(SELECT 1 FROM temp.compact_gone g WHERE g.table_id = e.table_id AND g.k1 = e.k1 "
                "AND g.k2 = e.k2 AND g.k3 = e.k3) ORDER BY table_id, k1, k2, k3, commit_id")
    cur.execute("DROP TABLE entity_log")
    cur.execute("ALTER TABLE entity_log_rebuild RENAME TO entity_log")
    for sql in index_sql:
        cur.execute(sql)


def _remove_erased(cur) -> None:
    """Remove the rows of the objects in `compact_gone`."""
    for t in _OBJECT_TABLES:
        ids = [r[0] for r in cur.execute("SELECT k1 FROM temp.compact_gone WHERE table_id = ?", (t,))]
        if ids:
            _remove_rows(cur, t, ids)


# The rows removed with an object: (table, column holding the object's id).
_HANGING = {
    CONTENTS: (('content_values', 'content_id'), ('content_tag_values', 'content_id'),
               ('content_zones', 'content_id'), ('zone_labels', 'content_id')),
    INSTANCES: (('instance_values', 'instance_id'), ('instance_tag_values', 'instance_id'),
                ('instance_contents', 'instance_id')),
    PROPERTIES: (('content_values', 'property_id'), ('instance_values', 'property_id'),
                 ('content_tag_values', 'property_id'), ('instance_tag_values', 'property_id'),
                 ('zone_labels', 'property_id')),
    TAGS: (('content_tag_values', 'tag_id'), ('instance_tag_values', 'tag_id'),
           ('vacuumed_tags', 'tag_id'), ('zone_labels', 'tag_id')),
}


def _remove_rows(cur, table_id: int, ids) -> list[int]:
    """Remove the rows `ids` of an object table and what hangs on
    them. Their unique keys are free; their ids are never given again, as the table's AUTOINCREMENT
    counter stays above them. Returns the ids removed."""
    info = TABLES[table_id]
    rows = cur.execute(
        f"DELETE FROM {info.table} WHERE id IN (SELECT value FROM json_each(?)) "
        "RETURNING id, deleted, sequence",
        (json.dumps(sorted(ids)),)).fetchall()
    removed = [r[0] for r in rows]
    if not removed:
        return removed
    if any(r[1] == 0 for r in rows):
        _visible(cur)
    _unseen(cur, max((r[2] for r in rows if r[1] == 1), default=None))
    gone = json.dumps(removed)
    for table, col in _HANGING.get(table_id, ()):
        cur.execute(f"DELETE FROM {table} WHERE {col} IN (SELECT value FROM json_each(?))", (gone,))
    if table_id == TAGS:   # without the tag's row, nothing hides the `tag` cells holding it
        for t in VALUE_TABLE_IDS:
            rows = cur.execute(f"DELETE FROM {TABLES[t].table} WHERE property_id IN "
                               "(SELECT id FROM properties WHERE dtype = ?) AND value IN "
                               "(SELECT value FROM json_each(?)) RETURNING sequence  -- any row",
                               (codec.TAG, gone)).fetchall()
            _unseen(cur, max((r[0] for r in rows), default=None))
    cur.execute("DELETE FROM hidden_links WHERE table_id = ? AND id IN (SELECT value FROM json_each(?))",
                (table_id, gone))
    cur.execute("DELETE FROM hidden_links WHERE owner_table = ? AND owner_id IN (SELECT value FROM json_each(?))",
                (table_id, gone))
    top = max(removed)
    if not cur.execute("UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = ?",
                       (top, info.table)).rowcount:
        cur.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (info.table, top))
    return removed


# --- leftovers no reader sees

def _vacuum(cur) -> tuple[int, int]:
    """Remove the hidden cells of every dead tag. Returns the number of tags and of cells.

    A deleted tag keeps its cells, hidden, so that deleting it or switching that off writes no cell. The
    tags cleaned here are put in `vacuumed_tags`: if one comes back, its cells are rebuilt from the log."""
    props = cur.execute("SELECT id, dtype, mode FROM properties  -- any row").fetchall()
    dead: set[int] = set()
    for table_id in TAG_TABLE_IDS:
        hidden = hidden_cells(table_id, None).lstrip('+')   # drop the `+`: the tag index is wanted here
        dead.update(r[0] for r in cur.execute(
            f"SELECT DISTINCT tag_id FROM {TABLES[table_id].table} WHERE {hidden} AND deleted = 0"))
    tag_cells = [(table_id, pid) for table_id in VALUE_TABLE_IDS for pid, dtype, mode in props
                 if dtype == codec.TAG and kind_matches(table_id, dtype, mode)]
    for table_id, pid in tag_cells:
        dead.update(r[0] for r in cur.execute(
            f"SELECT DISTINCT value FROM {TABLES[table_id].table} WHERE property_id = ? "
            f"AND {hidden_cells(table_id, codec.TAG)} AND deleted = 0", (pid,)))
    if not dead:
        return 0, 0
    ids = json.dumps(sorted(dead))
    # a client that did not see these rows change holds an older cell, and nothing will correct it
    for table_id in TAG_TABLE_IDS:
        for state in (0, 1):   # one statement each: the indexes are on `deleted = 0` or `deleted = 1`
            _unseen(cur, cur.execute(
                f"SELECT MAX(sequence) FROM {TABLES[table_id].table} WHERE deleted = {state} AND "
                f"{'+' if state else ''}tag_id IN (SELECT value FROM json_each(?))", (ids,)).fetchone()[0])
    for table_id, pid in tag_cells:
        _unseen(cur, cur.execute(
            f"SELECT MAX(sequence) FROM {TABLES[table_id].table} WHERE property_id = ? AND value IN "
            "(SELECT value FROM json_each(?))  -- any row", (pid, ids)).fetchone()[0])
    rows = 0
    for table_id in TAG_TABLE_IDS:
        table = TABLES[table_id].table
        # by property first: following the primary key is much faster than the tag index (`+` keeps
        # SQLite off it). Then what is left, through the index
        for pid, dtype, mode in props:
            if kind_matches(table_id, dtype, mode):
                rows += cur.execute(f"DELETE FROM {table} WHERE property_id = ? AND +tag_id IN "
                                    "(SELECT value FROM json_each(?))", (pid, ids)).rowcount
        rows += cur.execute(f"DELETE FROM {table} WHERE tag_id IN (SELECT value FROM json_each(?)) "
                            "AND deleted = 0",   # the tag index only covers these rows
                            (ids,)).rowcount
    for table_id, pid in tag_cells:
        rows += cur.execute(f"DELETE FROM {TABLES[table_id].table} WHERE property_id = ? AND "
                            "value IN (SELECT value FROM json_each(?))", (pid, ids)).rowcount
    cur.executemany("INSERT OR IGNORE INTO vacuumed_tags (tag_id) VALUES (?)", [(t,) for t in dead])
    return len(dead), rows


def _erase_dead_cells(cur) -> int:
    """Remove the dead cells: a cleared cell keeps its row only to tell the clients. Returns how many.
    The clients that did not see them die must reload. Dead objects stay: they hold their ids."""
    n = 0
    for table_id in (*VALUE_TABLE_IDS, *TAG_TABLE_IDS):
        table = TABLES[table_id].table
        _unseen(cur, cur.execute(f"SELECT MAX(sequence) FROM {table} WHERE deleted = 1").fetchone()[0])
        n += cur.execute(f"DELETE FROM {table} WHERE deleted = 1").rowcount
    return n


# The tables of objects: a compaction keeps the deleted ones as markers (`_fold`).
_OBJECT_TABLES = tuple(t for t, info in TABLES.items() if info.log is LogKind.CHANGES)
