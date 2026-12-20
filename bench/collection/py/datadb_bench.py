"""data.db benchmark: the same script runs before and after the
dead-rows work, through the public API only (`open_data_db`, `Writer`, `CommitGroup`, `Reader`,
`compaction` (B11, B12 when `erase_deleted` exists), and `erase_dead_cells`).

    panoptic_back/.venv/bin/python bench/collection/py/datadb_bench.py --n=200000 --tag=before \
        [--db=<path>] [--reps=5] [--upgrade=<layout 7 file>]

Writes one JSONL line per measure into bench/collection/results/datadb/<tag>-<n>.jsonl
(seconds; median of `reps` warm runs where a measure can repeat). The built data.db is kept at
`--db` (default bench/collection/results/datadb/<tag>-<n>.db): the "before" file is B9's input.
"""
import hashlib
import json
import os
import random
import shutil
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'panoptic_back'))

from panoptic.core.databases.layout3 import compaction, file_reads, reader as reader_mod  # noqa: E402
from panoptic.core.databases.layout3.adapter import Adapter  # noqa: E402
from panoptic.core.databases.layout3.reader import Reader  # noqa: E402
from panoptic.core.databases.layout3.schema import open_data_db  # noqa: E402
from panoptic.core.databases.layout3.table_ids import (  # noqa: E402
    CONTENTS, FILE_SOURCES, FILES, FOLDERS, INSTANCES, PROPERTIES, TAG_LISTS, TAGS,
)
from panoptic.core.databases.layout3.writer import CommitGroup, Create, Delete, Value, Writer  # noqa: E402


def arg(name, default=None):
    p = f'--{name}='
    return next((a[len(p):] for a in sys.argv[1:] if a.startswith(p)), default)


N = int(arg('n', 200_000))
TAG = arg('tag', 'before')
REPS = int(arg('reps', 5))
BATCH = 50_000
OUT_DIR = ROOT / 'bench/collection/results/datadb'
OUT_DIR.mkdir(parents=True, exist_ok=True)
OUT = OUT_DIR / f'{TAG}-{N}.jsonl'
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

    # B9 (after only): the 7 -> 8 upgrade of a copy of the "before" file
    src = arg('upgrade')
    if src:
        copy = OUT_DIR / f'upgrade-{N}.db'
        shutil.copy(src, copy)
        t, c = timed(lambda: open_data_db(copy, create=False))
        record('B9 upgrade 7 -> 8', t)
        c.close()
        copy.unlink()

    # B10 file size
    conn.execute('PRAGMA wal_checkpoint(TRUNCATE)')
    pages, size = conn.execute('PRAGMA page_count').fetchone()[0], conn.execute('PRAGMA page_size').fetchone()[0]
    try:
        per = dict(conn.execute('SELECT name, SUM(pgsize) FROM dbstat GROUP BY name ORDER BY 2 DESC'))
    except Exception:
        per = None
    record('B10 file size', 0, bytes=pages * size, per_object=per)
    conn.close()


if __name__ == '__main__':
    main()
