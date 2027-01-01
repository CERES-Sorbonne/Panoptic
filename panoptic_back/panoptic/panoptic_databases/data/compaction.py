"""Compaction and erases of data.db.

`compact` folds the log up to a horizon H into at most one row per entity; no entity changes state.
It only shortens the history: a deleted object stays hidden, and its id and its name or hash stay taken.
`erase` removes the rows and log rows of deleted objects for good, outside any commit."""
import json
from dataclasses import dataclass
from itertools import groupby

from panoptic.panoptic_databases.data import codec
from panoptic.panoptic_databases.data.errors import WriteError
from panoptic.panoptic_databases.data.resolver import PROPERTY_ROW_TABLES, _to_column, fold, fold_object
from panoptic.panoptic_databases.data.schema import plain_transaction
from panoptic.panoptic_databases.data.table_ids import (
    FILES, FILE_SOURCES, FOLDERS, CONTENTS, CONTENT_TAG_VALUES,
    CONTENT_VALUES, INSTANCES, INSTANCE_TAG_VALUES, INSTANCE_VALUES, LogKind, OP_CREATE, OP_DELETE,
    PROPERTIES, PROPERTY_GROUPS, TABLES, TAGS, TAG_LISTS, TAG_TABLE_IDS, VALUE_TABLE_IDS,
)

# Owned rows first, then their owners.
FOLD_ORDER = (INSTANCE_TAG_VALUES, CONTENT_TAG_VALUES, INSTANCE_VALUES, CONTENT_VALUES,
              INSTANCES, FILES, FOLDERS, FILE_SOURCES, CONTENTS,
              TAGS, PROPERTIES, PROPERTY_GROUPS, TAG_LISTS)

BATCH = 5000   # entities folded at once

_KEYS_DDL = ("CREATE TEMP TABLE IF NOT EXISTS compact_keys (table_id INTEGER NOT NULL, "
             "k1 INTEGER NOT NULL, k2 INTEGER NOT NULL, "
             "PRIMARY KEY (table_id, k1, k2)) WITHOUT ROWID")
_BATCH_DDL = _KEYS_DDL.replace('compact_keys', 'compact_batch')
_DEAD_DDL = "CREATE TEMP TABLE IF NOT EXISTS compact_dead (id INTEGER PRIMARY KEY)"
# The keys of the objects an erase removes, and of what they own: every log row of theirs is erased.
_GONE_DDL = _KEYS_DDL.replace('compact_keys', 'compact_gone')


def _reload(cur) -> None:
    """Every client must load everything again: none has to be told what a compaction or an erase changed."""
    seq = cur.execute("UPDATE sequence SET id = id + 1 RETURNING id").fetchall()[0][0]
    cur.execute("UPDATE erasure SET horizon = ?", (seq,))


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
    """The number of objects (or commits) erased, and the ids of the contents, files and skipped
    contents, sorted."""
    count: int
    content_ids: tuple[int, ...] = ()
    file_ids: tuple[int, ...] = ()
    skipped_content_ids: tuple[int, ...] = ()


def compact(conn, horizon: int, batch_size: int = BATCH) -> int | None:
    """Fold the history up to `horizon`, lowered by `effective_horizon`. Returns the horizon folded up
    to, or None when there is nothing to fold.

    It is one write transaction: an error rolls it all back."""
    for ddl in (_KEYS_DDL, _BATCH_DDL):
        conn.execute(ddl)
    with plain_transaction(conn) as cur:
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
        _reload(cur)
    return h


def _end_window(cur, base: int, h: int) -> None:
    """Delete the commits up to H left with no log row, those of an earlier compaction too. The others hold
    rows `_fold_all` left in place: they stay active, and are never switched."""
    cur.execute("DELETE FROM commits WHERE id <= ? AND id > 0 "
                "AND NOT EXISTS (SELECT 1 FROM entity_log WHERE commit_id = commits.id)", (h,))
    cur.execute("UPDATE commits SET group_id = NULL "
                "WHERE id > ? AND id <= ?", (base, h))


