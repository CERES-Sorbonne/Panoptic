"""data.db layout 6: schema, settings, open / create / refuse, transactions, the set properties
created with the file (layout3_plan.md step 2, sql-changes.md step 1)."""
import json
import hashlib
import re
import shutil
import sqlite3
import threading
from pathlib import Path

import pytest

from panoptic.core.databases.layout3 import schema, table_ids
from panoptic.core.databases.layout3.schema import (
    LayoutVersionError, SQLiteVersionError, open_data_db, read_transaction, write_transaction,
)

SPEC = Path(__file__).resolve().parents[3] / 'opti' / '01-sqlite-layout.md'
V2_FULL = Path(__file__).resolve().parents[1] / 'data' / 'layout3' / 'v2' / 'full' / 'data.db'

TABLES = {
    'files', 'file_paths', 'instances', 'instance_files', 'subimages', 'file_sources', 'folders',
    'property_groups', 'properties', 'tag_lists', 'tags', 'commits',
    'entity_log', 'sequence', 'baseline', 'file_values', 'instance_values', 'subimage_values',
    'file_tag_values', 'instance_tag_values', 'subimage_tag_values', 'tombstones', 'vacuumed_tags',
    'hidden_links',
}
WITHOUT_ROWID = {
    'entity_log', 'instance_files', 'hidden_links', 'file_values', 'instance_values', 'subimage_values',
    'file_tag_values', 'instance_tag_values', 'subimage_tag_values',
}
INDEXES = {  # name: (table, columns, unique, partial)
    'files_seq': ('files', ['sequence'], False, False),
    'file_paths_location': ('file_paths', ['folder_id', 'name'], True, False),
    'file_paths_file': ('file_paths', ['file_id'], False, False),
    'file_paths_missing': ('file_paths', ['folder_id'], False, True),
    'file_paths_seq': ('file_paths', ['sequence'], False, False),
    'instances_seq': ('instances', ['sequence'], False, False),
    'instance_files_file': ('instance_files', ['file_id', 'instance_id'], True, False),
    'instance_files_path': ('instance_files', ['path_id'], False, True),
    'subimages_file': ('subimages', ['file_id'], False, False),
    'subimages_seq': ('subimages', ['sequence'], False, False),
    'folders_location': ('folders', ['parent', 'name'], True, False),
    'folders_root': ('folders', ['source_id'], True, True),
    'folders_seq': ('folders', ['sequence'], False, False),
    'entity_log_commit': ('entity_log', ['commit_id'], False, False),
    'entity_log_tag': ('entity_log', ['k3'], False, True),
    'entity_log_hash': ('entity_log', [None], False, True),   # json_extract(changes, '$.hash')
    'commits_undo': ('commits', ['author', 'id'], False, True),
    'commits_redo': ('commits', ['author', 'id'], False, True),
    'file_values_seq': ('file_values', ['sequence'], False, False),
    'instance_values_seq': ('instance_values', ['sequence'], False, False),
    'subimage_values_seq': ('subimage_values', ['sequence'], False, False),
    'file_tag_values_tag': ('file_tag_values', ['tag_id'], False, False),
    'file_tag_values_seq': ('file_tag_values', ['sequence'], False, False),
    'instance_tag_values_tag': ('instance_tag_values', ['tag_id'], False, False),
    'instance_tag_values_seq': ('instance_tag_values', ['sequence'], False, False),
    'subimage_tag_values_tag': ('subimage_tag_values', ['tag_id'], False, False),
    'subimage_tag_values_seq': ('subimage_tag_values', ['sequence'], False, False),
    'tombstones_seq': ('tombstones', ['sequence'], False, False),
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
        pytest.skip('opti/01-sqlite-layout.md not found')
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
    # images.hash UNIQUE and instances.key UNIQUE are the two automatic indexes
    auto = conn.execute("SELECT tbl_name FROM sqlite_master WHERE type = 'index' "
                        "AND name LIKE 'sqlite_autoindex_%'").fetchall()
    assert sorted(t for (t,) in auto) == ['files', 'instances']


def test_autoincrement_tables(conn):
    sql = dict(conn.execute("SELECT name, sql FROM sqlite_master WHERE type = 'table'"))
    auto = {name for name, s in sql.items() if s and 'AUTOINCREMENT' in s}
    assert auto == {'files', 'file_paths', 'instances', 'subimages', 'file_sources', 'folders',
                    'property_groups', 'properties', 'tag_lists', 'tags', 'commits'}


def test_seed_rows(conn):
    # the set properties created with the file took sequence 1 (test_set_properties_*)
    assert conn.execute("SELECT id FROM sequence").fetchall() == [(1,)]
    assert conn.execute("SELECT horizon, pending FROM baseline").fetchall() == [(0, None)]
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
    for table in TABLES - {'commits', 'sequence', 'baseline', 'properties', 'tag_lists',
                           'entity_log'}:
        assert conn.execute(f"SELECT count(*) FROM {table}").fetchone() == (0,), table


def test_strict_refuses_wrong_types_and_any_keeps_them(conn):
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT INTO files (kind, hash, size, sequence) VALUES (1, x'01', 'big', 1)")
    for v in (12, 1.5, '12', 'text'):
        conn.execute("INSERT OR REPLACE INTO instance_values VALUES (1, 1, ?, 1)", (v,))
        assert conn.execute("SELECT value, typeof(value) FROM instance_values").fetchone() == \
            (v, {int: 'integer', float: 'real', str: 'text'}[type(v)])
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute("INSERT OR REPLACE INTO instance_values VALUES (1, 1, NULL, 1)")


def test_entity_log_and_tombstone_key_defaults(conn):
    conn.execute("INSERT INTO entity_log (table_id, k1, commit_id, op) VALUES (20, 5, 0, 1)")
    assert conn.execute("SELECT k2, k3, value, changes FROM entity_log WHERE k1 = 5").fetchone() == (0, 0, None, None)
    conn.execute("INSERT INTO tombstones (table_id, k1, sequence) VALUES (10, 5, 1)")
    assert conn.execute("SELECT k2, k3 FROM tombstones").fetchone() == (0, 0)


# Columns of a CHANGES table that are not logged: observed state (01 §3 notes), plus
# files.created_at, which the history table of §3 does not list either (open point, step 4).
NOT_LOGGED = {
    'file_paths': {'size', 'mtime', 'created_at', 'status'},
    'folders': {'status'},
    'tags': {'born'},
}


def test_table_ids_match_the_schema(conn):
    assert set(table_ids.TABLES) == {1, 2, 4, 5, 6, 7, 8, 10, 11, 12, 13, 14, 20, 21, 22, 23}
    assert not set(table_ids.TABLES) & table_ids.UNUSED_TABLE_IDS
    assert set(table_ids.TABLE_IDS) == TABLES - {
        'instance_files', 'commits', 'entity_log', 'sequence', 'baseline', 'tombstones', 'vacuumed_tags',
        'hidden_links'}
    for info in table_ids.TABLES.values():
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({info.table})")}
        assert set(info.keys) <= cols, info.table
        if info.log is table_ids.LogKind.CHANGES:
            assert not set(info.fields) & set(info.keys), info.table
            if info.id == table_ids.INSTANCES:   # `files` is the instance_files rows
                assert info.fields == ('key', 'files') and cols == {'id', 'key', 'sequence'}
                continue
            assert set(info.fields) | set(info.keys) | {'sequence'} | NOT_LOGGED.get(info.table, set()) \
                == cols, info.table
        elif info.log is table_ids.LogKind.PURGE:
            assert info.fields == ('kind', 'hash', 'size')
        else:
            assert info.fields == ()
    for owner, owned in table_ids.OWNS.items():
        for o in owned:
            cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table_ids.TABLES[o.table_id].table})")}
            assert o.column in cols, (owner, o)


