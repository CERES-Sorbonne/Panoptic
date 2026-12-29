"""data.db schema: the DDL against the spec, settings, open / create / refuse, transactions, the system rows created with the file."""
import json
import hashlib
import re
import shutil
import sqlite3
import threading
from pathlib import Path

import pytest

from panoptic_datadb import schema, table_ids
from panoptic_datadb.schema import (
    DamagedFileError, LayoutVersionError, SQLiteVersionError, open_data_db, read_transaction,
    write_transaction,
)

SPEC = Path(__file__).resolve().parents[3] / 'opti' / 'datadb' / 'layout.md'
V2_FULL = Path(__file__).resolve().parents[1] / 'data' / 'datadb' / 'v2' / 'full' / 'data.db'

TABLES = {
    'contents', 'files', 'instances', 'instance_files', 'content_zones', 'file_sources', 'folders',
    'property_groups', 'properties', 'tag_lists', 'tags', 'commits',
    'entity_log', 'sequence', 'baseline', 'erasure', 'content_values', 'instance_values',
    'content_tag_values', 'instance_tag_values', 'vacuumed_tags',
    'hidden_links',
}
WITHOUT_ROWID = {
    'entity_log', 'instance_files', 'hidden_links', 'content_values', 'instance_values',
    'content_tag_values', 'instance_tag_values',
}
INDEXES = {  # name: (table, columns, unique, partial)
    'contents_seq': ('contents', ['sequence'], False, False),
    'contents_dead': ('contents', ['deleted'], False, True),
    'files_dead': ('files', ['deleted'], False, True),
    'instances_dead': ('instances', ['deleted'], False, True),
    'tags_dead': ('tags', ['deleted'], False, True),
    'files_location': ('files', ['folder_id', 'name'], True, False),
    'files_content': ('files', ['content_id'], False, True),
    'files_missing': ('files', ['folder_id'], False, True),
    'files_seq': ('files', ['sequence'], False, False),
    'instances_key': ('instances', ['key'], True, False),
    'instances_seq': ('instances', ['sequence'], False, False),
    'instance_files_content': ('instance_files', ['content_id', 'instance_id'], True, False),
    'instance_files_file': ('instance_files', ['file_id'], False, True),
    'content_zones_parent': ('content_zones', ['parent_id'], False, False),
    'folders_location': ('folders', ['parent', 'name'], True, False),
    'folders_root': ('folders', ['source_id'], True, True),
    'folders_seq': ('folders', ['sequence'], False, False),
    'entity_log_commit': ('entity_log', ['commit_id'], False, False),
    'entity_log_tag': ('entity_log', ['k3'], False, True),
    'entity_log_update': ('entity_log', ['table_id', 'k1'], False, True),
    'commits_undo': ('commits', ['author', 'id'], False, True),
    'commits_redo': ('commits', ['author', 'id'], False, True),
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


# ---------------------------------------------------------------------------------------------
# schema

def _spec_block():
    if not SPEC.exists():
        pytest.skip('opti/datadb/layout.md not found')
    text = SPEC.read_text(encoding='utf-8')
    return re.search(r'### Tables\s*```sql\n(.*?)```', text, re.S).group(1)


def test_ddl_matches_the_spec_block():
    """`schema.DDL` is the §3 SQL block of 01, verbatim (skipped where opti/ is absent)."""
    assert schema.DDL == _spec_block()


def test_created_schema_equals_the_spec_schema(conn):
    reference = sqlite3.connect(':memory:')
    reference.executescript(_spec_block())
    assert _schema_objects(conn) == _schema_objects(reference)
    reference.close()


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
    # contents.hash UNIQUE is the one automatic index (instances_key is a CREATE INDEX)
    auto = conn.execute("SELECT tbl_name FROM sqlite_master WHERE type = 'index' "
                        "AND name LIKE 'sqlite_autoindex_%'").fetchall()
    assert sorted(t for (t,) in auto) == ['contents']


def test_no_views(conn):
    assert conn.execute("SELECT name FROM sqlite_master WHERE type = 'view'").fetchall() == []


def test_autoincrement_tables(conn):
    sql = dict(conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'"))
    auto = {name for name, s in sql.items() if s and 'AUTOINCREMENT' in s}
    assert auto == {'contents', 'files', 'instances', 'file_sources', 'folders',
                    'property_groups', 'properties', 'tag_lists', 'tags', 'commits'}


def test_seed_rows(conn):
    # the system rows created with the file took sequence 1 (test_system_rows_*)
    assert conn.execute("SELECT id FROM sequence").fetchall() == [(1,)]
    assert conn.execute("SELECT horizon, pending FROM baseline").fetchall() == [(0, None)]
    assert conn.execute("SELECT horizon, count FROM erasure").fetchall() == [(0, 0)]
    rows = conn.execute("SELECT id, group_id, source, active, redoable, undoable, author, "
                        "typeof(timestamp) FROM commits").fetchall()
    assert rows == [(0, None, 'baseline', 1, 0, 0, None, 'integer')]
    ts = conn.execute("SELECT timestamp FROM commits").fetchone()[0]
    assert abs(ts - schema.now_ms()) < 60_000
    # the next commit gets id 1, never 0 again
    assert conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'commits'").fetchone() == (0,)
    conn.execute("INSERT INTO commits (source, timestamp, active, redoable, undoable) "
                 "VALUES ('ui', 1, 1, 0, 1)")
    assert conn.execute("SELECT max(id) FROM commits").fetchone() == (1,)
    for table in TABLES - {'commits', 'sequence', 'baseline', 'erasure', 'properties', 'tag_lists',
                           'entity_log'}:
        assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,), table


def test_strict_refuses_wrong_types_and_any_keeps_them(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO contents (kind, hash, size, sequence) VALUES (1, x'01', 'big', 1)")
    for v in (12, 1.5, '12', 'text'):
        conn.execute("INSERT OR REPLACE INTO instance_values (property_id, instance_id, value, sequence) VALUES (1, 1, ?, 1)", (v,))
        assert conn.execute("SELECT value, typeof(value) FROM instance_values").fetchone() == \
            (v, {int: 'integer', float: 'real', str: 'text'}[type(v)])
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT OR REPLACE INTO instance_values (property_id, instance_id, value, sequence) VALUES (1, 1, NULL, 1)")


def test_entity_log_key_defaults(conn):
    conn.execute("INSERT INTO entity_log (table_id, k1, commit_id, op) VALUES (20, 5, 0, 1)")
    assert conn.execute("SELECT k2, k3, value, changes FROM entity_log WHERE k1 = 5").fetchone() == (0, 0, None, None)


# Columns of a CHANGES table that are not logged: observed state (layout §3 notes), plus
# files.created_at, which the history table of §3 does not list either (open point).
NOT_LOGGED = {
    'files': {'size', 'mtime', 'created_at', 'status'},
    'folders': {'status'},
    'tags': {'born'},
}


def test_table_ids_match_the_schema(conn):
    assert set(table_ids.TABLES) == {1, 2, 4, 5, 10, 11, 12, 13, 14, 20, 21, 22, 23}
    assert not set(table_ids.TABLES) & table_ids.UNUSED_TABLE_IDS
    assert {t.table for t in table_ids.TABLES.values()} == TABLES - {
        'instance_files', 'commits', 'entity_log', 'sequence', 'baseline', 'erasure', 'vacuumed_tags',
        'hidden_links', 'content_zones'}
    for info in table_ids.TABLES.values():
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({info.table})")} - {'deleted'}
        assert set(info.keys) <= cols, info.table
        if info.log is table_ids.LogKind.CHANGES:
            assert not set(info.fields) & set(info.keys), info.table
            if info.id == table_ids.INSTANCES:   # `contents` is the instance_files rows
                assert info.fields == ('key', 'contents') and cols == {'id', 'key', 'sequence'}
                continue
            assert set(info.fields) | set(info.keys) | {'sequence'} | NOT_LOGGED.get(info.table, set()) \
                == cols, info.table
        else:
            assert info.fields == ()
    for owner, owned in table_ids.OWNS.items():
        for o in owned:
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table_ids.TABLES[o.table_id].table})")}
            assert o.column in cols, (owner, o)


