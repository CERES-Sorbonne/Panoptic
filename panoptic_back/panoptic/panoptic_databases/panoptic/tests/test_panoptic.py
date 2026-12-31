"""The rules of CONTRACT.md, on the file, the writer and the reader."""
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from panoptic.panoptic_databases.panoptic.reader import Plugin, Project, Reader, User
from panoptic.panoptic_databases.panoptic.schema import LAYOUT_VERSION, TABLES, open_panoptic_db
from panoptic.panoptic_databases.panoptic.writer import Writer, WriteError
from panoptic.panoptic_databases.sqlite import DamagedFileError, FileVersionError

ROOT = Path(__file__).parents[4]


@pytest.fixture
def path(tmp_path):
    return tmp_path / 'panoptic.db'


@pytest.fixture
def conn(path):
    c = open_panoptic_db(path)
    yield c
    c.close()


@pytest.fixture
def w(conn):
    return Writer(conn)


@pytest.fixture
def r(conn):
    return Reader(conn)


def dump(conn):
    return {t: conn.execute(f"SELECT * FROM {t} ORDER BY 1, 2").fetchall() for t in TABLES}


def fill(w):
    w.add_user('u1', 'ann', '')
    w.add_user('u2', 'bob', 'second')
    w.set_password('u1', 'hash1')
    w.add_project('p1', '/a', 'A', ['ml'])
    w.add_project('p2', '/b', 'B', [])
    w.add_plugin('ml', '/plugins/ml', 'pip', 'panopticml')
    w.set_settings('u1', {'theme': 'dark'})
    w.set_settings('system', {'theme': 'light'})


# The module and the file

def test_it_imports_nothing_from_the_backend_nor_from_the_other_databases():
    code = ("import sys, panoptic.panoptic_databases.panoptic.writer, panoptic.panoptic_databases.panoptic.reader, "
            "panoptic.panoptic_databases.panoptic.schema; "
            "print(sorted(m for m in sys.modules if m.startswith('panoptic') "
            "and not m.startswith('panoptic.panoptic_databases.panoptic')))")
    out = subprocess.run([sys.executable, '-c', code], cwd=ROOT, capture_output=True, text=True)
    assert out.stdout.strip() == "['panoptic', 'panoptic.panoptic_databases', 'panoptic.panoptic_databases.sqlite']", out.stderr


def test_tables(conn):
    rows = {n: strict for s, n, _k, _c, _w, strict in conn.execute("PRAGMA table_list")
            if s == 'main' and not n.startswith('sqlite_')}
    assert rows == dict.fromkeys(TABLES, 1)
    assert conn.execute("SELECT count(*) FROM sqlite_master WHERE type = 'trigger'").fetchone() == (0,)
    assert conn.execute("PRAGMA user_version").fetchone() == (LAYOUT_VERSION,)


def test_a_new_file_is_empty(conn):
    assert dump(conn) == {t: [] for t in TABLES}


def test_open_modes(path):
    for args in ({'create': False}, {'readonly': True}):
        with pytest.raises(sqlite3.OperationalError):
            open_panoptic_db(path, **args)
    assert not path.exists()
    c = open_panoptic_db(path)
    fill(Writer(c))
    before = dump(c)
    c.close()
    ro = open_panoptic_db(path, readonly=True, check=True)
    with pytest.raises(sqlite3.OperationalError):
        Writer(ro).add_user('x', 'x', '')
    assert dump(ro) == before
    ro.close()


def test_an_old_file_is_refused_and_not_changed(path):
    c = sqlite3.connect(path)
    c.executescript("CREATE TABLE _version (key TEXT, value INTEGER); INSERT INTO _version VALUES ('db_version', 3)")
    c.close()
    before = path.read_bytes()
    with pytest.raises(FileVersionError, match='format is not the one of this code'):
        open_panoptic_db(path)
    assert path.read_bytes() == before


def test_a_lost_table_is_not_made_again(path):
    c = open_panoptic_db(path)
    c.execute("DROP TABLE users")
    c.close()
    with pytest.raises(DamagedFileError, match='users'):
        open_panoptic_db(path)


# Users

