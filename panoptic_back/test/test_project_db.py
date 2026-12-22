from pathlib import Path

import sqlite3

import pytest

from panoptic.core.databases.media.create import datastore_desc
from panoptic.core.databases.media.media_db import MediaDB
from panoptic.core.databases.media.models import ImageType
from panoptic.core.databases.sqlite_db import SQLiteVersionError
from panoptic.core.databases.vectors.create import vectors_desc
from panoptic.core.databases.vectors.models import Map, VectorType
from panoptic.core.databases.vectors.vector_db import VectorDB
from panoptic.core.databases.project.models import TabData, UserDefaults
from panoptic.core.databases.project.create import project_db_desc
from panoptic.core.databases.project.project_db import ProjectDB, open_project_db, project_db
from panoptic.core.databases.sqlite_db import open_helper

project_db_path = Path("~/tmp/project.db").expanduser()


def _setup():
    db_path = project_db_path
    db_path.parent.mkdir(parents=True, exist_ok=True)

    if db_path.exists():
        db_path.unlink()

    return ProjectDB(open_project_db(db_path))


def test_cycle_tab_data_complex():
    """Verifies TabData can handle complex Any types in state/selection."""
    db = _setup()
    tab_id = "main_view"

    state_data = {
        "layers": ["base", "overlay"],
        "viewport": {"x": 100, "y": 200, "scale": 1.5}
    }
    selection_data = [101, 102, 105]

    tab = TabData(id=tab_id, user_id="user_1", state=state_data, selection=selection_data)
    db.set_tab_data(tab)

    retrieved = db.get_tab_data(tab_id)
    assert retrieved.state["viewport"]["scale"] == 1.5
    assert 105 in retrieved.selection


def test_new_db_has_uuid():
    """Verifies that a newly created ProjectDB has a non-empty UUID in its config."""
    db = _setup()

    assert db.config.id is not None
    assert len(db.config.id) > 0

def test_uuid_persists_across_restart():
    """Verifies that reopening an existing DB yields the same UUID."""
    db = _setup()
    original_id = db.config.id
    db.conn.close()

    db2 = ProjectDB(open_project_db(project_db_path))

    assert db2.config.id == original_id


def test_user_defaults_and_plugin_data_isolation():
    """Checks compound primary key logic for UserDefaults."""
    db = _setup()
    uid = "user_1"

    # Two different keys for the same user
    db.set_user_defaults(UserDefaults(user_id=uid, key="theme", data="dark"))
    db.set_user_defaults(UserDefaults(user_id=uid, key="font", data="inter"))

    assert db.get_user_defaults(uid, "theme").data == "dark"

    # Update one key
    db.set_user_defaults(UserDefaults(user_id=uid, key="theme", data="light"))
    assert db.get_user_defaults(uid, "theme").data == "light"

def test_v2_file_migrates_to_v3(tmp_path):
    """v3 drops plugin_data; the id registry stays until the project drops it (data.db current)."""
    path = tmp_path / 'project.db'
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE _version (key TEXT PRIMARY KEY NOT NULL, value INTEGER NOT NULL);
        INSERT INTO _version VALUES ('db_version', 2);
        CREATE TABLE id_registry (key TEXT PRIMARY KEY, value JSON);
        INSERT INTO id_registry VALUES ('properties', 7);
        CREATE TABLE plugin_data (plugin_id INTEGER NOT NULL, key TEXT NOT NULL, data JSON NOT NULL,
                                  PRIMARY KEY (plugin_id, key));
    """)
    conn.close()
    with project_db(path) as db:
        names = {r[0] for r in db.conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        assert 'plugin_data' not in names and 'id_registry' in names
        assert project_db_desc.file.version.read(db.conn)[0] == 3
        db.drop_id_registry()
        assert not db._table_exists('id_registry')
        db.drop_id_registry()   # nothing left: no error


def test_new_file_has_no_registry(tmp_path):
    with project_db(tmp_path / 'project.db') as db:
        assert not db._table_exists('id_registry') and not db._table_exists('plugin_data')


def test_newer_file_is_refused(tmp_path):
    path = tmp_path / 'project.db'
    with project_db(path) as db:
        db.conn.execute("UPDATE _version SET value = 99")
    with pytest.raises(SQLiteVersionError, match='newer than this code'):
        open_project_db(path)


def test_ids_come_from_the_file_that_holds_the_rows(tmp_path):
    """image types, vector types and maps: one past the highest id held in their own file."""
    with open_helper(MediaDB, datastore_desc, tmp_path / 'media.db') as media:
        a = media.add_image_type(ImageType(id=-1, name='a', format='jpeg', width=1, height=1))
        media.upsert_image_type(ImageType(id=9, name='b', format='jpeg', width=1, height=1))
        c = media.add_image_type(ImageType(id=-1, name='c', format='jpeg', width=1, height=1))
        assert (a.id, c.id) == (1, 10)
        assert {t.id for t in media.get_image_types()} == {1, 9, 10}
    with open_helper(VectorDB, vectors_desc, tmp_path / 'vectors.db') as vectors:
        vectors.upsert_vector_type(VectorType(id=5, source='p', params={}))
        assert vectors.add_vector_type(VectorType(id=-1, source='p', params={})).id == 6
        m1 = vectors.add_map(Map(id=-1, source='p', name='m', key='k', count=0, data={}))
        m2 = vectors.add_map(Map(id=-1, source='p', name='n', key='k', count=0, data={}))
        assert (m1.id, m2.id) == (1, 2) and len(vectors.get_maps()) == 2