def test_logged_fields_per_spec():
    t = table_ids.TABLES
    assert t[table_ids.INSTANCES].fields == ('key', 'contents')
    # created_at is logged too
    assert t[table_ids.FILES].fields == ('folder_id', 'content_id', 'name', 'created_at')
    assert t[table_ids.FOLDERS].fields == ('source_id', 'parent', 'name')
    assert t[table_ids.FILE_SOURCES].fields == ('dtype', 'name', 'root_url', 'metadata')
    assert not {6, 7, 8} & set(t) and {6, 7, 8} <= table_ids.UNUSED_TABLE_IDS   # retired ids
    assert {i for i, x in t.items() if x.log is table_ids.LogKind.VALUE} == {1, 2}
    # tag rows carry an optional weight in entity_log.value (layout §3, history)
    assert {i for i, x in t.items() if x.log is table_ids.LogKind.TAG_ROW} == {4, 5}
    assert {i for i, x in t.items() if x.weighted} == {4, 5}
    # contents are logged like any object: op 1 with kind, hash (hex) and size
    assert t[table_ids.CONTENTS].log is table_ids.LogKind.CHANGES
    assert t[table_ids.CONTENTS].fields == ('kind', 'hash', 'size')
    assert table_ids.FILE_SOURCES not in table_ids.OWNS   # sources are deleted per row
    assert t[table_ids.INSTANCE_TAG_VALUES].key_parts(
        {'property_id': 3, 'instance_id': 9, 'tag_id': 4}) == (3, 9, 4)
    assert t[table_ids.PROPERTIES].key_parts({'id': 7}) == (7, 0, 0)