def test_logged_fields_per_spec():
    t = table_ids.TABLES
    assert t[table_ids.INSTANCES].fields == ('key', 'files')
    # created_at is logged too: a deviation from 01, layout3_plan.md step 4
    assert t[table_ids.FILE_PATHS].fields == ('folder_id', 'file_id', 'name', 'created_at')
    assert t[table_ids.FOLDERS].fields == ('source_id', 'parent', 'name')
    assert t[table_ids.FILE_SOURCES].fields == ('dtype', 'name', 'root_url', 'excludes', 'metadata')
    assert t[table_ids.SUBIMAGES].fields == ('x0', 'y0', 'x1', 'y1')
    assert t[table_ids.SUBIMAGES].keys == ('file_id', 'id')
    assert t[table_ids.SUBIMAGES].key_parts({'file_id': 4, 'id': 9}) == (4, 9, 0)
    assert (table_ids.SUBIMAGE_VALUES, table_ids.SUBIMAGE_TAG_VALUES, table_ids.SUBIMAGES) == (6, 7, 8)
    assert t[6].table == 'subimage_values' and t[7].table == 'subimage_tag_values'
    assert t[7].keys == ('property_id', 'subimage_id', 'tag_id')
    assert {i for i, x in t.items() if x.log is table_ids.LogKind.VALUE} == {1, 2, 6}
    # tag rows carry an optional weight in entity_log.value (01 §3, history)
    assert {i for i, x in t.items() if x.log is table_ids.LogKind.TAG_ROW} == {4, 5, 7}
    assert {i for i, x in t.items() if x.weighted} == {4, 5, 7}
    assert table_ids.LogKind.PRESENCE is table_ids.LogKind.TAG_ROW   # old name kept as an alias
    # images are logged only when purged (step 9, D23)
    assert {i for i, x in t.items() if x.log is table_ids.LogKind.PURGE} == {14}
    assert table_ids.FILE_SOURCES not in table_ids.OWNS   # sources are deleted per row
    assert t[table_ids.INSTANCE_TAG_VALUES].key_parts(
        {'property_id': 3, 'instance_id': 9, 'tag_id': 4}) == (3, 9, 4)
    assert t[table_ids.PROPERTIES].key_parts({'id': 7}) == (7, 0, 0)