def _fold_all(conn, cur, h: int, base: int, active: dict, batch_size: int) -> None:
    """Fold every entity with log rows in (base, H], inside the transaction of `compact`."""
    # Not in `compact_keys`: the entities whose only row up to H is an active create. That row stays where it
    # is, as their baseline row (`_end_window` freezes its commit). An empty cell is folded.
    # One pass of the log, in key order. A bare column of a group of one row is that row's.
    cur.execute("DELETE FROM temp.compact_keys")
    cur.execute(
        "INSERT INTO temp.compact_keys SELECT table_id, k1, k2 FROM entity_log "
        "WHERE commit_id <= ? GROUP BY table_id, k1, k2 "
        "HAVING (MAX(commit_id) > ? AND NOT (COUNT(*) = 1 AND op = ? "
        "AND (SELECT active FROM commits WHERE id = commit_id) = 1))", (h, base, OP_CREATE))
    for table_id in FOLD_ORDER:
        after = (-1, -1)   # keyset paging: `_fold` adds no key to `compact_keys`
        while True:
            keys = conn.execute("SELECT k1, k2 FROM temp.compact_keys WHERE table_id = ? "
                                "AND (k1, k2) > (?, ?) ORDER BY k1, k2 LIMIT ?",
                                (table_id, *after, batch_size)).fetchall()
            if not keys:
                break
            _fold(cur, table_id, keys, h, active)
            after = keys[-1]


def _add_owned(conn, owners: dict) -> set[int]:
    """Mark `owners` ({table_id: [(k1, k2)]}) in `compact_gone`, then, from every commit of the
    log, all they own, down the tree. Returns the ids of the tags marked.

    A cell holding a marked tag is not marked: `_erase_objects` takes the tag out of it."""
    pids = [r[0] for r in conn.execute(
        "SELECT id FROM properties  -- any row")]

    def add(where: str, params=()) -> None:
        conn.execute("INSERT OR IGNORE INTO temp.compact_gone SELECT DISTINCT table_id, k1, k2 "
                     f"FROM entity_log WHERE {where}", params)

    def mark(table_id, keys) -> None:
        conn.executemany("INSERT OR IGNORE INTO temp.compact_gone VALUES (?, ?, ?)",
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

    tags = {k[0] for k in owners.get(TAGS, ())}
    for k in owners.get(PROPERTIES, ()):
        for t in PROPERTY_ROW_TABLES:
            add("table_id = ? AND k1 = ?", (t, k[0]))
    contents = set(k[0] for k in owners.get(CONTENTS, ()))
    if contents:   # with their subcontents
        _fill_dead(conn, contents)
        contents |= {r[0] for r in conn.execute(
            "SELECT content_id FROM content_zones WHERE parent_id IN (SELECT id FROM temp.compact_dead)")}
    mark(CONTENTS, [(i, 0) for i in sorted(contents)])
    if contents:
        add_rows_of(contents, (CONTENT_VALUES, CONTENT_TAG_VALUES))
    add_rows_of([k[0] for k in owners.get(INSTANCES, ())], (INSTANCE_VALUES, INSTANCE_TAG_VALUES))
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
    return conn.execute("SELECT commit_id, changes FROM entity_log WHERE table_id = ? AND k1 = ? "
                        "AND k2 = 0 ORDER BY commit_id", (table_id, k1)).fetchall()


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
    return {t: sorted((i, 0) for i in ids) for t, ids in new.items() if ids}


def _strip_references(cur) -> None:
    """Remove the erased objects from the rows and log rows of the survivors, so that no switch
    brings a reference back.

    - 'soft': the field becomes NULL, in the row and in every log row.
    - `tags.parents`: the erased tags leave every list.
    - the zones of a `zones` cell: the labels of the erased tags leave them.
    - `instances.contents`: the erased contents leave every list."""
    gone = _gone_ids(cur)

    def write(table_id, i, cid, changes) -> None:
        cur.execute("UPDATE entity_log SET changes = ? WHERE table_id = ? AND k1 = ? AND k2 = 0 "
                    "AND commit_id = ?", (codec.dump_json(changes), table_id, i, cid))

    for holder, field, target, rule in _REF_RULES:
        targets = gone[target]
        if rule == 'erase' or not targets:
            continue
        table = TABLES[holder].table
        for i in sorted(_holders(cur, holder, field, targets) - gone[holder]):
            rows = [(cid, json.loads(c)) for cid, c in _log_rows(cur, holder, i) if c]
            for cid, c in rows:
                if field not in c or c[field] not in targets:
                    continue
                c[field] = None   # also in an update: without it, an older reference would come back
                write(holder, i, cid, c)
        cur.execute(f"UPDATE {table} SET {field} = NULL WHERE {field} IN (SELECT value FROM json_each(?))  -- any row",
                    (json.dumps(sorted(targets)),))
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
            for cid, c in _log_rows(cur, TAGS, i):
                c = json.loads(c) if c else {}
                if any(p in tags for p in c.get('parents') or ()):
                    write(TAGS, i, cid, {**c, 'parents': [p for p in c['parents'] if p not in tags]})
            row = cur.execute("SELECT parents FROM tags WHERE id = ?  -- any row", (i,)).fetchone()
            if row and row[0]:
                cur.execute("UPDATE tags SET parents = ? WHERE id = ?",
                            (_to_column(TAGS, 'parents', [p for p in json.loads(row[0]) if p not in tags]), i))
        _strip_labels(cur, tags)
    contents = gone[CONTENTS]
    if contents:
        def strip(content_ids):
            return [c for c in content_ids if c not in contents]
        for i in sorted(_instance_holders(cur, contents) - gone[INSTANCES]):
            for cid, c in _log_rows(cur, INSTANCES, i):
                c = json.loads(c) if c else {}
                if c.get('contents') and strip(c['contents']) != c['contents']:
                    write(INSTANCES, i, cid, {**c, 'contents': strip(c['contents'])})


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
                                "AND k2 = ? AND commit_id = ?", changed)
            else:
                cur.executemany("UPDATE content_values SET value = ? WHERE property_id = ? AND content_id = ?",
                                [c[:3] for c in changed])


