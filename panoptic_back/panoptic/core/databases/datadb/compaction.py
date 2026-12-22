"""Compaction of data.db (layout §7 writer rule 11): fold the history up to a horizon H
into the baseline: every log row at or below `baseline.horizon`, at most one per entity, in
commit 0 or in a frozen commit (`undoable = 0`, kept because it still holds such rows).
Compaction shortens the history; it does not erase what was
deleted. Erasing is `erase_deleted`, an explicit call.

- **Horizon.** H is lowered below the first commit of any group that also has commits above
  it (no partial undo) and below the open commits the caller names (the write groups still
  writing).
- **One write transaction** (`BEGIN IMMEDIATE`) holds the whole compaction: fold, end, and
  the erases and cascade of the fold. A crash or an error rolls it all back; there is no
  half-done state and nothing to resume. Readers keep reading (WAL); writers wait.
- **Fold**, every entity in batches of `batch_size` keys. Each entity with log rows in
  (`baseline.horizon`, H] is resolved from its rows at or below H (the active commits, the
  baseline included), and those rows are replaced by at most one row under commit 0:
  - alive at H: op 1 holding its whole state;
  - **deleted** at H (alive once, then deleted): op 3 holding its last state, the *marker*. The
    object stays known: its id cannot be created again (the writer refuses a create on an id
    with log rows), the CSV import reports it as deleted, and what it owns stays too, folded
    like any row and hidden by the resolver's dead-owner rule;
  - a value cleared, or a tag removed from a cell: nothing (an empty cell is no object);
  - **never created** at H (its creation undone): nothing, and its row is removed (an erase:
    `_remove_rows`). Nothing can bring it back, so what it owns goes with it (`_add_owned_keys`),
    rows above H included (`_erase_gone`).
  Owned entities fold before their owners (`FOLD_ORDER`): an owner keeps its log rows until what
  it owns is folded. An entity whose only row up to H is an active create, and that is not
  erased, is folded already (`_fold_trivial`): its row stays where it is, and nothing is
  written for it but an object's create completed to every field. Python reads and folds only
  the entities with a history.
- **Contents** fold like any object: alive at H, one op 1 row; deleted, a marker that keeps
  its values and subcontents (it stays known; `erase_deleted` erases it). One whose
  creation was undone is erased like any never-created object: no marker, its row removed (the
  hash is free), its id in the result's `content_ids`; the same picture scanned again gets a new id.
- **End**, in the same transaction: the commits in (`baseline.horizon`, H] left with no log
  row are deleted, the others frozen (`_end_window`), then
  `baseline.horizon = H` (`pending` stays NULL; a file of the old batched compaction holding
  one is folded up to it by the next `compact`).
- **Hidden rows** (layout §3): a cell erased because its tag never existed at H loses its hidden
  row in the same batch (else it would show again with no log behind it), and the compaction
  ends with a `vacuum` of the other hidden rows (the log keeps them).
- **Unused contents** (`erase_unused_contents`): after the end, the alive root contents nothing
  uses or remembers (no file, instance, value or subcontent, no log row above the horizon, and not
  kept by the caller) are erased: an erase, like `erase_deleted`, not a delete.
  A subcontent is never unused: its zone is kept for itself.

A fold changes how no entity resolves, but its erases may remove or rewrite rows readers see
(a holder erased by reference, an emptied instance): then the transaction takes a sequence and
raises `erasure.horizon` to it before it commits (`_reset`; every erase path does the same), so
delta clients older than it reload. An erase of rows already dead takes none: it raises the horizon
to the sequence of their deletes. Every erase that removes or rewrites log or commit rows moves
`erasure.count` (`_rewrote`). The unused-content sweep is an ordinary write after it. Folding
an entity twice changes nothing.

`erase_deleted` erases every object deleted now (a compaction's marker, or an op 3 still
undoable): their log rows in every commit, what they own (a content's subcontents too, down
the tree), what refers to them (`_REF_RULES`: erased with them, or the reference stripped from
every log row). Every erase path (fold of a never-created
object, `erase_deleted`, `erase_commit`) does this: no undo, redo or flip brings back an erased
object or a reference to it. Their rows are removed with what hangs on them
(values, tag cells, zones, `hidden_links`): their keys are free, and their ids are not handed out
again only because the AUTOINCREMENT counters never go back. The same picture scanned again
gets a new id. `erase_commit` erases one commit, and re-resolves what it had
logged; it never revives what the commit deleted (that is erased with it).

Every erase returns the ids of the contents whose rows went (`Compacted`, `Erased`,
`erase_unused_contents`). This module touches data.db only: what other files keep for those
contents is the caller's to drop.

Terms: a *delete* is an op 3 in a commit, undoable, the object keeps its id and its history;
an *erase* forgets: it removes rows and log rows for good, outside commits.
"""
import json
from contextlib import contextmanager
from dataclasses import dataclass
from itertools import groupby

from panoptic_datadb import codec
from panoptic_datadb.resolver import PROPERTY_ROW_TABLES, ROW_OWNER, Resolver, _to_column, fold_at_h, fold_step
from panoptic_datadb.schema import write_transaction
from panoptic.core.databases.datadb.vacuum import vacuum
from panoptic_datadb.table_ids import (
    FILES, FILE_SOURCES, FOLDERS, CONTENTS, CONTENT_TAG_VALUES,
    CONTENT_VALUES, INSTANCES, INSTANCE_TAG_VALUES, INSTANCE_VALUES, LogKind, MODE_FILE, OP_CREATE, OP_DELETE, OP_UPDATE,
    PROPERTIES, PROPERTY_GROUPS, TABLES, TAGS, TAG_LISTS, TAG_TABLE_IDS, VALUE_TABLE_IDS,
    hidden_cells,
)

# The rows an owner owns before the owner (the reverse of the resolver's order): an owner's
# log rows stay until the rows it owns are folded, so `_add_owned_keys` finds them again after
# a crash.
FOLD_ORDER = (INSTANCE_TAG_VALUES, CONTENT_TAG_VALUES, INSTANCE_VALUES, CONTENT_VALUES,
              INSTANCES, FILES, FOLDERS, FILE_SOURCES, CONTENTS,
              TAGS, PROPERTIES, PROPERTY_GROUPS, TAG_LISTS)

# The objects others own rows of or refer to (layout §3, table ids): what `_add_gone` follows.
OWNER_TABLES = (TAG_LISTS, TAGS, PROPERTIES, PROPERTY_GROUPS, CONTENTS, INSTANCES,
                FILE_SOURCES, FOLDERS, FILES)

BATCH = 5000   # entities per fold transaction

_KEYS_DDL = ("CREATE TEMP TABLE IF NOT EXISTS compact_keys (table_id INTEGER NOT NULL, "
             "k1 INTEGER NOT NULL, k2 INTEGER NOT NULL, k3 INTEGER NOT NULL, "
             "PRIMARY KEY (table_id, k1, k2, k3)) WITHOUT ROWID")
_BATCH_DDL = _KEYS_DDL.replace('compact_keys', 'compact_batch')
_DEAD_DDL = "CREATE TEMP TABLE IF NOT EXISTS compact_dead (id INTEGER PRIMARY KEY)"
# The keys of entities gone for good: an owner that never existed at H (a fold) or an erased
# object (`erase_deleted`), and everything they own. Every log row of theirs is erased.
_GONE_DDL = _KEYS_DDL.replace('compact_keys', 'compact_gone')
# The ids of the contents a fold erased (never created at H), for the result's `content_ids`.
_ERASED_DDL = "CREATE TEMP TABLE IF NOT EXISTS compact_erased (id INTEGER PRIMARY KEY)"
# What the clients cannot get from the delta once an erase is done, one row per case:
# - NULL: the erase removed or rewrote a row readers see (an alive holder erased by reference, an
#   unused content, a reference cleared in an alive row). No dead row tells it: the erase takes a
#   sequence and every client older than it reloads;
# - a sequence S: the erase removed a dead row (or a trace of a dead cell) stamped S. A client at S
#   or later has seen that delete; one below S reloads.
# `_reset` raises `erasure.horizon` accordingly.
_VISIBLE_DDL = "CREATE TEMP TABLE IF NOT EXISTS erase_visible (sequence INTEGER)"


