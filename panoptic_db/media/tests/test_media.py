"""The rules of CONTRACT.md, on the file, the writer and the reader."""
import re
import sqlite3
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest

from panoptic_db.media.reader import Reader
from panoptic_db.media.schema import COLOR_BLOCK, LAYOUT_VERSION, PAGE_SIZE, TABLES, open_media_db
from panoptic_db.media.writer import LargeImage, SmallImages, Writer, WriteError
from panoptic_db.sqlite import DamagedFileError, FileVersionError

ROOT = Path(__file__).parents[3]


@pytest.fixture
def path(tmp_path):
    return tmp_path / 'media.db'


@pytest.fixture
def conn(path):
    c = open_media_db(path)
    yield c
    c.close()


@pytest.fixture
def w(conn):
    return Writer(conn)


@pytest.fixture
def r(conn):
    return Reader(conn)


@pytest.fixture
def medium(w):
    return w.add_type('medium', 'jpeg', 512, 512, True)


@pytest.fixture
def large(w):
    return w.add_type('large', 'webp', 1024, None, False)


def small(content_id, n=1):
    """A set of small images, another one for each `n`."""
    return SmallImages(content_id, bytes([n, 0, 0]), bytes([n]) * 768, b'64-%d' % n, b'256-%d' % n)


def colors(r):
    """content id → color, of the contents that have one."""
    return {first + i: data[4 * i:4 * i + 3] for first, data in r.colors()
            for i in range(COLOR_BLOCK) if data[4 * i + 3]}


def dump(conn):
    return {t: conn.execute(f"SELECT * FROM {t} ORDER BY 1, 2").fetchall() for t in TABLES}


def check_counts(conn):
    real = dict(conn.execute("SELECT type_id, count(*) FROM large_images "
                             "WHERE type_id IN (SELECT id FROM large_types) GROUP BY type_id"))
    assert {i: n for i, n in conn.execute("SELECT id, image_count FROM large_types") if n} == real


# The module and the file

def test_it_imports_nothing_from_the_backend_nor_from_the_other_databases():
    code = ("import sys, panoptic_db.media.writer, panoptic_db.media.schema; "
            "print([m for m in sys.modules if m.split('.')[0] in ('panoptic', 'panoptic_datadb') "
            "or m.startswith(('panoptic_db.data', 'panoptic_db.vectors', 'panoptic_db.project'))])")
    out = subprocess.run([sys.executable, '-c', code], cwd=ROOT, capture_output=True, text=True)
    assert out.stdout.strip() == '[]', out.stderr


def test_tables(conn):
    rows = {n: strict for s, n, kind, _c, _w, strict in conn.execute("PRAGMA table_list")
            if s == 'main' and not n.startswith('sqlite_')}
    assert rows == dict.fromkeys(TABLES, 1)
    assert conn.execute("SELECT count(*) FROM sqlite_master WHERE type = 'trigger'").fetchone() == (0,)
    assert conn.execute("PRAGMA page_size").fetchone() == (PAGE_SIZE,)
    assert conn.execute("PRAGMA user_version").fetchone() == (LAYOUT_VERSION,)


def test_open_modes(path):
    with pytest.raises(sqlite3.OperationalError):
        open_media_db(path, create=False)
    assert not path.exists()
    open_media_db(path).close()
    ro = open_media_db(path, readonly=True, check=True)
    with pytest.raises(sqlite3.OperationalError):
        Writer(ro).add_type('a', 'png', None, None, True)
    ro.close()


def test_an_old_file_is_refused_and_not_changed(path):
    c = sqlite3.connect(path)
    c.executescript("CREATE TABLE _version (key TEXT, value INTEGER); "
                    "INSERT INTO _version VALUES ('db_version', 4); CREATE TABLE images (a)")
    c.close()
    before = path.read_bytes()
    with pytest.raises(FileVersionError):
        open_media_db(path)
    assert path.read_bytes() == before


def test_a_lost_table_is_not_made_again(path):
    c = open_media_db(path)
    c.execute("DROP TABLE large_images")
    c.close()
    with pytest.raises(DamagedFileError, match='large_images'):
        open_media_db(path)


# Image types

def test_types(w, r, medium, large):
    types = r.types()
    assert list(types) == [medium, large]
    t = types[large]
    assert (t.name, t.format, t.max_width, t.max_height, t.at_import, t.image_count) == \
        ('large', 'webp', 1024, None, False, 0)
    w.update_type(large, 'big', True)
    t = r.types()[large]
    assert (t.name, t.at_import, t.max_width) == ('big', True, 1024)
    w.update_type(large, 'big', False)   # its own name is not taken


def test_the_id_of_a_deleted_type_is_never_given_again(w, medium, large):
    w.delete_type(large)
    assert w.add_type('large', 'png', 10, 10, True) > large
    w.delete_type(large)   # already deleted: accepted


