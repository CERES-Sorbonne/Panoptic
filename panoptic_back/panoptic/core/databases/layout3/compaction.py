"""Compaction of data.db layout 5 (01 §7 writer rule 11): fold the history up to a horizon H
into the baseline, commit 0. Compaction shortens the history; it does not erase what was
deleted. Erasing is `erase_deleted`, an explicit call.

- **Horizon.** H is lowered below the first commit of any group that also has commits above
  it (no partial undo), below the open plugin commits (rule 10: `OPEN_PLUGIN_COMMITS`) and
  below the open commits the caller names (the write groups still writing).
- **Freeze**, one transaction: `undoable = 0`, `redoable = 0` on the commits in
  (`baseline.horizon`, H], and `baseline.pending = H`. Nothing flips them from then on.
- **Fold**, short transactions of a batch of entities. Each entity with log rows in
  (`baseline.horizon`, H] is resolved from its rows at or below H (commit 0 and the active
  commits), and those rows are replaced by at most one row under commit 0:
  - alive at H: op 1 holding its whole state;
  - **deleted** at H (alive once, then deleted): op 3 holding its last state, the *marker*. The
    object stays known: its id cannot be created again (the writer refuses a create on an id
    with log rows), the CSV import reports it as deleted, and what it owns stays too, folded
    like any row and hidden by the resolver's dead-owner rule;
  - a value cleared, or a tag removed from a cell: nothing (an empty cell is no object);
  - **never created** at H (its creation undone): nothing. Nothing can bring it back, so what
    it owns goes with it (`_add_owned_keys`), rows above H included (`_erase_gone`): kept, they
    would come back on a new object created with that id.
  Owned entities fold before their owners (`FOLD_ORDER`): an owner keeps its log rows until what
  it owns is folded, so a resume after a crash finds the same owned entities again.
- **Images**: an alive image keeps no log row (its `files` row is its state); one purged at H
  keeps a commit-0 purge row with its hash and size, and its media, so a scan of the same
  picture brings it back with its values (`Writer._revive`).
- **End**, one transaction: the commits in (`baseline.horizon`, H] are deleted, then
  `baseline.horizon = H`, `pending = NULL`.
- **Hidden rows** (01 §3): a cell erased because its tag never existed at H loses its hidden
  row in the same batch (else it would show again with no log behind it), and the compaction
  ends with a `vacuum` of the other hidden rows (the log keeps them).
- **Unused files** (`erase_unused_files`): after the end, the files nothing uses or remembers
  (no path, instance, pending change, log row or value) are erased, with their media. File rows
  are not logged, so an undone import leaves them, and nothing else removes them.

No fold step writes a visible row or a tombstone, and none takes a sequence: a fold never
changes how an entity resolves, so undo, redo and other writes may run between batches. Only
the unused-file sweep is an ordinary write, with a sequence and tombstones. After a crash,
`resume(conn)` at project open finishes the fold from `baseline.pending`; folding an entity
twice changes nothing.

`erase_deleted` deletes permanently the objects a compaction kept as markers: their log rows
in every commit, what they own, and the media of their images. Their ids are free again.
"""
import json
from contextlib import contextmanager
from itertools import groupby

from panoptic.core.databases.layout3 import codec
from panoptic.core.databases.layout3.resolver import PROPERTY_ROW_TABLES, fold_step
from panoptic.core.databases.layout3.schema import write_transaction
from panoptic.core.databases.layout3.vacuum import vacuum
from panoptic.core.databases.layout3.writer import BY_HASH, OPEN_PLUGIN_COMMITS, UNDOABLE_OPEN
from panoptic.core.databases.layout3.table_ids import (
    SUBIMAGES, SUBIMAGE_TAG_VALUES, SUBIMAGE_VALUES, FILE_PATHS, FILE_SOURCES, FOLDERS, FILES, FILE_TAG_VALUES,
    FILE_VALUES, INSTANCES, INSTANCE_TAG_VALUES, INSTANCE_VALUES, LogKind, MODE_FILE, OP_CREATE, OP_DELETE,
    PROPERTIES, PROPERTY_GROUPS, TABLES, TAGS, TAG_LISTS, TAG_TABLE_IDS, VALUE_TABLE_IDS,
    hidden_cells,
)