def _strip_cells(cur, tags: set) -> set:
    """Take the erased `tags` out of the log rows of the multi-tag cells. A row left without a tag goes, unless it
    still clears what older commits did. Returns the commits that lost a row."""
    horizon, = cur.execute("SELECT horizon FROM baseline").fetchone()
    changed, lost = [], []
    for pid in _tag_cell_properties(cur):
        for t in TAG_TABLE_IDS:
            for k2, cid, op, text in cur.execute("SELECT k2, commit_id, op, value FROM entity_log WHERE table_id = ? "
                                                 "AND k1 = ? AND value IS NOT NULL", (t, pid)):
                cell = codec.load_tags(text)
                if tags.isdisjoint(cell):
                    continue
                left = {tag: weight for tag, weight in cell.items() if tag not in tags}
                if left:
                    changed.append((op, codec.dump_tags(left), t, pid, k2, cid))
                elif op == OP_CREATE and cid > horizon:
                    changed.append((OP_DELETE, None, t, pid, k2, cid))
                else:
                    lost.append((t, pid, k2, cid))
    row = "WHERE table_id = ? AND k1 = ? AND k2 = ? AND commit_id = ?"
    cur.executemany(f"UPDATE entity_log SET op = ?, value = ? {row}", changed)
    cur.executemany(f"DELETE FROM entity_log {row}", lost)
    return {cid for *_key, cid in lost}


def _tag_cell_properties(conn) -> list[int]:
    """The properties whose cells may hold the tags of `compact_dead`: those of their lists."""
    lists = "SELECT list_id FROM tags WHERE id IN (SELECT id FROM temp.compact_dead)"
    return [r[0] for r in conn.execute(
        f"SELECT id FROM properties WHERE tag_list_id IN ({lists})  -- any row")]