@contextmanager
def _transaction(conn):
    """A write transaction that takes no sequence unless the erase changes what readers see
    (`_reset`)."""
    if conn.in_transaction:
        raise RuntimeError("compaction: a transaction is already open on this connection")
    conn.execute(_VISIBLE_DDL)
    cur = conn.cursor()
    cur.execute("BEGIN IMMEDIATE")
    try:
        cur.execute("DELETE FROM temp.erase_visible")
        yield cur
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")
    finally:
        cur.close()


def _visible(cur) -> None:
    """An erase changed a row readers see (`_VISIBLE_DDL`)."""
    cur.execute(_VISIBLE_DDL)
    cur.execute("INSERT INTO temp.erase_visible VALUES (NULL)")


def _unseen(cur, sequence: int | None) -> None:
    """An erase removed what told the delta of a delete stamped `sequence` (`_VISIBLE_DDL`)."""
    if sequence is not None:
        cur.execute(_VISIBLE_DDL)
        cur.execute("INSERT INTO temp.erase_visible VALUES (?)", (sequence,))


def _reset(cur, seq: int | None = None) -> int | None:
    """Inside the erase's transaction, before its commit: raise `erasure.horizon` to what the
    delta can no longer tell (`_VISIBLE_DDL`). If the erase changed a row readers see, that is a
    new sequence (or `seq`, the write's own), returned; else the highest sequence of the dead rows
    it removed, and no sequence is taken. A client whose last sequence is below the horizon
    reloads. Written in the erase's transaction, so no client can catch up past it without the
    reset."""
    cur.execute(_VISIBLE_DDL)
    rows, visible, dead = cur.execute(
        "SELECT COUNT(*), COUNT(*) - COUNT(sequence), MAX(sequence) FROM temp.erase_visible").fetchone()
    if not rows:
        return None
    cur.execute("DELETE FROM temp.erase_visible")
    if not visible:
        cur.execute("UPDATE erasure SET horizon = MAX(horizon, ?)", (dead,))
        return None
    if seq is None:
        seq = cur.execute("UPDATE sequence SET id = id + 1 RETURNING id").fetchall()[0][0]
    cur.execute("UPDATE erasure SET horizon = MAX(horizon, ?)", (seq,))
    return seq


def _rewrote(cur) -> None:
    """Inside the erase's transaction: it removed or rewrote `entity_log` or `commits` rows,
    so `erasure.count` moves (a follower knows the history changed). Takes no sequence."""
    cur.execute("UPDATE erasure SET count = count + 1")


def baseline(conn) -> tuple[int, int | None]:
    """`(horizon, pending)` of the baseline row (`pending` is NULL: only files written by the
    old batched compaction may hold one, folded by the next `compact`)."""
    return conn.execute("SELECT horizon, pending FROM baseline").fetchone()


def effective_horizon(conn, horizon: int, open_commits=()) -> int:
    """The horizon actually folded: at most the last commit, below every open commit, and
    lowered until no group has commits on both sides."""
    last = conn.execute("SELECT COALESCE(MAX(id), 0) FROM commits").fetchone()[0]
    h = min(horizon, last)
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


@dataclass(frozen=True)
class Compacted:
    """A compaction that folded: the horizon it folded up to, and the ids of the contents it
    erased (folded never-created ones, then the unused ones), in id order."""
    horizon: int
    content_ids: tuple[int, ...] = ()


@dataclass(frozen=True)
class Erased:
    """An erase that ran: `count` objects erased (`erase_deleted`; 1, the commit, for
    `erase_commit`), and the ids of every content whose row went with them, in id order."""
    count: int
    content_ids: tuple[int, ...] = ()


def compact(conn, horizon: int, open_commits=(), batch_size: int = BATCH,
            keep_content_ids=()) -> Compacted | None:
    """Fold the history up to `horizon` (lowered by `effective_horizon`) into the baseline, in ONE
    write transaction: a crash or an error rolls it all back, there is no half-done state.
    Readers keep reading (WAL); writers wait. Returns the horizon folded and the contents erased
    (`Compacted`), or None when there is nothing to fold. `open_commits` is a list, or a
    callable read inside the transaction (a unit that starts writing later commits).
    `keep_content_ids` are contents the app still needs. Moves `erasure` (`_reset`, `_rewrote`).
    `batch_size` only bounds the keys `_fold` reads at once."""
    for ddl in (_KEYS_DDL, _BATCH_DDL, _DEAD_DDL, _GONE_DDL, _ERASED_DDL):
        conn.execute(ddl)
    conn.execute("DELETE FROM temp.compact_erased")
    with _transaction(conn) as cur:
        base, pending = cur.execute("SELECT horizon, pending FROM baseline").fetchone()
        h = effective_horizon(conn, horizon, open_commits() if callable(open_commits) else open_commits)
        if pending is not None:   # left by the old batched compaction: its commits are frozen
            h = max(h, pending)
        if h <= base:
            return None
        active = dict(conn.execute("SELECT id, active FROM commits WHERE id <= ?", (h,)))
        _fold_all(conn, cur, h, base, active, batch_size)
        left = cur.execute("SELECT 1 FROM entity_log e CROSS JOIN commits c ON c.id = e.commit_id "
                           "WHERE e.commit_id > ? AND e.commit_id <= ? AND c.active = 0 LIMIT 1",
                           (base, h)).fetchone()
        if left is not None:
            raise RuntimeError("compaction: log rows of undone commits are left below the horizon")
        _end_window(cur, base, h)
        cur.execute("UPDATE baseline SET horizon = ?, pending = NULL", (h,))
        _rewrote(cur)
        _reset(cur)
        folded = [r[0] for r in cur.execute("SELECT id FROM temp.compact_erased ORDER BY id")]
        cur.execute("DELETE FROM temp.compact_erased")
    unused = erase_unused_contents(conn, keep_content_ids)
    vacuum(conn)
    return Compacted(h, tuple(sorted(set(folded) | set(unused))))


def _end_window(cur, base: int, h: int) -> None:
    """The commits of (base, H] after the fold: those left with no log row go; the others hold
    baseline rows left in place (`_fold_trivial`) and are frozen: active for good, never undone
    or redone, in no group (a group never straddles H: `effective_horizon`)."""
    cur.execute("DELETE FROM commits WHERE id > ? AND id <= ? AND id > 0 "
                "AND NOT EXISTS (SELECT 1 FROM entity_log WHERE commit_id = commits.id)", (base, h))
    cur.execute("UPDATE commits SET undoable = 0, redoable = 0, group_id = NULL "
                "WHERE id > ? AND id <= ? AND id > 0", (base, h))


