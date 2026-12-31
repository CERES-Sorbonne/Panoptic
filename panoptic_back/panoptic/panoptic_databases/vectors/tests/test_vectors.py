"""The rules of CONTRACT.md, on the file, the writer and the reader."""
import sqlite3
import subprocess
import sys
from array import array
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest

from panoptic.panoptic_databases.vectors.reader import Reader
from panoptic.panoptic_databases.vectors.schema import LAYOUT_VERSION, PAGE_SIZE, TABLES, open_vectors_db
from panoptic.panoptic_databases.vectors.writer import PART_SIZE, Array, Writer, WriteError
from panoptic.panoptic_databases.sqlite import DamagedFileError, FileVersionError

ROOT = Path(__file__).parents[4]


@pytest.fixture
def path(tmp_path):
    return tmp_path / 'vectors.db'


@pytest.fixture
def conn(path):
    c = open_vectors_db(path)
    yield c
    c.close()


@pytest.fixture
def w(conn):
    return Writer(conn)


@pytest.fixture
def r(conn):
    return Reader(conn)


def dump(conn):
    return {t: conn.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in TABLES}


# The module and the file

def test_it_imports_nothing_from_the_backend_nor_from_the_other_databases():
    code = ("import sys, panoptic.panoptic_databases.vectors.writer, panoptic.panoptic_databases.vectors.schema; "
            "print(sorted(m for m in sys.modules if m.startswith('panoptic') "
            "and not m.startswith('panoptic.panoptic_databases.vectors')))")
    out = subprocess.run([sys.executable, '-c', code], cwd=ROOT, capture_output=True, text=True)
    assert out.stdout.strip() == "['panoptic', 'panoptic.panoptic_databases', 'panoptic.panoptic_databases.sqlite']", out.stderr


def test_tables(conn):
    rows = {n: strict for s, n, _k, _c, _w, strict in conn.execute("PRAGMA table_list")
            if s == 'main' and not n.startswith('sqlite_')}
    assert rows == dict.fromkeys(TABLES, 1)
    assert conn.execute("SELECT count(*) FROM sqlite_master WHERE type = 'trigger'").fetchone() == (0,)
    assert conn.execute("PRAGMA user_version").fetchone() == (LAYOUT_VERSION,)


def test_open_modes(path):
    with pytest.raises(sqlite3.OperationalError):
        open_vectors_db(path, create=False)
    assert not path.exists()
    open_vectors_db(path).close()
    ro = open_vectors_db(path, readonly=True, check=True)
    with pytest.raises(sqlite3.OperationalError):
        Writer(ro).add_type('p', {})
    ro.close()


def test_an_old_file_is_refused_and_not_changed(path):
    c = sqlite3.connect(path)
    c.executescript("CREATE TABLE _version (key TEXT, value INTEGER); INSERT INTO _version VALUES ('db_version', 1)")
    c.close()
    before = path.read_bytes()
    with pytest.raises(FileVersionError, match='format is not the one of this code'):
        open_vectors_db(path)
    assert path.read_bytes() == before


def test_a_lost_table_is_not_made_again(path):
    c = open_vectors_db(path)
    c.execute("DROP TABLE vectors")
    c.close()
    with pytest.raises(DamagedFileError, match='vectors'):
        open_vectors_db(path)


def f32(*values):
    return array('f', values).tobytes()


@pytest.fixture
def t(w):
    return w.add_type('ml', {'model': 'clip'})


def check_counts(conn):
    real = dict(conn.execute("SELECT type_id, count(*) FROM vectors "
                             "WHERE type_id IN (SELECT id FROM vector_types) GROUP BY type_id"))
    assert {i: n for i, n in conn.execute("SELECT id, vector_count FROM vector_types") if n} == real


# Vector types