def _fill_dead(conn, ids) -> None:
    conn.execute("DELETE FROM temp.compact_dead")
    conn.executemany("INSERT OR IGNORE INTO temp.compact_dead VALUES (?)", [(i,) for i in ids])


def _fold(cur, table_id: int, keys, h: int, active: dict) -> None:
    """Replace the log rows of `keys` at or below H by at most one row in commit 0: a create holding
    the state, or for an object not alive a delete holding its last state (its marker). An empty cell
    leaves nothing."""
    info = TABLES[table_id]
    cur.execute("DELETE FROM temp.compact_batch")
    cur.executemany("INSERT INTO temp.compact_batch VALUES (?, ?, ?)", [(table_id, *k) for k in keys])
    rows = cur.execute(
        "SELECT b.k1, b.k2, e.commit_id, e.op, e.value, e.changes FROM temp.compact_batch b "
        "CROSS JOIN entity_log e ON e.table_id = b.table_id AND e.k1 = b.k1 AND e.k2 = b.k2 "
        "WHERE e.commit_id <= ? ORDER BY b.k1, b.k2, e.commit_id", (h,)).fetchall()
    out = []   # (key, op, state)
    for key, group in groupby(rows, key=lambda r: r[:2]):
        group = [(op, v, c, active.get(cid)) for _k1, _k2, cid, op, v, c in group]
        if info.log is LogKind.CHANGES:
            fields, alive = fold_object(info, group)
            out.append((key, OP_CREATE if alive else OP_DELETE, fields))
        else:
            state = fold(info, group)
            if state is not None:
                out.append((key, OP_CREATE, state))
    cur.execute("DELETE FROM entity_log WHERE (table_id, k1, k2) IN "
                "(SELECT table_id, k1, k2 FROM temp.compact_batch) AND commit_id <= ?", (h,))
    cur.executemany("INSERT INTO entity_log (table_id, k1, k2, commit_id, op, value, changes) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)", [_baseline_row(table_id, info, *r) for r in out])


def _baseline_row(table_id: int, info, key, op: int, state) -> tuple:
    if info.log is LogKind.VALUE:
        return (table_id, *key, 0, op, state, None)
    if info.log is LogKind.TAGS:
        return (table_id, *key, 0, op, codec.dump_tags(state), None)
    return (table_id, *key, 0, op, None, codec.dump_json(state))


def _drop_empty_commits(cur, commits) -> None:
    cur.executemany(
        "DELETE FROM commits WHERE id = ? AND id > 0 "
        "AND NOT EXISTS (SELECT 1 FROM entity_log WHERE commit_id = ?)",
        [(c, c) for c in commits])


def erase(conn, objects=None, *, erase_dead_cells: bool = True) -> Erased:
    """Erase the objects whose row is deleted, with what they own and what refers to them
    (`_REF_RULES`). An object that is not deleted always stays. It is not a commit and cannot be switched off. An erased
    tag leaves the cells that held it, the zones and the parents of other tags.

    `objects`: the `(table_id, id)` to erase, default every deleted object; those that are not
    deleted are ignored. `erase_dead_cells`: the dead cells are removed too, whatever `objects`
    says; a scoped erase keeps those of other objects. With `objects`, `Erased.count` does not
    include what was erased along with them."""
    if objects is not None:
        objects = [tuple(o) if isinstance(o, (list, tuple)) else o for o in objects]
        for o in objects:
            if not (isinstance(o, tuple) and len(o) == 2 and o[0] in _OBJECT_TABLES and type(o[1]) is int):
                raise WriteError(f"erase: expected (table id, object id), got {o!r}")
    for ddl in (_DEAD_DDL, _GONE_DDL):
        conn.execute(ddl)
    with plain_transaction(conn) as cur:
        markers = _deleted_objects(cur)
        if objects is not None:
            wanted = {(*o, 0) for o in objects}
            markers = [m for m in markers if m in wanted]
        content_ids, file_ids = [], []
        if markers:
            content_ids, file_ids = _erase_objects(cur, markers)
        dead = _erase_dead_cells(cur) if erase_dead_cells else 0
        if dead or markers:
            _reload(cur)
    return Erased(len(markers), tuple(content_ids), tuple(file_ids))