def test_deleting_a_type_hides_its_images_only(conn, w, r, medium, large):
    w.put_large([LargeImage(medium, 1, b's'), LargeImage(large, 1, b'l')])
    w.delete_type(large)
    assert r.large_image(large, 1) is None and r.large_image(medium, 1) == b's'
    check_counts(conn)


@pytest.mark.parametrize('fields', [
    ('medium', 'jpeg', 1, 1, True), ('', 'jpeg', 1, 1, True), (None, 'jpeg', 1, 1, True),
    ('a', 'jpg', 1, 1, True), ('a', 'gif', 1, 1, True), ('a', 'png', 0, 1, True),
    ('a', 'png', 1, '1', True), ('a', 'png', 1.0, 1, True), ('a', 'png', True, 1, True),
    ('a', 'png', 1, 1, 1), ('a', 'png', 1, 1, None)])
def test_refused_types(conn, w, medium, fields):
    before = dump(conn)
    with pytest.raises(WriteError):
        w.add_type(*fields)
    assert dump(conn) == before


def test_refused_type_updates(conn, w, medium, large):
    before = dump(conn)
    for args in [(large, 'medium', True), (99, 'x', True), (large, '', True), (large, 'x', 1)]:
        with pytest.raises(WriteError):
            w.update_type(*args)
    assert dump(conn) == before


# Large images

def test_large_images(conn, w, r, medium, large):
    w.put_large([LargeImage(medium, 1, b'a'), LargeImage(medium, 2, b'b'), LargeImage(large, 1, b'c')])
    w.put_large([LargeImage(medium, 2, b'B'), LargeImage(medium, 3, b'd')])
    w.put_large([])
    assert r.large_image(medium, 2) == b'B' and r.large_image(medium, 9) is None
    assert r.large_images(medium, [3, 1, 9]) == {1: b'a', 3: b'd'}
    assert r.having_large(large, [1, 2, 3]) == {1}
    assert r.content_ids() == [1, 2, 3]
    assert [t.image_count for t in r.types().values()] == [3, 1]
    check_counts(conn)


@pytest.mark.parametrize('bad', [
    (99, 5, b'x'), ('s', 5, b''), ('s', 5, None), ('s', 5, 'text'), ('s', 0, b'x'), ('s', -1, b'x'),
    ('s', '5', b'x'), ('s', 2 ** 63, b'x'), ('s', True, b'x'), ('s', 4, b'twice')])
def test_one_refused_image_refuses_the_whole_write(conn, w, medium, bad):
    w.put_large([LargeImage(medium, 1, b'a')])
    before = dump(conn)
    with pytest.raises(WriteError):
        w.put_large([LargeImage(medium, 1, b'new'), LargeImage(medium, 4, b'x'),
                      LargeImage(medium if bad[0] == 's' else bad[0], *bad[1:])])
    assert dump(conn) == before


# Small images

def test_small_images(w, r):
    w.put_small([small(1), small(2)])
    w.put_small([small(2, 7), small(3)])
    w.put_small([])
    assert r.small_images(16, [3, 2, 9]) == {2: b'\x07' * 768, 3: b'\x01' * 768}
    assert r.small_images(64, [2]) == {2: b'64-7'} and r.small_images(256, [2]) == {2: b'256-7'}
    assert r.having_small([1, 3, 9, COLOR_BLOCK + 1]) == {1, 3}
    assert colors(r) == {1: b'\x01\0\0', 2: b'\x07\0\0', 3: b'\x01\0\0'}
    assert r.content_ids() == [1, 2, 3]
    with pytest.raises(KeyError):
        r.small_images(128, [1])


def test_colors_are_by_block(conn, w, r):
    ids = [1, COLOR_BLOCK - 1, COLOR_BLOCK, 5 * COLOR_BLOCK + 3, 2 ** 63 - 1]
    w.put_small([small(c, 1 + i) for i, c in enumerate(ids)])
    assert colors(r) == {c: bytes([1 + i, 0, 0]) for i, c in enumerate(ids)}
    assert [first for first, _ in r.colors()] == [0, COLOR_BLOCK, 5 * COLOR_BLOCK, 2 ** 63 - COLOR_BLOCK]
    assert r.having_small(ids) == set(ids) and r.content_ids() == ids
    w.remove_contents(ids[2:])   # their blocks are empty
    assert conn.execute("SELECT block FROM colors").fetchall() == [(0,)]


def test_a_black_image_is_not_a_missing_one(w, r):
    w.put_small([SmallImages(5, bytes(3), bytes(768), b'a', b'b')])
    assert colors(r) == {5: bytes(3)} and r.having_small([4, 5]) == {5} and r.content_ids() == [5]


