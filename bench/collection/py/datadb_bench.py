"""data.db benchmark: the same script runs before and after the
dead-rows work, through the public API only (`open_data_db`, `Writer`, `CommitGroup`, `Reader`,
`compaction` (B11, B12 when `erase_deleted` exists), and `erase_dead_cells`).

    panoptic_back/.venv/bin/python bench/collection/py/datadb_bench.py --n=200000 --tag=before \
        [--db=<path>] [--reps=5] [--only=subcontents,history,contention] [--work=<dir>]

`--only` runs the named extra measures instead of B0-B12, each on a copy of one built db kept in
`--work` (default: the results folder): `subcontents` (B13: delete a 1M-subcontent detector run,
undo, redo), `history` (B14: compact at 90% of a 10k-commit history), `contention` (B15: one-cell
UI writes while a plugin process commits N values, as one commit and in 50k batches).

Writes one JSONL line per measure into bench/collection/results/datadb/<tag>-<n>.jsonl
(seconds; median of `reps` warm runs where a measure can repeat). The built data.db is kept at
`--db` (default bench/collection/results/datadb/<tag>-<n>.db).
"""
import hashlib
import json
import os
import random
import shutil
import statistics
import subprocess
import threading
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'panoptic_back'))

from panoptic_datadb import reader as reader_mod  # noqa: E402
from panoptic.core.databases.datadb import compaction, file_reads  # noqa: E402
from panoptic.core.databases.datadb.api import Adapter  # noqa: E402
from panoptic_datadb.reader import Reader  # noqa: E402
from panoptic_datadb.schema import open_data_db  # noqa: E402
from panoptic_datadb.table_ids import (  # noqa: E402
    CONTENTS, FILE_SOURCES, FILES, FOLDERS, INSTANCES, PROPERTIES, TAG_LISTS, TAGS,
)
from panoptic_datadb.writer import CommitGroup, Create, Delete, Value, Writer  # noqa: E402


def arg(name, default=None):
    p = f'--{name}='
    return next((a[len(p):] for a in sys.argv[1:] if a.startswith(p)), default)


N = int(arg('n', 200_000))
TAG = arg('tag', 'before')
REPS = int(arg('reps', 5))
BATCH = 50_000
OUT_DIR = ROOT / 'bench/collection/results/datadb'
OUT_DIR.mkdir(parents=True, exist_ok=True)
ONLY = [x for x in arg('only', '').split(',') if x]
OUT = OUT_DIR / (f'{TAG}-{N}.jsonl' if not ONLY else f'{TAG}-{N}-{"-".join(ONLY)}.jsonl')
WORK = Path(arg('work', OUT_DIR))
DB = Path(arg('db', OUT_DIR / f'{TAG}-{N}.db'))
AUTHOR = 'bench'
rnd = random.Random(1)
out = open(OUT, 'w')


def record(name, seconds, **extra):
    line = {'measure': name, 'n': N, 'tag': TAG, 'seconds': round(seconds, 6), **extra}
    out.write(json.dumps(line) + '\n')
    out.flush()
    print(json.dumps(line), flush=True)


def timed(fn):
    t = time.perf_counter()
    r = fn()
    return time.perf_counter() - t, r


def median_of(fn, reps=REPS):
    fn()   # warm
    return statistics.median(timed(fn)[0] for _ in range(reps))


def content_hash(i: int) -> bytes:
    return b'\x01' + hashlib.sha1(str(i).encode()).digest()


# --- B0 build ---------------------------------------------------------------------------------

