"""Schema: tables, indexes, first rows, system rows, opening, transactions, damaged files."""
import json
import hashlib
import re
import sqlite3
import threading
from pathlib import Path

import pytest

from panoptic.panoptic_databases import sqlite
from panoptic.panoptic_databases.data import schema, table_ids
from panoptic.panoptic_databases.data.schema import (
    DamagedFileError, LayoutVersionError, SQLiteVersionError, open_data_db, read_transaction,
    write_transaction,
)


TABLES = {
    'contents', 'files', 'instances', 'instance_contents', 'content_zones', 'file_sources', 'folders',
    'property_groups', 'properties', 'tag_lists', 'tags', 'commits',
    'entity_log', 'sequence', 'baseline', 'erasure', 'content_values', 'instance_values',
    'content_tag_values', 'instance_tag_values', 'zone_labels',
    'hidden_links',
}
WITHOUT_ROWID = {
    'entity_log', 'instance_contents', 'hidden_links', 'content_values', 'instance_values',
    'content_tag_values', 'instance_tag_values', 'zone_labels',
}
INDEXES = {  # name: (table, columns, unique, partial)
    'contents_seq': ('contents', ['sequence'], False, False),
    'contents_dead': ('contents', ['deleted'], False, True),
    'files_dead': ('files', ['deleted'], False, True),
    'instances_dead': ('instances', ['deleted'], False, True),
    'tags_dead': ('tags', ['deleted'], False, True),
    'files_location': ('files', ['folder_id', 'name'], True, False),
    'files_content': ('files', ['content_id'], False, True),
    'files_seq': ('files', ['sequence'], False, False),
    'instances_seq': ('instances', ['sequence'], False, False),
    'instance_contents_content': ('instance_contents', ['content_id', 'instance_id'], True, False),
    'content_zones_parent': ('content_zones', ['parent_id'], False, False),
    'folders_location': ('folders', ['parent', 'name'], True, False),
    'folders_root': ('folders', ['source_id'], True, True),
    'folders_seq': ('folders', ['sequence'], False, False),
    'entity_log_commit': ('entity_log', ['commit_id'], False, False),
    'content_values_seq': ('content_values', ['sequence'], False, True),
    'content_values_dead': ('content_values', ['sequence'], False, True),
    'instance_values_seq': ('instance_values', ['sequence'], False, True),
    'instance_values_dead': ('instance_values', ['sequence'], False, True),
    'content_tag_values_tag': ('content_tag_values', ['tag_id'], False, True),
    'content_tag_values_seq': ('content_tag_values', ['sequence'], False, True),
    'content_tag_values_dead': ('content_tag_values', ['sequence'], False, True),
    'instance_tag_values_tag': ('instance_tag_values', ['tag_id'], False, True),
    'instance_tag_values_seq': ('instance_tag_values', ['sequence'], False, True),
    'instance_tag_values_dead': ('instance_tag_values', ['sequence'], False, True),
    'zone_labels_tag': ('zone_labels', ['tag_id'], False, False),
    'tags_list': ('tags', ['list_id'], False, True),
    'tags_seq': ('tags', ['sequence'], False, False),
    'hidden_links_row': ('hidden_links', ['table_id', 'id'], False, False),
}


@pytest.fixture
def db_path(tmp_path):
    return tmp_path / 'data.db'


@pytest.fixture
def conn(db_path):
    c = open_data_db(db_path)
    yield c
    c.close()


def _normalize(sql: str) -> str:
    sql = re.sub(r'--[^\n]*', '', sql)
    return re.sub(r'\s+', ' ', sql).strip()


def _schema_objects(c):
    rows = c.execute("SELECT type, name, tbl_name, sql FROM sqlite_master "
                     "WHERE name NOT LIKE 'sqlite_%'").fetchall()
    return {(t, n, tbl, _normalize(sql or '')) for t, n, tbl, sql in rows}


# schema