def test_users(w, r):
    w.add_user('z', "L'été \"1\"; --", '')
    w.add_user('a', 'bob', 'text')
    w.add_user('b', 'Bob', '')   # compared as they are given
    assert r.users() == [User('z', "L'été \"1\"; --", ''), User('a', 'bob', 'text'), User('b', 'Bob', '')]
    w.set_user('z', 'ann', 'new')
    w.set_user('a', 'bob', '')   # their own name is not taken
    assert r.user('z') == User('z', 'ann', 'new') and r.user('a').description == '' and r.user('x') is None
    assert [u.id for u in r.users()] == ['z', 'a', 'b']


def test_the_name_of_another_user_is_refused_and_both_stay(conn, w):
    """Old code: it deleted the other user, and left their data."""
    fill(w)
    before = dump(conn)
    for write in (lambda: w.set_user('u2', 'ann', ''), lambda: w.add_user('u3', 'ann', '')):
        with pytest.raises(WriteError, match='taken'):
            write()
    assert dump(conn) == before


def test_passwords(w, r):
    fill(w)
    assert r.password_hash('u1') == 'hash1' and r.password_hash('u2') is None and r.password_hash('x') is None
    w.set_user('u1', 'anna', '')
    assert r.password_hash('u1') == 'hash1'
    w.set_password('u2', 'hash2')
    w.set_password('u1', 'other')
    assert (r.password_hash('u1'), r.password_hash('u2')) == ('other', 'hash2')
    w.set_password('u1', None)
    w.set_password('u1', None)
    assert (r.password_hash('u1'), r.password_hash('u2')) == (None, 'hash2')
    assert 'hash2' not in repr(r.users())


def test_removing_a_user(w, r):
    fill(w)
    w.set_password('u2', 'hash2')
    w.set_settings('u2', {'a': 1})
    w.remove_user('u1')
    w.remove_user('u1')
    assert [u.id for u in r.users()] == ['u2'] and r.password_hash('u1') is None and r.settings('u1') == {}
    assert r.password_hash('u2') == 'hash2' and r.settings('u2') == {'a': 1} and r.settings('system') == {'theme': 'light'}
    w.remove_user('system')   # not a user: nothing is removed
    assert r.settings('system') == {'theme': 'light'}
    w.add_user('u1', 'ann', '')
    assert r.password_hash('u1') is None
    assert [u.id for u in r.users()] == ['u2', 'u1']


def test_an_error_never_shows_a_hash(conn, w):
    fill(w)
    before = dump(conn)
    for user, value in [('u1', ['s3cret']), ('u1', b's3cret'), ('u1', 's3cret\ud800'), ('nobody', 's3cret'), ('', 's3cret')]:
        with pytest.raises(WriteError) as e:
            w.set_password(user, value)
        assert 's3cret' not in str(e.value) and e.value.__context__ is None and e.value.__cause__ is None
    with pytest.raises(WriteError):
        w.set_password('u1', '')
    assert dump(conn) == before


def test_a_removed_hash_is_no_longer_in_the_file(path):
    c = open_panoptic_db(path)
    w = Writer(c)
    for user in ('a', 'b', 'c'):
        w.add_user(user, user, '')
        w.set_password(user, 's3cret' * 20)
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    assert b's3cret' in path.read_bytes()
    w.set_password('a', 'other')
    w.set_password('b', None)
    w.remove_user('c')
    c.close()
    assert b's3cret' not in path.read_bytes() and not Path(f"{path}-wal").exists()