def schema_writes(w: Writer):
    lists = w.reserve_ids('tag_lists', 2)
    props = w.reserve_ids('properties', 8)
    tags = w.reserve_ids('tags', 70)
    src = w.reserve_ids('file_sources', 1)[0]
    folders = w.reserve_ids('folders', 100)
    p = dict(zip(['number', 'text', 'date', 'checkbox', 'tag', 'multi_tags', 'file_number', 'extra'], props))
    changes = [Create(TAG_LISTS, lists[0], {'name': 'mono'}), Create(TAG_LISTS, lists[1], {'name': 'multi'})]
    for name, dtype, mode, lst in [('number', 'number', 'instance', None), ('text', 'text', 'instance', None),
                                   ('date', 'date', 'instance', None), ('checkbox', 'checkbox', 'instance', None),
                                   ('tag', 'tag', 'instance', lists[0]), ('multi_tags', 'multi_tags', 'instance', lists[1]),
                                   ('file_number', 'number', 'file', None)]:
        fields = {'dtype': dtype, 'mode': mode, 'name': name}
        if lst is not None:
            fields['tag_list_id'] = lst
        changes.append(Create(PROPERTIES, p[name], fields))
    mono, multi = list(tags[:20]), list(tags[20:])
    changes += [Create(TAGS, t, {'list_id': lists[0], 'value': f'm{t}', 'parents': []}) for t in mono]
    changes += [Create(TAGS, t, {'list_id': lists[1], 'value': f't{t}', 'parents': []}) for t in multi]
    changes.append(Create(FILE_SOURCES, src, {'dtype': 'local', 'name': 'bench', 'root_url': '/bench'}))
    changes.append(Create(FOLDERS, folders[0], {'source_id': src, 'parent': None, 'name': ''}))
    changes += [Create(FOLDERS, f, {'source_id': src, 'parent': folders[0], 'name': f'd{f}'}) for f in folders[1:]]
    w.commit('bench', AUTHOR, changes)
    return p, mono, multi, list(folders)


def import_rows(w: Writer, group: CommitGroup, start: int, count: int, folders, props: dict,
                mono=None, multi=None, all_values=True):
    """`count` contents, files and instances from hash index `start`, with values."""
    for b in range(start, start + count, BATCH):
        k = min(BATCH, start + count - b)
        cids = w.register_contents([content_hash(i) for i in range(b, b + k)])
        fids = w.reserve_ids('files', k)
        iids = w.reserve_ids('instances', k)
        changes = []
        for j, (h, cid) in enumerate(cids.items()):
            i = b + j
            changes.append(Create(CONTENTS, cid, {'size': 1000 + i, 'hash': h}))
            changes.append(Create(FILES, fids[j], {'folder_id': folders[i % len(folders)], 'content_id': cid,
                                                   'name': f'f{i}.jpg', 'size': 1000 + i, 'mtime': i}))
            changes.append(Create(INSTANCES, iids[j], {'contents': [[cid, fids[j]]]}))
            changes.append(Value(props['number'], iids[j], i))
            if all_values:
                changes.append(Value(props['text'], iids[j], f'text {i}'))
                changes.append(Value(props['date'], iids[j], f'2024-{1 + i % 12:02d}-{1 + i % 28:02d}'))
                changes.append(Value(props['checkbox'], iids[j], bool(i % 2)))
                changes.append(Value(props['tag'], iids[j], mono[i % 20]))
                changes.append(Value(props['multi_tags'], iids[j], rnd.sample(multi, 1 + i % 4)))
                changes.append(Value(props['file_number'], cid, i * 2))
        group.commit(changes)


def build():
    for suffix in ('', '-wal', '-shm'):
        Path(str(DB) + suffix).unlink(missing_ok=True)
    conn = open_data_db(DB)
    w = Writer(conn)
    props, mono, multi, folders = schema_writes(w)
    import_rows(w, CommitGroup(w, 'import', AUTHOR), 0, N, folders, props, mono, multi)
    return conn, w, props, folders


# --- measures ---------------------------------------------------------------------------------

def b1(r: Reader, props, label='B1'):
    for name in ['number', 'text', 'date', 'checkbox', 'tag', 'multi_tags', 'file_number']:
        record(f'{label} load_column {name}', median_of(lambda: r.load_column(props[name])))


def b3(conn, label='B3'):
    for t in ('instances', 'contents', 'files'):
        record(f'{label} count {t}', median_of(lambda: conn.execute(f'SELECT COUNT(*) FROM {t} WHERE deleted = 0').fetchone()))
    a = Adapter(conn)
    record(f'{label} level_counts', median_of(lambda: file_reads.level_counts(a)))