def test_tables_strict_and_without_rowid(conn):
    rows = conn.execute("PRAGMA table_list").fetchall()
    user = {name: (wr, strict) for s, name, kind, ncol, wr, strict in rows
            if s == 'main' and kind == 'table' and not name.startswith('sqlite_')}
    assert set(user) == TABLES
    assert all(strict for _, strict in user.values()), 'every table is STRICT'
    assert {name for name, (wr, _) in user.items() if wr} == WITHOUT_ROWID


def test_indexes(conn):
    rows = conn.execute("SELECT name, tbl_name FROM sqlite_master WHERE type = 'index' "
                        "AND name NOT LIKE 'sqlite_autoindex_%'").fetchall()
    assert {name for name, _ in rows} == set(INDEXES)
    for name, (table, columns, unique, partial) in INDEXES.items():
        listed = {r[1]: r for r in conn.execute(f"PRAGMA index_list({table})")}
        _, _, is_unique, origin, is_partial = listed[name]
        assert (bool(is_unique), bool(is_partial), origin) == (unique, partial, 'c'), name
        cols = [r[2] for r in conn.execute(f"PRAGMA index_info({name})")]
        assert cols == columns, name
    # `contents.hash` is the only UNIQUE column
    auto = conn.execute("SELECT tbl_name FROM sqlite_master WHERE type = 'index' "
                        "AND name LIKE 'sqlite_autoindex_%'").fetchall()
    assert sorted(t for (t,) in auto) == ['contents']


def test_autoincrement_tables(conn):
    sql = dict(conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'"))
    auto = {name for name, s in sql.items() if s and 'AUTOINCREMENT' in s}
    assert auto == {'contents', 'files', 'instances', 'file_sources', 'folders',
                    'property_groups', 'properties', 'tag_lists', 'tags', 'commits'}


def test_seed_rows(conn):
    # the system rows took sequence 1
    assert conn.execute("SELECT id FROM sequence").fetchall() == [(1,)]
    assert conn.execute("SELECT horizon FROM baseline").fetchall() == [(0,)]
    assert conn.execute("SELECT horizon FROM erasure").fetchall() == [(0,)]
    rows = conn.execute("SELECT id, group_id, source, active, author, "
                        "typeof(timestamp) FROM commits").fetchall()
    assert rows == [(0, None, 'baseline', 1, None, 'integer')]
    ts = conn.execute("SELECT timestamp FROM commits").fetchone()[0]
    assert abs(ts - schema.now_ms()) < 60_000
    # the next commit gets id 1, never 0 again
    assert conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'commits'").fetchone() == (0,)
    conn.execute("INSERT INTO commits (source, timestamp, active) "
                 "VALUES ('ui', 1, 1)")
    assert conn.execute("SELECT max(id) FROM commits").fetchone() == (1,)
    for table in TABLES - {'commits', 'sequence', 'baseline', 'erasure', 'properties', 'tag_lists',
                           'entity_log'}:
        assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,), table


