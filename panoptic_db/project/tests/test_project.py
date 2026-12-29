"""The rules of CONTRACT.md, on the file, the writer and the reader."""
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from panoptic_db.project.reader import Reader, SourceAccess
from panoptic_db.project.schema import LAYOUT_VERSION, TABLES, open_project_db
from panoptic_db.project.writer import Writer, WriteError
from panoptic_db.sqlite import DamagedFileError, FileVersionError

ROOT = Path(__file__).parents[3]


@pytest.fixture
def path(tmp_path):
    return tmp_path / 'project.db'


@pytest.fixture
def conn(path):
    c = open_project_db(path)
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
    code = ("import sys, panoptic_db.project.writer, panoptic_db.project.schema; "
            "print(sorted(m for m in sys.modules if m.startswith('panoptic') "
            "and not m.startswith('panoptic_db.project')))")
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
        open_project_db(path, create=False)
    assert not path.exists()
    open_project_db(path).close()
    ro = open_project_db(path, readonly=True, check=True)
    with pytest.raises(sqlite3.OperationalError):
        Writer(ro).set_flag('erase_pending', True)
    ro.close()


def test_an_old_file_is_refused_and_not_changed(path):
    c = sqlite3.connect(path)
    c.executescript("CREATE TABLE _version (key TEXT, value INTEGER); INSERT INTO _version VALUES ('db_version', 1)")
    c.close()
    before = path.read_bytes()
    with pytest.raises(FileVersionError):
        open_project_db(path)
    assert path.read_bytes() == before


def test_a_lost_table_is_not_made_again(path):
    c = open_project_db(path)
    c.execute("DROP TABLE tabs")
    c.close()
    with pytest.raises(DamagedFileError, match='tabs'):
        open_project_db(path)


# Project and flags

def test_project(path):
    c = open_project_db(path)
    made = Reader(c).project()
    assert len(made.id) == 32 and (made.name, made.description) == (None, None)
    Writer(c).set_project('Étoile', 'a text')
    with pytest.raises(WriteError):
        Writer(c).set_project(3, None)
    c.close()
    c = open_project_db(path)
    p = Reader(c).project()
    assert (p.id, p.name, p.description) == (made.id, 'Étoile', 'a text')
    c.close()
    other = open_project_db(path.with_name('other.db'))
    assert Reader(other).project().id != made.id
    other.close()


def test_flags(w, r):
    assert r.flags() == set()
    w.set_flag('erase_pending', True)
    w.set_flag('erase_pending', True)
    assert r.flags() == {'erase_pending'}
    for args in [('unknown', True), ('erase_pending', 'maybe'), ('erase_pending', 0)]:
        with pytest.raises(WriteError):
            w.set_flag(*args)
    w.set_flag('erase_pending', False)
    w.set_flag('thumbnails_missing', False)
    assert r.flags() == set()


# Tabs

def test_tabs(w, r):
    w.put_tab('b', 'u1', {'filters': [1, None, 'é']}, [1, 2])
    w.put_tab('a', 'u1', {}, None)
    w.put_tab('c', 'u2', {}, None)
    w.put_tab('b', 'u1', {'x': 1.5}, None)
    assert [t.id for t in r.tabs('u1')] == ['b', 'a']   # the order they were made
    assert r.tab('b').state == {'x': 1.5} and r.tab('b').selection is None
    with pytest.raises(WriteError, match='another user'):
        w.put_tab('b', 'u2', {}, None)
    assert r.tab('b').user_id == 'u1'
    w.delete_tab('b')
    w.delete_tab('b')
    assert r.tab('b') is None


def test_refused_tabs(conn, w):
    before = dump(conn)
    for args in [('', 'u', {}, None), ('a', None, {}, None), ('a', 'u', {1: 2}, None),
                 ('a', 'u', {}, (1, 2)), ('a', 'u', float('nan'), None), ('a', 'u', {'x': b'x'}, None)]:
        with pytest.raises(WriteError):
            w.put_tab(*args)
    assert dump(conn) == before


# Settings

def test_settings(conn, w, r):
    w.set_settings('u1', {'theme': 'dark', 'size': 3, 'off': False})
    w.set_settings('plugin.ml', {'theme': {'a': [1]}})
    w.set_settings('u1', {'size': None, 'theme': 'light', 'unknown': None})
    assert r.settings('u1') == {'theme': 'light', 'off': False}
    assert r.settings('plugin.ml') == {'theme': {'a': [1]}} and r.settings('nobody') == {}
    before = dump(conn)
    for args in [('', {'a': 1}), ('u1', {'theme': 'x', '': 1}), ('u1', {'theme': 'x', 'b': {1}})]:
        with pytest.raises(WriteError):
            w.set_settings(*args)
    assert dump(conn) == before


# Sources

def test_source_access(w, r):
    access = SourceAccess('iiif.org', {'type': 'bearer', 'token': 's3cret'}, {'X-Key': 's3cret'}, {'delay': 2})
    w.set_source_access(4, access)
    assert r.source_access(4) == access and r.source_access(5) is None
    assert 's3cret' not in repr(r.source_access(4))
    w.set_source_access(4, SourceAccess('iiif.org', settings={'delay': 2}))   # whole: the secrets go
    assert r.source_access(4) == SourceAccess('iiif.org', None, None, {'delay': 2})


def test_refused_access_never_shows_the_secret(conn, w):
    before = dump(conn)
    for access in [SourceAccess('', {}), SourceAccess('h', 's3cret'), SourceAccess('h', {'t': b's3cret'}),
                   SourceAccess('h', None, {'k': ('s3cret',)})]:
        with pytest.raises(WriteError) as e:
            w.set_source_access(1, access)
        assert 's3cret' not in str(e.value)
    with pytest.raises(WriteError):
        w.set_source_access(0, SourceAccess('h'))
    assert dump(conn) == before


# Scans

def test_scans(w, r):
    now = time.time_ns() // 1_000_000
    a, b, c = w.start_scan(1), w.start_scan(1), w.start_scan(2)
    w.finish_scan(a, found=5, imported=4, failed=1, missing=0, skipped=0, unread_folders=2)
    w.finish_scan(b, error='disk unplugged')
    last, first = r.scans(1)
    assert (last.id, last.error, last.found) == (b, 'disk unplugged', None)
    assert (first.found, first.imported, first.failed, first.missing, first.unread_folders) == (5, 4, 1, 0, 2)
    assert now <= first.started_at <= first.finished_at
    assert r.scans(2)[0].finished_at is None and r.scans(3) == []


def test_refused_scans(conn, w):
    a = w.start_scan(1)
    done = w.start_scan(1)
    w.finish_scan(done)
    before = dump(conn)
    for scan, fields in [(done, {}), (99, {}), (a, {'found': -1}), (a, {'failed': '1'}), (a, {'error': ''})]:
        with pytest.raises(WriteError):
            w.finish_scan(scan, **fields)
    with pytest.raises(WriteError):
        w.start_scan('1')
    assert dump(conn) == before


def test_removing_a_source(w, r):
    for s in (1, 2):
        w.set_source_access(s, SourceAccess('h'))
        w.start_scan(s)
    w.remove_source(1)
    w.remove_source(1)
    assert r.source_access(1) is None and r.scans(1) == []
    assert r.source_access(2) is not None and len(r.scans(2)) == 1