# (user, size of the hash), 0: removed. Found by trying many: without the rewrite of the table, each leaves
# a copy of an old hash: the first when a new hash is written in its row, the second when it is written in a new row.
MOVES = [
    [(18, 110), (9, 330), (10, 110), (5, 0), (7, 110), (7, 0), (22, 900), (5, 0), (11, 900), (17, 330), (22, 330),
     (13, 0), (6, 900), (17, 900), (14, 0), (0, 330), (9, 0), (15, 330), (4, 0), (22, 900), (4, 900), (12, 0),
     (21, 110), (18, 110), (8, 0), (12, 900), (4, 0), (8, 900), (17, 330), (19, 900)],
    [(12, 110), (6, 330), (5, 0), (2, 900), (4, 330), (12, 330), (22, 330), (5, 330), (10, 110), (9, 900), (8, 0),
     (23, 900), (0, 330), (15, 330), (6, 330), (22, 0), (24, 110), (3, 110), (7, 900), (0, 900), (11, 330), (7, 110),
     (15, 330), (9, 0), (18, 900), (18, 900), (19, 900), (5, 900), (15, 330), (24, 900), (16, 330), (15, 330), (8, 900),
     (10, 0), (3, 110), (3, 900), (3, 900), (21, 900), (17, 110), (5, 900), (5, 900), (14, 900), (20, 900), (22, 330),
     (8, 330), (11, 110), (22, 110), (8, 900), (11, 110), (5, 900), (19, 110), (8, 110), (17, 900), (2, 900), (22, 110),
     (18, 900), (4, 330), (8, 900), (17, 0), (4, 330)],
]


@pytest.mark.parametrize('moves', MOVES)
def test_no_old_hash_stays_when_rows_move_between_pages(path, moves):
    c = open_panoptic_db(path)
    w = Writer(c)
    for user in range(25):
        w.add_user(f'u{user}', f'n{user}', '')
    current, old = {}, []
    for step, (user, size) in enumerate(moves):
        if user in current:
            old.append(current.pop(user))
        w.set_password(f'u{user}', (f'<{step}>' * 300)[:size] or None)
        if size:
            current[user] = f'<{step}>'.encode()
    c.close()
    data = path.read_bytes()
    assert all(mark in data for mark in current.values())
    assert [mark for mark in old if mark in data] == []


# Projects

def test_projects(w, r):
    w.add_project('p2', '/b', 'same', ['ml', 'not installed'])
    w.add_project('p1', '/a', 'same', [])
    assert r.projects() == [Project('p2', '/b', 'same', ['ml', 'not installed']), Project('p1', '/a', 'same', [])]
    w.set_project('p2', '/moved', 'B', [])
    assert r.project('p2') == Project('p2', '/moved', 'B', []) and r.project('x') is None
    w.set_project('p1', '/b', 'A', ['ml'])   # the folder is free again
    w.remove_project('p2')
    w.remove_project('p2')
    assert r.projects() == [Project('p1', '/b', 'A', ['ml'])]


def test_a_folder_belongs_to_one_project(conn, w):
    """Old code: two projects could have the same folder."""
    fill(w)
    before = dump(conn)
    for write in (lambda: w.add_project('p3', '/a', 'C', []), lambda: w.set_project('p2', '/a', 'B', [])):
        with pytest.raises(WriteError, match='taken'):
            write()
    assert dump(conn) == before


# Plugins

def test_plugins(w, r):
    w.add_plugin('ml', '/plugins/ml', 'pip', 'panopticml')
    w.add_plugin('a', '/plugins/ml', 'git', 'https://x')
    w.add_project('p', '/p', 'P', ['ml'])
    w.set_plugin('ml', '/new', 'path', '/src')
    assert r.plugins() == [Plugin('ml', '/new', 'path', '/src'), Plugin('a', '/plugins/ml', 'git', 'https://x')]
    w.remove_plugin('ml')
    w.remove_plugin('ml')
    assert r.plugin('ml') is None and r.plugin('a').kind == 'git'
    assert r.project('p').excluded_plugins == ['ml']   # only a name


# Adding never replaces, changing never adds

def test_adding_what_is_there_is_refused(conn, w):
    """Old code: it replaced it, so that a copy of a project took the place of the original."""
    fill(w)
    before = dump(conn)
    for write in (lambda: w.add_user('u1', 'new', ''), lambda: w.add_project('p1', '/copy', 'A', []),
                  lambda: w.add_plugin('ml', '/x', 'git', 'x')):
        with pytest.raises(WriteError, match='already there'):
            write()
    assert dump(conn) == before