def test_types(conn, w, r, t):
    other = w.add_type('ml', {'model': 'clip'})
    assert r.types()[t].params == {'model': 'clip'} and r.types()[t].dim is None
    w.put_vectors(t, {1: f32(1, 2)})
    w.put_vectors(other, {1: f32(1, 2, 3)})   # each type has its own size
    w.delete_type(other)
    assert list(r.types()) == [t] and list(r.vector_ids(other)) == []
    w.delete_type(other)
    assert w.add_type('ml', {}) > other   # an id is never given again
    check_counts(conn)


@pytest.mark.parametrize('args', [('', {}), (None, {}), ('\ud800', {}), ('p', {'a': '\ud800'}), ('p', []), ('p', None), ('p', {1: 2}),
                                  ('p', {'a': (1, 2)}), ('p', {'a': float('nan')}), ('p', {'a': float('inf')}), ('p', {'a': b'x'})])
def test_refused_types(conn, w, args):
    before = dump(conn)
    with pytest.raises(WriteError):
        w.add_type(*args)
    assert dump(conn) == before


# Vectors

def test_vectors(conn, w, r, t):
    w.put_vectors(t, {3: f32(3, 3), 1: f32(1, 1)})
    w.put_vectors(t, {2: f32(2, 2), 1: f32(9, 9)})
    w.put_vectors(t, {})
    assert r.vectors(t, [1, 3, 7]) == {1: f32(9, 9), 3: f32(3, 3)}
    m = r.matrix(t)
    assert list(m.ids) == [1, 2, 3] == list(r.vector_ids(t)) == r.content_ids()
    assert list(array('f', bytes(m.data))) == [9, 9, 2, 2, 3, 3]
    assert (r.types()[t].dim, r.types()[t].vector_count) == (2, 3)
    assert list(r.matrix(99).ids) == []
    check_counts(conn)


@pytest.mark.parametrize('bad', [
    {5: f32(1, 2, 3)}, {5: b''}, {5: b'abc'}, {5: [1.0, 2.0]}, {5: f32(1, float('nan'))},
    {5: f32(float('inf'), float('-inf'))}, {5: f32(1, float('inf'))}, {5: bytearray(8)}, {5: np.zeros(2, '<f4')}, {0: f32(1, 2)}, {'5': f32(1, 2)}, {2 ** 63: f32(1, 2)}])
def test_one_refused_vector_refuses_the_whole_write(conn, w, t, bad):
    w.put_vectors(t, {1: f32(1, 1)})
    before = dump(conn)
    with pytest.raises(WriteError):
        w.put_vectors(t, {1: f32(7, 7), **bad})
    with pytest.raises(WriteError):
        w.put_vectors(t, bad)   # against the size already stored
    with pytest.raises(WriteError):
        w.put_vectors(99, {1: f32(1, 1)})
    assert dump(conn) == before


@pytest.mark.parametrize('bad', [0, '1', True, 1.0, None, np.int64(1)])
def test_writes_refuse_a_bad_type_id(conn, w, t, bad):
    before = dump(conn)
    for write in (lambda: w.put_vectors(bad, {1: f32(1)}), lambda: w.delete_type(bad)):
        with pytest.raises(WriteError):
            write()
    with pytest.raises(WriteError):
        w.put_vectors(t, {1: b''})   # the first vector of the type
    assert dump(conn) == before


def test_the_size_stays_when_the_vectors_are_gone(w, r, t):
    w.put_vectors(t, {1: f32(1, 1)})
    w.remove_contents([1])
    with pytest.raises(WriteError):
        w.put_vectors(t, {1: f32(1, 1, 1)})


@pytest.mark.parametrize('bad', [0, -1, 1.0, 1.9, '1', True, None, 2 ** 63, np.int64(1)])
def test_reads_refuse_a_bad_id(w, r, t, bad):
    w.put_vectors(t, {1: f32(1)})
    for read in (lambda: r.vectors(t, [1, bad]), lambda: r.vectors(bad, [1]), lambda: r.matrix(bad),
                 lambda: r.vector_ids(bad)):
        with pytest.raises(ValueError):
            read()