def erase_unused_contents(conn, keep_content_ids=()) -> list[int]:
    """Erase the alive contents nothing uses or remembers (`_erasable_contents`): a content whose
    path changed to another content stays alive with no path, and nothing else would remove
    it. An erase, not a delete: its log rows (all in the baseline) and its
    row go (the hash is free; the counter never hands the id out again). `keep_content_ids` are
    contents the app still needs (the old contents of open pending changes in project.db): they
    stay. The rows were alive: `_reset`; log rows go: `_rewrote`. Returns the ids erased."""
    keep = frozenset(keep_content_ids)
    # a read first: most compactions find nothing, and then take no sequence
    if not _erasable_contents(conn, keep):
        return []
    conn.execute(_VISIBLE_DDL)
    with write_transaction(conn) as (cur, seq):
        cur.execute("DELETE FROM temp.erase_visible")
        gone = _erasable_contents(cur, keep)
        ids = [(i,) for i, _h in gone]
        # the row goes (`_remove_rows`): the hash is free, the counter keeps the id
        _remove_rows(cur, CONTENTS, [i for (i,) in ids], dead_only=False)
        cur.executemany(f"DELETE FROM entity_log WHERE table_id = {CONTENTS} AND k1 = ?", ids)
        _rewrote(cur)
        _reset(cur, seq)
    return [i for i, _h in gone]


def _erasable_contents(cur, keep=frozenset()) -> list[tuple]:
    """`(id, hash)` of the alive root contents nothing uses or remembers: not in `keep`, no file
    and no instance names them, their own log rows are all in the baseline (no commit can be undone
    or redone on them), no subcontent is registered on them, and no value, file or instance
    log row is theirs or names them (an undone import a redo may bring back). A content holding
    values is kept, so a later scan of the same picture finds them. Subcontents (no hash) are
    never unused."""
    candidates = {i: bytes(h) for i, h in cur.execute(
        "SELECT c.id, c.hash FROM contents c "
        "WHERE c.hash IS NOT NULL AND c.deleted = 0 "
        "AND NOT EXISTS (SELECT 1 FROM files f WHERE f.content_id = c.id AND f.deleted = 0) "
        "AND NOT EXISTS (SELECT 1 FROM instance_files i WHERE i.content_id = c.id) "
        "AND NOT EXISTS (SELECT 1 FROM entity_log e WHERE e.table_id = ? AND e.k1 = c.id "
        "AND e.commit_id > (SELECT horizon FROM baseline)) "
        "AND NOT EXISTS (SELECT 1 FROM content_zones z WHERE z.parent_id = c.id)",
        (CONTENTS,)) if i not in keep}
    if not candidates:
        return []
    file_pids = [r[0] for r in cur.execute(
        "SELECT id FROM properties WHERE mode = ? UNION SELECT k1 FROM entity_log "
        f"WHERE table_id = {PROPERTIES} AND json_extract(changes, '$.mode') = ?  -- any row",
        (MODE_FILE, MODE_FILE))]
    for i in list(candidates):
        if any(cur.execute("SELECT 1 FROM entity_log WHERE table_id = ? AND k1 = ? AND k2 = ? LIMIT 1",
                           (t, pid, i)).fetchone() for pid in file_pids for t in (CONTENT_VALUES, CONTENT_TAG_VALUES)):
            del candidates[i]
    if not candidates:
        return []
    # one JSON pass over the path and instance log (small next to the value log)
    named = {r[0] for r in cur.execute(
        "SELECT json_extract(changes, '$.content_id') FROM entity_log WHERE table_id = ? AND changes IS NOT NULL",
        (FILES,))}
    named.update(r[0] for r in cur.execute(
        "SELECT json_extract(j.value, '$[0]') FROM entity_log e, json_each(e.changes, '$.contents') j "
        "WHERE e.table_id = ? AND e.changes IS NOT NULL", (INSTANCES,)))
    return sorted((i, h) for i, h in candidates.items() if i not in named)


def _fold_all(conn, cur, h: int, base: int, active: dict, batch_size: int) -> None:
    """Fold every entity with log rows in (base, H], owned rows first (`FOLD_ORDER`), inside
    `compact`'s transaction. One pass: the keys and the entities gone for good are known before
    any fold, and the rows `_fold_trivial` keeps stay in the window."""
    conn.execute("DELETE FROM temp.compact_keys")
    conn.execute("DELETE FROM temp.compact_gone")
    conn.execute("INSERT OR IGNORE INTO temp.compact_keys SELECT table_id, k1, k2, k3 "
                 "FROM entity_log WHERE commit_id > ? AND commit_id <= ?", (base, h))
    if conn.execute("SELECT 1 FROM temp.compact_keys LIMIT 1").fetchone() is None:
        return
    _add_owned_keys(conn, h, active)
    _strip_references(cur)
    _fold_trivial(cur, base, h)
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


_TRIVIAL_DDL = ("CREATE TEMP TABLE IF NOT EXISTS compact_trivial (table_id INTEGER NOT NULL, "
                "k1 INTEGER NOT NULL, k2 INTEGER NOT NULL, k3 INTEGER NOT NULL, commit_id INTEGER NOT NULL, "
                "PRIMARY KEY (table_id, k1, k2, k3)) WITHOUT ROWID")


def _fold_trivial(cur, base: int, h: int) -> None:
    """The entities whose only row up to H is a create in an active commit of the window, not
    erased, are folded already: that row stays where it is, as their baseline row (its commit
    is frozen at the end, `_end_window`). An object's create gets its `changes` rewritten to
    every logged field (NULL when the create does not set it), as `_fold` writes it, unless it
    holds them already. They leave the fold keys, so `_fold` reads, folds and rewrites only the
    rest: most entities of an import are such. A value cell keeps the slow path when its value
    is NULL (no value: it folds to nothing) or names an erased tag (`_fold` decides from the
    property's dtype)."""
    values = ', '.join(str(t) for t in VALUE_TABLE_IDS)
    same = "x.table_id = e.table_id AND x.k1 = e.k1 AND x.k2 = e.k2 AND x.k3 = e.k3"
    cur.execute(_TRIVIAL_DDL)
    cur.execute("DELETE FROM temp.compact_trivial")
    # one ordered pass over the log (its primary key order): a key with one row up to H
    cur.execute(
        "INSERT INTO temp.compact_trivial SELECT e.table_id, e.k1, e.k2, e.k3, e.commit_id FROM ("
        "  SELECT table_id, k1, k2, k3, commit_id, op, value FROM entity_log WHERE commit_id <= ? "
        "  GROUP BY table_id, k1, k2, k3 HAVING COUNT(*) = 1) e "
        "WHERE e.commit_id > ? AND e.op = ? "
        "AND (SELECT active FROM commits WHERE id = e.commit_id) = 1 "
        f"AND NOT EXISTS (SELECT 1 FROM temp.compact_gone x WHERE {same}) "
        f"AND (e.table_id NOT IN ({values}) OR (e.value IS NOT NULL AND e.value NOT IN "
        f"(SELECT k1 FROM temp.compact_gone WHERE table_id = {TAGS})))",
        (h, base, OP_CREATE))
    kept = ("(table_id, k1, k2, k3, commit_id) IN "
            "(SELECT table_id, k1, k2, k3, commit_id FROM temp.compact_trivial WHERE table_id = ?)")
    for table_id, info in TABLES.items():
        if info.log is LogKind.CHANGES:
            # json_object keeps a `->` result as JSON (a list stays a list); a missing field is null
            state = "json_object(" + ", ".join(f"'{f}', changes -> '$.\"{f}\"'" for f in info.fields) + ")"
            cur.execute(f"UPDATE entity_log SET changes = {state} WHERE {kept} AND changes IS NOT {state}",
                        (table_id,))
    # the fold keys left: copied out and back (cheaper than deleting most of them one by one)
    cur.execute("DELETE FROM temp.compact_batch")
    cur.execute("INSERT INTO temp.compact_batch SELECT * FROM temp.compact_keys k WHERE NOT EXISTS "
                "(SELECT 1 FROM temp.compact_trivial t WHERE t.table_id = k.table_id AND t.k1 = k.k1 "
                "AND t.k2 = k.k2 AND t.k3 = k.k3)")
    cur.execute("DELETE FROM temp.compact_keys")
    cur.execute("INSERT INTO temp.compact_keys SELECT * FROM temp.compact_batch")
    cur.execute("DELETE FROM temp.compact_batch")
    cur.execute("DELETE FROM temp.compact_trivial")