# The rows an owner owns before the owner (the reverse of the resolver's order): an owner's
# log rows stay until the rows it owns are folded, so `_add_owned_keys` finds them again after
# a crash.
FOLD_ORDER = (INSTANCE_TAG_VALUES, FILE_TAG_VALUES, SUBIMAGE_TAG_VALUES,
              INSTANCE_VALUES, FILE_VALUES, SUBIMAGE_VALUES,
              SUBIMAGES, INSTANCES, FILE_PATHS, FOLDERS, FILE_SOURCES, FILES,
              TAGS, PROPERTIES, PROPERTY_GROUPS, TAG_LISTS)

# The owners whose rows may be owned by others (01 §3, table ids): what `_add_owned` follows.
OWNER_TABLES = (TAG_LISTS, TAGS, PROPERTIES, FILES, INSTANCES, SUBIMAGES)

BATCH = 5000   # entities per fold transaction

_KEYS_DDL = ("CREATE TEMP TABLE IF NOT EXISTS compact_keys (table_id INTEGER NOT NULL, "
             "k1 INTEGER NOT NULL, k2 INTEGER NOT NULL, k3 INTEGER NOT NULL, "
             "PRIMARY KEY (table_id, k1, k2, k3)) WITHOUT ROWID")
_BATCH_DDL = _KEYS_DDL.replace('compact_keys', 'compact_batch')
_DEAD_DDL = "CREATE TEMP TABLE IF NOT EXISTS compact_dead (id INTEGER PRIMARY KEY)"
# The keys of entities gone for good: an owner that never existed at H (a fold) or an erased
# object (`erase_deleted`), and everything they own. Every log row of theirs is erased.
_GONE_DDL = _KEYS_DDL.replace('compact_keys', 'compact_gone')


@contextmanager
def _transaction(conn):
    """A short write transaction that takes no sequence (the history changes, not the data)."""
    if conn.in_transaction:
        raise RuntimeError("compaction: a transaction is already open on this connection")
    cur = conn.cursor()
    cur.execute("BEGIN IMMEDIATE")
    try:
        yield cur
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")
    finally:
        cur.close()


def baseline(conn) -> tuple[int, int | None]:
    """`(horizon, pending)` of the baseline row."""
    return conn.execute("SELECT horizon, pending FROM baseline").fetchone()


def effective_horizon(conn, horizon: int, open_commits=()) -> int:
    """The horizon actually folded: at most the last commit, below every open commit, and
    lowered until no group has commits on both sides."""
    last = conn.execute("SELECT COALESCE(MAX(id), 0) FROM commits").fetchone()[0]
    h = min(horizon, last)
    open_commits = set(open_commits)
    open_commits.update(r[0] for r in conn.execute(OPEN_PLUGIN_COMMITS))
    if open_commits:
        h = min(h, min(open_commits) - 1)
    while h > 0:
        first = conn.execute(
            "SELECT MIN(id) FROM commits WHERE group_id IN ("
            "  SELECT group_id FROM commits WHERE group_id IS NOT NULL AND id > 0 AND id <= ? "
            "  INTERSECT SELECT group_id FROM commits WHERE id > ?)", (h, h)).fetchone()[0]
        if first is None:
            break
        h = first - 1
    return max(h, 0)


def compact(conn, horizon: int, open_commits=(), batch_size: int = BATCH,
            on_purged=None) -> int | None:
    """Fold the history up to `horizon` (lowered by `effective_horizon`) into commit 0.
    Finishes a compaction left pending first. Returns the horizon folded, or None when there is
    nothing to fold. `on_purged(sha1s)` gets the hex sha1s of the unused files erased
    (`erase_unused_files`), for their media."""
    resume(conn, batch_size, on_purged)
    base, _pending = baseline(conn)
    h = effective_horizon(conn, horizon, open_commits)
    if h <= base:
        return None
    freeze(conn, h)
    fold_batches(conn, batch_size)
    _finish(conn, on_purged)
    return h


def resume(conn, batch_size: int = BATCH, on_purged=None) -> int | None:
    """At project open: finish a compaction a crash left in `baseline.pending`."""
    _base, pending = baseline(conn)
    if pending is None:
        return None
    fold_batches(conn, batch_size)
    _finish(conn, on_purged)
    return pending


