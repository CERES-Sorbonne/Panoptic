"""Compaction of data.db layout 5 (01 §7 writer rule 11): fold the history up to a horizon H
into the baseline, commit 0.

- **Horizon.** H is lowered below the first commit of any group that also has commits above
  it (no partial undo), below the open plugin commits it can see (rule 10: `OPEN_PLUGIN_COMMITS`,
  the ones not flushed yet) and below the open commits the caller names.
- **Freeze**, one transaction: `undoable = 0`, `redoable = 0` on the commits in
  (`baseline.horizon`, H], and `baseline.pending = H`. Nothing flips them from then on.
- **Fold**, short transactions of a batch of entities, owners first. Each entity with log rows
  in (`baseline.horizon`, H] is resolved from its rows at or below H (commit 0 and the active
  commits); those rows are replaced by one op 1 row under commit 0 holding its whole state, or
  by nothing when the entity is dead at H: deleted, never created, or under a dead owner (the
  resolver's rules, evaluated at H from the log). Rows above H are not touched.
- **Images** keep no log row after a fold, except a commit-0 purge row for an image purged at H
  that still has log rows above H. An image purged at H with no row above is gone for good:
  compaction is the only erase (D23). Its sha1 is handed to `on_purged` after the
  batch that folded it commits, unless an image row or another purge row still holds the same
  hash, so the caller can delete its media (`media.db`). A crash between the two leaves only
  unused media.
- **End**, one transaction: the commits in (`baseline.horizon`, H] are deleted, then
  `baseline.horizon = H`, `pending = NULL`.

No step writes a value table or a tombstone, and none takes a sequence: a fold never changes
how an entity resolves, so undo, redo and other writes may run between batches. After a crash,
`resume(conn)` at project open finishes the fold from `baseline.pending`; folding an entity
twice changes nothing.
"""
import json
from contextlib import contextmanager
from itertools import groupby

from panoptic.core.databases.layout3 import codec
from panoptic.core.databases.layout3.resolver import ROW_OWNER, fold, kind_matches
from panoptic.core.databases.layout3.writer import OPEN_PLUGIN_COMMITS
from panoptic.core.databases.layout3.table_ids import (
    SUBIMAGES, SUBIMAGE_TAG_VALUES, SUBIMAGE_VALUES, FILES, FILE_SOURCES, FOLDERS, IMAGES, IMAGE_TAG_VALUES,
    IMAGE_VALUES, INSTANCES, INSTANCE_TAG_VALUES, INSTANCE_VALUES, LogKind, OP_CREATE, OP_DELETE,
    PROPERTIES, PROPERTY_GROUPS, TABLES, TAGS, TAG_LISTS, TAG_TABLE_IDS, VALUE_TABLE_IDS,
)

# Owners before the rows they own (rule 11: 8 and 20-23 before what they own).
FOLD_ORDER = (TAG_LISTS, PROPERTY_GROUPS, PROPERTIES, TAGS, IMAGES,
              FILE_SOURCES, FOLDERS, FILES, INSTANCES, SUBIMAGES,
              INSTANCE_VALUES, IMAGE_VALUES, SUBIMAGE_VALUES,
              INSTANCE_TAG_VALUES, IMAGE_TAG_VALUES, SUBIMAGE_TAG_VALUES)

BATCH = 5000   # entities per fold transaction

_KEYS_DDL = ("CREATE TEMP TABLE IF NOT EXISTS compact_keys (table_id INTEGER NOT NULL, "
             "k1 INTEGER NOT NULL, k2 INTEGER NOT NULL, k3 INTEGER NOT NULL, "
             "PRIMARY KEY (table_id, k1, k2, k3)) WITHOUT ROWID")