def _add_owned_keys(conn, h: int, active: dict) -> None:
    """The owners of the fold that never existed at H (`_AtH.ever_alive`: their creation undone,
    or never made) are gone for good: mark them, and add what they own to the fold
    (`_add_owned`), even entities with no row in the window (folded into the baseline by an earlier
    compaction). An owner deleted at H is not gone: it folds to a marker and keeps what it owns.
    A content is no exception: one never created at H is erased (`_fold` removes its row), so the same picture scanned again gets a new id."""
    at_h = _AtH(conn, h, active)
    owners = {t: [k for k in _maybe_dead(conn, t, h) if not at_h.ever_alive(t, k)]
              for t in OWNER_TABLES}
    _add_gone(conn, {t: ks for t, ks in owners.items() if ks}, into=('compact_keys', 'compact_gone'))


def _add_owned(conn, owners: dict, into) -> set[int]:
    """Mark `owners` ({table_id: [(k1, k2, k3)]}) in `temp.compact_gone`, then every entity
    they own, transitively, read from `entity_log` (every commit): a tag list's tags, a tag's tag
    rows, a property's rows, a content's subcontents (down the tree, from the register
    `content_zones`) and values, an instance's values. `into` names the temp tables the owned keys go to (`compact_keys` too for a fold).

    A `tag` cell is not owned whole by the tag it holds (it may hold another one later): it goes
    to `compact_keys` only, and the fold decides from its state (`_fold`). Returns the ids of the
    tags marked."""
    pids = [r[0] for r in conn.execute(
        f"SELECT id FROM properties UNION SELECT k1 FROM entity_log WHERE table_id = {PROPERTIES}"
        "  -- any row")]

    def add(where: str, params=(), gone: bool = True) -> None:
        for table in into:
            if gone or table != 'compact_gone':
                conn.execute(f"INSERT OR IGNORE INTO temp.{table} SELECT DISTINCT table_id, k1, k2, k3 "
                             f"FROM entity_log WHERE {where}", params)

    def mark(table_id, keys) -> None:
        conn.executemany("INSERT OR IGNORE INTO temp.compact_gone VALUES (?, ?, ?, ?)",
                         [(table_id, *k) for k in keys])

    for t, ks in owners.items():
        mark(t, ks)

    def add_rows_of(dead_ids, table_ids) -> None:
        """The value or tag rows of dead instances or contents (k2), per property."""
        _fill_dead(conn, dead_ids)
        if len(dead_ids) > SCAN_ROWS_OVER:   # many owners: one pass per table beats a probe per owner
            for t in table_ids:
                add("table_id = ? AND k2 IN (SELECT id FROM temp.compact_dead)", (t,))
            return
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
    contents = set(k[0] for k in owners.get(CONTENTS, ()))
    frontier = set(contents)
    while frontier:   # the subcontents, down the tree
        _fill_dead(conn, frontier)
        frontier = {r[0] for r in conn.execute(
            "SELECT content_id FROM content_zones WHERE parent_id IN (SELECT id FROM temp.compact_dead)")} - contents
        contents |= frontier
    mark(CONTENTS, [(i, 0, 0) for i in sorted(contents)])
    if contents:
        add_rows_of(contents, (CONTENT_VALUES, CONTENT_TAG_VALUES))
    instances = list(owners.get(INSTANCES, ()))
    mark(INSTANCES, instances)
    add_rows_of([k[0] for k in instances], (INSTANCE_VALUES, INSTANCE_TAG_VALUES))
    return tags


# ---------------------------------------------------------------------------------------------
# erase by reference: what refers to an erased object is erased with it, or forgets it

# The logged reference fields (writer `_REFERENCES`; `contents.parent_id` is the register
# `content_zones`, followed by `_add_owned`), and what an erase does to a holder that names an
# erased target in its row or in any of its log rows:
# - 'erase': the field never changes, so the holder cannot exist without its target: erased.
# - 'move': a location. The holder is erased when its row (alive or dead) names the target, or
#   it has no row. Otherwise it was moved away: its log rows forget the target
#   (`_strip_references`), so no undo or redo moves it back.
# - 'soft': a reference readers hide when its target is dead (a property's group; its tag list,
#   which may die while the property lives). The holder stays; the reference is cleared (NULL)
#   in its row and its log rows.
# `tags.parents` (soft, a list) and `instances.contents` (pairs) are handled apart.
_REF_RULES = (
    (FOLDERS, 'source_id', FILE_SOURCES, 'erase'),
    (TAGS, 'list_id', TAG_LISTS, 'erase'),
    (PROPERTIES, 'tag_list_id', TAG_LISTS, 'soft'),
    (FOLDERS, 'parent', FOLDERS, 'move'),
    (FILES, 'folder_id', FOLDERS, 'move'),
    (FILES, 'content_id', CONTENTS, 'move'),
    (PROPERTIES, 'property_group_id', PROPERTY_GROUPS, 'soft'),
)


def _add_gone(conn, owners: dict, into) -> set[int]:
    """`_add_owned` for `owners`, then for the objects that refer to the erased ones
    (`_dependents`), until no new one. In a fold every erased key is folded too. Returns the
    ids of the tags marked."""
    tags = set()
    while owners:
        tags |= _add_owned(conn, owners, into)
        owners = _dependents(conn)
    if 'compact_keys' in into:
        conn.execute("INSERT OR IGNORE INTO temp.compact_keys SELECT * FROM temp.compact_gone")
    return tags


def _gone_ids(conn) -> dict[int, set]:
    gone = {t: set() for t in _OBJECT_TABLES}
    for t, i in conn.execute("SELECT table_id, k1 FROM temp.compact_gone"):
        if t in gone:
            gone[t].add(i)
    return gone


def _holders(conn, holder: int, field: str, ids) -> set[int]:
    """The ids of `holder` whose row (any state) or a log row names one of `ids` in `field`."""
    ref = json.dumps(sorted(ids))
    table = TABLES[holder].table
    out = {r[0] for r in conn.execute(
        f"SELECT id FROM {table} WHERE {field} IN (SELECT value FROM json_each(?))  -- any row", (ref,))}
    out.update(r[0] for r in conn.execute(
        f"SELECT DISTINCT k1 FROM entity_log WHERE table_id = ? AND changes IS NOT NULL "
        f"AND json_extract(changes, '$.{field}') IN (SELECT value FROM json_each(?))", (holder, ref)))
    return out


def _instance_holders(conn, contents, files=()) -> set[int]:
    """The instances whose current list or a logged list names one of `contents` (or `files`)."""
    out = set()
    for ids, col, idx in ((contents, 'content_id', 0), (files, 'file_id', 1)):
        if not ids:
            continue
        ref = json.dumps(sorted(ids))
        out.update(r[0] for r in conn.execute(
            f"SELECT instance_id FROM instance_files WHERE {col} IN (SELECT value FROM json_each(?))", (ref,)))
        out.update(r[0] for r in conn.execute(
            "SELECT DISTINCT e.k1 FROM entity_log e, json_each(e.changes, '$.contents') j "
            f"WHERE e.table_id = ? AND e.changes IS NOT NULL AND json_extract(j.value, '$[{idx}]') "
            "IN (SELECT value FROM json_each(?))", (INSTANCES, ref)))
    return out


def _log_rows(conn, table_id: int, k1: int) -> list[tuple]:
    return conn.execute("SELECT commit_id, op, changes FROM entity_log WHERE table_id = ? AND k1 = ? "
                        "AND k2 = 0 AND k3 = 0 ORDER BY commit_id", (table_id, k1)).fetchall()