def test_ownership():
    owns = {o: {(x.table_id, x.column, x.only) for x in xs} for o, xs in table_ids.OWNS.items()}
    assert (table_ids.SUBIMAGES, 'file_id', None) in owns[table_ids.FILES]
    assert owns[table_ids.SUBIMAGES] == {(6, 'subimage_id', None), (7, 'subimage_id', None)}
    assert {t for t, _c, _o in owns[table_ids.PROPERTIES]} == {1, 2, 4, 5, 6, 7}
    assert table_ids.SUBIMAGES not in {t for xs in owns.values() for t, c, _o in xs if c == 'property_id'}
    assert {t for t, c, _o in owns[table_ids.TAGS]} == {1, 2, 4, 5, 6, 7}
    assert table_ids.ROW_OWNER_TABLE == {1: 10, 4: 10, 2: 14, 5: 14, 6: 8, 7: 8}
    assert table_ids.MODES == {'file', 'instance'}
    assert table_ids.MODE_LEVELS['file'] == ('file', 'subimage')
    assert not hasattr(table_ids, 'MODE_BOX')
    assert table_ids.DTYPE_WEIGHTED_MULTI_TAGS == 'weighted_multi_tags'
    assert table_ids.SET_SYSTEM_KEYS == {'instance_sets': ('instance', 'instance'),
                                         'file_sets': ('file', 'file'),
                                         'subimage_sets': ('file', 'subimage')}


def test_value_table_id():
    v = table_ids.value_table_id
    assert v('instance', 'text') == 1 and v('file', 'number') == 2
    assert v('file', 'date', 'subimage') == 6 and v('file', 'date', 'file') == 2
    assert v('instance', 'tag') == 1 and v('file', 'tag') == 2 and v('file', 'tag', 'subimage') == 6
    assert v('instance', 'multi_tags') == 4 and v('file', 'multi_tags') == 5
    assert v('file', 'multi_tags', 'subimage') == 7
    assert v('instance', 'weighted_multi_tags') == 4 and v('file', 'weighted_multi_tags') == 5
    assert v('file', 'weighted_multi_tags', 'subimage') == 7
    for mode, level in (('box', None), ('sha1', None), ('instance', 'subimage'), ('instance', 'file')):
        with pytest.raises(ValueError):
            v(mode, 'text', level)