def test_removing_contents(conn, w, r, t):
    other = w.add_type('ml', {})
    w.put_vectors(t, {1: f32(1, 1), 2: f32(2, 2)})
    w.put_vectors(other, {1: f32(1), 3: f32(3)})
    assert r.content_ids() == [1, 2, 3]
    w.remove_contents([1, 1, 77])
    assert r.content_ids() == [2, 3] and list(r.vector_ids(t)) == [2] and list(r.vector_ids(other)) == [3]
    check_counts(conn)
    before = dump(conn)
    w.remove_contents([])
    with pytest.raises(WriteError):
        w.remove_contents([2, '3'])
    assert dump(conn) == before


# Sequence

def test_every_write_moves_the_sequence(path, w, r, t):
    other = Reader(open_vectors_db(path, readonly=True))
    seen = [other.sequence()]
    for write in (lambda: w.put_vectors(t, {1: f32(1)}), lambda: w.remove_contents([1]),
                  lambda: w.delete_type(t), lambda: w.add_type('ml', {})):
        write()
        seen.append(other.sequence())
    assert seen == sorted(set(seen))
    assert [x.sequence for x in r.types().values()] == [seen[-1]]
    other.conn.close()


def test_a_type_gives_the_number_of_its_last_write(w, r, t):
    other = w.add_type('ml', {})
    alone = r.types()[other].sequence
    for write in (lambda: w.put_vectors(t, {1: f32(1)}), lambda: w.put_vectors(t, {1: f32(2)}),
                  lambda: w.remove_contents([1])):
        write()
        assert r.types()[t].sequence == r.sequence() and r.types()[other].sequence == alone


def test_replaced_moves_only_when_a_vector_is_replaced_or_removed(w, r, t):
    other = w.add_type('ml', {})
    w.put_vectors(other, {5: f32(5)})
    alone = r.types()[other].replaced
    w.put_vectors(t, {1: f32(1), 2: f32(2)})
    start = r.types()[t].replaced
    w.put_vectors(t, {3: f32(3)})        # a new vector
    w.remove_contents([99])              # a content that has none
    assert r.types()[t].replaced == start
    w.put_vectors(t, {2: f32(9), 4: f32(4)})
    assert r.types()[t].replaced == r.sequence() > start
    w.put_vectors(t, {6: f32(6)})
    w.remove_contents([1])
    assert r.types()[t].replaced == r.sequence()
    assert r.types()[other].replaced == alone


# Maps

def i32(*values):
    return Array('int32', array('i', values).tobytes())


POINTS = {'ids': i32(4, 9), 'x': Array('float32', f32(0.5, -1)), 'y': Array('float32', f32(3, 2))}


def test_maps(conn, w, r):
    a = w.add_map('points', 'umap', {'on': 'contents'}, POINTS)
    b = w.add_map('tree', 'umap', {}, {'left': Array('int32', b'')})   # the same name, and an array with no number
    maps = r.maps()
    assert list(maps) == [a, b]
    assert (maps[a].kind, maps[a].name, maps[a].info) == ('points', 'umap', {'on': 'contents'})
    assert maps[a].arrays == {'ids': ('int32', 2), 'x': ('float32', 2), 'y': ('float32', 2)}
    assert (maps[a].type_id, maps[a].out_of_date) == (None, None)
    assert {n: r.map_array(a, n) for n in POINTS} == {n: v.data for n, v in POINTS.items()}
    assert r.map_array(b, 'left') == b'' and r.map_array(b, 'x') is None and r.map_array(99, 'x') is None
    w.delete_map(b)
    w.delete_map(b)
    assert list(r.maps()) == [a] and r.map_array(b, 'left') is None
    assert w.add_map('tree', 't', {}, POINTS) > b   # an id is never given again
    w.delete_map(a)
    assert {row[0] for t in ('map_arrays', 'map_parts') for row in conn.execute(f"SELECT map_id FROM {t}")} == {b + 1}