def b2(conn, w: Writer, r: Reader, props, iids):
    seq = r.sequence()
    t0 = time.perf_counter()
    for k in range(2000):
        row = rnd.choice(iids)
        w.commit('bench', AUTHOR, [Value(props['number'], row, None if k % 2 else k)])
        r.changes_since(seq)
        seq = r.sequence()
    record('B2 2000 one-cell commits + changes_since', time.perf_counter() - t0)
    before = r.sequence()
    w.commit('bench', AUTHOR, [Value(props['text'], i, None) for i in iids[:100_000]])
    record('B2 changes_since over a 100k-cell clear', median_of(lambda: r.changes_since(before)))
    w.undo(AUTHOR)


def cleanup(conn):
    fn = reader_mod.erase_dead_cells
    return fn(conn)


def main():
    t_build, (conn, w, props, folders) = timed(build)
    record('B0 build', t_build)
    r = Reader(conn)
    iids = [x[0] for x in conn.execute('SELECT id FROM instances WHERE deleted = 0 ORDER BY id')]
    b1(r, props)
    b2(conn, w, r, props, iids)
    b3(conn)

    # B4 import 50k more, B5 undo / redo of it, then B1 and B3 "after undo"
    group = CommitGroup(w, 'import', AUTHOR)
    record('B4 import 50k', timed(lambda: import_rows(w, group, N, 50_000, folders, props, all_values=False))[0])
    record('B5 undo 50k import', timed(lambda: w.undo(AUTHOR))[0])
    record('B5 redo 50k import', timed(lambda: w.redo(AUTHOR))[0])
    w.undo(AUTHOR)
    b1(r, props, 'B5 after undo: B1')
    b3(conn, 'B5 after undo: B3')

    # B6 delete the number property (N cells), then undo
    record('B6 delete number property', timed(lambda: w.commit('bench', AUTHOR, [Delete(PROPERTIES, props['number'])]))[0])
    record('B6 undo property delete', timed(lambda: w.undo(AUTHOR))[0])

    # B7 remove 10% of the instances (files and orphan contents with them), then undo
    some = iids[::10]
    record('B7 remove 10% instances', timed(lambda: w.remove(instances=some, author=AUTHOR))[0], rows=len(some))
    record('B7 undo remove', timed(lambda: w.undo(AUTHOR))[0])

    # B8 clear 100k cells, then the open-time cleanup
    record('B8 clear 100k cells', timed(lambda: w.commit('bench', AUTHOR,
                                                         [Value(props['date'], i, None) for i in iids[:100_000]]))[0])
    record('B8 open-time cleanup', timed(lambda: cleanup(conn))[0])

    # B12 compaction of the whole history, the undone 50k import of B4 included (erased: never
    # created at H): one write transaction, so this is how long writers are blocked
    if hasattr(compaction, 'erase_deleted'):
        last = conn.execute('SELECT MAX(id) FROM commits').fetchone()[0]
        resets = []
        kw = {'on_reset': resets.append} if 'on_reset' in compaction.compact.__code__.co_varnames else {}
        record('B12 compact after an undone 50k import', timed(lambda: compaction.compact(conn, last, **kw))[0],
               reset=bool(resets))

        # B11 erase_deleted after deleting 10 folders and their files (cascade by reference)
        gone = folders[1:11]
        nfiles = conn.execute('SELECT COUNT(*) FROM files WHERE deleted = 0 AND folder_id IN (%s)'
                              % ','.join(map(str, gone))).fetchone()[0]
        record('B11 remove 10 folders', timed(lambda: w.remove(folders=gone, author=AUTHOR))[0], files=nfiles)
        resets = []
        kw = {'on_reset': resets.append} if 'on_reset' in compaction.erase_deleted.__code__.co_varnames else {}
        record('B11 erase_deleted of the 10 folders', timed(lambda: compaction.erase_deleted(conn, **kw))[0],
               files=nfiles, reset=bool(resets))

    # B10 file size
    conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    pages, size = conn.execute('PRAGMA page_count').fetchone()[0], conn.execute('PRAGMA page_size').fetchone()[0]
    try:
        per = dict(conn.execute('SELECT name, SUM(pgsize) FROM dbstat GROUP BY name ORDER BY 2 DESC'))
    except Exception:
        per = None
    record('B10 file size', 0, bytes=pages * size, per_object=per)
    conn.close()