def _finish(conn, on_purged) -> None:
    end(conn)
    erase_unused_files(conn, on_purged)
    vacuum(conn)


def erase_unused_files(conn, on_purged=None) -> list[int]:
    """Erase the files nothing uses or remembers (`_erasable_files`). File rows are not logged
    (01 §3), so an undone import leaves them behind, and nothing else would ever remove them.
    One write with a sequence and a tombstone per file; `on_purged` then gets their hex sha1s,
    for the media. Returns the ids erased."""
    # a read first: most compactions find nothing, and then take no sequence
    if not _erasable_files(conn):
        return []
    with write_transaction(conn) as (cur, seq):
        gone = _erasable_files(cur)
        cur.executemany("DELETE FROM files WHERE id = ?", [(i,) for i, _h in gone])
        cur.executemany("INSERT INTO tombstones (table_id, k1, k2, k3, sequence) VALUES (?, ?, 0, 0, ?)",
                        [(FILES, i, seq) for i, _h in gone])
        # the media goes unless an older purged file of the same picture may still come back
        sha1s = [codec.hex_from_hash(h) for _i, h in gone if not cur.execute(
            f"SELECT 1 FROM entity_log WHERE {BY_HASH} = ? LIMIT 1", (h.hex(),)).fetchone()]
    if sha1s and on_purged is not None:
        on_purged(sha1s)
    return [i for i, _h in gone]


def _erasable_files(cur) -> list[tuple]:
    """`(id, hash)` of the files nothing uses or remembers: no path, no instance and no pending
    change names them, and no log row is theirs (a purge), a subimage's, a value's, or a path's
    or an instance's that names them (an undone import a redo may bring back). A file holding
    values is kept, so a later scan of the same picture finds them."""
    candidates = {i: bytes(h) for i, h in cur.execute(
        "SELECT f.id, f.hash FROM files f "
        "WHERE NOT EXISTS (SELECT 1 FROM file_paths p WHERE p.file_id = f.id) "
        "AND NOT EXISTS (SELECT 1 FROM instance_files i WHERE i.file_id = f.id) "
        "AND NOT EXISTS (SELECT 1 FROM pending_changes c WHERE c.old_file_id = f.id) "
        "AND NOT EXISTS (SELECT 1 FROM entity_log e WHERE e.table_id IN (?, ?) AND e.k1 = f.id)",
        (FILES, SUBIMAGES))}
    if not candidates:
        return []
    file_pids = [r[0] for r in cur.execute(
        "SELECT id FROM properties WHERE mode = ? UNION SELECT k1 FROM entity_log "
        f"WHERE table_id = {PROPERTIES} AND json_extract(changes, '$.mode') = ?", (MODE_FILE, MODE_FILE))]
    for i in list(candidates):
        if any(cur.execute("SELECT 1 FROM entity_log WHERE table_id = ? AND k1 = ? AND k2 = ? LIMIT 1",
                           (t, pid, i)).fetchone() for pid in file_pids for t in (FILE_VALUES, FILE_TAG_VALUES)):
            del candidates[i]
    if not candidates:
        return []
    # one JSON pass over the path and instance log (small next to the value log)
    named = {r[0] for r in cur.execute(
        "SELECT json_extract(changes, '$.file_id') FROM entity_log WHERE table_id = ? AND changes IS NOT NULL",
        (FILE_PATHS,))}
    named.update(r[0] for r in cur.execute(
        "SELECT json_extract(j.value, '$[0]') FROM entity_log e, json_each(e.changes, '$.files') j "
        "WHERE e.table_id = ? AND e.changes IS NOT NULL", (INSTANCES,)))
    return sorted((i, h) for i, h in candidates.items() if i not in named)


def freeze(conn, h: int) -> None:
    with _transaction(conn) as cur:
        base, pending = cur.execute("SELECT horizon, pending FROM baseline").fetchone()
        if pending is not None:
            raise RuntimeError(f"a compaction to {pending} is pending: resume it first")
        cur.execute("UPDATE commits SET undoable = 0, redoable = 0 WHERE id > ? AND id <= ? AND id > 0",
                    (base, h))
        cur.execute("UPDATE baseline SET pending = ?", (h,))


