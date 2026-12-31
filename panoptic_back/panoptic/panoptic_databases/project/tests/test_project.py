"""The rules of CONTRACT.md, on the file, the writer and the reader."""
import sqlite3
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np
import pytest

from panoptic.panoptic_databases.project.reader import Reader, SourceAccess
from panoptic.panoptic_databases.project.schema import LAYOUT_VERSION, TABLES, create_project_db, open_project_db
from panoptic.panoptic_databases.project.writer import Writer, WriteError
from panoptic.panoptic_databases.sqlite import DamagedFileError, FileVersionError

ROOT = Path(__file__).parents[4]


@pytest.fixture
def path(tmp_path):
    return tmp_path / 'project.db'


@pytest.fixture
def conn(path):
    c = create_project_db(path, 'p')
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
    code = ("import sys, panoptic.panoptic_databases.project.writer, panoptic.panoptic_databases.project.schema; "
            "print(sorted(m for m in sys.modules if m.startswith('panoptic') "
            "and not m.startswith('panoptic.panoptic_databases.project')))")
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
        open_project_db(path)
    assert not path.exists()
    create_project_db(path, 'a').close()
    ro = open_project_db(path, readonly=True, check=True)
    with pytest.raises(sqlite3.OperationalError):
        Writer(ro).set_project('b', '')
    ro.close()


def test_creating_a_project(path):
    for args in [('',), (' \n',), (None,), (3,), ('a\ud800',), ('a', None), ('a', 3), ('a', '\ud800')]:
        with pytest.raises(WriteError):
            create_project_db(path, *args)
    assert not path.exists()
    c = create_project_db(path, "L'été \"1\"; --\0x", 'd')
    made = Reader(c).project()
    assert (made.name, made.description) == ("L'été \"1\"; --\0x", 'd')
    assert c.execute("SELECT count(*) FROM temp.sqlite_master").fetchone() == (0,)
    Writer(c).set_settings('u', {'a': 1})
    c.close()
    with pytest.raises(FileExistsError):
        create_project_db(path, 'other')
    c = open_project_db(path)
    assert Reader(c).project() == made and Reader(c).settings('u') == {'a': 1}
    c.close()


def test_a_project_is_created_once(path):
    def create(name):
        try:
            create_project_db(path, name).close()
            return name
        except FileExistsError:
            return None
    with ThreadPoolExecutor(8) as pool:
        made = [n for n in pool.map(create, 'abcdefgh') if n]
    c = open_project_db(path)
    assert [Reader(c).project().name] == made
    assert c.execute("SELECT count(*) FROM project").fetchone() == (1,)
    c.close()


def test_an_old_file_is_refused_and_not_changed(path):
    c = sqlite3.connect(path)
    c.executescript("CREATE TABLE _version (key TEXT, value INTEGER); INSERT INTO _version VALUES ('db_version', 1)")
    c.close()
    before = path.read_bytes()
    with pytest.raises(FileVersionError, match='format is not the one of this code'):
        open_project_db(path)
    assert path.read_bytes() == before


def test_a_lost_table_is_not_made_again(path):
    c = create_project_db(path, 'p')
    c.execute("DROP TABLE tabs")
    c.close()
    with pytest.raises(DamagedFileError, match='tabs'):
        open_project_db(path)


# Project

def test_project(path):
    c = create_project_db(path, 'Étoile')
    made = Reader(c).project()
    assert len(made.id) == 32 and (made.name, made.description) == ('Étoile', '')
    Writer(c).set_project('1', 'a text')
    for args in [(3, ''), ('', ''), (' ', ''), (None, ''), ('a', None), ('a', 3)]:
        with pytest.raises(WriteError):
            Writer(c).set_project(*args)
    c.close()
    c = open_project_db(path)
    p = Reader(c).project()
    assert (p.id, p.name, p.description) == (made.id, '1', 'a text')
    Writer(c).set_project('1', '')
    assert Reader(c).project().description == ''
    c.close()
    other = create_project_db(path.with_name('other.db'), 'Étoile')
    assert Reader(other).project().id != made.id
    other.close()


# Settings