def test_ownership():
    owns = {o: {(x.table_id, x.column, x.only) for x in xs} for o, xs in table_ids.OWNS.items()}
    assert {t for t, _c, _o in owns[table_ids.PROPERTIES]} == {1, 2, 4, 5}
    assert {t for t, c, _o in owns[table_ids.TAGS]} == {1, 2, 4, 5}
    assert table_ids.ROW_OWNER_TABLE == {1: 10, 4: 10, 2: 14, 5: 14}
    assert table_ids.MODES == {'file', 'instance'}
    assert table_ids.MODE_LEVELS['file'] == ('file', 'subcontent')
    assert table_ids.canonical_level('subimage') == 'subcontent' and table_ids.canonical_level('file') == 'file'
    assert not hasattr(table_ids, 'MODE_BOX')
    assert table_ids.DTYPE_WEIGHTED_MULTI_TAGS == 'weighted_multi_tags'
    assert not hasattr(table_ids, 'SET_SYSTEM_KEYS')


def test_value_table_id():
    v = table_ids.value_table_id
    assert v('instance', 'text') == 1 and v('file', 'number') == 2
    assert v('file', 'date', 'subimage') == 2 and v('file', 'date', 'file') == 2
    assert v('instance', 'tag') == 1 and v('file', 'tag') == 2 and v('file', 'tag', 'subcontent') == 2
    assert v('instance', 'multi_tags') == 4 and v('file', 'multi_tags') == 5
    assert v('file', 'multi_tags', 'subimage') == 5
    assert v('instance', 'weighted_multi_tags') == 4 and v('file', 'weighted_multi_tags') == 5
    assert v('file', 'weighted_multi_tags', 'subcontent') == 5
    for mode, level in (('box', None), ('sha1', None), ('instance', 'subimage'), ('instance', 'file')):
        with pytest.raises(ValueError):
            v(mode, 'text', level)


# ---------------------------------------------------------------------------------------------
# system rows created with the file (layout §3 notes, reserved system ids)


def test_system_rows_created_with_the_file(conn):
    props = conn.execute("SELECT id, system_key, sequence FROM properties ORDER BY id").fetchall()
    assert props == [(p.id, p.system_key, 1) for p in table_ids.SYSTEM_PROPERTY_ROWS]
    assert min(p[0] for p in props) == 10   # ids 1-9 are retired (the sets of layouts 5 and 6)
    assert conn.execute("SELECT count(*) FROM tag_lists").fetchone() == (0,)
    assert conn.execute("SELECT id FROM sequence").fetchone() == (1,)