def fold_batches(conn, batch_size: int = BATCH, max_batches: int | None = None) -> int:
    """Fold the pending compaction's entities, owned rows first, `batch_size` per transaction.
    `max_batches` stops early (a crash, in tests). Returns the number of batches run."""
    base, h = baseline(conn)
    if h is None:
        return 0
    for ddl in (_KEYS_DDL, _BATCH_DDL, _DEAD_DDL, _GONE_DDL):
        conn.execute(ddl)
    active = dict(conn.execute("SELECT id, active FROM commits WHERE id > ? AND id <= ?", (base, h)))
    active[0] = 1
    done = 0
    while True:
        conn.execute("DELETE FROM temp.compact_keys")
        conn.execute("DELETE FROM temp.compact_gone")
        conn.execute("INSERT OR IGNORE INTO temp.compact_keys SELECT table_id, k1, k2, k3 "
                     "FROM entity_log WHERE commit_id > ? AND commit_id <= ?", (base, h))
        if conn.execute("SELECT 1 FROM temp.compact_keys LIMIT 1").fetchone() is None:
            return done
        _add_owned_keys(conn, h, active)
        for table_id in FOLD_ORDER:
            while True:
                keys = conn.execute("SELECT k1, k2, k3 FROM temp.compact_keys WHERE table_id = ? "
                                    "ORDER BY k1, k2, k3 LIMIT ?", (table_id, batch_size)).fetchall()
                if not keys:
                    break
                if max_batches is not None and done >= max_batches:
                    return done
                with _transaction(conn) as cur:
                    _fold(cur, table_id, keys, h, active)
                    cur.executemany("DELETE FROM temp.compact_keys WHERE table_id = ? AND k1 = ? "
                                    "AND k2 = ? AND k3 = ?", [(table_id, *k) for k in keys])
                done += 1


def _add_owned_keys(conn, h: int, active: dict) -> None:
    """The owners of the fold that never existed at H (`_AtH.ever_alive`: their creation undone,
    or never made) are gone for good: mark them, and add what they own to the fold
    (`_add_owned`), even entities with no row in the window (folded into commit 0 by an earlier
    compaction). An owner deleted at H is not gone: it folds to a marker and keeps what it owns.
    Images are never gone here: an image has no creation in the log."""
    at_h = _AtH(conn, h, active)
    owners = {t: [k for k in _maybe_dead(conn, t, h) if not at_h.ever_alive(t, k)]
              for t in OWNER_TABLES if t != FILES}
    _add_owned(conn, owners, into=('compact_keys', 'compact_gone'))