def test_settings(conn, w, r):
    w.set_settings('u1', {'theme': 'dark', 'size': 3, 'off': False})
    w.set_settings('plugin.ml', {'theme': {'a': [1]}})
    w.set_settings('u1', {'size': None, 'theme': 'light', 'unknown': None})
    w.set_settings('u1', {})
    assert r.settings('u1') == {'theme': 'light', 'off': False}
    assert r.settings('plugin.ml') == {'theme': {'a': [1]}} and r.settings('nobody') == {}
    before = dump(conn)
    for args in [('', {'a': 1}), (None, {'a': 1}), ('u1', {'theme': 'x', '': 1}), ('u1', {'theme': 'x', 'b': {1}}),
                 ('u1', {'theme': 'x', 'b': '\ud800'}), ('u1', {'theme': 'x', 'b': float('inf')})]:
        with pytest.raises(WriteError):
            w.set_settings(*args)
    assert dump(conn) == before


# Tabs

def test_tabs(w, r):
    w.put_tab('b', 'u1', {'filters': [1, None, 'é']})
    w.put_tab('a', 'u1', {})
    w.put_tab('c', 'u2', {})
    w.put_tab('b', 'u1', {'x': 1.5})
    assert [t.id for t in r.tabs('u1')] == ['b', 'a']   # the order they were made
    assert r.tab('b').state == {'x': 1.5} and r.tab('z') is None and r.tabs('z') == []
    with pytest.raises(WriteError, match='another user'):
        w.put_tab('b', 'u2', {})
    assert (r.tab('b').user_id, r.tab('b').state) == ('u1', {'x': 1.5})
    w.delete_tab('b')
    w.delete_tab('b')
    assert r.tab('b') is None and [t.id for t in r.tabs('u1')] == ['a']


def test_selections(conn, w, r):
    w.put_tab('a', 'u1', {})
    w.put_tab('b', 'u1', {})
    assert r.selection('a') is None
    w.set_selection('a', [1, 2])
    w.set_selection('b', [])
    w.put_tab('a', 'u1', {'x': 1})
    assert r.selection('a') == [1, 2] and r.selection('b') == []   # an empty one is not none
    w.set_selection('a', [3])
    assert r.selection('a') == [3]
    w.set_selection('a', None)
    assert r.selection('a') is None
    w.delete_tab('b')
    w.put_tab('b', 'u2', {})
    assert r.selection('b') is None   # nothing is left of the deleted tab
    before = dump(conn)
    for args in [('z', [1]), ('z', None), ('', [1]), ('a', (1, 2)), ('a', {1})]:
        with pytest.raises(WriteError):
            w.set_selection(*args)
    assert dump(conn) == before


def test_refused_tabs(conn, w):
    before = dump(conn)
    deep = []
    for _ in range(100_000):
        deep = [deep]
    for args in [('a', 'u', deep), ('', 'u', {}), ('a', None, {}), ('a', 'u', {1: 2}), ('a', 'u', (1, 2)), ('a', 'u', float('nan')),
                 ('a', 'u', {'x': b'x'}), ('\ud800', 'u', {})]:
        with pytest.raises(WriteError):
            w.put_tab(*args)
    assert dump(conn) == before


# Sources

def test_source_access(w, r):
    access = SourceAccess('iiif.org', {'type': 'bearer', 'token': 's3cret'}, {'X-Key': 's3cret'}, {'delay': 2})
    w.set_source_access(4, access)
    assert r.source_access(4) == access and r.source_access(5) is None
    assert 's3cret' not in repr(r.source_access(4))
    w.set_source_access(4, SourceAccess('iiif.org', settings={'delay': 2}))   # whole: the secrets go
    assert r.source_access(4) == SourceAccess('iiif.org', None, None, {'delay': 2})


def test_an_error_never_shows_a_secret(conn, w):
    before = dump(conn)
    for access in [SourceAccess(['s3cret']), SourceAccess('s3cret\ud800'), SourceAccess('h', 's3cret'),
                   SourceAccess('h', {'t': b's3cret'}), SourceAccess('h', {'t': 's3cret\ud800'}),
                   SourceAccess('h', None, {'k': ('s3cret',)}), SourceAccess('h', None, None, ['s3cret'])]:
        with pytest.raises(WriteError) as e:
            w.set_source_access(1, access)
        assert 's3cret' not in str(e.value) and e.value.__context__ is None and e.value.__cause__ is None
    with pytest.raises(WriteError):
        w.set_source_access(0, SourceAccess('h'))
    assert dump(conn) == before