def _active_state(conn, table_id: int, i: int) -> tuple[dict | None, dict | None]:
    """`(state, last)` of an object by the active log rows: its fields when alive, else the last
    ones it had."""
    rows = conn.execute(
        "SELECT op, NULL, changes FROM entity_log e WHERE table_id = ? AND k1 = ? AND k2 = 0 AND k3 = 0 "
        "AND (commit_id = 0 OR EXISTS (SELECT 1 FROM commits c WHERE c.id = e.commit_id AND c.active = 1)) "
        "ORDER BY commit_id", (table_id, i)).fetchall()
    return fold_at_h(TABLES[table_id], rows)


def _row_names(conn, holder: int, field: str, i: int, targets) -> bool:
    """Whether the holder has no row, or names one of `targets` now. A dead row keeps the fields
    it had when it was last shown: when the log says it is alive (hidden by a dead owner), the
    log's field counts."""
    row = conn.execute(f"SELECT {field}, deleted FROM {TABLES[holder].table} WHERE id = ?  -- any row",
                       (i,)).fetchone()
    if row is None:
        return True
    if row[1]:
        state, _last = _active_state(conn, holder, i)
        if state is not None:
            return state.get(field) in targets
    return row[0] in targets


def _instance_emptied(conn, i: int, contents) -> bool:
    """Whether the instance's current list (its last active state, or its last create if it
    is not alive) loses its every content to `contents`."""
    state, last = _active_state(conn, INSTANCES, i)
    ref = state if state is not None else last
    if ref is None:   # never created now: what a redo would bring back
        creates = [c for _cid, op, c in _log_rows(conn, INSTANCES, i) if op == OP_CREATE and c]
        ref = json.loads(creates[-1]) if creates else {}
    pairs = ref.get('contents') or []
    return bool(pairs) and all(p[0] in contents for p in pairs)


def _dependents(conn) -> dict:
    """The objects not erased yet that must go with the erased ones (`_REF_RULES`, and the
    instances whose list is left empty): `{table_id: [(id, 0, 0)]}`."""
    gone = _gone_ids(conn)
    new = {}
    for holder, field, target, rule in _REF_RULES:
        if rule == 'soft' or not gone[target]:
            continue
        ids = _holders(conn, holder, field, gone[target]) - gone[holder]
        if rule == 'move':
            ids = {i for i in ids if _row_names(conn, holder, field, i, gone[target])}
        new.setdefault(holder, set()).update(ids)
    if gone[CONTENTS]:
        new.setdefault(INSTANCES, set()).update(
            i for i in _instance_holders(conn, gone[CONTENTS]) - gone[INSTANCES]
            if _instance_emptied(conn, i, gone[CONTENTS]))
    return {t: sorted((i, 0, 0) for i in ids) for t, ids in new.items() if ids}


def _dump(changes: dict) -> str:
    return json.dumps(changes, separators=(',', ':'), ensure_ascii=False)


