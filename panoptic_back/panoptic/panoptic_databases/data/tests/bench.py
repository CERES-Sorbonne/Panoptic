"""Time of the main operations on a made-up project. The figures of ../BENCHMARKS.md come from here.

`python bench.py [N]`: N contents (default 150,000), each with one file and one instance."""
import random
import sys
import tempfile
import time
from pathlib import Path

sys.path[:0] = [str(Path(__file__).parents[4])]

from panoptic.panoptic_databases.data import compaction
from panoptic.panoptic_databases.data.reader import Reader
from panoptic.panoptic_databases.data.schema import open_data_db
from panoptic.panoptic_databases.data.table_ids import (
    CONTENTS, FILE_SOURCES, FILES, FOLDERS, INSTANCES, PROPERTIES, TAG_LISTS, TAGS,
)
from panoptic.panoptic_databases.data.writer import AddTags, Create, Delete, Restore, Value, Writer

NUMBER, TAGGED, TEXT, ZONES, N_TAGS = 101, 102, 103, 104, 100


def timed(name, run, times=1):
    """Run it `times` times and print the median."""
    took = []
    for _ in range(times):
        start = time.perf_counter()
        out = run()
        took.append(time.perf_counter() - start)
    print(f'{name:48s} {sorted(took)[len(took) // 2] * 1000:10.1f} ms', flush=True)
    return out


def bench(folder: Path, n: int) -> None:
    path = folder / 'data.db'
    conn = open_data_db(path)
    writer, reader, rng = Writer(conn), Reader(conn), random.Random(1)

    def commit(*writes):
        return writer.commit('ui', None, list(writes))

    def switch(c, on):
        return lambda: writer.set_commit_active(c.id, on)

    def some():
        return rng.sample(every, 1000)

    def size() -> str:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        rows, = conn.execute("SELECT count(*) FROM entity_log").fetchone()
        return f'{path.stat().st_size / 1e6:.0f} MB, {rows:,} rows in the history'

    every = range(1, n + 1)
    commit(Create(TAG_LISTS, 1, {'name': 'l'}),
           *[Create(TAGS, i, {'list_id': 1, 'value': str(i)}) for i in range(1, N_TAGS + 1)],
           Create(PROPERTIES, NUMBER, {'dtype': 'number', 'mode': 'instance'}),
           Create(PROPERTIES, TAGGED, {'dtype': 'multi_tags', 'mode': 'instance', 'tag_list_id': 1}),
           Create(PROPERTIES, TEXT, {'dtype': 'text', 'mode': 'content'}),
           Create(PROPERTIES, ZONES, {'dtype': 'zones', 'mode': 'content', 'tag_list_id': 1}),
           Create(FILE_SOURCES, 1, {'dtype': 'local', 'root_url': '/r'}), Create(FOLDERS, 1, {'source_id': 1, 'name': ''}),
           *[Create(FOLDERS, i, {'source_id': 1, 'parent': 1, 'name': str(i)}) for i in range(2, 1001)])

    print(f'# {n:,} contents, files and instances\n\n## Large writes, one commit each')
    timed('import: contents, files, instances', lambda: commit(*[w for i in every for w in (
        Create(CONTENTS, i, {'hash': b'\x01' + rng.randbytes(20)}),
        Create(FILES, i, {'folder_id': 1 + i % 1000, 'content_id': i, 'name': f'{i}.jpg'}),
        Create(INSTANCES, i, {'contents': [i]}))]))
    timed('a number on each instance', lambda: commit(*[Value(NUMBER, i, i) for i in every]))
    timed('a text on each content', lambda: commit(*[Value(TEXT, i, f't{i}') for i in every]))
    timed('2 tags on each instance', lambda: commit(
        *[Value(TAGGED, i, [1 + i % N_TAGS, 1 + (i + 7) % N_TAGS]) for i in every]))
    timed('2 zones on 1 content in 10', lambda: commit(
        *[Value(ZONES, i, [[0, 0, 5 + k, 5, None, [[1 + i % N_TAGS, .5]]] for k in range(2)]) for i in every[::10]]))
    print(size())

    print('\n## Small writes')
    timed('1 number', lambda: commit(Value(NUMBER, 5, rng.randrange(10 ** 6))), 31)
    timed('1,000 numbers', lambda: commit(*[Value(NUMBER, i, rng.randrange(99)) for i in some()]), 7)
    timed('1,000 cells of tags, set', lambda: commit(*[Value(TAGGED, i, [rng.randrange(1, 101)]) for i in some()]), 7)
    timed('1,000 tags added', lambda: commit(*[AddTags(TAGGED, i, [rng.randrange(1, 101)]) for i in some()]), 7)

    print('\n## Reads')
    for name, pid in (('numbers', NUMBER), ('texts', TEXT), ('tags', TAGGED), ('zones', ZONES)):
        timed(f'a column of {name}', lambda: reader.load_column(pid), 5)
    timed('the number of cells of each tag', lambda: reader.tag_counts(TAGGED), 5)
    timed('every instance', reader.instances, 3)
    timed('every file', reader.files, 3)
    since = reader.sequence()
    timed('changes: nothing new', lambda: reader.changes_since(since), 5)
    commit(*[Value(NUMBER, i, 3) for i in some()])
    timed('changes: 1,000 numbers', lambda: reader.changes_since(since), 5)

    print('\n## Delete, undo, restore')
    for name, writes, back in (
            ('1 tag', [Delete(TAGS, 5)], [Restore(TAGS, 5)]),
            ('the property of tags', [Delete(PROPERTIES, TAGGED)], [Restore(PROPERTIES, TAGGED)]),
            ('1 instance in 3', [Delete(INSTANCES, i) for i in every[::3]], [Restore(INSTANCES, i) for i in every[::3]]),
            ('the source, with every file', [Delete(FILE_SOURCES, 1)], [Restore(FILE_SOURCES, 1)])):
        c = timed(f'delete {name}', lambda: commit(*writes))
        timed('  undo', switch(c, False))
        switch(c, True)()
        timed('  restore', lambda: commit(*back))

    print('\n## Maintenance')
    last, = conn.execute("SELECT max(id) FROM commits").fetchone()
    print(size())
    timed('compact everything', lambda: compaction.compact(conn, last))
    print(size())
    commit(Delete(TAGS, 9))
    timed('erase 1 tag', lambda: compaction.erase(conn))
    commit(Delete(FILE_SOURCES, 1))
    timed('erase the source, with every file', lambda: compaction.erase(conn))
    conn.close()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as d:
        bench(Path(d), int(sys.argv[1]) if len(sys.argv) > 1 else 150_000)