def test_an_array_in_several_parts(conn, w, r):
    data = np.arange(2 * PART_SIZE // 4 + 5, dtype='<i4').tobytes()
    exact = data[:PART_SIZE]
    m = w.add_map('tree', 't', {}, {'a': Array('int32', data), 'b': Array('int32', exact)})
    assert r.map_array(m, 'a') == data and r.map_array(m, 'b') == exact
    assert conn.execute("SELECT name, count(*) FROM map_parts GROUP BY 1").fetchall() == [('a', 3), ('b', 1)]


def test_a_map_says_when_it_is_out_of_date(w, r, t):
    other = w.add_type('ml', {})
    w.put_vectors(t, {1: f32(1), 2: f32(2)})
    m = w.add_map('points', 'm', {}, POINTS, t, r.sequence())
    alone = w.add_map('points', 'm', {}, POINTS, other, r.sequence())
    out = lambda i: r.maps()[i].out_of_date
    w.put_vectors(t, {3: f32(3)})   # a new vector does not count
    assert out(m) is False
    w.put_vectors(t, {1: f32(9)})
    assert out(m) is True and out(alone) is False
    assert out(w.add_map('points', 'm', {}, POINTS, t, r.sequence())) is False   # read just after the change
    at = r.sequence()
    w.remove_contents([2])          # during the computation
    late = w.add_map('points', 'm', {}, POINTS, t, at)
    assert out(late) is True
    now = w.add_map('points', 'm', {}, POINTS, t, r.sequence())
    assert out(now) is False
    w.delete_type(t)
    w.clean()
    assert out(now) is True and r.maps()[now].type_id == t and r.map_array(now, 'ids') == POINTS['ids'].data


@pytest.mark.parametrize('args', [
    ('', 'n', {}, POINTS), (None, 'n', {}, POINTS), ('k', '', {}, POINTS), ('k', '\ud800', {}, POINTS), ('k', 'n', [], POINTS),
    ('k', 'n', {'a': (1,)}, POINTS), ('k', 'n', {}, {}), ('k', 'n', {}, {'': i32(1)}), ('k', 'n', {}, {'a': b'1234'}),
    ('k', 'n', {}, {'ok': i32(1), 'a': Array('int64', bytes(8))}), ('k', 'n', {}, {'a': Array('int32', b'123')}),
    ('k', 'n', {}, {'a': Array('int32', bytearray(4))}), ('k', 'n', {}, {'a': Array('float32', f32(1, float('nan')))}),
    ('k', 'n', {}, {'a': Array('float32', f32(float('inf')))}), ('k', 'n', {}, POINTS, 1), ('k', 'n', {}, POINTS, None, 1),
    ('k', 'n', {}, POINTS, 99, 1), ('k', 'n', {}, POINTS, True, 1), ('k', 'n', {}, POINTS, 1, 0), ('k', 'n', {}, POINTS, 1, 2)])
def test_refused_maps(conn, w, t, args):
    before = dump(conn)   # the type t is 1, and so is the sequence
    with pytest.raises(WriteError):
        w.add_map(*args)
    assert dump(conn) == before


@pytest.mark.parametrize('bad', [0, 1.0, '1', True, None, 2 ** 63, np.int64(1)])
def test_a_bad_map_id_is_refused(conn, w, r, bad):
    w.add_map('k', 'n', {}, POINTS)
    before = dump(conn)
    with pytest.raises(WriteError):
        w.delete_map(bad)
    with pytest.raises(ValueError):
        r.map_array(bad, 'x')
    assert dump(conn) == before


def test_maps_and_vectors_do_not_touch_each_other(conn, w, r, t):
    w.put_vectors(t, {4: f32(1)})
    types, s = r.types(), r.sequence()
    m = w.add_map('points', 'm', {}, POINTS)
    assert r.types() == types and r.sequence() == s + 1
    w.delete_map(m)
    assert r.types() == types and r.sequence() == s + 2
    m = w.add_map('points', 'm', {}, POINTS)
    w.remove_contents([4])
    assert r.map_array(m, 'ids') == POINTS['ids'].data   # a map never changes


# Deleted types

def test_the_vectors_of_a_deleted_type_are_hidden_then_cleaned(conn, w, r, t):
    gone = w.add_type('ml', {})
    w.put_vectors(t, {1: f32(1), 2: f32(2)})
    w.put_vectors(gone, {1: f32(1), 9: f32(9)})
    w.delete_type(gone)
    assert r.vectors(gone, [1, 9]) == {} and list(r.matrix(gone).ids) == [] == list(r.vector_ids(gone))
    assert r.content_ids() == [1, 2] and list(r.types()) == [t]
    with pytest.raises(WriteError):
        w.put_vectors(gone, {1: f32(1)})
    left = lambda: [x[0] for x in conn.execute("SELECT content_id FROM vectors WHERE type_id = ?", (gone,))]
    w.remove_contents([1])
    assert left() == [9] and r.content_ids() == [2]   # nothing of a removed content is left
    s, types = r.sequence(), r.types()
    w.clean()
    assert left() == [] and r.vectors(t, [2]) == {2: f32(2)}
    assert (r.sequence(), r.types()) == (s, types)
    check_counts(conn)


def test_clean_gives_the_space_back(path, conn, w, r, t):
    gone = w.add_type('ml', {}), w.add_type('ml', {})
    w.put_vectors(t, {1: f32(1, 2)})
    for g in gone:
        w.put_vectors(g, {c: f32(*[1] * 512) for c in range(1, 1001)})
        w.delete_type(g)
    w.delete_map(w.add_map('tree', 't', {}, {'a': Array('int32', bytes(4_000_000))}))
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    size = path.stat().st_size
    w.clean()
    assert size > 8_000_000 and path.stat().st_size < 1_000_000
    assert Path(f"{path}-wal").stat().st_size == 0
    assert r.vectors(t, [1]) == {1: f32(1, 2)} and w.add_type('ml', {}) > max(gone)
    assert conn.execute("PRAGMA temp_store").fetchone() == (2,)
    w.clean()   # nothing to do


def test_a_failure_in_clean_leaves_everything(conn, w, t):
    gone = [w.add_type('ml', {}) for _ in range(2)]
    for g in gone:
        w.put_vectors(g, {1: f32(1)})
        w.delete_type(g)
    before = dump(conn)
    conn.execute(f"CREATE TEMP TRIGGER stop BEFORE DELETE ON main.vectors WHEN OLD.type_id = {gone[1]} "
                 "BEGIN SELECT RAISE(ABORT, 'stop'); END")
    with pytest.raises(sqlite3.IntegrityError):
        w.clean()
    assert dump(conn) == before and not conn.in_transaction


# A failure in the middle, several connections, and speed

@pytest.mark.parametrize('event, write', [
    ('INSERT ON main.vectors WHEN NEW.content_id = 3', lambda w, t: w.put_vectors(t, {1: f32(9), 2: f32(2), 3: f32(3)})),
    ('UPDATE OF replaced ON main.vector_types', lambda w, t: w.put_vectors(t, {1: f32(9)})),
    ('UPDATE ON main.vector_types', lambda w, t: w.remove_contents([1])),
    ('DELETE ON main.vector_types', lambda w, t: w.delete_type(t)),
    ('INSERT ON main.vector_types', lambda w, t: w.add_type('ml', {})),
    ("INSERT ON main.map_parts WHEN NEW.name = 'y'", lambda w, t: w.add_map('k', 'n', {}, POINTS)),
    ('DELETE ON main.maps', lambda w, t: w.delete_map(1))])
def test_a_failure_in_the_middle_leaves_nothing(conn, w, t, event, write):
    w.put_vectors(t, {1: f32(1)})
    w.add_map('k', 'n', {}, POINTS)
    before = dump(conn)
    conn.execute(f"CREATE TEMP TRIGGER stop BEFORE {event} BEGIN SELECT RAISE(ABORT, 'stop'); END")
    with pytest.raises(sqlite3.IntegrityError):
        write(w, t)
    assert dump(conn) == before and not conn.in_transaction


def test_two_connections_write_at_once(path, conn, r, t):
    def write(start):
        c = open_vectors_db(path)
        try:
            for i in range(start, start + 200, 2):
                Writer(c).put_vectors(t, {i: f32(i), 1000: f32(i)})   # 1000: written by both
        finally:
            c.close()
    with ThreadPoolExecutor(2) as pool:
        for f in [pool.submit(write, s) for s in (1, 2)]:
            f.result()
    assert r.content_ids() == [*range(1, 201), 1000]
    assert r.sequence() == 201   # the type, then one number per write
    check_counts(conn)


def test_clean_does_not_copy_the_file_in_memory(conn, w):
    seen = []
    conn.set_trace_callback(seen.append)
    w.clean()
    conn.set_trace_callback(None)
    assert seen.index("PRAGMA temp_store = FILE") < seen.index("VACUUM") < seen.index("PRAGMA temp_store = 2")


def test_a_clean_that_stops_can_be_done_again(path, conn, w, r, t):
    w.put_vectors(t, {1: f32(1)})
    w.delete_type(w.add_type('ml', {}))
    conn.set_authorizer(lambda action, *_: sqlite3.SQLITE_DENY if action == sqlite3.SQLITE_ATTACH else sqlite3.SQLITE_OK)
    with pytest.raises(sqlite3.Error):   # VACUUM attaches its temporary copy
        w.clean()
    conn.set_authorizer(None)
    assert conn.execute("PRAGMA temp_store").fetchone() == (2,) and not conn.in_transaction
    w.clean()
    assert r.vectors(t, [1]) == {1: f32(1)}


def test_check_finds_a_damaged_page(path):
    c = open_vectors_db(path)
    ty = Writer(c).add_type('ml', {})
    Writer(c).put_vectors(ty, {i: f32(*[i] * 512) for i in range(1, 1001)})
    c.close()
    data = bytearray(path.read_bytes())
    root = sqlite3.connect(path).execute("SELECT rootpage FROM sqlite_master WHERE name = 'vectors'").fetchone()[0]
    data[(root - 1) * PAGE_SIZE:root * PAGE_SIZE] = b'\xff' * PAGE_SIZE
    path.write_bytes(data)
    open_vectors_db(path).close()
    with pytest.raises(DamagedFileError):
        open_vectors_db(path, check=True)


def test_page_size(conn):
    assert conn.execute("PRAGMA page_size").fetchone() == (PAGE_SIZE,) == (65536,)


def test_reads_go_straight_to_their_rows(conn, w, r, t):
    """The plans of the queries that really run."""
    w.put_vectors(t, {1: f32(1)})

    def plan(read):
        seen = []
        conn.set_trace_callback(seen.append)
        read()
        conn.set_trace_callback(None)
        return ' / '.join(row[3] for row in conn.execute(f"EXPLAIN QUERY PLAN {seen[0]}"))
    assert '(type_id=? AND content_id=?)' in plan(lambda: r.vectors(t, [1]))
    assert plan(lambda: r.map_array(1, 'x')).count('SEARCH') == 2 and 'SCAN' not in plan(lambda: r.map_array(1, 'x'))
    assert 'map_parts' not in plan(r.maps)
    whole, ids = plan(lambda: r.matrix(t)), plan(lambda: r.vector_ids(t))
    assert 'COVERING INDEX' in ids and 'COVERING INDEX' in plan(r.content_ids)
    for p in (whole, ids):
        assert '(type_id=?)' in p and 'TEMP B-TREE' not in p, p