def test_a_removed_secret_is_no_longer_in_the_file(path):
    c = create_project_db(path, 'p')
    secret = SourceAccess('h', {'token': 's3cret' * 20})
    for source in (1, 2):
        Writer(c).set_source_access(source, secret)
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    assert b's3cret' in path.read_bytes()
    Writer(c).set_source_access(1, SourceAccess('h'))
    Writer(c).remove_source(2)
    c.close()
    assert b's3cret' not in path.read_bytes() and not Path(f"{path}-wal").exists()


def test_no_old_secret_stays_when_rows_move_between_pages(path):
    """Without the rewrite of the table, this history leaves a copy of the secret of source 4."""
    c = create_project_db(path, 'p')
    for source, letter, size in [
            (9, 'A', 900), (2, 'B', 110), (5, 'C', 110), (10, 'D', 900), (12, 'E', 330), (3, 'F', 900), (5, 'G', 900),
            (7, 'H', 330), (2, 'I', 330), (4, 'VICTIM', 330), (9, None, 0), (6, 'J', 900), (12, 'K', 900),
            (2, 'L', 900), (4, 'M', 330)]:
        auth = {'t': (letter * size)[:size]} if letter else None
        Writer(c).set_source_access(source, SourceAccess('h', auth))
    assert len(c.execute("SELECT * FROM source_access").fetchall()) == 9
    c.close()
    assert b'VICTIM' not in path.read_bytes()


def test_an_access_is_replaced_whole(w, r):
    w.set_source_access(1, SourceAccess('a', {'k': 1}, {'k': 1}, {'k': 1}))
    w.set_source_access(1, SourceAccess('b'))
    assert r.source_access(1) == SourceAccess('b')


def test_scans(w, r):
    now = time.time_ns() // 1_000_000
    a, b, c = w.start_scan(1), w.start_scan(1), w.start_scan(2)
    w.finish_scan(a, [], [], {'found': 5, 'failed': 1})
    w.fail_scan(b, 'disk unplugged')
    last, first = r.scans(1)
    assert (last.id, last.result, last.error) == (b, None, 'disk unplugged') and last.started_at <= last.finished_at
    assert (first.id, first.result, first.error) == (a, {'found': 5, 'failed': 1}, None)
    assert now <= first.started_at <= first.finished_at
    running = r.scans(2)[0]
    assert (running.id, running.finished_at, running.result, running.error) == (c, None, None, None)
    assert r.scans(3) == []


def test_refused_scans(conn, w):
    a, done = w.start_scan(1), w.start_scan(1)
    w.finish_scan(done, [], [], {})
    before = dump(conn)
    for write in (lambda: w.finish_scan(done, [], [], {}), lambda: w.fail_scan(done, 'x'), lambda: w.finish_scan(99, [], [], {}),
                  lambda: w.finish_scan(a, [1], [], None), lambda: w.finish_scan(a, [1], [], [1]),
                  lambda: w.finish_scan(a, [1], [], {'a': (1,)}), lambda: w.finish_scan(a, [1, 2], [2], {}),
                  lambda: w.finish_scan(a, [1, '2'], [], {}),
                  lambda: w.finish_scan(a, [], [np.int64(1)], {}), lambda: w.remove_files([7, True]),
                  lambda: w.fail_scan(a, ''), lambda: w.fail_scan('1', 'x'), lambda: w.start_scan('1')):
        with pytest.raises(WriteError):
            write()
    assert dump(conn) == before


def test_a_missing_file_stays_flagged_until_it_is_found(w, r):
    w.finish_scan(w.start_scan(1), [5, 3, 3], [9], {})   # 9 was not flagged
    assert r.missing_files(1) == [3, 5]
    w.finish_scan(w.start_scan(1), iter([3, 4]), [], {})   # does not look at 5
    assert r.missing_files(1) == [3, 4, 5]
    w.finish_scan(w.start_scan(1), [], [3, 5], {})
    assert r.missing_files(1) == [4]
    w.finish_scan(w.start_scan(1), [3], [], {})   # missing once more
    assert r.missing_files(1) == [3, 4] and r.missing_files(9) == []


def test_the_flags_of_another_source_do_not_count(w, r):
    w.finish_scan(w.start_scan(2), [5, 6], [], {})
    w.finish_scan(w.start_scan(1), [5], [6], {})
    assert r.missing_files(1) == [5] and r.missing_files(2) == [5, 6]