# ---------------------------------------------------------------------------------------------
# set properties created with the file (01 §3 notes, sets)

SET_KEYS = {'instance_sets': 'instance', 'file_sets': 'file', 'subimage_sets': 'file'}


def test_set_properties_created_with_the_file(conn):
    props = conn.execute("SELECT id, dtype, mode, name, access, tag_list_id, system_key, "
                         "property_group_id, sequence FROM properties ORDER BY id").fetchall()
    sets = [p for p in props if p[6] in SET_KEYS]
    assert {p[6]: p[2] for p in sets} == SET_KEYS
    assert [p[0] for p in sets] == [1, 2, 3] and [p[5] for p in sets] == [1, 2, 3]
    assert all(p[1] == 'multi_tags' and p[7] is None and p[8] == 1 and p[3] for p in sets)
    assert [r[0] for r in conn.execute("SELECT id FROM tag_lists ORDER BY id")] == [1, 2, 3]
    assert conn.execute("SELECT count(*) FROM tag_lists WHERE sequence = 1").fetchone() == (3,)
    assert conn.execute("SELECT count(*) FROM tags").fetchone() == (0,)   # no set yet
    assert conn.execute("SELECT id FROM sequence").fetchone() == (1,)


def test_set_properties_logged_under_commit_0(conn):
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


def test_set_properties_resolve(conn):
    """Re-resolving every logged schema entity from entity_log gives back the stored rows."""
    from panoptic.core.databases.layout3.resolver import fold, from_stored
    for table_id in (table_ids.PROPERTIES, table_ids.TAG_LISTS):
        info = table_ids.TABLES[table_id]
        cols = ', '.join(info.fields)
        for (row_id, *stored) in conn.execute(f"SELECT id, {cols} FROM {info.table}").fetchall():
            log = conn.execute("SELECT op, value, changes FROM entity_log WHERE table_id = ? "
                               "AND k1 = ? ORDER BY commit_id", (table_id, row_id)).fetchall()
            assert fold(info, log) == from_stored(info, tuple(stored))


def test_set_properties_created_once_by_concurrent_creators_too(tmp_path):
    path = tmp_path / 'data.db'
    a, b = open_data_db(path), open_data_db(path)
    n_props, n_lists = len(table_ids.SYSTEM_PROPERTY_ROWS), len(table_ids.SYSTEM_TAG_LISTS)
    assert b.execute("SELECT count(*) FROM properties").fetchone() == (n_props,)
    assert b.execute("SELECT count(*) FROM entity_log").fetchone() == (n_props + n_lists,)
    a.close()
    b.close()


def test_ddl_statements_split():
    stmts = schema.ddl_statements()
    assert len(stmts) == 55  # 24 tables, 29 indexes, 2 seed inserts
    assert sum(s.lstrip("-").find("CREATE TABLE") >= 0 for s in stmts) == 24
    with pytest.raises(ValueError):
        schema.ddl_statements("CREATE TABLE x (a INTEGER")


# ---------------------------------------------------------------------------------------------
# settings and open

def test_file_and_connection_settings(conn, db_path):
    def pragma(c, name):
        return c.execute(f"PRAGMA {name}").fetchone()[0]

    assert pragma(conn, 'page_size') == 8192
    assert pragma(conn, 'journal_mode') == 'wal'
    assert pragma(conn, 'user_version') == 6
    assert pragma(conn, 'synchronous') == 1   # NORMAL
    assert pragma(conn, 'busy_timeout') == 5000
    assert pragma(conn, 'mmap_size') == 1073741824
    assert pragma(conn, 'temp_store') == 2    # MEMORY
    assert pragma(conn, 'foreign_keys') == 0
    assert conn.isolation_level is None
    assert not conn.in_transaction

    # a plain connection sees what is stored in the file, not the per-connection settings
    plain = sqlite3.connect(db_path)
    assert pragma(plain, 'page_size') == 8192
    assert pragma(plain, 'journal_mode') == 'wal'
    assert pragma(plain, 'user_version') == 6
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
    assert c.execute("PRAGMA busy_timeout").fetchone() == (5000,)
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
    assert c.execute("PRAGMA user_version").fetchone() == (6,)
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


