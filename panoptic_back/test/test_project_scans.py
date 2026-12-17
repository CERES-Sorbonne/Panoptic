"""Scan bookkeeping in project.db (opti/02-storage.md §3, note 04)."""
import sqlite3

import pytest

from panoptic.core.databases.project.project_db import ProjectDB


@pytest.fixture
def db(tmp_path):
    with ProjectDB(tmp_path / 'project.db') as d:
        yield d


def test_scans_and_pending_changes(db):
    scan = db.start_scan(source_id=1, mode=1, folder_id=4, started_at=100)
    db.replace_pending_changes(scan, [10, 11], [(10, 7), (11, 8)])
    db.finish_scan(scan, finished_at=200, new_count=0, missing_count=1)
    assert db.get_scans() == [{'id': scan, 'source_id': 1, 'folder_id': 4, 'mode': 1,
                               'started_at': 100, 'finished_at': 200, 'new_count': 0,
                               'missing_count': 1, 'changed_count': None, 'back_count': None}]
    changes = db.get_pending_changes()
    assert [(c['path_id'], c['old_file_id'], c['decision']) for c in changes] == [(10, 7, None), (11, 8, None)]
    db.decide_pending_change(changes[0]['id'], 0)
    assert [c['path_id'] for c in db.get_pending_changes(open_only=True)] == [11]
    assert db.get_pending_old_file_ids() == {7, 8}   # decided or not
    # a rescan rebuilds its scope only
    again = db.start_scan(1, 1)
    db.replace_pending_changes(again, [10], [])
    assert [(c['scan_id'], c['path_id']) for c in db.get_pending_changes()] == [(scan, 11)]


def test_path_and_folder_scans(db):
    scan = db.start_scan(1, 0)
    db.set_path_scans({5: {'added_scan_id': scan}, 6: {'status_scan_id': scan}})
    db.set_path_scans({5: {'status_scan_id': scan}})          # a field left out keeps its value
    assert db.get_path_scans() == {5: {'added_scan_id': scan, 'status_scan_id': scan},
                                   6: {'added_scan_id': None, 'status_scan_id': scan}}
    assert db.get_paths_added_by(scan) == [5]
    db.set_folder_scans({3: scan})
    db.set_folder_scans({3: None})
    assert db.get_folder_scans() == {3: None}
    with pytest.raises(ValueError):
        db.set_path_scans({5: {'size': 1}})


def test_a_version_1_project_db_gets_the_scan_tables(tmp_path):
    path = tmp_path / 'project.db'
    with ProjectDB(path) as d:
        for table in ('scans', 'pending_changes', 'path_scans', 'folder_scans'):
            d.conn.execute(f"DROP TABLE {table}")
        d.conn.execute("UPDATE _version SET value = 1")
    with ProjectDB(path) as d:
        assert d.conn.execute("SELECT value FROM _version").fetchone() == (2,)
        assert d.start_scan(1, 0) == 1
    conn = sqlite3.connect(path)
    names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
    conn.close()
    assert {'scans', 'pending_changes', 'path_scans', 'folder_scans', 'path_scans_added'} <= names