# --- B13-B15 (--only) -------------------------------------------------------------------------

def db_bytes(conn, path=None):
    """Main file size after a full checkpoint, and the WAL size before it."""
    wal = os.path.getsize(f'{path}-wal') if path and os.path.exists(f'{path}-wal') else 0
    conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    return os.path.getsize(path) if path else None, wal


def log_rows(conn):
    return conn.execute('SELECT COUNT(*) FROM entity_log').fetchone()[0]


class WalPeak:
    """Polls the WAL file size every 5 ms while a block runs."""

    def __init__(self, path):
        self.path, self.peak, self.stop = f'{path}-wal', 0, threading.Event()

    def __enter__(self):
        def run():
            while not self.stop.wait(0.005):
                try:
                    self.peak = max(self.peak, os.path.getsize(self.path))
                except OSError:
                    pass
        self.thread = threading.Thread(target=run, daemon=True)
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.stop.set()
        self.thread.join()


def base_db():
    """The built N db at WORK/base-<n>.db (built once, reused while it exists)."""
    WORK.mkdir(parents=True, exist_ok=True)
    base = WORK / f'base-{N}.db'
    if not base.exists():
        global DB
        DB = WORK / f'base-{N}.db.tmp'
        t, (conn, _w, _p, _f) = timed(build)
        record('B0 build', t)
        conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
        conn.close()
        os.replace(DB, base)
        for suffix in ('-wal', '-shm'):
            Path(str(DB) + suffix).unlink(missing_ok=True)
    return base


def work_copy(name):
    path = WORK / f'{name}-{N}.db'
    for suffix in ('', '-wal', '-shm'):
        Path(str(path) + suffix).unlink(missing_ok=True)
    shutil.copyfile(base_db(), path)
    return path


def bench_props(conn):
    return {name: pid for pid, name in conn.execute('SELECT id, name FROM properties WHERE deleted = 0')}


def b13_subcontents():
    """B13: a detector run makes one subcontent per content (N, one commit), then one commit
    deletes them all (N dead rows), then undo and redo of that delete."""
    path = work_copy('b13')
    conn = open_data_db(path)
    w = Writer(conn)
    roots = [x[0] for x in conn.execute('SELECT id FROM contents WHERE deleted = 0 ORDER BY id')]
    ids = w.reserve_ids('contents', len(roots))
    # one group of 1000-row commits, as a detector plugin writes them in batches
    group = CommitGroup(w, 'plugin:detector', AUTHOR)
    zone = {'label': 'face', 'x0': 1000, 'y0': 1000, 'x1': 5000, 'y1': 5000, 'polygon': None}
    t = timed(lambda: [group.commit([Create(CONTENTS, sid, {'parent_id': root, **zone})
                                     for sid, root in zip(ids[b:b + 1000], roots[b:b + 1000])])
                       for b in range(0, len(ids), 1000)])[0]
    record('B13 create detector run (1000-row commits)', t, rows=len(ids))
    one = {}
    for k in (1000, 2000, 4000):
        c = conn.execute('SELECT id FROM contents WHERE deleted = 0 AND id NOT IN '
                         '(SELECT content_id FROM content_zones) ORDER BY id LIMIT ?', (k,)).fetchall()
        sub = w.reserve_ids('contents', k)
        one[k] = timed(lambda: w.commit('plugin:detector', AUTHOR, [
            Create(CONTENTS, sid, {'parent_id': r[0], **zone}) for sid, r in zip(sub, c)]))[0]
        w.undo(AUTHOR)
    record('B13 create k subcontents in one commit', 0, **{str(k): v for k, v in one.items()})
    runs = []
    for _ in range(3):
        size0, _ = db_bytes(conn, path)
        log0 = log_rows(conn)
        step = {}
        for name, fn in [('delete', lambda: w.commit('bench', AUTHOR, [Delete(CONTENTS, i) for i in ids])),
                         ('undo', lambda: w.undo(AUTHOR)), ('redo', lambda: w.redo(AUTHOR))]:
            l0 = log_rows(conn)
            with WalPeak(path) as peak:
                t = timed(fn)[0]
            size, _ = db_bytes(conn, path)
            step[name] = {'seconds': t, 'wal_peak': peak.peak, 'log_rows': log_rows(conn) - l0, 'db_bytes': size}
        w.undo(AUTHOR)   # alive again for the next run
        runs.append({'db_before': size0, 'log_before': log0, **step})
        record('B13 run', 0, **runs[-1])
    for name in ('delete', 'undo', 'redo'):
        record(f'B13 {name} {len(ids)} subcontents', statistics.median(r[name]['seconds'] for r in runs),
               wal_peak=statistics.median(r[name]['wal_peak'] for r in runs),
               log_rows=runs[0][name]['log_rows'], db_before=runs[0]['db_before'],
               db_after=runs[0][name]['db_bytes'])
    conn.close()