def erase_source(conn, source_id: int, content_ids=None) -> Erased:
    """Erase a deleted source with its folders and files, and the deleted root contents that belong
    only to it, with their subcontents and cells. It is one transaction and cannot be switched off.

    `content_ids`: the root contents captured before the deletion; None derives the roots that have
    a file under this source and no file in any other source. A content that is a subcontent, is not
    deleted, or still has a file in another source is skipped. Subcontents are never selected on their
    own: erasing a root erases its subcontents through `content_zones.parent_id`.
    A missing source is a no-op without a reload; a source that is not deleted raises WriteError.
    Unlike `erase`, dead cells of other objects are kept."""
    if type(source_id) is not int:
        raise WriteError(f"erase_source: expected a source id, got {source_id!r}")
    candidates = None
    if content_ids is not None:
        candidates = list(dict.fromkeys(content_ids))
        for content_id in candidates:
            if type(content_id) is not int:
                raise WriteError(f"erase_source: expected content ids, got {content_id!r}")
    for ddl in (_DEAD_DDL, _GONE_DDL):
        conn.execute(ddl)
    with plain_transaction(conn) as cur:
        row = cur.execute("SELECT deleted FROM file_sources WHERE id = ?", (source_id,)).fetchone()
        if row is None:
            return Erased(0)
        if row[0] != 1:
            raise WriteError(f"erase_source: source {source_id} is not deleted")
        skipped = []
        if candidates is None:
            roots = _source_root_contents(cur, source_id)
        else:
            roots = []
            for content_id in candidates:
                if _erasable_root(cur, source_id, content_id):
                    roots.append(content_id)
                else:
                    skipped.append(content_id)
        markers = [(FILE_SOURCES, source_id, 0), *((CONTENTS, c, 0) for c in roots)]
        erased_contents, erased_files = _erase_objects(cur, markers)
        _reload(cur)
    return Erased(len(markers), tuple(erased_contents), tuple(erased_files), tuple(sorted(skipped)))


def _erasable_root(cur, source_id: int, content_id: int) -> bool:
    """Whether `content_id` is a deleted root content with no file in another source."""
    row = cur.execute("SELECT deleted FROM contents WHERE id = ?", (content_id,)).fetchone()
    if row is None or row[0] != 1:
        return False
    if cur.execute("SELECT 1 FROM content_zones WHERE content_id = ?", (content_id,)).fetchone() is not None:
        return False
    return cur.execute(
        "SELECT 1 FROM files f JOIN folders fo ON fo.id = f.folder_id "
        "WHERE f.content_id = ? AND fo.source_id != ? LIMIT 1", (content_id, source_id)).fetchone() is None


def _source_root_contents(cur, source_id: int) -> list[int]:
    """The deleted root contents with a file under this source and no file in another source."""
    return [r[0] for r in cur.execute(
        "SELECT DISTINCT f.content_id FROM files f "
        "JOIN folders fo ON fo.id = f.folder_id "
        "JOIN contents c ON c.id = f.content_id AND c.deleted = 1 "
        "WHERE fo.source_id = ? "
        "AND NOT EXISTS (SELECT 1 FROM content_zones z WHERE z.content_id = c.id) "
        "AND NOT EXISTS (SELECT 1 FROM files f2 JOIN folders fo2 ON fo2.id = f2.folder_id "
        "WHERE f2.content_id = f.content_id AND fo2.source_id != ?) "
        "ORDER BY f.content_id", (source_id, source_id)).fetchall()]