@pytest.mark.parametrize('change', [
    dict(content_id=0), dict(content_id='5'), dict(content_id=True), dict(content_id=2 ** 63), dict(content_id=4),
    dict(color=b'ab'), dict(color=b'abcd'), dict(color=(1, 2, 3)), dict(px16=bytes(767)), dict(px16=None),
    dict(px64=b''), dict(px64=None), dict(px256=b''), dict(px256='text')])
def test_one_refused_set_refuses_the_whole_write(conn, w, change):
    w.put_small([small(1)])
    before = dump(conn)
    with pytest.raises(WriteError):
        w.put_small([small(1, 2), small(4), replace(small(5), **change)])
    assert dump(conn) == before


def test_a_write_that_fails_in_the_middle_leaves_nothing(conn, w):
    w.put_small([small(1)])
    before = dump(conn)
    conn.execute("CREATE TEMP TRIGGER stop BEFORE INSERT ON main.small_256 WHEN NEW.content_id = 2 "
                 "BEGIN SELECT RAISE(ABORT, 'stop'); END")
    with pytest.raises(sqlite3.IntegrityError):
        w.put_small([small(1, 2), small(2)])
    assert dump(conn) == before and not conn.in_transaction


# Both

def test_removing_a_content_removes_all_of_it(conn, w, r, medium, large):
    w.put_large([LargeImage(t, c, b'x') for t in (medium, large) for c in (1, 2, 4)])
    w.put_small([small(c) for c in (1, 2, 3)])
    w.remove_contents([1, 1, 77])
    assert r.content_ids() == [2, 3, 4]
    assert list(colors(r)) == [2, 3] and r.having_small([1, 2, 3, 4]) == {2, 3}
    assert all(r.small_images(size, [1, 2, 3]).keys() == {2, 3} for size in (16, 64, 256))
    check_counts(conn)
    w.remove_contents([])
    with pytest.raises(WriteError):
        w.remove_contents([2, '3'])
    assert r.content_ids() == [2, 3, 4]


def test_deleting_a_type_leaves_the_small_images(w, r, large):
    w.put_small([small(1)])
    w.put_large([LargeImage(large, 1, b'x')])
    w.delete_type(large)
    assert r.having_small([1]) == {1} and r.content_ids() == [1]


# Deleted types

def test_the_images_of_a_deleted_type_are_hidden_then_cleaned(conn, w, r, medium, large):
    w.put_large([LargeImage(t, c, b'x') for t in (medium, large) for c in (1, 2, 3)] + [LargeImage(large, 9, b'x')])
    w.delete_type(large)
    assert r.large_image(large, 1) is None and r.large_images(large, [1, 2]) == {}
    assert r.having_large(large, [1, 2]) == set() and r.content_ids() == [1, 2, 3]
    with pytest.raises(WriteError):
        w.put_large([LargeImage(large, 1, b'x')])
    again = w.add_type('large', 'png', None, None, True)   # its name is free
    assert again > large and r.having_large(again, [1, 2]) == set()

    left = lambda: conn.execute("SELECT count(*) FROM large_images WHERE type_id = ?", (large,)).fetchone()[0]
    assert left() == 4
    assert w.clean(3) is True and left() == 1
    assert w.clean(1) is False and left() == 0
    assert w.clean(1) is False
    assert r.having_large(medium, [1, 2, 3]) == {1, 2, 3}
    check_counts(conn)


def test_clean_goes_through_several_deleted_types(conn, w, r, medium, large):
    w.put_large([LargeImage(t, c, b'x') for t in (medium, large) for c in (1, 2)])
    w.delete_type(medium)
    w.delete_type(large)
    assert w.clean(2) is True      # exactly the first type
    assert w.clean(1) is True and w.clean(10) is False
    assert dump(conn)['large_images'] == []
    for n in (0, -1, True, '1'):
        with pytest.raises(WriteError):
            w.clean(n)


def test_a_removed_content_leaves_nothing_in_a_deleted_type(conn, w, large):
    w.put_large([LargeImage(large, c, b'x') for c in (1, 2)])
    w.delete_type(large)
    w.remove_contents([1])
    assert conn.execute("SELECT content_id FROM large_images").fetchall() == [(2,)]


# Query plans: no read of ids walks the images

@pytest.mark.parametrize('sql', [
    "SELECT content_id FROM large_images WHERE type_id = 1 AND content_id IN (SELECT value FROM json_each('[1]'))",
    "SELECT content_id FROM large_images WHERE type_id IN (SELECT id FROM large_types)",
    "SELECT min(type_id) FROM large_images WHERE type_id > 1",
    "SELECT rowid FROM large_images WHERE type_id = 1 LIMIT 5"])
def test_keys_are_read_from_the_index(conn, sql):
    plan = ' / '.join(row[3] for row in conn.execute(f"EXPLAIN QUERY PLAN {sql}"))
    assert re.search(r'large_images USING COVERING INDEX', plan), plan