_BATCH_DDL = _KEYS_DDL.replace('compact_keys', 'compact_batch')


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
    nothing to fold. `on_purged(sha1s)` gets the hex sha1s of the images erased, per batch."""
    resume(conn, batch_size, on_purged)
    base, _pending = baseline(conn)
    h = effective_horizon(conn, horizon, open_commits)
    if h <= base:
        return None
    freeze(conn, h)
    fold_batches(conn, batch_size, on_purged=on_purged)
    end(conn)
    return h


def resume(conn, batch_size: int = BATCH, on_purged=None) -> int | None:
    """At project open: finish a compaction a crash left in `baseline.pending`."""
    _base, pending = baseline(conn)
    if pending is None:
        return None
    fold_batches(conn, batch_size, on_purged=on_purged)
    end(conn)
    return pending


def freeze(conn, h: int) -> None:
    with _transaction(conn) as cur:
        base, pending = cur.execute("SELECT horizon, pending FROM baseline").fetchone()
        if pending is not None:
            raise RuntimeError(f"a compaction to {pending} is pending: resume it first")
        cur.execute("UPDATE commits SET undoable = 0, redoable = 0 WHERE id > ? AND id <= ? AND id > 0",
                    (base, h))
        cur.execute("UPDATE baseline SET pending = ?", (h,))


def fold_batches(conn, batch_size: int = BATCH, max_batches: int | None = None,
                 on_purged=None) -> int:
    """Fold the pending compaction's entities, owners first, `batch_size` per transaction.
    `max_batches` stops early (a crash, in tests). Returns the number of batches run.
    `on_purged(sha1s)` is called after each batch that erased images (`_fold`)."""
    base, h = baseline(conn)
    if h is None:
        return 0
    conn.execute(_KEYS_DDL)
    conn.execute(_BATCH_DDL)
    active = dict(conn.execute("SELECT id, active FROM commits WHERE id > ? AND id <= ?", (base, h)))
    active[0] = 1
    done = 0
    while True:
        conn.execute("DELETE FROM temp.compact_keys")
        conn.execute("INSERT OR IGNORE INTO temp.compact_keys SELECT table_id, k1, k2, k3 "
                     "FROM entity_log WHERE commit_id > ? AND commit_id <= ?", (base, h))
        if conn.execute("SELECT 1 FROM temp.compact_keys LIMIT 1").fetchone() is None:
            return done
        for table_id in FOLD_ORDER:
            while True:
                keys = conn.execute("SELECT k1, k2, k3 FROM temp.compact_keys WHERE table_id = ? "
                                    "ORDER BY k1, k2, k3 LIMIT ?", (table_id, batch_size)).fetchall()
                if not keys:
                    break
                if max_batches is not None and done >= max_batches:
                    return done
                with _transaction(conn) as cur:
                    erased = _fold(cur, table_id, keys, h, active)
                    cur.executemany("DELETE FROM temp.compact_keys WHERE table_id = ? AND k1 = ? "
                                    "AND k2 = ? AND k3 = ?", [(table_id, *k) for k in keys])
                done += 1
                if erased and on_purged is not None:
                    on_purged(erased)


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


def _fold(cur, table_id: int, keys, h: int, active: dict) -> list[str]:
    """Fold one batch of entities of a table. Returns the hex sha1s of the images erased (whose
    media can go), empty for the other tables."""
    info = TABLES[table_id]
    cur.execute("DELETE FROM temp.compact_batch")
    cur.executemany("INSERT INTO temp.compact_batch VALUES (?, ?, ?, ?)", [(table_id, *k) for k in keys])
    rows = cur.execute(
        "SELECT b.k1, b.k2, b.k3, e.commit_id, e.op, e.value, e.changes FROM temp.compact_batch b "
        "CROSS JOIN entity_log e ON e.table_id = b.table_id AND e.k1 = b.k1 AND e.k2 = b.k2 "
        "AND e.k3 = b.k3 WHERE e.commit_id <= ? ORDER BY b.k1, b.k2, b.k3, e.commit_id", (h,))
    if table_id == IMAGES:
        return _fold_images(cur, keys, rows.fetchall(), h, active)
    at_h = _AtH(cur, h, active)
    folded = []
    for key, group in groupby(rows.fetchall(), key=lambda r: r[:3]):
        state = fold(info, [(op, v, c) for _k1, _k2, _k3, cid, op, v, c in group if active.get(cid)])
        if state is not None and at_h.alive(table_id, key, state):
            folded.append((key, state))
    cur.executemany("DELETE FROM entity_log WHERE table_id = ? AND k1 = ? AND k2 = ? AND k3 = ? "
                    "AND commit_id <= ?", [(table_id, *k, h) for k in keys])
    out = []
    for key, state in folded:
        if info.log is LogKind.VALUE:
            out.append((table_id, *key, 0, OP_CREATE, state, None))
        elif info.log is LogKind.TAG_ROW:   # the weight, NULL for multi_tags
            out.append((table_id, *key, 0, OP_CREATE, state[0], None))
        else:   # every logged column (rule 11)
            out.append((table_id, *key, 0, OP_CREATE, None,
                        json.dumps(state, separators=(',', ':'), ensure_ascii=False)))
    cur.executemany("INSERT INTO entity_log (table_id, k1, k2, k3, commit_id, op, value, changes) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", out)
    return []


def _fold_images(cur, keys, rows, h: int, active: dict) -> list[str]:
    """Images: the rows at or below H are replaced by nothing when the image is alive at H (an
    alive image needs no log row), and by one commit-0 purge row when it is purged at H and still
    has rows above H (a revival or a purge that may be undone). An image purged at H with no row
    above H is erased: its sha1 is returned unless an image row or another log row holds the
    same hash."""
    erased_hashes, keep = set(), []
    for key, group in groupby(rows, key=lambda r: r[:3]):
        group = list(group)
        ops = [op for _k1, _k2, _k3, cid, op, _v, _c in group if active.get(cid)]
        if not ops or ops[-1] != OP_DELETE:
            continue
        changes = group[-1][6]
        above = cur.execute("SELECT 1 FROM entity_log WHERE table_id = ? AND k1 = ? AND k2 = ? "
                            "AND k3 = ? AND commit_id > ? LIMIT 1", (IMAGES, *key, h)).fetchone()
        if above:
            keep.append((IMAGES, *key, 0, OP_DELETE, None, changes))
        else:
            erased_hashes.add(json.loads(changes)['hash'])
    cur.executemany("DELETE FROM entity_log WHERE table_id = ? AND k1 = ? AND k2 = ? AND k3 = ? "
                    "AND commit_id <= ?", [(IMAGES, *k, h) for k in keys])
    cur.executemany("INSERT INTO entity_log (table_id, k1, k2, k3, commit_id, op, value, changes) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", keep)
    erased = []
    for hx in sorted(erased_hashes):
        if cur.execute("SELECT 1 FROM images WHERE hash = ?", (bytes.fromhex(hx),)).fetchone():
            continue
        if cur.execute("SELECT 1 FROM entity_log WHERE table_id = ? AND json_extract(changes, '$.hash') = ? "
                       "LIMIT 1", (IMAGES, hx)).fetchone():
            continue
        erased.append(codec.hex_from_hash(bytes.fromhex(hx)))
    return erased


class _AtH:
    """States at H of the owners, read from the log (commit 0 and the active commits up to H).
    The same dead-owner rules as the resolver's `_ALIVE`, at H instead of now."""

    def __init__(self, cur, h: int, active: dict):
        self.cur = cur
        self.h = h
        self.active = active
        self._states = {}
        self._images = {}
        self._subimage_images = {}

    def state(self, table_id: int, key: tuple):
        k = (table_id, *key)
        if k not in self._states:
            rows = self.cur.execute(
                "SELECT commit_id, op, value, changes FROM entity_log WHERE table_id = ? AND k1 = ? "
                "AND k2 = ? AND k3 = ? AND commit_id <= ? ORDER BY commit_id", (table_id, *key, self.h))
            self._states[k] = fold(TABLES[table_id], [(op, v, c) for cid, op, v, c in rows
                                                      if self.active.get(cid)])
        return self._states[k]

    def image(self, image_id) -> bool:
        """An image is alive at H unless its last active log row at or below H is a purge.
        Images fold before the rows they own, so an image erased at H has no row and no log row
        left, and one purged at H with rows above keeps a commit-0 purge row."""
        if image_id not in self._images:
            rows = self.cur.execute(
                "SELECT commit_id, op FROM entity_log WHERE table_id = ? AND k1 = ? AND k2 = 0 "
                "AND k3 = 0 ORDER BY commit_id", (IMAGES, image_id)).fetchall()
            ops = [op for cid, op in rows if cid <= self.h and self.active.get(cid)]
            if ops and ops[-1] == OP_DELETE:
                alive = False
            else:
                alive = bool(rows) or self.cur.execute(
                    "SELECT 1 FROM images WHERE id = ?", (image_id,)).fetchone() is not None
            self._images[image_id] = alive
        return self._images[image_id]

    def prop(self, pid):
        return self.state(PROPERTIES, (pid, 0, 0))

    def tag(self, tag_id) -> bool:
        s = self.state(TAGS, (tag_id, 0, 0))
        return s is not None and (s['list_id'] is None or self.state(TAG_LISTS, (s['list_id'], 0, 0)) is not None)

    def subimage(self, subimage_id) -> bool:
        """A subimage is alive at H when created and not deleted at H, and its image is alive
        at H. Its image id is k1 of its log key (or of its row)."""
        if subimage_id not in self._subimage_images:
            row = self.cur.execute("SELECT image_id FROM subimages WHERE id = ?", (subimage_id,)).fetchone()
            if row is None:   # a dead subimage: its image is only in its log key
                row = self.cur.execute("SELECT k1 FROM entity_log WHERE table_id = ? AND k2 = ? LIMIT 1",
                                       (SUBIMAGES, subimage_id)).fetchone()
            self._subimage_images[subimage_id] = None if row is None else row[0]
        image_id = self._subimage_images[subimage_id]
        if image_id is None:
            return False
        s = self.state(SUBIMAGES, (image_id, subimage_id, 0))
        return s is not None and self.alive(SUBIMAGES, (image_id, subimage_id, 0), s)

    def alive(self, table_id: int, key: tuple, state) -> bool:
        if table_id == TAGS:
            return state['list_id'] is None or self.state(TAG_LISTS, (state['list_id'], 0, 0)) is not None
        if table_id == SUBIMAGES:
            return self.image(key[0])
        if table_id in VALUE_TABLE_IDS or table_id in TAG_TABLE_IDS:
            p = self.prop(key[0])
            if p is None or not kind_matches(table_id, p['dtype'], p['mode']):
                return False
            owner = ROW_OWNER[table_id]
            if owner == INSTANCES and self.state(INSTANCES, (key[1], 0, 0)) is None:
                return False
            if owner == IMAGES and not self.image(key[1]):
                return False
            if owner == SUBIMAGES and not self.subimage(key[1]):
                return False
            if table_id in TAG_TABLE_IDS:
                return self.tag(key[2])
            return p['dtype'] != codec.TAG or self.tag(state)
        return True   # schema and structure: alive by their own log (file / folder / source
                      # references are kept true by the writer and the resolver's check)