def test_changing_what_is_not_there_is_refused(conn, w):
    """Old code: it added it."""
    fill(w)
    before = dump(conn)
    for write in (lambda: w.set_user('x', 'new', ''), lambda: w.set_password('x', 'h'), lambda: w.set_password('x', None),
                  lambda: w.set_project('x', '/x', 'X', []), lambda: w.set_plugin('x', '/x', 'git', 'x')):
        with pytest.raises(WriteError, match='does not exist'):
            write()
    assert dump(conn) == before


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
                 ('u1', {'theme': 'x', 'b': (1, 2)}), ('u1', {'theme': 'x', 'b': {1: 2}}),
                 ('u1', {'theme': 'x', 'b': '\ud800'}), ('u1', {'theme': 'x', 'b': float('inf')})]:
        with pytest.raises(WriteError):
            w.set_settings(*args)
    assert dump(conn) == before


# Invalid values, a failure in the middle, and several connections

@pytest.mark.parametrize('bad', ['', None, 1, b'a', '\ud800'])
def test_a_bad_text_is_refused(conn, w, bad):
    fill(w)
    before = dump(conn)
    valid = [(w.add_user, ['n', 'new', 'd'], 2), (w.set_user, ['u1', 'new', 'd'], 2),
             (w.add_project, ['n', '/n', 'N', ['x']], 3), (w.set_project, ['p1', '/n', 'N', ['x']], 3),
             (w.add_plugin, ['n', '/n', 'k', 'l'], 4), (w.set_plugin, ['ml', '/n', 'k', 'l'], 4),
             (w.remove_user, ['u1'], 1), (w.remove_project, ['p1'], 1), (w.remove_plugin, ['ml'], 1)]
    for write, args, texts in valid:
        for i in range(texts):
            with pytest.raises(WriteError):
                write(*args[:i], bad, *args[i + 1:])
    for write, first in ((w.add_user, 'n'), (w.set_user, 'u1')):
        if bad != '':   # a description can be empty
            with pytest.raises(WriteError):
                write(first, 'new', bad)
    for write, first in ((w.add_project, 'n'), (w.set_project, 'p1')):
        with pytest.raises(WriteError):
            write(first, '/n', 'N', ['ok', bad])
        for no_list in (bad, 'ml', ('ml',), {'ml': 1}):
            with pytest.raises(WriteError):
                write(first, '/n', 'N', no_list)
        with pytest.raises(WriteError):
            write(first, '/n', ' \n', [])
    with pytest.raises(WriteError):
        w.set_user('u1', ' ', '')
    assert dump(conn) == before


@pytest.mark.parametrize('bad', ['', None, 1, b'a'])
def test_reads_refuse_a_bad_text(r, bad):
    for read in (r.user, r.password_hash, r.project, r.plugin, r.settings):
        with pytest.raises(ValueError):
            read(bad)


@pytest.mark.parametrize('event, write', [
    ("INSERT ON main.settings WHEN NEW.key = 'b'", lambda w: w.set_settings('u1', {'theme': None, 'a': 1, 'b': 2})),
    ('INSERT ON main.passwords', lambda w: w.set_password('u1', 'new')),
    ('DELETE ON main.passwords', lambda w: w.remove_user('u1')),
    ('DELETE ON main.settings', lambda w: w.remove_user('u1'))])
def test_a_failure_in_the_middle_leaves_nothing(conn, w, event, write):
    fill(w)
    before = dump(conn)
    conn.execute(f"CREATE TEMP TRIGGER stop BEFORE {event} BEGIN SELECT RAISE(ABORT, 'stop'); END")
    with pytest.raises(sqlite3.IntegrityError):
        write(w)
    assert dump(conn) == before and not conn.in_transaction


def test_connections_add_at_once(path):
    """Making the file included. Each user is added by one of them only."""
    def add(worker):
        c = open_panoptic_db(path)
        added = 0
        try:
            for i in range(50):
                Writer(c).set_settings('system', {f'{worker}.{i}': i})
                try:
                    Writer(c).add_user(f'u{i}', f'n{i}', worker)
                    added += 1
                except WriteError:
                    pass
        finally:
            c.close()
        return added
    with ThreadPoolExecutor(4) as pool:
        added = list(pool.map(add, 'abcd'))
    c = open_panoptic_db(path)
    users = Reader(c).users()
    assert added == [sum(u.description == worker for u in users) for worker in 'abcd'] and sum(added) == 50
    assert len(Reader(c).settings('system')) == 200
    c.close()