def test_a_failed_scan_changes_no_flag(w, r):
    w.finish_scan(w.start_scan(1), [1], [], {})
    w.fail_scan(w.start_scan(1), 'disk unplugged')
    assert r.missing_files(1) == [1]


def test_reads_use_an_index(conn, r):
    ran = []
    conn.set_trace_callback(ran.append)
    r.tabs('u'), r.scans(1), r.missing_files(1), r.source_access(1), r.selection('t'), r.tab('t')
    conn.set_trace_callback(None)
    assert len(ran) == 6
    for sql in ran:
        plan = [row[3] for row in conn.execute("EXPLAIN QUERY PLAN " + sql)]
        assert all(step.startswith('SEARCH') for step in plan), (sql, plan)


def test_removing_files(w, r):
    w.finish_scan(w.start_scan(1), [3, 4], [], {})
    w.finish_scan(w.start_scan(2), [5], [], {})
    w.remove_files([1, 3, 5, 99])
    w.remove_files([])
    assert r.missing_files(1) == [4] and r.missing_files(2) == []


def test_removing_a_source(w, r):
    for s in (1, 2):
        w.set_source_access(s, SourceAccess('h'))
        last = w.start_scan(s)
        w.finish_scan(last, [s + 10], [], {})
    w.remove_source(2)
    w.remove_source(2)
    assert r.source_access(2) is None and r.scans(2) == []
    assert r.missing_files(2) == [] and r.missing_files(1) == [11]
    assert r.source_access(1) is not None and len(r.scans(1)) == 1
    assert w.start_scan(1) > last   # an id is never given again


# Reads, a failure in the middle, and several connections

@pytest.mark.parametrize('bad', [0, -1, 1.0, '1', True, None, 2 ** 63, np.int64(1)])
def test_a_bad_id_is_refused(conn, w, r, bad):
    before = dump(conn)
    for read in (r.source_access, r.scans, r.missing_files):
        with pytest.raises(ValueError):
            read(bad)
    for write in (w.start_scan, w.remove_source):
        with pytest.raises(WriteError):
            write(bad)
    assert dump(conn) == before


@pytest.mark.parametrize('bad', ['', None, 1, b'a'])
def test_reads_refuse_a_bad_text(r, bad):
    for read in (r.settings, r.tab, r.tabs, r.selection):
        with pytest.raises(ValueError):
            read(bad)


@pytest.mark.parametrize('event, write', [
    ("INSERT ON main.settings WHEN NEW.key = 'b'", lambda w: w.set_settings('u', {'old': None, 'a': 1, 'b': 2})),
    ('DELETE ON main.tabs', lambda w: w.delete_tab('t')),
    ('UPDATE ON main.scans', lambda w: w.finish_scan(2, [2], [1], {})),
    ('DELETE ON main.missing_files WHEN OLD.file_id = 1', lambda w: w.remove_files([1])),
    ('DELETE ON main.scans', lambda w: w.remove_source(1))])
def test_a_failure_in_the_middle_leaves_nothing(conn, w, event, write):
    w.set_settings('u', {'old': 1})
    w.put_tab('t', 'u', {})
    w.set_selection('t', [1])
    w.set_source_access(1, SourceAccess('h'))
    w.finish_scan(w.start_scan(1), [1], [], {})
    assert w.start_scan(1) == 2
    before = dump(conn)
    conn.execute(f"CREATE TEMP TRIGGER stop BEFORE {event} BEGIN SELECT RAISE(ABORT, 'stop'); END")
    with pytest.raises(sqlite3.IntegrityError):
        write(w)
    assert dump(conn) == before and not conn.in_transaction


def test_two_connections_write_at_once(path, conn, r):
    def write(user):
        c = open_project_db(path)
        taken = 0
        try:
            for i in range(100):
                Writer(c).set_settings('system', {f'{user}{i}': i})
                try:
                    Writer(c).put_tab(f't{i}', user, {})
                    taken += 1
                except WriteError:   # the other user made it first
                    pass
        finally:
            c.close()
        return taken
    with ThreadPoolExecutor(2) as pool:
        taken = list(pool.map(write, ('a', 'b')))
    assert len(r.settings('system')) == 200
    assert taken == [len(r.tabs('a')), len(r.tabs('b'))] and sum(taken) == 100