def _strip_references(cur) -> dict[int, set]:
    """The survivors' log rows and rows forget the erased objects (`temp.compact_gone`), so that
    no undo, redo or timeline flip brings a reference back:
    - a 'move' field: an update naming an erased target loses the field (the row goes when
      nothing is left); a create or a marker takes the next value the log gives the field after
      it, or the row's (the holder was moved away, `_dependents`);
    - a 'soft' field: an update loses it, a create or a marker and the row get NULL;
    - `tags.parents`: the erased tags leave every logged list and the row;
    - `instances.contents`: the pairs of erased contents leave every logged list and
      `instance_files` (positions closed up); an erased file's pair keeps its content, file None.
      A past list left empty stays empty (the current one is not: `_dependents`).
    Returns `{table_id: ids of the survivors touched}`."""
    gone = _gone_ids(cur)
    touched = {}
    emptied = set()   # commits that lost a log row

    def write(table_id, i, cid, op, changes) -> None:
        if op == OP_UPDATE and not changes:
            cur.execute("DELETE FROM entity_log WHERE table_id = ? AND k1 = ? AND k2 = 0 AND k3 = 0 "
                        "AND commit_id = ?", (table_id, i, cid))
            emptied.add(cid)
        else:
            cur.execute("UPDATE entity_log SET changes = ? WHERE table_id = ? AND k1 = ? AND k2 = 0 "
                        "AND k3 = 0 AND commit_id = ?", (_dump(changes), table_id, i, cid))
        touched.setdefault(table_id, set()).add(i)

    for holder, field, target, rule in _REF_RULES:
        targets = gone[target]
        if rule == 'erase' or not targets:
            continue
        table = TABLES[holder].table
        for i in sorted(_holders(cur, holder, field, targets) - gone[holder]):
            rows = [(cid, op, json.loads(c)) for cid, op, c in _log_rows(cur, holder, i) if c]
            current = cur.execute(f"SELECT {field} FROM {table} WHERE id = ?  -- any row", (i,)).fetchone()
            for n, (cid, op, c) in enumerate(rows):
                if field not in c or c[field] not in targets:
                    continue
                if op == OP_UPDATE:
                    del c[field]
                elif rule == 'soft':
                    c[field] = None
                else:
                    c[field] = next((later[field] for _c, _o, later in rows[n + 1:]
                                     if field in later and later[field] not in targets),
                                    current[0] if current else None)
                write(holder, i, cid, op, c)
            if rule == 'soft' and cur.execute(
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
    contents, files = gone[CONTENTS], gone[FILES]
    if contents or files:
        holders = _instance_holders(cur, contents, files) - gone[INSTANCES]

        def strip(pairs):
            return [[c, None if f in files else f] for c, f in pairs if c not in contents]
        for i in sorted(holders):
            for cid, op, c in _log_rows(cur, INSTANCES, i):
                c = json.loads(c) if c else {}
                if c.get('contents') and strip(c['contents']) != c['contents']:
                    write(INSTANCES, i, cid, op, {**c, 'contents': strip(c['contents'])})
            pairs = cur.execute("SELECT content_id, file_id FROM instance_files WHERE instance_id = ? "
                                "ORDER BY position", (i,)).fetchall()
            kept = strip([list(p) for p in pairs])
            if kept != [list(p) for p in pairs]:
                if cur.execute("SELECT 1 FROM instances WHERE id = ? AND deleted = 0", (i,)).fetchone():
                    _visible(cur)
                cur.execute("DELETE FROM instance_files WHERE instance_id = ?", (i,))
                cur.executemany("INSERT INTO instance_files (instance_id, position, content_id, file_id) "
                                "VALUES (?, ?, ?, ?)", [(i, n, c, f) for n, (c, f) in enumerate(kept)])
                touched.setdefault(INSTANCES, set()).add(i)
    _drop_empty_commits(cur, emptied)
    return touched


def _tag_cell_properties(conn) -> list[int]:
    """The `tag` properties of the lists of the tags in `temp.compact_dead`, alive or in the log:
    their cells may hold those tags. A tag's list is read from its log and from its row (an
    `erase_commit` has already removed the log row that created it)."""
    lists = (f"SELECT json_extract(changes, '$.list_id') FROM entity_log WHERE table_id = {TAGS} "
             "AND k1 IN (SELECT id FROM temp.compact_dead) AND changes IS NOT NULL "
             "UNION SELECT list_id FROM tags WHERE id IN (SELECT id FROM temp.compact_dead)")
    return [r[0] for r in conn.execute(
        f"SELECT id FROM properties WHERE tag_list_id IN ({lists}) UNION "
        f"SELECT k1 FROM entity_log WHERE table_id = {PROPERTIES} AND "
        f"json_extract(changes, '$.tag_list_id') IN ({lists})  -- any row")]


def _maybe_dead(conn, table_id: int, h: int) -> list[tuple]:
    """The keys of `table_id` in the fold that may be dead at H: those with a delete, a row of an
    undone commit, or an update with no create before it (`erase_commit` erased the create), at or
    below H. Every other key is alive at H by its own log, so this spares a log read per key of a
    large import."""
    return conn.execute(
        "SELECT DISTINCT k.k1, k.k2, k.k3 FROM temp.compact_keys k CROSS JOIN entity_log e "
        "ON e.table_id = k.table_id AND e.k1 = k.k1 AND e.k2 = k.k2 AND e.k3 = k.k3 "
        "CROSS JOIN commits c ON c.id = e.commit_id "
        "WHERE k.table_id = ? AND e.commit_id <= ? AND (e.op = ? OR c.active = 0 OR (e.op = ? "
        "AND NOT EXISTS (SELECT 1 FROM entity_log x WHERE x.table_id = e.table_id AND x.k1 = e.k1 "
        "AND x.k2 = e.k2 AND x.k3 = e.k3 AND x.commit_id < e.commit_id AND x.op = ?)))",
        (table_id, h, OP_DELETE, OP_UPDATE, OP_CREATE)).fetchall()


def _forgotten_cells(cur, table_id: int, keys) -> None:
    """The log no longer knows the cells `keys` of a value or tag table. When the property, the
    row or the tag of one is dead and comes back, the resolver cannot tell the delta that the cell
    is empty: a client that did not see that owner die reloads (`_unseen`)."""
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
    erased = [k for k in keys if k in gone]   # entities erased by this batch (their rows removed)
    for key, group in groupby(rows, key=lambda r: r[:3]):
        if key in gone:
            continue
        group = list(group)
        state, last = fold_at_h(info, [(op, v, c) for _k1, _k2, _k3, cid, op, v, c in group if active.get(cid)])
        if state is None and last is None and info.log is LogKind.CHANGES:
            erased.append(key)   # never created at H: erased, its row removed
            continue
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
    cur.execute("DELETE FROM entity_log WHERE (table_id, k1, k2, k3) IN "
                "(SELECT table_id, k1, k2, k3 FROM temp.compact_batch) AND commit_id <= ?", (h,))
    _erase_gone(cur, table_id, h)
    if table_id in VALUE_TABLE_IDS or table_id in TAG_TABLE_IDS:
        dropped = set(keys) - {k for k, _op, _s in out}
        _drop_hidden(cur, table_id, dropped)
        _forgotten_cells(cur, table_id, dropped)
    cur.executemany("INSERT INTO entity_log (table_id, k1, k2, k3, commit_id, op, value, changes) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [_baseline_row(table_id, info, *r) for r in out])
    if erased and info.log is LogKind.CHANGES:
        ids = [k[0] for k in erased]
        if table_id == CONTENTS:   # reported in the result (`compact`)
            cur.execute(_ERASED_DDL)
            cur.executemany("INSERT OR IGNORE INTO temp.compact_erased VALUES (?)", [(i,) for i in ids])
        # a holder erased by reference may be alive (an instance left with no content)
        _remove_rows(cur, table_id, ids, dead_only=False)


def _baseline_row(table_id: int, info, key, op: int, state) -> tuple:
    if info.log is LogKind.VALUE:
        return (table_id, *key, 0, op, state, None)
    if info.log is LogKind.TAG_ROW:   # the weight, NULL for multi_tags
        return (table_id, *key, 0, op, state[0], None)
    # every logged column (rule 11); a marker (op 3) holds the last state
    return (table_id, *key, 0, op, None, json.dumps(state, separators=(',', ':'), ensure_ascii=False))


def _erase_gone(cur, table_id: int, h: int) -> None:
    """The rows above H of the batch's entities gone for good (`_add_owned_keys`): dead forever,
    they are erased too. A commit above H left with no log row goes with them."""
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
        "DELETE FROM commits WHERE id = ? AND id > 0 "
        "AND NOT EXISTS (SELECT 1 FROM entity_log WHERE commit_id = ?)",
        [(c, c) for c in commits])


def _drop_hidden(cur, table_id: int, erased) -> None:
    """The hidden rows (layout §3: of a dead tag) of cells erased by a fold: with no log row left,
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
        tag_pids = {r[0] for r in cur.execute("SELECT id FROM properties WHERE dtype = ? AND deleted = 0",
                                              (codec.TAG,))}
        hidden, keys = hidden_cells(table_id, codec.TAG), [k[:n] for k in erased if k[0] in tag_pids]
    # as a vacuum does: the tag is marked, so that if it comes back the rows the log still
    # holds above H are rebuilt (Resolver._tags_changed)
    for key in keys:
        row = cur.execute(f"DELETE FROM {info.table} WHERE {where} AND {hidden} RETURNING {tag_col}",
                          key).fetchone()
        if row is not None:
            cur.execute("INSERT OR IGNORE INTO vacuumed_tags (tag_id) VALUES (?)", row)


class _AtH:
    """States at H, read from the log (the active commits up to H, the baseline included)."""

    def __init__(self, cur, h: int, active: dict):
        self.cur = cur
        self.h = h
        self.active = active
        self._history = {}

    def history(self, table_id: int, key: tuple) -> tuple:
        """`(state, last)` at H (`fold_at_h`)."""
        k = (table_id, *key)
        if k not in self._history:
            rows = self.cur.execute(
                "SELECT commit_id, op, value, changes FROM entity_log WHERE table_id = ? AND k1 = ? "
                "AND k2 = ? AND k3 = ? AND commit_id <= ? ORDER BY commit_id", (table_id, *key, self.h))
            self._history[k] = fold_at_h(TABLES[table_id], [(op, v, c) for cid, op, v, c in rows
                                                            if self.active.get(cid)])
        return self._history[k]

    def ever_alive(self, table_id: int, key: tuple) -> bool:
        """Whether the entity was alive at some point up to H: alive or deleted, not never created."""
        return self.history(table_id, key)[1] is not None

    def dtype(self, pid: int):
        """The property's dtype at H, or its last one if it is deleted."""
        last = self.history(PROPERTIES, (pid, 0, 0))[1]
        return None if last is None else last['dtype']


def erase_deleted(conn, keys=None, on_step=None) -> Erased:
    """Delete permanently every object that is deleted now: its last active create or delete
    row is a delete, in any commit (a baseline marker, or an op 3 of a commit still undoable).
    Everything it owns goes too, with its log rows in every commit. Their rows are removed
    (`_remove_rows`): their keys are free, the counters never hand their ids out again. `keys`:
    the `(table_id, k1, k2, k3)` of the deleted objects to erase, default all of them. Returns
    the number of objects erased and the ids of the contents erased (`Erased`; the same
    picture named again gets a new id).

    Not undoable, and no commit. Nothing brings an erased object or a reference to it back:
    what refers to it is erased with it or forgets it (`_add_gone`, `_strip_references`): a
    folder's subfolders and files, a source's folders, a content's files, an instance left with
    no content; a `tag` cell that held an erased tag is cleared in every row that held it, a soft
    reference (`property_group_id`, `tag_list_id`, `parents`) is cleared, an instance's list
    loses the erased contents and file hints, in its row and every log row. Readers see no change,
    but for the alive rows erased by reference (an instance left with no content, an alive file
    of an erased folder) and the references cleared in alive rows: then the erase takes a
    sequence and raises `erasure.horizon` to it (`_reset`: older clients reload). Else the horizon
    goes to the sequence of the last delete erased, which an older client cannot learn from a
    delta any more. `erasure.count` moves (`_rewrote`). `on_step(key)` is told
    each phase as it starts: `find`, `erase`, `vacuum`."""
    step = on_step or (lambda key: None)
    for ddl in (_DEAD_DDL, _GONE_DDL):
        conn.execute(ddl)
    with _transaction(conn) as cur:
        step('find')
        markers = _deleted_objects(cur)
        if keys is not None:
            wanted = {tuple(k) for k in keys}
            markers = [m for m in markers if m in wanted]
        if not markers:
            return Erased(0)
        step('erase')
        tags, content_ids, _kept = _erase_objects(cur, markers, dead_only=False)
        _rewrote(cur)
        _reset(cur)
    _after_erase(conn, tags, step)
    return Erased(len(markers), tuple(sorted(content_ids)))


def erase_commit(conn, commit_id: int) -> Erased | None:
    """Delete permanently one commit: its log rows and its `commits` row, as if it had never
    been written. Only this commit, not its group. Commit 0 and frozen commits (`undoable = 0`)
    are refused (None). Returns `Erased(1, content_ids)` when the commit was erased.

    An active commit changes what readers see: one write transaction with a sequence, and the
    resolver re-resolves the keys the commit logged (not strict: what hung on it is hidden, as
    for an undo). An object left with no create or delete row was created only by this commit: it is
    gone for good, with what it owns and what refers to it in every commit (its row is removed;
    `_erase_objects`); the survivors whose log lost a reference are resolved again. `erasure`
    as for `erase_deleted` (the horizon gets the write's own sequence)."""
    for ddl in (_DEAD_DDL, _GONE_DDL, _VISIBLE_DDL):
        conn.execute(ddl)
    try:
        with write_transaction(conn) as (cur, seq):
            cur.execute("DELETE FROM temp.erase_visible")
            tags, content_ids = _erase_commit(cur, seq, commit_id)
            _rewrote(cur)
            _reset(cur, seq)
    except _NotErasable:   # rolled back, sequence included
        return None
    _after_erase(conn, tags)
    return Erased(1, tuple(sorted(content_ids)))


class _NotErasable(Exception):
    pass


def _erase_commit(cur, seq, commit_id: int) -> tuple[set, list]:
    """The write of `erase_commit`: keys first, then the rows, then the resolver. It never
    revives: the objects the commit deleted that are dead now are erased with it (their rows
    removed), since without their op 3 they would come back."""
    if not cur.execute("SELECT 1 FROM commits WHERE id = ? AND id > 0 AND undoable = 1",
                       (commit_id,)).fetchone():
        raise _NotErasable
    resolver = Resolver(cur, seq, strict=False)
    resolver.add_commits([commit_id])   # the keys, read before their rows go
    for t in PROPERTY_ROW_TABLES:
        _forgotten_cells(cur, t, cur.execute(
            "SELECT k1, k2, k3 FROM entity_log WHERE commit_id = ? AND table_id = ?", (commit_id, t)).fetchall())
    objects = [tuple(r) for r in cur.execute(
        "SELECT table_id, k1, k2, k3 FROM entity_log WHERE commit_id = ? AND table_id IN "
        f"({', '.join(str(t) for t in _OBJECT_TABLES)})", (commit_id,))]
    dead_before = {k for k in objects if cur.execute(
        f"SELECT 1 FROM {TABLES[k[0]].table} WHERE id = ? AND deleted = 1  -- any row",
        (k[1],)).fetchone()}
    deleted_here = {tuple(r) for r in cur.execute(
        "SELECT table_id, k1, k2, k3 FROM entity_log WHERE commit_id = ? AND op = ? AND table_id IN "
        f"({', '.join(str(t) for t in _OBJECT_TABLES)})", (commit_id, OP_DELETE))} & dead_before
    cur.execute("DELETE FROM entity_log WHERE commit_id = ?", (commit_id,))
    cur.execute("DELETE FROM commits WHERE id = ?", (commit_id,))
    # no create or delete left: created only here, and an update alone never makes it alive
    orphans = [k for k in objects if not cur.execute(
        "SELECT 1 FROM entity_log WHERE table_id = ? AND k1 = ? AND k2 = ? AND k3 = ? "
        "AND op IN (?, ?) LIMIT 1", (*k, OP_CREATE, OP_DELETE)).fetchone()]
    erased = sorted(set(orphans) | deleted_here)
    tags, content_ids, kept = _erase_objects(cur, erased) if erased else (set(), [], {})
    for t, ids in kept.items():   # holders whose log lost a reference: resolved again
        resolver.add_keys(t, [(i, 0, 0) for i in ids])
    resolver.run()
    if erased:   # dead now: remove them, and the holders erased by reference
        for t in _OBJECT_TABLES:   # died in this write: no client has their dead row (`_reset`)
            if cur.execute(f"SELECT 1 FROM {TABLES[t].table} WHERE sequence = ? AND id IN "
                           "(SELECT k1 FROM temp.compact_gone WHERE table_id = ?) LIMIT 1  -- any row",
                           (seq, t)).fetchone():
                _visible(cur)
                break
        _remove_erased(cur, dead_only=False)
    for k in dead_before:
        if cur.execute(f"SELECT 1 FROM {TABLES[k[0]].table} WHERE id = ? AND deleted = 0",
                       (k[1],)).fetchone():
            raise _NotErasable   # it would come back outside undo / redo: rolled back
    return tags, content_ids


def _deleted_objects(cur) -> list[tuple]:
    """The keys of the objects deleted now: the last active op 1 or op 3 of the key is an op 3
    (an op 2 after a delete is ignored by the fold)."""
    rows = cur.execute(
        "SELECT e.table_id, e.k1, e.k2, e.k3, e.op, MAX(e.commit_id) FROM entity_log e "
        "CROSS JOIN commits c ON c.id = e.commit_id "
        f"WHERE c.active = 1 AND e.op IN (?, ?) AND e.table_id IN "
        f"({', '.join(str(t) for t in _OBJECT_TABLES)}) "
        "GROUP BY e.table_id, e.k1, e.k2, e.k3", (OP_CREATE, OP_DELETE)).fetchall()
    return [tuple(r[:4]) for r in rows if r[4] == OP_DELETE]


def _erase_objects(cur, objects, dead_only: bool = True) -> tuple[set, list, dict]:
    """Erase `objects` (keys), everything they own and everything that refers to them
    (`_add_gone`): every log row of theirs, their rows removed (`_remove_erased`, dead ones only
    when `dead_only`), the `tag` cells holding an erased tag (cleared in the log), and the
    references the survivors' log rows hold (`_strip_references`). Commits left empty go.
    Returns `(erased tag ids, ids of the erased contents (subcontents included), {table_id: ids of
    the survivors whose log was rewritten})`."""
    cur.execute("DELETE FROM temp.compact_gone")
    cur.executemany("INSERT OR IGNORE INTO temp.compact_gone VALUES (?, ?, ?, ?)", objects)
    owners = {}
    for t, *k in objects:
        if t in OWNER_TABLES:
            owners.setdefault(t, []).append(tuple(k))
    tags = _add_gone(cur, owners, into=('compact_gone',))
    erased_files = [r[0] for r in cur.execute(
        f"SELECT k1 FROM temp.compact_gone WHERE table_id = {CONTENTS}")]
    if tags:   # the `tag` cells holding them: cleared (a baseline row is dropped)
        _fill_dead(cur, tags)
        for pid in _tag_cell_properties(cur):
            for t in VALUE_TABLE_IDS:
                held = "table_id = ? AND k1 = ? AND value IN (SELECT id FROM temp.compact_dead)"
                cur.execute(f"DELETE FROM entity_log WHERE {held} AND commit_id <= "
                            "(SELECT horizon FROM baseline)", (t, pid))
                cur.execute(f"UPDATE entity_log SET op = ?, value = NULL WHERE {held}", (OP_DELETE, t, pid))
    kept = _strip_references(cur)   # after the `tag` cells: it clears `tag_list_id`
    gone_rows = ("FROM entity_log WHERE (table_id, k1, k2, k3) IN "
                 "(SELECT table_id, k1, k2, k3 FROM temp.compact_gone)")
    if _gone_share(cur) > REBUILD_LOG_OVER:
        # the commits it can empty: those holding log rows now (an empty one stays, as it would)
        commits = [r[0] for r in cur.execute(
            "SELECT DISTINCT commit_id FROM entity_log INDEXED BY entity_log_commit")]
        _rebuild_log_without_gone(cur)
    else:
        commits = {r[0] for r in cur.execute(f"SELECT DISTINCT commit_id {gone_rows}")}
        cur.execute(f"DELETE {gone_rows}")
    _drop_empty_commits(cur, commits)
    _remove_erased(cur, dead_only)
    return tags, sorted(set(erased_files)), kept


# An erase of more owners than this finds their value and tag rows with one pass per table.
SCAN_ROWS_OVER = 50_000
# An erase removing more than about this share of `entity_log` copies the survivors into a new table
# instead of deleting row by row (a large delete reads the whole B-tree in random order).
REBUILD_LOG_OVER = 0.25
REBUILD_LOG_MIN_KEYS = 100_000


def _gone_share(cur) -> float:
    """About the share of `entity_log` the erase removes: its keys (`temp.compact_gone`, each one
    log row at least) over the log's rows."""
    keys = cur.execute("SELECT COUNT(*) FROM temp.compact_gone").fetchone()[0]
    if keys < REBUILD_LOG_MIN_KEYS:
        return 0.0
    total = cur.execute("SELECT COUNT(*) FROM entity_log INDEXED BY entity_log_commit").fetchone()[0]
    return keys / total if total else 0.0


def _rebuild_log_without_gone(cur) -> None:
    """Replace `entity_log` with a copy of the rows whose key is not in `temp.compact_gone`, under
    the same schema and indexes (read from `sqlite_master`), in the open transaction."""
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


def _remove_erased(cur, dead_only: bool = True) -> None:
    """Remove the rows of the erased objects (`temp.compact_gone`) and what hangs on them
    (`_remove_rows`). With `dead_only`, a row still alive (an `erase_commit` orphan before its
    resolver runs) is left alone: `_erase_commit` calls this again after the resolver."""
    for t in _OBJECT_TABLES:
        ids = [r[0] for r in cur.execute("SELECT k1 FROM temp.compact_gone WHERE table_id = ?", (t,))]
        if ids:
            _remove_rows(cur, t, ids, dead_only)


# The rows that hang on an object, removed with it: (table, column holding the object's id).
_HANGING = {
    CONTENTS: (('content_values', 'content_id'), ('content_tag_values', 'content_id'),
               ('content_zones', 'content_id')),
    INSTANCES: (('instance_values', 'instance_id'), ('instance_tag_values', 'instance_id'),
                ('instance_files', 'instance_id')),
    PROPERTIES: (('content_values', 'property_id'), ('instance_values', 'property_id'),
                 ('content_tag_values', 'property_id'), ('instance_tag_values', 'property_id')),
    TAGS: (('content_tag_values', 'tag_id'), ('instance_tag_values', 'tag_id'),
           ('vacuumed_tags', 'tag_id')),
}


def _remove_rows(cur, table_id: int, ids, dead_only: bool = True) -> list[int]:
    """Erase (layout §7 rule 11): delete the rows `ids` of an object table (dead ones only, unless
    `dead_only` is False), the rows hanging on them (`_HANGING`) and their own `hidden_links`. Their
    keys are free; their ids are not handed out again only because the table's AUTOINCREMENT
    counter never goes back (it is raised to the largest id removed if it lies below). Returns
    the ids removed."""
    info = TABLES[table_id]
    rows = cur.execute(
        f"DELETE FROM {info.table} WHERE id IN (SELECT value FROM json_each(?))"
        f"{' AND deleted = 1' if dead_only else ''} RETURNING id, deleted, sequence",
        (json.dumps(sorted(ids)),)).fetchall()
    removed = [r[0] for r in rows]
    if not removed:
        return removed
    if any(r[1] == 0 for r in rows):   # readers saw it: no dead row tells the delta (`_reset`)
        _visible(cur)
    _unseen(cur, max((r[2] for r in rows if r[1] == 1), default=None))
    gone = json.dumps(removed)
    for table, col in _HANGING.get(table_id, ()):
        cur.execute(f"DELETE FROM {table} WHERE {col} IN (SELECT value FROM json_each(?))", (gone,))
    if table_id == TAGS:   # the `tag` cells holding them: without the tag's row nothing hides them
        for t in VALUE_TABLE_IDS:
            cur.execute(f"DELETE FROM {TABLES[t].table} WHERE deleted = 0 AND property_id IN "
                        "(SELECT id FROM properties WHERE dtype = ?) AND value IN "
                        "(SELECT value FROM json_each(?))  -- any row", (codec.TAG, gone))
    # its own hidden links, and the links it owns: what hung on it is erased with it or no
    # longer names it (`_add_gone`, `_strip_references`)
    cur.execute("DELETE FROM hidden_links WHERE table_id = ? AND id IN (SELECT value FROM json_each(?))",
                (table_id, gone))
    cur.execute("DELETE FROM hidden_links WHERE owner_table = ? AND owner_id IN (SELECT value FROM json_each(?))",
                (table_id, gone))
    top = max(removed)
    if not cur.execute("UPDATE sqlite_sequence SET seq = MAX(seq, ?) WHERE name = ?",
                       (top, info.table)).rowcount:
        cur.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (info.table, top))
    return removed