def test_strict_refuses_wrong_types_and_any_keeps_them(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO contents (kind, hash, sequence) VALUES (1, x'01', 'big')")
    for v in (12, 1.5, '12', 'text'):
        conn.execute("INSERT OR REPLACE INTO instance_values (property_id, instance_id, value, sequence) VALUES (1, 1, ?, 1)", (v,))
        assert conn.execute("SELECT value, typeof(value) FROM instance_values").fetchone() == \
            (v, {int: 'integer', float: 'real', str: 'text'}[type(v)])
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT OR REPLACE INTO instance_values (property_id, instance_id, value, sequence) VALUES (1, 1, NULL, 1)")


def test_entity_log_key_defaults(conn):
    conn.execute("INSERT INTO entity_log (table_id, k1, commit_id, op) VALUES (20, 5, 0, 1)")
    assert conn.execute("SELECT k2, value, changes FROM entity_log WHERE k1 = 5").fetchone() == (0, None, None)


# columns allowed to be missing from the logged fields
NOT_LOGGED = {
    'tags': {'born'}, 'properties': {'born'},
}


def test_table_ids_match_the_schema(conn):
    assert set(table_ids.TABLES) == {1, 2, 4, 5, 10, 11, 12, 13, 14, 20, 21, 22, 23}
    assert {t.table for t in table_ids.TABLES.values()} == TABLES - {
        'instance_contents', 'commits', 'entity_log', 'sequence', 'baseline', 'erasure',
        'hidden_links', 'content_zones', 'zone_labels'}
    for info in table_ids.TABLES.values():
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({info.table})")} - {'deleted'}
        assert set(info.keys) <= cols, info.table
        if info.log is table_ids.LogKind.CHANGES:
            assert not set(info.fields) & set(info.keys), info.table
            if info.id == table_ids.INSTANCES:  # `contents` is stored in instance_contents
                assert info.fields == ('contents',) and cols == {'id', 'sequence'}
                continue
            assert set(info.fields) | set(info.keys) | {'sequence'} | NOT_LOGGED.get(info.table, set()) \
                == cols, info.table
        else:
            assert info.fields == ()


def test_logged_fields_per_spec():
    t = table_ids.TABLES
    assert t[table_ids.INSTANCES].fields == ('contents',)
    assert t[table_ids.FILES].fields == ('folder_id', 'content_id', 'name', 'created_at')
    assert t[table_ids.FOLDERS].fields == ('source_id', 'parent', 'name')
    assert t[table_ids.FILE_SOURCES].fields == ('dtype', 'name', 'root_url')
    assert {i for i, x in t.items() if x.log is table_ids.LogKind.VALUE} == {1, 2}
    assert {i for i, x in t.items() if x.log is table_ids.LogKind.TAGS} == {4, 5}
    assert t[table_ids.CONTENTS].log is table_ids.LogKind.CHANGES
    assert t[table_ids.CONTENTS].fields == ('kind', 'hash')


def test_value_table_id():
    v = table_ids.value_table_id
    assert v('instance', 'text') == 1 and v('content', 'number') == 2
    assert v('instance', 'tag') == 1 and v('content', 'tag') == 2
    assert v('instance', 'multi_tags') == 4 and v('content', 'multi_tags') == 5
    assert v('instance', 'weighted_multi_tags') == 4 and v('content', 'weighted_multi_tags') == 5


@pytest.mark.parametrize('sql', [
    "INSERT INTO tags (value, sequence) VALUES ('no list', 1)",
    "INSERT INTO contents (kind, sequence) VALUES (1, 1)",
    "INSERT INTO properties (mode, name, sequence) VALUES ('content', 'no type', 1)",
    "INSERT INTO properties (dtype, name, sequence) VALUES ('text', 'no level', 1)"])
def test_the_file_refuses_a_row_without_a_required_field(conn, sql):
    with pytest.raises(sqlite3.IntegrityError, match='NOT NULL'):
        conn.execute(sql)


# system rows


def test_system_rows_created_with_the_file(conn):
    props = conn.execute("SELECT id, name, sequence FROM properties ORDER BY id").fetchall()
    assert props == [(p.id, p.name, 1) for p in table_ids.SYSTEM_PROPERTY_ROWS]
    assert min(p.id for p in table_ids.SYSTEM_PROPERTY_ROWS) == 16  # ids 1-15 are never given
    assert conn.execute("SELECT count(*) FROM tag_lists").fetchone() == (0,)
    assert conn.execute("SELECT id FROM sequence").fetchone() == (1,)


def test_system_rows_logged_under_commit_0(conn):
    log = conn.execute("SELECT table_id, k1, k2, commit_id, op, value, changes "
                       "FROM entity_log").fetchall()
    assert len(log) == len(table_ids.SYSTEM_PROPERTY_ROWS)
    assert all(r[2:6] == (0, 0, 1, None) for r in log)
    rows = {(r[0], r[1]): json.loads(r[6]) for r in log}
    for pid, dtype, mode, name, writer, list_id, group in conn.execute(
            "SELECT id, dtype, mode, name, writer, tag_list_id, property_group_id "
            "FROM properties"):
        assert rows[(20, pid)] == {'dtype': dtype, 'mode': mode, 'name': name, 'writer': writer,
                                   'tag_list_id': list_id,
                                   'property_group_id': group}
        assert list(rows[(20, pid)]) == list(table_ids.TABLES[20].fields)


def test_system_rows_resolve(conn):
    """Resolving the log of the system rows gives the stored rows."""
    from panoptic.panoptic_databases.data.resolver import fold, from_stored
    info = table_ids.TABLES[table_ids.PROPERTIES]
    cols = ', '.join(info.fields)
    for (row_id, *stored) in conn.execute(f"SELECT id, {cols} FROM {info.table}").fetchall():
        log = conn.execute("SELECT op, value, changes, 1 FROM entity_log WHERE table_id = ? "
                           "AND k1 = ? ORDER BY commit_id", (info.id, row_id)).fetchall()
        assert fold(info, log) == from_stored(info, tuple(stored))


def test_ddl_statements_split():
    stmts = schema.ddl_statements()
    assert len(stmts) == 54  # 22 tables, 29 indexes, 3 first rows
    assert sum(s.lstrip("-").find("CREATE TABLE") >= 0 for s in stmts) == 22
    with pytest.raises(ValueError):
        schema.ddl_statements("CREATE TABLE x (a INTEGER")


# settings and open


def test_file_and_connection_settings(conn, db_path):
    def pragma(c, name):
        return c.execute(f"PRAGMA {name}").fetchone()[0]

    assert pragma(conn, 'page_size') == 8192
    assert pragma(conn, 'journal_mode') == 'wal'
    assert pragma(conn, 'user_version') == 12
    assert pragma(conn, 'synchronous') == 1   # NORMAL
    assert pragma(conn, 'wal_autocheckpoint') == 8192
    assert pragma(conn, 'busy_timeout') == 30000
    assert pragma(conn, 'mmap_size') == 1073741824
    assert pragma(conn, 'temp_store') == 2    # MEMORY
    assert pragma(conn, 'foreign_keys') == 0
    assert conn.isolation_level is None
    assert not conn.in_transaction

    # a plain connection sees only what the file stores
    plain = sqlite3.connect(db_path)
    assert pragma(plain, 'page_size') == 8192
    assert pragma(plain, 'journal_mode') == 'wal'
    assert pragma(plain, 'user_version') == 12
    plain.close()


def test_reopen_keeps_the_file(db_path):
    c = open_data_db(db_path)
    with write_transaction(c) as (cur, seq):
        cur.execute("INSERT INTO property_groups (name, sequence) VALUES ('g', ?)", (seq,))
    c.close()
    c = open_data_db(db_path)
    assert c.execute("SELECT id FROM sequence").fetchone() == (2,)
    assert c.execute("SELECT count(*) FROM commits").fetchone() == (1,)
    assert c.execute("SELECT count(*) FROM properties").fetchone() == \
        (len(table_ids.SYSTEM_PROPERTY_ROWS),)   # not created twice
    assert c.execute("SELECT name, sequence FROM property_groups").fetchall() == [('g', 2)]
    assert c.execute("PRAGMA busy_timeout").fetchone() == (30000,)
    assert c.execute("PRAGMA synchronous").fetchone() == (1,)
    c.close()


def test_readonly(conn, db_path):
    ro = open_data_db(db_path, readonly=True)
    with read_transaction(ro) as (cur, seq):
        assert seq == 1
    with pytest.raises(sqlite3.OperationalError, match='readonly'):
        ro.execute("UPDATE sequence SET id = 5")
    ro.close()


def test_create_false_makes_no_file(tmp_path):
    path = tmp_path / 'missing.db'
    with pytest.raises(sqlite3.OperationalError):
        open_data_db(path, create=False)
    with pytest.raises(sqlite3.OperationalError):
        open_data_db(path, readonly=True)
    assert not path.exists()


def test_empty_file_without_create(tmp_path):
    path = tmp_path / 'empty.db'
    path.touch()
    for kwargs in ({'create': False}, {'readonly': True}):
        with pytest.raises(LayoutVersionError) as e:
            open_data_db(path, **kwargs)
        assert (e.value.found, e.value.has_tables) == (0, False)
    assert path.stat().st_size == 0
    c = open_data_db(path)  # an empty file is a new file
    assert c.execute("PRAGMA user_version").fetchone() == (12,)
    assert c.execute("PRAGMA page_size").fetchone() == (8192,)
    c.close()


def test_path_with_special_characters(tmp_path):
    path = tmp_path / 'a dir #1 ?x%20' / 'data.db'
    path.parent.mkdir()
    open_data_db(path).close()
    assert path.exists()
    open_data_db(path, readonly=True).close()


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def test_refuses_a_v2_file(tmp_path):
    path = tmp_path / 'data.db'
    c = sqlite3.connect(path)  # an older format: no `user_version`
    c.execute("CREATE TABLE _version (key TEXT PRIMARY KEY, value INTEGER)")
    c.close()
    before = _sha(path)
    for kwargs in ({}, {'readonly': True}, {'create': False}):
        with pytest.raises(LayoutVersionError) as e:
            open_data_db(path, **kwargs)
        assert e.value.found == 0
        assert e.value.has_tables
        assert 'a file of an older format' in str(e.value)
    assert _sha(path) == before
    c = sqlite3.connect(path)
    assert c.execute("SELECT count(*) FROM sqlite_master WHERE name = '_version'").fetchone() == (1,)
    c.close()


@pytest.mark.parametrize('version, with_table', [(2, True), (3, True), (4, False), (5, True), (6, True), (7, True), (8, True), (3_000, True)])
def test_refuses_other_versions(tmp_path, version, with_table):
    path = tmp_path / 'data.db'
    c = sqlite3.connect(path)
    if with_table:
        c.execute("CREATE TABLE t (x)")
    c.execute(f"PRAGMA user_version = {version}")
    c.commit()
    c.close()
    with pytest.raises(LayoutVersionError) as e:
        open_data_db(path)
    assert e.value.found == version
    c = sqlite3.connect(path)
    assert c.execute("SELECT count(*) FROM sqlite_master").fetchone() == (int(with_table),)
    c.close()


def test_refuses_an_old_sqlite(tmp_path, monkeypatch):
    class Fake:
        def execute(self, sql):
            assert sql == "SELECT sqlite_version()"
            return self

        def fetchone(self):
            return ('3.36.0',)

    with pytest.raises(SQLiteVersionError, match='3.36.0.*3.37.0'):
        schema.check_sqlite_version(Fake())
    schema.check_sqlite_version(sqlite3.connect(':memory:'))  # the installed one passes

    monkeypatch.setattr(schema, 'MIN_SQLITE_VERSION', (99, 0, 0))
    path = tmp_path / 'data.db'
    with pytest.raises(SQLiteVersionError):
        open_data_db(path)
    assert not path.exists()


def test_concurrent_creators(tmp_path):
    path = tmp_path / 'data.db'
    errors, barrier = [], threading.Barrier(4)

    def create():
        try:
            barrier.wait()
            open_data_db(path).close()
        except Exception as e:  # pragma: no cover
            errors.append(e)

    threads = [threading.Thread(target=create) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
    c = open_data_db(path)
    assert c.execute("SELECT count(*) FROM commits").fetchone() == (1,)
    assert c.execute("SELECT count(*) FROM sequence").fetchone() == (1,)
    c.close()


# transactions

def test_write_transaction_takes_one_sequence(conn):
    seqs = []
    for _ in range(3):
        with write_transaction(conn) as (cur, seq):
            assert conn.in_transaction
            cur.execute("INSERT INTO tag_lists (name, sequence) VALUES ('l', ?)", (seq,))
            cur.execute("INSERT INTO tags (list_id, value, sequence) VALUES (1, 't', ?)", (seq,))
            seqs.append(seq)
        assert not conn.in_transaction
    assert seqs == [2, 3, 4]  # sequence 1: the system rows
    assert conn.execute("SELECT id FROM sequence").fetchone() == (4,)
    assert conn.execute("SELECT sequence FROM tags ORDER BY id").fetchall() == [(2,), (3,), (4,)]


@pytest.mark.parametrize('transaction', [write_transaction, sqlite.write_transaction])
def test_an_interrupted_begin_leaves_no_transaction_open(conn, transaction):
    interrupted = 0
    for steps in range(1, 12):
        left = [steps]

        def stop():
            left[0] -= 1
            return left[0] == 0
        conn.set_progress_handler(stop, 1)
        try:
            with transaction(conn):
                pass
        except sqlite3.OperationalError:
            interrupted += 1
        conn.set_progress_handler(None, 1)
        assert not conn.in_transaction
    assert interrupted


def test_an_interrupted_read_leaves_no_transaction_open(conn):
    conn.set_progress_handler(lambda: 1, 1)   # stops the BEGIN
    try:
        with pytest.raises(sqlite3.OperationalError):
            with read_transaction(conn):
                pass
    finally:
        conn.set_progress_handler(None, 1)
    with write_transaction(conn):
        pass


def test_a_nested_shared_transaction_is_refused_and_leaves_the_first_one(conn):
    with sqlite.write_transaction(conn):
        with pytest.raises(RuntimeError, match='already open'):
            with sqlite.write_transaction(conn):
                pass
        assert conn.in_transaction


def test_write_transaction_rolls_back(conn):
    with pytest.raises(RuntimeError, match='boom'):
        with write_transaction(conn) as (cur, seq):
            cur.execute("INSERT INTO tag_lists (name, sequence) VALUES ('l', ?)", (seq,))
            raise RuntimeError('boom')
    assert not conn.in_transaction
    assert conn.execute("SELECT id FROM sequence").fetchone() == (1,)
    assert conn.execute("SELECT count(*) FROM tag_lists").fetchone() == (0,)
    with pytest.raises(sqlite3.IntegrityError):
        with write_transaction(conn) as (cur, seq):
            cur.execute("INSERT INTO tag_lists (name) VALUES ('no sequence')")
    assert not conn.in_transaction
    assert conn.execute("SELECT id FROM sequence").fetchone() == (1,)


def test_no_nested_transactions(conn):
    with write_transaction(conn):
        with pytest.raises(RuntimeError):
            with write_transaction(conn):
                pass
        with pytest.raises(RuntimeError):
            with read_transaction(conn):
                pass


def test_python_opens_and_commits_nothing_by_itself(conn, db_path):
    """No implicit BEGIN, and no implicit COMMIT before DDL or DML."""
    conn.execute("INSERT INTO property_groups (name, sequence) VALUES ('a', 0)")
    assert not conn.in_transaction
    other = open_data_db(db_path)
    with write_transaction(conn) as (cur, seq):
        cur.execute("CREATE TABLE scratch (x INTEGER) STRICT")
        cur.execute("INSERT INTO scratch VALUES (1)")
        cur.execute("UPDATE property_groups SET sequence = ?", (seq,))
        assert conn.in_transaction
        assert other.execute("SELECT count(*) FROM sqlite_master WHERE name = 'scratch'").fetchone() == (0,)
    assert other.execute("SELECT count(*) FROM scratch").fetchone() == (1,)
    other.close()


def test_connection_commit_inside_write_transaction_is_an_error(conn):
    """It cuts the write in two, so the end of the transaction fails."""
    with pytest.raises(sqlite3.OperationalError, match='no transaction is active'):
        with write_transaction(conn) as (cur, seq):
            conn.commit()
    assert conn.execute("SELECT id FROM sequence").fetchone() == (2,)


def test_a_commit_that_fails_leaves_no_open_transaction(conn):
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("CREATE TEMP TABLE a (id INTEGER PRIMARY KEY)")
    conn.execute("CREATE TEMP TABLE b (a INTEGER REFERENCES a(id) DEFERRABLE INITIALLY DEFERRED)")
    with pytest.raises(sqlite3.IntegrityError):   # raised by the COMMIT itself
        with write_transaction(conn) as (cur, seq):
            cur.execute("INSERT INTO b VALUES (1)")
    assert not conn.in_transaction
    with write_transaction(conn):
        pass


def test_read_transaction_is_a_stable_snapshot(conn, db_path):
    writer = open_data_db(db_path)
    with write_transaction(writer) as (cur, seq):
        cur.execute("INSERT INTO tag_lists (name, sequence) VALUES ('before', ?)", (seq,))

    with read_transaction(conn) as (cur, seq):
        assert seq == 2
        with write_transaction(writer) as (wcur, wseq):  # a writer goes on beside a reader
            wcur.execute("INSERT INTO tag_lists (name, sequence) VALUES ('after', ?)", (wseq,))
        assert wseq == 3
        assert writer.execute("SELECT id FROM sequence").fetchone() == (3,)
        # the reader still sees the file at sequence 2
        assert cur.execute("SELECT id FROM sequence").fetchone() == (2,)
        assert cur.execute("SELECT name FROM tag_lists").fetchall() == [('before',)]
        assert cur.execute("SELECT max(sequence) FROM tag_lists").fetchone() == (2,)
    assert not conn.in_transaction
    with read_transaction(conn) as (cur, seq):
        assert seq == 3
        assert cur.execute("SELECT count(*) FROM tag_lists").fetchone() == (2,)
    writer.close()


# reserved system ids

def test_system_rows_at_their_fixed_ids(conn):
    rows = conn.execute("SELECT id, dtype, mode, name, writer, tag_list_id, "
                        "property_group_id FROM properties ORDER BY id").fetchall()
    assert rows == [(p.id, p.dtype, p.mode, p.name, 'system', None, None)
                    for p in table_ids.SYSTEM_PROPERTY_ROWS]
    assert all(p.id <= table_ids.RESERVED_MAX_ID for p in table_ids.SYSTEM_PROPERTY_ROWS)
    assert dict(conn.execute("SELECT name, seq FROM sqlite_sequence WHERE name = 'properties'")) == \
        {'properties': 100}


def test_the_file_has_no_trigger_and_its_counters_one_row(conn):
    assert conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall() == []
    for table in ('sequence', 'baseline', 'erasure'):
        assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (1,)


def test_open_refuses_an_older_layout_and_leaves_it(db_path):
    c = open_data_db(db_path)
    c.execute("PRAGMA user_version = 7")
    c.close()
    with pytest.raises(LayoutVersionError):
        open_data_db(db_path, create=False)
    c = sqlite3.connect(db_path)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 7
    c.close()


# damaged files

def test_open_refuses_a_file_that_lost_a_table(db_path):
    c = open_data_db(db_path)
    c.execute("DROP TABLE content_values")
    c.close()
    with pytest.raises(DamagedFileError, match='content_values'):
        open_data_db(db_path)
    c = sqlite3.connect(db_path)   # nothing made again
    assert not c.execute("SELECT 1 FROM sqlite_master WHERE name = 'content_values'").fetchall()
    c.close()


def test_open_refuses_a_file_that_lost_an_index(db_path):
    c = open_data_db(db_path)
    c.execute("DROP INDEX tags_list")
    c.close()
    with pytest.raises(DamagedFileError, match='tags_list'):
        open_data_db(db_path, readonly=True)


def test_check_refuses_a_corrupt_file(db_path):
    c = open_data_db(db_path)
    c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    page = c.execute("PRAGMA page_size").fetchone()[0]
    root = c.execute("SELECT rootpage FROM sqlite_master WHERE name = 'properties'").fetchone()[0]
    c.close()
    with open(db_path, 'r+b') as f:  # the root page of `properties` made nonsense
        f.seek((root - 1) * page)
        f.write(b'\x0d\x00\x00\x00\x05\xff\xff\x00' + b'\xee' * 64)
    open_data_db(db_path).close()  # opens without the check
    with pytest.raises(DamagedFileError):
        open_data_db(db_path, check=True)


def test_check_passes_a_sound_file(db_path):
    open_data_db(db_path, check=True).close()