@pytest.mark.parametrize('version, with_table', [(2, True), (3, True), (4, False), (3_000, True)])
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
    assert conn.execute("SELECT count(*) FROM tag_lists").fetchone() == (3,)   # the set lists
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
# reserved system ids (01 §3 notes; step 7)

def test_system_rows_at_their_fixed_ids(conn):
    rows = conn.execute("SELECT id, system_key, dtype, mode, name, access, tag_list_id, "
                        "property_group_id FROM properties ORDER BY id").fetchall()
    assert rows == [(p.id, p.system_key, p.dtype, p.mode, p.name, p.access, p.tag_list_id, None)
                    for p in table_ids.SYSTEM_PROPERTY_ROWS]
    assert all(p.id <= table_ids.RESERVED_MAX_ID for p in table_ids.SYSTEM_PROPERTY_ROWS)
    assert dict(conn.execute("SELECT name, seq FROM sqlite_sequence WHERE name IN "
                             "('properties', 'tag_lists')")) == {'properties': 1000, 'tag_lists': 1000}
    # the app's system property list and the fixed table agree
    from panoptic.core.databases.data.system_properties import SYSTEM_PROPERTIES
    assert {sp.key for sp in SYSTEM_PROPERTIES} <= set(table_ids.SYSTEM_PROPERTY_IDS)


def test_ensure_system_rows_adds_a_missing_row_under_commit_0(conn):
    # a file made by an older version that lacked one system row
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
    # a layout 5 file made before step 7: user rows on low ids, counters below 1000
    conn.execute("UPDATE properties SET system_key = 'mine' WHERE id = 12")
    conn.execute("UPDATE sqlite_sequence SET seq = 20 WHERE name = 'properties'")
    with pytest.raises(schema.LayoutError, match='migration to layout 5 not available yet'):
        schema.ensure_system_rows(conn)


# --- user_version 5 -> 6 (opti/sql-changes.md §6 step 1) ------------------------------------------

V5 = Path(__file__).resolve().parents[1] / 'data' / 'layout3' / 'v5' / 'data.db'


@pytest.fixture
def v5_path(tmp_path):
    path = tmp_path / 'data.db'
    shutil.copy(V5, path)
    return path