def history(conn, commits=10_000):
    """`commits` UI commits over the N instances: value edits of 1-5 cells on a skewed hot set,
    tag changes, instance deletes, and 5% undone."""
    w = Writer(conn)
    p = bench_props(conn)
    iids = [x[0] for x in conn.execute('SELECT id FROM instances WHERE deleted = 0 ORDER BY id')]
    mono = [x[0] for x in conn.execute('SELECT id FROM tags WHERE value LIKE "m%" AND deleted = 0')]
    multi = [x[0] for x in conn.execute('SELECT id FROM tags WHERE value LIKE "t%" AND deleted = 0')]
    hot = iids[:len(iids) // 50]
    pick = lambda: rnd.choice(hot) if rnd.random() < 0.8 else rnd.choice(iids)
    alive = set(iids)
    for k in range(commits):
        kind = k % 10
        if kind < 6:
            changes = [Value(p['number' if kind % 2 else 'text'], pick(), k if kind % 2 else f'edit {k}')
                       for _ in range(rnd.randint(1, 5))]
        elif kind < 9:
            changes = [Value(p['tag'], pick(), rnd.choice(mono)),
                       Value(p['multi_tags'], pick(), rnd.sample(multi, 2))]
        else:
            row = rnd.choice(iids)
            if row not in alive:
                continue
            alive.discard(row)
            changes = [Delete(INSTANCES, row)]
        try:
            w.commit('ui', AUTHOR, changes)
        except Exception:
            continue
        if rnd.random() < 0.05:
            w.undo(AUTHOR)


def b14_history():
    """B14: compact at the commit at 90% of a history (the N import, then 10k UI commits)."""
    path = work_copy('b14')
    conn = open_data_db(path)
    record('B14 10k UI commits', timed(lambda: history(conn))[0])
    commits = [x[0] for x in conn.execute('SELECT id FROM commits WHERE id > 0 ORDER BY id')]
    horizon = commits[int(len(commits) * 0.9)]
    size, _ = db_bytes(conn, path)
    record('B14 before', 0, commits=len(commits), log_rows=log_rows(conn), bytes=size, horizon=horizon)
    conn.close()
    runs = []
    for k in range(3):
        cp = WORK / f'b14-{N}-run.db'
        for suffix in ('', '-wal', '-shm'):
            Path(str(cp) + suffix).unlink(missing_ok=True)
        shutil.copyfile(path, cp)
        c = open_data_db(cp)
        t = timed(lambda: compaction.compact(c, horizon))[0]
        size, _ = db_bytes(c, cp)
        left = c.execute('SELECT COUNT(*) FROM commits WHERE id > 0').fetchone()[0]
        free = c.execute('PRAGMA freelist_count').fetchone()[0] * c.execute('PRAGMA page_size').fetchone()[0]
        run = {'log_rows': log_rows(c), 'bytes': size, 'free_bytes': free, 'commits_left': left}
        if k == 0:
            run['vacuum_seconds'] = timed(lambda: c.execute('VACUUM'))[0]
            run['bytes_vacuumed'], _ = db_bytes(c, cp)
        c.close()
        runs.append((t, run))
        record('B14 compact run', t, **run)
    record('B14 compact at 90%', statistics.median(t for t, _ in runs), **runs[0][1])


# The plugin side of B15, run in its own process (an SDK plugin is a process of its own):
# builds `n` value changes, says "go", commits them (one commit, or `batch` rows per commit of
# one group), then prints the commit's start and end (time.time()).
PLUGIN_CHILD = r"""
import sys, time
sys.path.insert(0, sys.argv[1])
from panoptic_datadb.schema import open_data_db
from panoptic_datadb.writer import CommitGroup, Value, Writer
path, prop, n, batch = sys.argv[2], int(sys.argv[3]), int(sys.argv[4]), int(sys.argv[5])
conn = open_data_db(path)
w = Writer(conn)
rows = [x[0] for x in conn.execute('SELECT id FROM instances WHERE deleted = 0 ORDER BY id LIMIT ?', (n,))]
changes = [Value(prop, r, float(i)) for i, r in enumerate(rows)]
print('go', flush=True)
time.sleep(0.5)
t0 = time.time()
if batch:
    g = CommitGroup(w, 'plugin:bench', 'plugin')
    for b in range(0, len(changes), batch):
        g.commit(changes[b:b + batch])
else:
    w.commit('plugin:bench', 'plugin', changes)
print(t0, time.time(), flush=True)
"""


def b15_contention():
    """B15: one-cell UI writes (own connection, `Writer.commit`) every 10 ms while a plugin
    process commits N values of a new property."""
    path = work_copy('b15')
    conn = open_data_db(path)
    w = Writer(conn)
    pid = w.reserve_ids('properties', 1)[0]
    w.commit('bench', AUTHOR, [Create(PROPERTIES, pid, {'dtype': 'number', 'mode': 'instance', 'name': 'plugin'})])
    p = bench_props(conn)
    iids = [x[0] for x in conn.execute('SELECT id FROM instances WHERE deleted = 0 ORDER BY id LIMIT 1000')]
    for batch in (0, BATCH):
        runs = []
        for _ in range(3):
            child = subprocess.Popen([sys.executable, '-c', PLUGIN_CHILD, str(ROOT / 'panoptic_datadb'),
                                      str(path), str(pid), str(N), str(batch)],
                                     stdout=subprocess.PIPE, text=True)
            assert child.stdout.readline().strip() == 'go'
            lat = []   # (start, seconds)
            done = threading.Event()
            out = {}
            threading.Thread(target=lambda: (out.setdefault('line', child.stdout.readline()), done.set()),
                             daemon=True).start()
            k = 0
            while not done.is_set():
                t0 = time.time()
                w.commit('ui', AUTHOR, [Value(p['number'], rnd.choice(iids), k)])
                lat.append((t0, time.time() - t0))
                k += 1
                time.sleep(0.01)
            child.wait()
            start, end = map(float, out['line'].split())
            during = sorted(s for t, s in lat if t < end and t + s > start)
            whole = sum(1 for t, s in lat if t <= start + 0.05 and t + s >= end - 0.05)
            run = {'plugin_seconds': end - start, 'writes': len(during),
                   'p50': during[len(during) // 2] if during else None,
                   'p95': during[int(len(during) * 0.95)] if during else None,
                   'max': during[-1] if during else None, 'waited_whole': whole}
            runs.append(run)
            record(f'B15 run batch={batch or "none"}', end - start, **run)
        med = lambda k: statistics.median(r[k] for r in runs if r[k] is not None)
        record(f'B15 UI write during a {N}-row plugin commit, batch={batch or "one commit"}',
               med('plugin_seconds'), p50=med('p50'), p95=med('p95'), max=med('max'),
               writes=med('writes'), waited_whole=med('waited_whole'))
    conn.close()


EXTRA = {'subcontents': b13_subcontents, 'history': b14_history, 'contention': b15_contention}


if __name__ == '__main__':
    if ONLY:
        for name in ONLY:
            EXTRA[name]()
    else:
        main()