def clear_lost_tag_cells(conn) -> int:
    """Clear the `tag` cells naming a tag that has no `tags` row and no log row, in the result
    tables and in the log (as an erase of that tag does): an erase that left them wrote a wrong
    value. Run once per project, at open. Returns the number of cells and log rows cleared."""
    n = 0
    with _transaction(conn) as cur:
        pids = [r[0] for r in cur.execute("SELECT id FROM properties WHERE dtype = ?  -- any row", (codec.TAG,))]
        lost = ("typeof(value) = 'integer' AND value >= 1 AND value NOT IN (SELECT id FROM tags) "
                f"AND value NOT IN (SELECT k1 FROM entity_log WHERE table_id = {TAGS})")
        for t in VALUE_TABLE_IDS:
            for pid in pids:
                alive = cur.execute(f"DELETE FROM {TABLES[t].table} WHERE property_id = ? AND deleted = 0 "
                                    f"AND {lost}  -- any row", (pid,)).rowcount
                if alive:
                    _visible(cur)
                held = f"table_id = ? AND k1 = ? AND {lost}"
                n += alive + cur.execute(f"DELETE FROM entity_log WHERE {held} AND commit_id <= "
                                         "(SELECT horizon FROM baseline)", (t, pid)).rowcount
                n += cur.execute(f"UPDATE entity_log SET op = ?, value = NULL WHERE {held}",
                                 (OP_DELETE, t, pid)).rowcount
        if n:
            _rewrote(cur)
            _reset(cur)
    return n


def _after_erase(conn, tags, step=None) -> None:
    """After an erase: the hidden rows of dead tags go (`vacuum`), and erased tags leave
    `vacuumed_tags`."""
    step = step or (lambda key: None)
    step('vacuum')
    vacuum(conn)
    if tags:   # erased, not vacuumed: nothing to rebuild if the id is used again
        conn.executemany("DELETE FROM vacuumed_tags WHERE tag_id = ?", [(t,) for t in tags])
        conn.commit()


# The tables of objects, which a compaction keeps as markers when deleted (`_fold`).
_OBJECT_TABLES = tuple(t for t, info in TABLES.items() if info.log is LogKind.CHANGES)