def test_system_rows_logged_under_commit_0(conn):
    log = conn.execute("SELECT table_id, k1, k2, k3, commit_id, op, value, changes "
                       "FROM entity_log").fetchall()
    assert len(log) == len(table_ids.SYSTEM_PROPERTY_ROWS) + len(table_ids.SYSTEM_TAG_LISTS)
    assert all(r[2:7] == (0, 0, 0, 1, None) for r in log)
    rows = {(r[0], r[1]): json.loads(r[7]) for r in log}
    for pid, dtype, mode, name, access, list_id, key, group in conn.execute(
            "SELECT id, dtype, mode, name, access, tag_list_id, system_key, property_group_id "
            "FROM properties"):
        assert rows[(20, pid)] == {'dtype': dtype, 'mode': mode, 'name': name, 'access': access,
                                   'tag_list_id': list_id, 'system_key': key,
                                   'property_group_id': group}
        assert list(rows[(20, pid)]) == list(table_ids.TABLES[20].fields)
    for list_id, name in conn.execute("SELECT id, name FROM tag_lists"):
        assert rows[(23, list_id)] == {'name': name}


def test_system_rows_resolve(conn):
    """Re-resolving every logged schema entity from entity_log gives back the stored rows."""
    from panoptic_datadb.resolver import fold, from_stored
    for table_id in (table_ids.PROPERTIES, table_ids.TAG_LISTS):
        info = table_ids.TABLES[table_id]
        cols = ', '.join(info.fields)
        for (row_id, *stored) in conn.execute(f"SELECT id, {cols} FROM {info.table}").fetchall():
            log = conn.execute("SELECT op, value, changes FROM entity_log WHERE table_id = ? "
                               "AND k1 = ? ORDER BY commit_id", (table_id, row_id)).fetchall()
            assert fold(info, log) == from_stored(info, tuple(stored))


def test_system_rows_created_once_by_concurrent_creators_too(tmp_path):
    path = tmp_path / 'data.db'
    a, b = open_data_db(path), open_data_db(path)
    n_props, n_lists = len(table_ids.SYSTEM_PROPERTY_ROWS), len(table_ids.SYSTEM_TAG_LISTS)
    assert b.execute("SELECT count(*) FROM properties").fetchone() == (n_props,)
    assert b.execute("SELECT count(*) FROM entity_log").fetchone() == (n_props + n_lists,)
    a.close()
    b.close()


def test_ddl_statements_split():
    stmts = schema.ddl_statements()
    assert len(stmts) == 63  # 22 tables, 35 indexes, 3 seed inserts, 3 one-row triggers
    assert sum(s.lstrip("-").find("CREATE TABLE") >= 0 for s in stmts) == 22
    with pytest.raises(ValueError):
        schema.ddl_statements("CREATE TABLE x (a INTEGER")


# ---------------------------------------------------------------------------------------------
# settings and open

def test_file_and_connection_settings(conn, db_path):
    def pragma(c, name):
        return c.execute(f"PRAGMA {name}").fetchone()[0]

    assert pragma(conn, 'page_size') == 8192
    assert pragma(conn, 'journal_mode') == 'wal'
    assert pragma(conn, 'user_version') == 8
    assert pragma(conn, 'synchronous') == 1   # NORMAL
    assert pragma(conn, 'busy_timeout') == 30000
    assert pragma(conn, 'mmap_size') == 1073741824
    assert pragma(conn, 'temp_store') == 2    # MEMORY
    assert pragma(conn, 'foreign_keys') == 0
    assert conn.isolation_level is None
    assert not conn.in_transaction

    # a plain connection sees what is stored in the file, not the per-connection settings
    plain = sqlite3.connect(db_path)
    assert pragma(plain, 'page_size') == 8192
    assert pragma(plain, 'journal_mode') == 'wal'
    assert pragma(plain, 'user_version') == 8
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
    assert c.execute("PRAGMA user_version").fetchone() == (8,)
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
    shutil.copy(V2_FULL, path)
    before = _sha(path)
    for kwargs in ({}, {'readonly': True}, {'create': False}):
        with pytest.raises(LayoutVersionError) as e:
            open_data_db(path, **kwargs)
        assert e.value.found == 0
        assert e.value.has_tables
        assert 'older data.db format' in str(e.value)
    assert _sha(path) == before
    c = sqlite3.connect(path)
    assert c.execute("SELECT count(*) FROM sqlite_master WHERE name = '_version'").fetchone() == (1,)
    c.close()


@pytest.mark.parametrize('version, with_table', [(2, True), (3, True), (4, False), (5, True), (6, True), (7, True), (3_000, True)])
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


