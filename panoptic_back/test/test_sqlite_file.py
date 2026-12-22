"""The common open of the project's SQLite files (`sqlite_file.open_conn`)."""
import sqlite3

import pytest

from panoptic_datadb.schema import DATA_FILE, LayoutVersionError, open_data_db
from panoptic.core.databases.db_description import DbDescription
from panoptic.core.databases.media.create import datastore_desc
from panoptic.core.databases.panoptic.create import panoptic_db_desc
from panoptic.core.databases.project.create import project_db_desc
from panoptic_datadb.sqlite_file import (
    CREATE, FOREIGN, NO_UPGRADE, READ_ONLY, DamagedFileError, FileVersionError, open_conn,
)
from panoptic.core.databases.media.media_db import MediaDB
from panoptic.core.databases.sqlite_db import open_helper
from panoptic.core.databases.vectors.create import PAGE_SIZE, vectors_desc

FILES = {
    'data.db': DATA_FILE,
    'media.db': datastore_desc.file,
    'vectors.db': vectors_desc.file,
    'project.db': project_db_desc.file,
    'panoptic.db': panoptic_db_desc.file,
}

BASE = {'busy_timeout': 30000, 'synchronous': 1, 'temp_store': 2, 'checkpoint_fullfsync': 1,
        'journal_size_limit': 67108864}


def _pragmas(conn):
    return {name: conn.execute(f"PRAGMA {name}").fetchone()[0] for name in BASE}


@pytest.mark.parametrize('name', FILES)
def test_every_connection_gets_the_base_pragmas(tmp_path, name):
    path = tmp_path / name
    for mode in (CREATE, NO_UPGRADE, READ_ONLY):
        conn = open_conn(FILES[name], path, mode)
        assert _pragmas(conn) == BASE, mode
        assert conn.isolation_level is None
        assert conn.execute("PRAGMA journal_mode").fetchone()[0] == 'wal'
        conn.close()


def test_writer_and_data_db_connections_get_the_base_pragmas(tmp_path):
    with open_helper(MediaDB, datastore_desc, tmp_path / 'media.db') as db:
        assert _pragmas(db.conn) == BASE
    conn = open_data_db(tmp_path / 'data.db')
    assert _pragmas(conn) == BASE
    assert conn.execute("PRAGMA cache_size").fetchone()[0] == -65536
    conn.close()
    conn = open_conn(FOREIGN, tmp_path / 'data.db', READ_ONLY)
    assert _pragmas(conn) == BASE
    conn.close()


def test_vectors_page_size(tmp_path):
    conn = open_conn(vectors_desc.file, tmp_path / 'vectors.db', CREATE)
    assert conn.execute("PRAGMA page_size").fetchone()[0] == PAGE_SIZE
    conn.close()


@pytest.mark.parametrize('name', FILES)
def test_read_only_refuses_writes(tmp_path, name):
    open_conn(FILES[name], tmp_path / name, CREATE).close()
    conn = open_conn(FILES[name], tmp_path / name, READ_ONLY)
    with pytest.raises(sqlite3.OperationalError, match='readonly'):
        conn.execute("CREATE TABLE x (a)")
    conn.close()


def test_new_file_not_made_without_create(tmp_path):
    with pytest.raises(sqlite3.OperationalError):
        open_conn(datastore_desc.file, tmp_path / 'none.db', READ_ONLY)
    with pytest.raises(FileVersionError, match='empty'):
        open_conn(datastore_desc.file, tmp_path / 'none.db', NO_UPGRADE)
    assert not (tmp_path / 'none.db').exists()


@pytest.mark.parametrize('name', FILES)
def test_newer_version_refused(tmp_path, name):
    path = tmp_path / name
    conn = open_conn(FILES[name], path, CREATE)
    FILES[name].version.write(conn, FILES[name].version.current + 1)
    conn.close()
    for mode in (CREATE, NO_UPGRADE, READ_ONLY):
        with pytest.raises(FileVersionError):
            open_conn(FILES[name], path, mode).close()


def test_older_version_refused_without_upgrade(tmp_path):
    desc = _desc(2, migrations={1: lambda conn, owner: None})
    conn = open_conn(desc.file, tmp_path / 'x.db', CREATE)
    desc.file.version.write(conn, 1)
    conn.close()
    with pytest.raises(FileVersionError, match='without upgrade'):
        open_conn(desc.file, tmp_path / 'x.db', NO_UPGRADE)
    conn = open_conn(desc.file, tmp_path / 'x.db', CREATE)
    assert desc.file.version.read(conn)[0] == 2
    conn.close()


def _desc(version=1, added=(), migrations=None):
    return DbDescription(version=version, name='x.db', added_in_place=frozenset(added),
                         migrations=migrations or {},
                         tables={'a': "CREATE TABLE IF NOT EXISTS a (id INTEGER PRIMARY KEY)",
                                 'b': "CREATE TABLE IF NOT EXISTS b (id INTEGER PRIMARY KEY)"})


def _drop(desc, path, table):
    conn = open_conn(desc.file, path, CREATE)
    conn.execute(f"DROP TABLE {table}")
    conn.close()


def test_missing_table_is_damage(tmp_path):
    desc = _desc()
    _drop(desc, tmp_path / 'x.db', 'b')
    for mode in (CREATE, NO_UPGRADE, READ_ONLY):
        with pytest.raises(DamagedFileError, match='missing b'):
            open_conn(desc.file, tmp_path / 'x.db', mode)


def test_missing_addition_is_made(tmp_path):
    desc = _desc(added={'b'})
    _drop(desc, tmp_path / 'x.db', 'b')
    conn = open_conn(desc.file, tmp_path / 'x.db', READ_ONLY)   # tolerated, not made
    assert desc.file.missing(conn) == ['b']
    conn.close()
    conn = open_conn(desc.file, tmp_path / 'x.db', CREATE)
    assert desc.file.missing(conn) == []
    conn.close()


def test_upgraded_file_gets_its_missing_tables(tmp_path):
    old = _desc()
    _drop(old, tmp_path / 'x.db', 'b')
    new = _desc(2, migrations={1: lambda conn, owner: None})
    conn = open_conn(new.file, tmp_path / 'x.db', CREATE)
    assert new.file.missing(conn) == [] and new.file.version.read(conn)[0] == 2
    conn.close()


def test_data_db_missing_table_is_damage(tmp_path):
    path = tmp_path / 'data.db'
    open_data_db(path).close()
    conn = sqlite3.connect(path)
    conn.execute("DROP TABLE erasure")   # an addition: made again
    conn.close()
    conn = open_data_db(path)
    assert conn.execute("SELECT count(*) FROM erasure").fetchone()[0] == 1
    conn.execute("DROP TABLE content_values")
    conn.close()
    with pytest.raises(DamagedFileError, match='content_values'):
        open_data_db(path)


def test_data_db_refusal_is_a_file_version_error(tmp_path):
    path = tmp_path / 'data.db'
    open_data_db(path).close()
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA user_version = 99")
    conn.close()
    with pytest.raises(LayoutVersionError) as e:
        open_data_db(path)
    assert isinstance(e.value, FileVersionError)
