"""The rules of CONTRACT.md, on the file, the writer and the reader."""
import sqlite3
import subprocess
import sys
from array import array
from pathlib import Path

import pytest

from panoptic_db.vectors.reader import Reader
from panoptic_db.vectors.schema import LAYOUT_VERSION, TABLES, open_vectors_db
from panoptic_db.vectors.writer import Writer, WriteError
from panoptic_db.sqlite import DamagedFileError, FileVersionError

ROOT = Path(__file__).parents[3]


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
    code = ("import sys, panoptic_db.vectors.writer, panoptic_db.vectors.schema; "
            "print(sorted(m for m in sys.modules if m.startswith('panoptic') "
            "and not m.startswith('panoptic_db.vectors')))")
    out = subprocess.run([sys.executable, '-c', code], cwd=ROOT, capture_output=True, text=True)
    assert out.stdout.strip() == "['panoptic_db', 'panoptic_db.sqlite']", out.stderr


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
    with pytest.raises(FileVersionError):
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
    real = dict(conn.execute("SELECT type_id, count(*) FROM vectors GROUP BY type_id"))
    assert {i: n for i, n in conn.execute("SELECT id, vector_count FROM vector_types") if n} == real


# Vector types

def test_types(conn, w, r, t):
    other = w.add_type('ml', {'model': 'clip'})
    assert r.types()[t].params == {'model': 'clip'} and r.types()[t].dim is None
    w.put_vectors(t, {1: f32(1, 2)})
    w.put_vectors(other, {1: f32(1, 2, 3)})   # each type has its own size
    s = r.sequence()
    assert w.put_tree(other, 'k', b'tree', s, 8)
    w.delete_type(other)
    assert list(r.types()) == [t] and r.tree('k') is None and list(r.vector_ids(other)) == []
    w.delete_type(other)
    assert w.add_type('ml', {}) > other   # an id is never given again
    check_counts(conn)


@pytest.mark.parametrize('args', [('', {}), (None, {}), ('p', []), ('p', None), ('p', {1: 2}),
                                  ('p', {'a': (1, 2)}), ('p', {'a': float('nan')}), ('p', {'a': b'x'})])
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
    {5: f32(float('inf'), float('-inf'))}, {0: f32(1, 2)}, {'5': f32(1, 2)}, {2 ** 63: f32(1, 2)}])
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


def test_the_size_stays_when_the_vectors_are_gone(w, r, t):
    w.put_vectors(t, {1: f32(1, 1)})
    w.remove_contents([1])
    with pytest.raises(WriteError):
        w.put_vectors(t, {1: f32(1, 1, 1)})


def test_removing_contents(conn, w, r, t):
    w.put_vectors(t, {1: f32(1, 1), 2: f32(2, 2)})
    by_content = w.add_map('ml', 'a', 'content', {1: (0.0, 1.0), 3: (2, 3)})
    by_instance = w.add_map('ml', 'b', 'instance', {1: (0.0, 1.0), 8: (1.0, 1.0)})
    assert r.content_ids() == [1, 2, 3]
    w.remove_contents([1, 1, 77])
    assert r.content_ids() == [2, 3]
    assert r.points(by_content) == {3: (2.0, 3.0)} and set(r.points(by_instance)) == {1, 8}
    w.remove_instances([8])
    assert set(r.points(by_instance)) == {1} and set(r.points(by_content)) == {3}
    check_counts(conn)
    before = dump(conn)
    w.remove_contents([])
    w.remove_instances([])
    with pytest.raises(WriteError):
        w.remove_contents([2, '3'])
    assert dump(conn) == before


# Sequence