def _add_owned(conn, owners: dict, into) -> set[int]:
    """Mark `owners` ({table_id: [(k1, k2, k3)]}) in `temp.compact_gone`, then every entity
    they own, transitively, read from `entity_log` (every commit): a tag list's tags, a tag's tag
    rows, a property's rows, an image's subimages and values, an instance's or a subimage's
    values. `into` names the temp tables the owned keys go to (`compact_keys` too for a fold).

    A `tag` cell is not owned whole by the tag it holds (it may hold another one later): it goes
    to `compact_keys` only, and the fold decides from its state (`_fold`). Returns the ids of the
    tags marked."""
    pids = [r[0] for r in conn.execute(
        f"SELECT id FROM properties UNION SELECT k1 FROM entity_log WHERE table_id = {PROPERTIES}")]

    def add(where: str, params=(), gone: bool = True) -> None:
        for table in into:
            if gone or table != 'compact_gone':
                conn.execute(f"INSERT OR IGNORE INTO temp.{table} SELECT DISTINCT table_id, k1, k2, k3 "
                             f"FROM entity_log WHERE {where}", params)

    def mark(table_id, keys) -> None:
        conn.executemany("INSERT OR IGNORE INTO temp.compact_gone VALUES (?, ?, ?, ?)",
                         [(table_id, *k) for k in keys])

    def add_rows_of(dead_ids, table_ids) -> None:
        """The value or tag rows of dead instances, images or subimages (k2), per property."""
        _fill_dead(conn, dead_ids)
        for pid in pids:
            for t in table_ids:
                add("table_id = ? AND k1 = ? AND k2 IN (SELECT id FROM temp.compact_dead)", (t, pid))

    lists = [k[0] for k in owners.get(TAG_LISTS, ())]
    mark(TAG_LISTS, [(i, 0, 0) for i in lists])
    tags = {k[0] for k in owners.get(TAGS, ())}
    if lists:   # their tags go with them (a tag's list never changes; the tags log is small)
        _fill_dead(conn, lists)
        of_lists = f"table_id = {TAGS} AND json_extract(changes, '$.list_id') IN (SELECT id FROM temp.compact_dead)"
        tags.update(r[0] for r in conn.execute(f"SELECT DISTINCT k1 FROM entity_log WHERE {of_lists}"))
    mark(TAGS, [(i, 0, 0) for i in tags])
    if tags:
        _fill_dead(conn, tags)
        add("k3 IN (SELECT id FROM temp.compact_dead) AND k3 > 0")   # index entity_log_tag
        for pid in _tag_cell_properties(conn):
            for t in VALUE_TABLE_IDS:
                add("table_id = ? AND k1 = ? AND value IN (SELECT id FROM temp.compact_dead)", (t, pid),
                    gone=False)
    props = [k for k in owners.get(PROPERTIES, ())]
    mark(PROPERTIES, props)
    for k in props:
        for t in PROPERTY_ROW_TABLES:
            add("table_id = ? AND k1 = ?", (t, k[0]))
    images = [k[0] for k in owners.get(FILES, ())]
    mark(FILES, [(i, 0, 0) for i in images])
    subimages = set()
    if images:
        _fill_dead(conn, images)
        subimages.update(r[0] for r in conn.execute(
            f"SELECT DISTINCT k2 FROM entity_log WHERE table_id = {SUBIMAGES} "
            "AND k1 IN (SELECT id FROM temp.compact_dead)"))
        add(f"table_id = {SUBIMAGES} AND k1 IN (SELECT id FROM temp.compact_dead)")
        add_rows_of(images, (FILE_VALUES, FILE_TAG_VALUES))
    instances = list(owners.get(INSTANCES, ()))
    mark(INSTANCES, instances)
    add_rows_of([k[0] for k in instances], (INSTANCE_VALUES, INSTANCE_TAG_VALUES))
    dead_subimages = list(owners.get(SUBIMAGES, ()))
    mark(SUBIMAGES, dead_subimages)
    subimages.update(k[1] for k in dead_subimages)
    add_rows_of(subimages, (SUBIMAGE_VALUES, SUBIMAGE_TAG_VALUES))
    return tags


def _tag_cell_properties(conn) -> list[int]:
    """The `tag` properties of the lists of the tags in `temp.compact_dead`, alive or in the log:
    their cells may hold those tags."""
    lists = (f"SELECT json_extract(changes, '$.list_id') FROM entity_log WHERE table_id = {TAGS} "
             "AND k1 IN (SELECT id FROM temp.compact_dead) AND changes IS NOT NULL")
    return [r[0] for r in conn.execute(
        f"SELECT id FROM properties WHERE tag_list_id IN ({lists}) UNION "
        f"SELECT k1 FROM entity_log WHERE table_id = {PROPERTIES} AND "
        f"json_extract(changes, '$.tag_list_id') IN ({lists})")]


def _maybe_dead(conn, table_id: int, h: int) -> list[tuple]:
    """The keys of `table_id` in the fold that may be dead at H: those with a delete, or a row
    of an undone commit, at or below H. Every other key is alive at H by its own log, so this
    spares a log read per key of a large import."""
    return conn.execute(
        "SELECT DISTINCT k.k1, k.k2, k.k3 FROM temp.compact_keys k CROSS JOIN entity_log e "
        "ON e.table_id = k.table_id AND e.k1 = k.k1 AND e.k2 = k.k2 AND e.k3 = k.k3 "
        "CROSS JOIN commits c ON c.id = e.commit_id "
        "WHERE k.table_id = ? AND e.commit_id <= ? AND (e.op = ? OR c.active = 0)",
        (table_id, h, OP_DELETE)).fetchall()


def _fill_dead(conn, ids) -> None:
    conn.execute("DELETE FROM temp.compact_dead")
    conn.executemany("INSERT OR IGNORE INTO temp.compact_dead VALUES (?)", [(i,) for i in ids])