def test_a_layout_5_file_is_renamed_in_place_at_open(v5_path):
    from panoptic.core.databases.layout3.migrate_check import check_replay
    from panoptic.core.databases.layout3.upgrade import fresh_signature, schema_signature
    before = sqlite3.connect(v5_path)
    counts = {t: before.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
              for t in ('images', 'files', 'instance_images', 'image_values', 'image_tag_values',
                        'subimages', 'entity_log', 'tombstones')}
    seqs = dict(before.execute("SELECT name, seq FROM sqlite_sequence"))
    before.close()
    conn = open_data_db(v5_path)
    assert conn.execute("PRAGMA user_version").fetchone() == (6,)
    want, have = fresh_signature(), schema_signature(conn)
    assert sorted(k for k in want.keys() | have.keys() if want.get(k) != have.get(k)) == []
    after = {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
             for t in ('files', 'file_paths', 'instance_files', 'file_values', 'file_tag_values',
                       'subimages', 'entity_log', 'tombstones')}
    assert list(after.values()) == list(counts.values())
    new_seqs = dict(conn.execute("SELECT name, seq FROM sqlite_sequence"))
    assert new_seqs['files'] == seqs['images'] and new_seqs['file_paths'] == seqs['files']
    assert conn.execute("SELECT DISTINCT kind FROM files").fetchall() == [(1,)]
    # the scan bookkeeping moved to project.db: dropped after the rename
    assert not conn.execute("SELECT 1 FROM sqlite_master WHERE name IN ('scans', 'pending_changes')").fetchall()
    # stored names and log fields follow
    assert conn.execute("SELECT count(*) FROM properties WHERE mode = 'image' OR system_key = 'image_sets'"
                        ).fetchone() == (0,)
    assert conn.execute("SELECT mode FROM properties WHERE system_key = 'file_sets'").fetchone() == ('file',)
    logs = {(t, k1): json.loads(c) for t, k1, c in conn.execute(
        "SELECT table_id, k1, changes FROM entity_log WHERE changes IS NOT NULL")}
    assert logs[(table_ids.INSTANCES, 1)] == {'key': 'k1', 'files': [[1, 1], [2, None]]}
    assert logs[(table_ids.FILE_PATHS, 1)]['file_id'] == 1
    assert list(logs[(table_ids.FILES, 3)]) == ['kind', 'hash', 'size']
    assert check_replay(conn)['rows'] > 0
    # the file works: undo the purge (file 3 comes back with its kind), redo it
    from panoptic.core.databases.layout3.writer import Writer
    w = Writer(conn)
    w.undo('a')
    assert conn.execute("SELECT id, kind, size FROM files WHERE id = 3").fetchone() == (3, 1, 30)
    w.redo('a')
    assert conn.execute("SELECT count(*) FROM files WHERE id = 3").fetchone() == (0,)
    conn.close()
    open_data_db(v5_path).close()   # a second open finds layout 6


def test_a_layout_5_file_is_refused_read_only(v5_path):
    with pytest.raises(LayoutVersionError) as e:
        open_data_db(v5_path, readonly=True)
    assert e.value.found == 5


def test_a_layout_6_file_with_scan_tables_loses_them_at_open(db_path):
    """The scan bookkeeping moved to project.db: an older layout 6 file drops it at open."""
    open_data_db(db_path).close()
    old = sqlite3.connect(db_path)
    old.executescript("""
        ALTER TABLE file_paths ADD COLUMN status_scan_id INTEGER;
        ALTER TABLE file_paths ADD COLUMN added_scan_id INTEGER;
        ALTER TABLE folders ADD COLUMN status_scan_id INTEGER;
        CREATE INDEX file_paths_added ON file_paths(added_scan_id);
        CREATE TABLE scans (id INTEGER PRIMARY KEY AUTOINCREMENT, source_id INTEGER NOT NULL,
          folder_id INTEGER, mode INTEGER NOT NULL, started_at INTEGER NOT NULL, finished_at INTEGER,
          new_count INTEGER, missing_count INTEGER, changed_count INTEGER, back_count INTEGER,
          sequence INTEGER NOT NULL) STRICT;
        CREATE TABLE pending_changes (id INTEGER PRIMARY KEY, scan_id INTEGER NOT NULL,
          path_id INTEGER NOT NULL, old_file_id INTEGER NOT NULL, decision INTEGER,
          sequence INTEGER NOT NULL) STRICT;
        INSERT INTO scans (source_id, mode, started_at, sequence) VALUES (1, 0, 1, 1);
    """)
    old.close()
    ro = open_data_db(db_path, readonly=True)          # a read-only connection changes nothing
    assert ro.execute("SELECT count(*) FROM scans").fetchone() == (1,)
    ro.close()
    conn = open_data_db(db_path)
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    assert not names & {'scans', 'pending_changes', 'file_paths_added'}
    assert 'status_scan_id' not in {r[1] for r in conn.execute("PRAGMA table_info(folders)")}
    assert not {'status_scan_id', 'added_scan_id'} & {r[1] for r in conn.execute("PRAGMA table_info(file_paths)")}
    from panoptic.core.databases.layout3.upgrade import fresh_signature, schema_signature
    want, have = fresh_signature(), schema_signature(conn)
    assert sorted(k for k in want.keys() | have.keys() if want.get(k) != have.get(k)) == []
    conn.close()