def test_every_write_but_that_of_a_tree_moves_the_sequence(path, w, r, t):
    other = Reader(open_vectors_db(path, readonly=True))
    seen = [other.sequence()]
    for write in (lambda: w.put_vectors(t, {1: f32(1)}), lambda: w.add_map('ml', 'a', 'content', {}),
                  lambda: w.rename_map(1, 'b'), lambda: w.delete_map(1), lambda: w.remove_contents([1]),
                  lambda: w.delete_type(t)):
        write()
        seen.append(other.sequence())
    assert seen == sorted(set(seen))
    t2 = w.add_type('ml', {})
    s = r.sequence()
    assert r.types()[t2].sequence == s
    w.put_tree(t2, 'k', b'x', s, 8)
    assert other.sequence() == s
    other.conn.close()


# Maps

def test_maps(w, r):
    a = w.add_map('ml', 'umap', 'content', {2: (1.5, -2.0), 1: (0, 0)})
    m = r.maps()[a]
    assert (m.source, m.name, m.level, m.point_count) == ('ml', 'umap', 'content', 2)
    w.rename_map(a, 'other')
    assert r.maps()[a].name == 'other' and r.points(a) == {1: (0.0, 0.0), 2: (1.5, -2.0)}
    w.delete_map(a)
    w.delete_map(a)
    assert r.maps() == {} and r.points(a) == {} and r.content_ids() == []
    assert w.add_map('ml', 'umap', 'instance', {}) > a


def test_refused_maps(conn, w):
    before = dump(conn)
    for args in [('', 'a', 'content', {}), ('ml', '', 'content', {}), ('ml', 'a', 'sha1', {}),
                 ('ml', 'a', 'content', {0: (1.0, 1.0)}), ('ml', 'a', 'content', {1: (1.0,)}),
                 ('ml', 'a', 'content', {1: (1.0, float('nan'))}), ('ml', 'a', 'content', {1: ('1', 2.0)}),
                 ('ml', 'a', 'content', {'1': (1.0, 1.0)})]:
        with pytest.raises(WriteError):
            w.add_map(*args)
    with pytest.raises(WriteError):
        w.rename_map(9, 'x')
    assert dump(conn) == before


# Trees

def test_trees_keep_the_newest(w, r, t):
    s = r.sequence()
    for k in ('a', 'b', 'c', 'a'):   # `a` is written again: it is the newest
        assert w.put_tree(t, k, k.encode(), s, 2)
    assert [r.tree(k) for k in 'abc'] == [b'a', None, b'c']


def test_a_tree_goes_when_a_vector_is_replaced_or_removed(w, r, t):
    w.put_vectors(t, {1: f32(1), 2: f32(2)})
    s = r.sequence()
    assert w.put_tree(t, 'k', b'x', s, 8)
    w.put_vectors(t, {3: f32(3)})        # a new vector changes no tree
    w.remove_contents([99])
    assert r.tree('k') == b'x' and w.put_tree(t, 'k2', b'x', s, 8)
    w.remove_contents([1])
    assert r.tree('k') is None and r.tree('k2') is None
    assert not w.put_tree(t, 'k', b'x', s, 8)   # computed from the vectors of before
    s = r.sequence()
    assert w.put_tree(t, 'k', b'x', s, 8)
    w.put_vectors(t, {2: f32(9)})
    assert r.tree('k') is None and not w.put_tree(t, 'k', b'x', s, 8)
    s = r.sequence()
    w.delete_type(t)
    assert not w.put_tree(t, 'k', b'x', s, 8)


def test_refused_trees(conn, w, t):
    before = dump(conn)
    for args in [(t, '', b'x', 1, 8), (t, 'k', b'', 1, 8), (t, 'k', 'x', 1, 8), (t, 'k', b'x', None, 8),
                 (t, 'k', b'x', 1, 0)]:
        with pytest.raises(WriteError):
            w.put_tree(*args)
    assert dump(conn) == before


def test_ids_are_read_without_the_vectors(conn):
    plan = ' / '.join(row[3] for row in conn.execute(
        "EXPLAIN QUERY PLAN SELECT content_id FROM vectors WHERE type_id = 1 ORDER BY content_id"))
    assert 'COVERING INDEX' in plan and 'TEMP B-TREE' not in plan, plan
