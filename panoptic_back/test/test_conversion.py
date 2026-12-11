"""Project check and conversion of an old data DB (layout3_plan.md step 7).

`data/old_layout_data_db.sql` is a dump of a DB produced by the pre-rewrite writer
(commit 0f293319^): per-entity `_log` tables, a deleted property (14), a deleted tag (103)
and an undone edit of instance 1 / property 10 ('undone', inactive commit).

The app opens data.db layout 3 only: an older file is listed as openable ("migrated when
opened") and `convert_project` runs the layout 3 migration (`layout3.migrate`).
"""
import sqlite3
from pathlib import Path

import pytest

from panoptic.core.databases.layout3.adapter import Adapter
from panoptic.core.databases.layout3.adapter_writes import ApiWriter
from panoptic.core.databases.layout3.schema import open_data_db
from panoptic.core.databases.data.models import DataCommit, InstanceValue
from panoptic.core.project.conversion import (
    MIGRATED_WHEN_OPENED, MIGRATION_DEFERRED, STATUS_INCOMPATIBLE, STATUS_MISSING, STATUS_OK, check_project,
    convert_project,
)

DUMP = Path(__file__).parent / 'data' / 'old_layout_data_db.sql'


@pytest.fixture
def old_project(tmp_path):
    conn = sqlite3.connect(tmp_path / 'data.db')
    conn.executescript(DUMP.read_text())
    conn.close()
    (tmp_path / 'project.db').touch()
    return tmp_path


def _adapter(folder):
    return Adapter(open_data_db(folder / 'data.db', create=False))


@pytest.mark.skip(reason='migration to layout 5 deferred (step 7)')
def test_old_layout_is_migrated_when_opened(old_project):
    status = check_project(old_project)
    assert status.status == STATUS_OK and status.reason == MIGRATED_WHEN_OPENED


def test_old_layout_is_refused_until_the_migration_is_redone(old_project):
    """Step 7: the migration would collide with the reserved ids, so it is refused."""
    from panoptic.core.databases.layout3.migrate import MigrationError
    from panoptic.core.project.project import Project
    before = (old_project / 'data.db').read_bytes()
    status = check_project(old_project)
    assert status.status == STATUS_INCOMPATIBLE and MIGRATION_DEFERRED in status.reason
    with pytest.raises(MigrationError, match=MIGRATION_DEFERRED):
        convert_project(old_project)
    project = Project(old_project)
    try:
        with pytest.raises(MigrationError, match=MIGRATION_DEFERRED):
            project._open_data_db()
    finally:
        project.close()
    assert (old_project / 'data.db').read_bytes() == before
    assert not list(old_project.glob('data.db.backup-*'))


def test_missing_project(tmp_path):
    assert check_project(tmp_path / 'nope').status == STATUS_MISSING


def test_new_project_is_ok(tmp_path):
    (tmp_path / 'project.db').touch()
    assert check_project(tmp_path) == check_project(tmp_path)   # no data.db: ok
    assert check_project(tmp_path).status == STATUS_OK
    open_data_db(tmp_path / 'data.db').close()
    status = check_project(tmp_path)
    assert status.status == STATUS_OK and status.reason is None


def test_unknown_layout_is_incompatible(tmp_path):
    (tmp_path / 'project.db').touch()
    conn = sqlite3.connect(tmp_path / 'data.db')
    conn.execute("PRAGMA user_version = 7")
    conn.execute("CREATE TABLE x (a)")
    conn.close()
    assert check_project(tmp_path).status == STATUS_INCOMPATIBLE


@pytest.mark.skip(reason='migration to layout 5 deferred (step 7)')
def test_conversion_keeps_current_state(old_project):
    backup = convert_project(old_project)
    assert backup.is_file()
    status = check_project(old_project)
    assert status.status == STATUS_OK and status.reason is None
    # the backup is a complete copy of the old DB
    assert check_project_backup(backup)

    a = _adapter(old_project)
    try:
        assert {10, 11, 12, 13} <= {p.id for p in a.get_properties()}
        assert 14 not in {p.id for p in a.get_properties()}
        assert [g.name for g in a.get_property_groups()] == ['grp']
        assert {t.id: t.parents for t in a.get_tags()} == {100: [], 101: [100], 102: []}
        values = {(v.property_id, v.instance_id): v.value for v in a.get_instance_values()}
        # the file value of property 15 became an instance value (D7: no file mode)
        assert values == {(10, 1): 'hello', (11, 1): 3.5, (11, 2): 7, (15, 1): 'fv'}
        # everything is baseline: nothing to undo
        assert a.get_undo_redo(all_authors=True) == ([], [])
    finally:
        a.conn.close()


@pytest.mark.skip(reason='migration to layout 5 deferred (step 7)')
def test_first_edit_after_conversion_keeps_rows(old_project):
    convert_project(old_project)
    conn = open_data_db(old_project / 'data.db', create=False)
    try:
        ApiWriter(conn).apply_commit('t', DataCommit(instance_values=[
            InstanceValue(property_id=11, instance_id=1, value=4.0)]))
        a = Adapter(conn)
        values = {(v.property_id, v.instance_id): v.value for v in a.get_instance_values()}
        assert values[(11, 1)] == 4.0 and values[(10, 1)] == 'hello'
    finally:
        conn.close()


def test_convert_refuses_current_layout(tmp_path):
    (tmp_path / 'project.db').touch()
    open_data_db(tmp_path / 'data.db').close()
    with pytest.raises(ValueError):
        convert_project(tmp_path)


def check_project_backup(backup: Path) -> bool:
    conn = sqlite3.connect(backup)
    try:
        return conn.execute(
            "SELECT count(*) FROM sqlite_master WHERE name = 'properties_log'").fetchone()[0] == 1
    finally:
        conn.close()