# ---------------------------------------------------------------------------------------------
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
    assert seqs == [2, 3, 4]   # sequence 1: the set properties created with the file
    assert conn.execute("SELECT id FROM sequence").fetchone() == (4,)
    assert conn.execute("SELECT sequence FROM tags ORDER BY id").fetchall() == [(2,), (3,), (4,)]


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
    """Legacy transaction control with isolation_level=None: no implicit BEGIN, no implicit
    COMMIT before DDL or DML."""
    conn.execute("INSERT INTO property_groups (name, sequence) VALUES ('a', 0)")
    assert not conn.in_transaction  # autocommit: no implicit BEGIN before a DML statement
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
    """conn.commit() does commit an explicit transaction: the write is then cut in two, and
    write_transaction refuses to end it silently."""
    with pytest.raises(sqlite3.OperationalError, match='no transaction is active'):
        with write_transaction(conn) as (cur, seq):
            conn.commit()
    assert conn.execute("SELECT id FROM sequence").fetchone() == (2,)


def test_executescript_commits_an_open_transaction():
    """Why schema.py does not use executescript inside its creating transaction."""
    c = sqlite3.connect(':memory:', isolation_level=None)
    c.execute("BEGIN IMMEDIATE")
    c.executescript("CREATE TABLE a (x INTEGER) STRICT;")
    assert not c.in_transaction
    c.close()


def test_read_transaction_is_a_stable_snapshot(conn, db_path):
    writer = open_data_db(db_path)
    with write_transaction(writer) as (cur, seq):
        cur.execute("INSERT INTO tag_lists (name, sequence) VALUES ('before', ?)", (seq,))

    # sequence 1 and tag lists 1-3: the set properties created with the file
    with read_transaction(conn) as (cur, seq):
        assert seq == 2
        with write_transaction(writer) as (wcur, wseq):  # WAL: a writer goes on beside a reader
            wcur.execute("INSERT INTO tag_lists (name, sequence) VALUES ('after', ?)", (wseq,))
        assert wseq == 3
        assert writer.execute("SELECT id FROM sequence").fetchone() == (3,)
        # the reader still sees the file at sequence 2
        assert cur.execute("SELECT id FROM sequence").fetchone() == (2,)
        assert cur.execute("SELECT name FROM tag_lists WHERE id > 3").fetchall() == [('before',)]
        assert cur.execute("SELECT max(sequence) FROM tag_lists").fetchone() == (2,)
    assert not conn.in_transaction
    with read_transaction(conn) as (cur, seq):
        assert seq == 3
        assert cur.execute("SELECT count(*) FROM tag_lists WHERE id > 3").fetchone() == (2,)
    writer.close()


# ---------------------------------------------------------------------------------------------
# reserved system ids (layout §3 notes)

def test_system_rows_at_their_fixed_ids(conn):
    rows = conn.execute("SELECT id, system_key, dtype, mode, name, access, tag_list_id, "
                        "property_group_id FROM properties ORDER BY id").fetchall()
    assert rows == [(p.id, p.system_key, p.dtype, p.mode, p.name, p.access, p.tag_list_id, None)
                    for p in table_ids.SYSTEM_PROPERTY_ROWS]
    assert all(p.id <= table_ids.RESERVED_MAX_ID for p in table_ids.SYSTEM_PROPERTY_ROWS)
    assert dict(conn.execute("SELECT name, seq FROM sqlite_sequence WHERE name IN "
                             "('properties', 'tag_lists')")) == {'properties': 1000, 'tag_lists': 1000}
    # the app's system property list and the fixed table agree
    from panoptic.core.databases.datadb.system_properties import SYSTEM_PROPERTIES
    assert {sp.key for sp in SYSTEM_PROPERTIES} <= set(table_ids.SYSTEM_PROPERTY_IDS)


def test_ensure_system_rows_adds_a_missing_row_under_commit_0(conn):
    # a file that lacks one system row
    conn.execute("DELETE FROM properties WHERE id = 19")
    conn.execute("DELETE FROM entity_log WHERE table_id = 20 AND k1 = 19")
    seq = conn.execute("SELECT id FROM sequence").fetchone()[0]
    assert schema.ensure_system_rows(conn) == [19]
    assert conn.execute("SELECT system_key, sequence FROM properties WHERE id = 19").fetchone() == \
        ('created_at', seq + 1)
    assert conn.execute("SELECT commit_id, op FROM entity_log WHERE table_id = 20 AND k1 = 19"
                        ).fetchall() == [(0, 1)]
    assert schema.ensure_system_rows(conn) == []   # nothing missing: nothing written
    assert conn.execute("SELECT id FROM sequence").fetchone()[0] == seq + 1