def _deleted_objects(cur) -> list[tuple]:
    """The keys of the objects whose row is deleted, whatever hid them: a delete, a creation switched
    off, or a deleted owner. The resolver has decided: the log is not read again."""
    return [(t, i, 0) for t in _OBJECT_TABLES
            for i, in cur.execute(f"SELECT id FROM {TABLES[t].table} WHERE deleted = 1 ORDER BY id").fetchall()]


def _erase_objects(cur, objects) -> tuple[list[int], list[int]]:
    """Erase `objects`, what they own and what refers to them: log rows, rows, and the references left
    in the survivors. Returns the ids of the contents and files erased, sorted."""
    cur.execute("DELETE FROM temp.compact_gone")
    owners = {}
    for t, *k in objects:
        owners.setdefault(t, []).append(tuple(k))
    tags = _add_gone(cur, owners)
    contents = [r[0] for r in cur.execute(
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
        cleared |= _strip_cells(cur, tags)
    _strip_references(cur)   # after the `tag` cells: they are found by `tag_list_id`
    gone_rows = ("FROM entity_log WHERE (table_id, k1, k2) IN "
                 "(SELECT table_id, k1, k2 FROM temp.compact_gone)")
    if _gone_share(cur) > REBUILD_LOG_OVER:
        commits = [r[0] for r in cur.execute(
            "SELECT DISTINCT commit_id FROM entity_log INDEXED BY entity_log_commit")]
        _rebuild_log_without_gone(cur)
    else:
        commits = {r[0] for r in cur.execute(f"SELECT DISTINCT commit_id {gone_rows}")}
        cur.execute(f"DELETE {gone_rows}")
    _drop_empty_commits(cur, cleared.union(commits))
    files = [r[0] for r in cur.execute(
        f"SELECT k1 FROM temp.compact_gone WHERE table_id = {FILES}")]
    _remove_erased(cur)
    return sorted(contents), sorted(files)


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
                "AND g.k2 = e.k2) ORDER BY table_id, k1, k2, commit_id")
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
           ('zone_labels', 'tag_id')),
}


def _remove_rows(cur, table_id: int, ids) -> None:
    """Remove the rows `ids` of an object table and what hangs on
    them. Their unique keys are free; their ids are never given again, as the table's AUTOINCREMENT
    counter stays above them."""
    info = TABLES[table_id]
    gone = json.dumps(sorted(ids))
    cur.execute(f"DELETE FROM {info.table} WHERE id IN (SELECT value FROM json_each(?))", (gone,))
    for table, col in _HANGING.get(table_id, ()):
        cur.execute(f"DELETE FROM {table} WHERE {col} IN (SELECT value FROM json_each(?))", (gone,))
    if table_id == TAGS:   # without the tag's row, nothing hides the `tag` cells holding it
        for t in VALUE_TABLE_IDS:
            cur.execute(f"DELETE FROM {TABLES[t].table} WHERE property_id IN "
                        "(SELECT id FROM properties WHERE dtype = ?) AND value IN "
                        "(SELECT value FROM json_each(?))  -- any row", (codec.TAG, gone))
    cur.execute("DELETE FROM hidden_links WHERE table_id = ? AND id IN (SELECT value FROM json_each(?))",
                (table_id, gone))
    cur.execute("DELETE FROM hidden_links WHERE owner_table = ? AND owner_id IN (SELECT value FROM json_each(?))",
                (table_id, gone))


def _erase_dead_cells(cur) -> int:
    """Remove the dead cells: a cleared cell keeps its row only to tell the clients. Returns how many.
    Dead objects stay: they hold their ids."""
    return sum(cur.execute(f"DELETE FROM {TABLES[t].table} WHERE deleted = 1").rowcount
               for t in (*VALUE_TABLE_IDS, *TAG_TABLE_IDS))


# The tables of objects: a compaction keeps the deleted ones as markers (`_fold`).
_OBJECT_TABLES = tuple(t for t, info in TABLES.items() if info.log is LogKind.CHANGES)