def end(conn) -> None:
    with _transaction(conn) as cur:
        base, h = cur.execute("SELECT horizon, pending FROM baseline").fetchone()
        if h is None:
            return
        left = cur.execute("SELECT 1 FROM entity_log WHERE commit_id > ? AND commit_id <= ? LIMIT 1",
                           (base, h)).fetchone()
        if left is not None:
            raise RuntimeError("compaction end: log rows are left below the horizon")
        cur.execute("DELETE FROM commits WHERE id > ? AND id <= ? AND id > 0", (base, h))
        cur.execute("UPDATE baseline SET horizon = ?, pending = NULL", (h,))


def _fold(cur, table_id: int, keys, h: int, active: dict) -> None:
    """Fold one batch of entities of a table (module doc)."""
    info = TABLES[table_id]
    cur.execute(_GONE_DDL)   # `_fold` also runs alone (tests)
    cur.execute("DELETE FROM temp.compact_batch")
    cur.executemany("INSERT INTO temp.compact_batch VALUES (?, ?, ?, ?)", [(table_id, *k) for k in keys])
    rows = cur.execute(
        "SELECT b.k1, b.k2, b.k3, e.commit_id, e.op, e.value, e.changes FROM temp.compact_batch b "
        "CROSS JOIN entity_log e ON e.table_id = b.table_id AND e.k1 = b.k1 AND e.k2 = b.k2 "
        "AND e.k3 = b.k3 WHERE e.commit_id <= ? ORDER BY b.k1, b.k2, b.k3, e.commit_id", (h,)).fetchall()
    gone = {tuple(r) for r in cur.execute(
        "SELECT g.k1, g.k2, g.k3 FROM temp.compact_batch b CROSS JOIN temp.compact_gone g "
        "ON g.table_id = b.table_id AND g.k1 = b.k1 AND g.k2 = b.k2 AND g.k3 = b.k3")}
    at_h = _AtH(cur, h, active)
    gone_tags = None
    out = []   # (key, op, state)
    for key, group in groupby(rows, key=lambda r: r[:3]):
        if key in gone:
            continue
        state, last = _fold_at_h(info, [(op, v, c) for _k1, _k2, _k3, cid, op, v, c in group if active.get(cid)])
        if table_id == FILES:
            if state is None and last is not None:   # purged at H: its purge row stays
                out.append((key, OP_DELETE, last))
            continue   # an alive image needs no log row: its `files` row is its state
        if state is not None:
            if table_id in VALUE_TABLE_IDS and at_h.dtype(key[0]) == codec.TAG:
                if gone_tags is None:
                    gone_tags = {r[0] for r in cur.execute(
                        f"SELECT k1 FROM temp.compact_gone WHERE table_id = {TAGS}")}
                if state in gone_tags:   # a `tag` cell holding a tag that never existed
                    continue
            out.append((key, OP_CREATE, state))
        elif last is not None and info.log is LogKind.CHANGES:
            out.append((key, OP_DELETE, last))   # the marker of a deleted object
    cur.executemany("DELETE FROM entity_log WHERE table_id = ? AND k1 = ? AND k2 = ? AND k3 = ? "
                    "AND commit_id <= ?", [(table_id, *k, h) for k in keys])
    _erase_gone(cur, table_id, h)
    if table_id in VALUE_TABLE_IDS or table_id in TAG_TABLE_IDS:
        _drop_hidden(cur, table_id, set(keys) - {k for k, _op, _s in out})
    cur.executemany("INSERT INTO entity_log (table_id, k1, k2, k3, commit_id, op, value, changes) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [_baseline_row(table_id, info, *r) for r in out])


def _fold_at_h(info, rows) -> tuple:
    """`(state, last)`: the entity's state after its active rows (the resolver's fold), and its
    last alive state (None if it never was alive)."""
    state = last = None
    for op, value, changes in rows:
        if info.table == 'files':   # an image's rows carry its hash and size, whatever the op
            state = None if op == OP_DELETE else json.loads(changes)
            last = json.loads(changes)
            continue
        if op == OP_DELETE and changes is not None:   # a marker: the state it was deleted in
            last = fold_step(info, None, OP_CREATE, None, changes)
        state = fold_step(info, state, op, value, changes)
        if state is not None:
            last = state
    return state, last


def _baseline_row(table_id: int, info, key, op: int, state) -> tuple:
    if info.log is LogKind.VALUE:
        return (table_id, *key, 0, op, state, None)
    if info.log is LogKind.TAG_ROW:   # the weight, NULL for multi_tags
        return (table_id, *key, 0, op, state[0], None)
    # every logged column (rule 11); a marker (op 3) holds the last state
    return (table_id, *key, 0, op, None, json.dumps(state, separators=(',', ':'), ensure_ascii=False))


def _erase_gone(cur, table_id: int, h: int) -> None:
    """The rows above H of the batch's entities gone for good (`_add_owned_keys`): dead forever,
    they are erased too. A commit above H left with no log row goes with them, unless it is an
    open plugin commit (its apply then finds no row and drops it)."""
    gone = cur.execute(
        "SELECT g.k1, g.k2, g.k3 FROM temp.compact_batch b CROSS JOIN temp.compact_gone g "
        "ON g.table_id = b.table_id AND g.k1 = b.k1 AND g.k2 = b.k2 AND g.k3 = b.k3").fetchall()
    commits = set()
    for k in gone:
        where = "table_id = ? AND k1 = ? AND k2 = ? AND k3 = ? AND commit_id > ?"
        commits.update(r[0] for r in cur.execute(f"SELECT commit_id FROM entity_log WHERE {where}",
                                                 (table_id, *k, h)))
        cur.execute(f"DELETE FROM entity_log WHERE {where}", (table_id, *k, h))
    _drop_empty_commits(cur, commits)


def _drop_empty_commits(cur, commits) -> None:
    cur.executemany(
        f"DELETE FROM commits WHERE id = ? AND id > 0 AND undoable <> {UNDOABLE_OPEN} "
        "AND NOT EXISTS (SELECT 1 FROM entity_log WHERE commit_id = ?)",
        [(c, c) for c in commits])


def _drop_hidden(cur, table_id: int, erased) -> None:
    """The hidden rows (01 §3: of a dead tag) of cells erased by a fold: with no log row left,
    they must not show again if their tag comes back. A row that is visible stays: it resolves
    from its rows above H."""
    if not erased:
        return
    info = TABLES[table_id]
    where = ' AND '.join(f"{c} = ?" for c in info.keys)
    n = len(info.keys)
    tag_col = 'tag_id' if table_id in TAG_TABLE_IDS else 'value'
    if table_id in TAG_TABLE_IDS:
        hidden, keys = hidden_cells(table_id, None), [k[:n] for k in erased]
    else:
        tag_pids = {r[0] for r in cur.execute("SELECT id FROM properties WHERE dtype = ?", (codec.TAG,))}
        hidden, keys = hidden_cells(table_id, codec.TAG), [k[:n] for k in erased if k[0] in tag_pids]
    # as a vacuum does: the tag is marked, so that if it comes back the rows the log still
    # holds above H are rebuilt (Resolver._tags_changed)
    for key in keys:
        row = cur.execute(f"DELETE FROM {info.table} WHERE {where} AND {hidden} RETURNING {tag_col}",
                          key).fetchone()
        if row is not None:
            cur.execute("INSERT OR IGNORE INTO vacuumed_tags (tag_id) VALUES (?)", row)


class _AtH:
    """States at H, read from the log (commit 0 and the active commits up to H)."""

    def __init__(self, cur, h: int, active: dict):
        self.cur = cur
        self.h = h
        self.active = active
        self._history = {}

    def history(self, table_id: int, key: tuple) -> tuple:
        """`(state, last)` at H (`_fold_at_h`)."""
        k = (table_id, *key)
        if k not in self._history:
            rows = self.cur.execute(
                "SELECT commit_id, op, value, changes FROM entity_log WHERE table_id = ? AND k1 = ? "
                "AND k2 = ? AND k3 = ? AND commit_id <= ? ORDER BY commit_id", (table_id, *key, self.h))
            self._history[k] = _fold_at_h(TABLES[table_id], [(op, v, c) for cid, op, v, c in rows
                                                            if self.active.get(cid)])
        return self._history[k]

    def ever_alive(self, table_id: int, key: tuple) -> bool:
        """Whether the entity was alive at some point up to H: alive or deleted, not never created."""
        return self.history(table_id, key)[1] is not None

    def dtype(self, pid: int):
        """The property's dtype at H, or its last one if it is deleted."""
        last = self.history(PROPERTIES, (pid, 0, 0))[1]
        return None if last is None else last['dtype']


def erase_deleted(conn, keys=None, on_purged=None) -> int:
    """Delete permanently the objects a compaction kept as deleted (a commit-0 op 3 row, the
    marker), with everything they own: their log rows in every commit, and the media of their
    images. Their ids are then unknown to data.db: a create may use them again, and starts
    empty. `keys`: the `(table_id, k1, k2, k3)` of the markers to erase, default all of them.
    `on_purged(sha1s)` gets the hex sha1s of the images erased. Returns the number of objects
    erased.

    Not undoable, and no commit. Readers see no change: the objects were already dead. A `tag`
    cell that held an erased tag is cleared in every row that held it (its hidden row goes with
    the vacuum). A soft reference to an erased group or tag (`property_group_id`, `parents`)
    stays in its holder's row, as for a deleted one."""
    if baseline(conn)[1] is not None:
        raise RuntimeError("a compaction is pending: resume it first")
    for ddl in (_DEAD_DDL, _GONE_DDL):
        conn.execute(ddl)
    with _transaction(conn) as cur:
        markers = cur.execute(
            "SELECT table_id, k1, k2, k3 FROM entity_log WHERE commit_id = 0 AND op = ? AND table_id IN "
            f"({', '.join(str(t) for t in (*_OBJECT_TABLES, FILES))})", (OP_DELETE,)).fetchall()
        if keys is not None:
            wanted = {tuple(k) for k in keys}
            markers = [m for m in markers if tuple(m) in wanted]
        if not markers:
            return 0
        cur.execute("DELETE FROM temp.compact_gone")
        for m in markers:
            cur.execute("INSERT OR IGNORE INTO temp.compact_gone VALUES (?, ?, ?, ?)", m)
        owners = {}
        for t, *k in markers:
            if t in OWNER_TABLES:
                owners.setdefault(t, []).append(tuple(k))
        tags = _add_owned(cur, owners, into=('compact_gone',))
        hashes = [json.loads(c)['hash'] for (c,) in cur.execute(
            "SELECT e.changes FROM entity_log e JOIN temp.compact_gone g ON g.table_id = e.table_id "
            f"AND g.k1 = e.k1 WHERE e.table_id = {FILES} AND e.commit_id = 0")]
        if tags:   # the `tag` cells holding them: cleared (a commit-0 row is dropped)
            _fill_dead(cur, tags)
            for pid in _tag_cell_properties(cur):
                for t in VALUE_TABLE_IDS:
                    held = "table_id = ? AND k1 = ? AND value IN (SELECT id FROM temp.compact_dead)"
                    cur.execute(f"DELETE FROM entity_log WHERE {held} AND commit_id = 0", (t, pid))
                    cur.execute(f"UPDATE entity_log SET op = ?, value = NULL WHERE {held}", (OP_DELETE, t, pid))
        gone_rows = ("FROM entity_log WHERE (table_id, k1, k2, k3) IN "
                     "(SELECT table_id, k1, k2, k3 FROM temp.compact_gone)")
        commits = {r[0] for r in cur.execute(f"SELECT DISTINCT commit_id {gone_rows}")}
        cur.execute(f"DELETE {gone_rows}")
        _drop_empty_commits(cur, commits)
        sha1s = [codec.hex_from_hash(bytes.fromhex(hx)) for hx in sorted(set(hashes))
                 if not cur.execute("SELECT 1 FROM files WHERE hash = ?", (bytes.fromhex(hx),)).fetchone()
                 and not cur.execute(f"SELECT 1 FROM entity_log WHERE {BY_HASH} = ? LIMIT 1",
                                     (hx,)).fetchone()]
    vacuum(conn)
    if tags:   # erased, not vacuumed: nothing to rebuild if the id is used again
        conn.executemany("DELETE FROM vacuumed_tags WHERE tag_id = ?", [(t,) for t in tags])
        conn.commit()
    if sha1s and on_purged is not None:
        on_purged(sha1s)
    return len(markers)


# The tables of objects, which a compaction keeps as markers when deleted (`_fold`).
_OBJECT_TABLES = tuple(t for t, info in TABLES.items() if info.log is LogKind.CHANGES)