def test_a_reserved_id_held_by_another_row_is_refused(conn):
    # user rows on reserved ids, counters below 1000
    conn.execute("UPDATE properties SET system_key = 'mine' WHERE id = 12")
    conn.execute("UPDATE sqlite_sequence SET seq = 20 WHERE name = 'properties'")
    with pytest.raises(schema.LayoutError, match='made before the id reservation'):
        schema.ensure_system_rows(conn)


# ---------------------------------------------------------------------------------------------
# one-row tables

@pytest.mark.parametrize('table, row', [('sequence', '(5)'), ('baseline', '(5, NULL)'),
                                        ('erasure', '(5, 5)')])
def test_one_row_tables_refuse_a_second_row(conn, table, row):
    with pytest.raises(sqlite3.IntegrityError, match='holds one row'):
        conn.execute(f"INSERT INTO {table} VALUES {row}")
    assert conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] == 1


def test_open_adds_the_one_row_triggers_to_a_file_without_them(db_path):
    c = open_data_db(db_path)
    c.execute("DROP TRIGGER sequence_one_row")
    c.execute("DROP TRIGGER baseline_one_row")
    c.close()
    c = open_data_db(db_path)
    names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")}
    c.close()
    assert {'sequence_one_row', 'baseline_one_row'} <= names


def test_open_adds_the_erasure_table_and_row_to_a_file_without_it(db_path):
    """A layout 8 file made before `erasure` reads (0, 0) read-only or not upgraded, and gets the
    table, its row and its trigger at the next open that writes."""
    from panoptic_datadb.reader import Reader
    c = open_data_db(db_path)
    c.execute("DROP TABLE erasure")
    c.close()
    for kw in ({'readonly': True}, {'upgrade': False}):
        c = open_data_db(db_path, **kw)
        assert Reader(c).erasure() == (0, 0) and not Reader(c).stale(0)
        assert c.execute("SELECT 1 FROM sqlite_master WHERE name = 'erasure'").fetchone() is None
        c.close()
    c = open_data_db(db_path)
    assert c.execute("SELECT horizon, count FROM erasure").fetchall() == [(0, 0)]
    names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")}
    assert 'erasure_one_row' in names
    c.close()
    c = open_data_db(db_path)   # a second open adds nothing
    assert c.execute("SELECT count(*) FROM erasure").fetchone()[0] == 1
    c.close()


# ---------------------------------------------------------------------------------------------
# upgrade=False

def test_no_upgrade_open_writes_nothing(db_path):
    c = open_data_db(db_path)
    c.execute("DROP TRIGGER sequence_one_row")
    c.close()
    c = open_data_db(db_path, create=False, upgrade=False)
    names = {r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'")}
    c.close()
    assert 'sequence_one_row' not in names


def test_no_upgrade_open_refuses_an_older_layout(db_path):
    c = open_data_db(db_path)
    c.execute("PRAGMA user_version = 7")
    c.close()
    with pytest.raises(LayoutVersionError):
        open_data_db(db_path, create=False, upgrade=False)
    c = sqlite3.connect(db_path)
    assert c.execute("PRAGMA user_version").fetchone()[0] == 7
    c.close()


def test_no_upgrade_open_does_not_make_the_layout(db_path):
    with pytest.raises(LayoutVersionError):
        open_data_db(db_path, upgrade=False)


# ---------------------------------------------------------------------------------------------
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
    with open(db_path, 'r+b') as f:   # an index entry of a b-tree page made nonsense
        f.seek((root - 1) * page)
        f.write(b'\x0d\x00\x00\x00\x05\xff\xff\x00' + b'\xee' * 64)
    open_data_db(db_path).close()    # without check: opens
    with pytest.raises(DamagedFileError):
        open_data_db(db_path, check=True)


def test_check_passes_a_sound_file(db_path):
    open_data_db(db_path, check=True).close()
