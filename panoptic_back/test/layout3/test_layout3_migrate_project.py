"""`migrate_project` / `needs_migration` and the other sources of the migration: the in-place
swap and its backup, crash safety, a WAL left next to the file, v1 files, old per-entity-log
files, the legacy chain (vendored migrator → v2 → current layout), and the value conversions and
timestamps.
"""
import json
import os
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

import pytest

from panoptic.core.databases.layout3 import migrate as migrate_mod
from panoptic.core.databases.layout3.migrate import (
    MigrationError, migrate_file, migrate_project, needs_migration,
)
from panoptic.core.databases.layout3.migrate_build import _REFUSED, convert, text_form, valid_sha1
from panoptic.core.databases.layout3.migrate_source import (
    KIND_EMPTY, KIND_LAYOUT3, KIND_OLD, KIND_V1, KIND_V2, detect, timestamp_ms,
)
from panoptic.core.databases.layout3.replay import result_rows
from panoptic.core.databases.layout3.schema import open_data_db


TEST_DATA = Path(__file__).resolve().parents[1] / 'data'
FIXTURES = TEST_DATA / 'layout3' / 'v2'
LEGACY = Path(__file__).resolve().parents[2] / 'panoptic' / 'migration' / 'tests' / 'fixtures'
LEGACY_SHAPES = ('P0', 'P1', 'v1', 'v2', 'v3', 'v4', 'v5', 'v6', 'v7a', 'v7b', 'v7c')


def copy_fixture(name, folder: Path) -> Path:
    shutil.copytree(FIXTURES / name, folder, ignore=shutil.ignore_patterns('*.json'))
    return folder


def table_dump(path) -> list:
    """Every row of every table, to compare two files' content."""
    conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        out = []
        for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name"):
            out.append((t, sorted(map(repr, conn.execute(f'SELECT * FROM "{t}"')))))
        return out
    finally:
        conn.close()


def leftovers(folder: Path) -> list:
    # the empty lock file stays on purpose (migrate.LOCK)
    return sorted(p.name for p in folder.iterdir() if p.name != 'data.db.migration.lock'
                  and (p.name.startswith('data.db.') or p.name.endswith(('-wal', '-shm'))))


def make_old_layout(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(folder / 'data.db')
    conn.executescript((TEST_DATA / 'old_layout_data_db.sql').read_text())
    conn.close()
    (folder / 'project.db').touch()
    return folder


def make_v1(folder: Path) -> Path:
    """A v1 file: the `full` fixture without `commits.redoable`, `_version` 1."""
    copy_fixture('full', folder)
    conn = sqlite3.connect(folder / 'data.db')
    conn.execute("ALTER TABLE commits DROP COLUMN redoable")
    conn.execute("UPDATE _version SET value = 1 WHERE key = 'db_version'")
    conn.commit()
    conn.close()
    return folder


# --- migrate_project -------------------------------------------------------------------------

def test_migrate_project_swaps_and_keeps_a_backup(tmp_path):
    folder = copy_fixture('full', tmp_path / 'p')
    before = table_dump(folder / 'data.db')
    project_db = (folder / 'project.db').read_bytes()
    assert needs_migration(folder)

    report = migrate_project(folder, stat_files=False)
    files = leftovers(folder)

    assert detect(folder / 'data.db') == (KIND_LAYOUT3, None)
    assert not needs_migration(folder)
    backup = folder / report.backup
    assert backup.name.startswith('data.db.backup-')
    assert table_dump(backup) == before                      # the original, whole
    assert detect(backup)[0] == KIND_V2
    report_file = folder / backup.name.replace('.backup-', '.migration-')
    report_file = report_file.with_name(report_file.name + '.json')
    saved = json.loads(report_file.read_text())
    assert saved['verification']['state']['differences'] == 0
    assert saved['source_kind'] == 'v2' and saved['changes'] == json.loads(json.dumps(report.changes))
    assert files == sorted([backup.name, report_file.name])
    assert (folder / 'project.db').read_bytes() == project_db
    with pytest.raises(MigrationError):
        migrate_project(folder)                              # already layout 3


@pytest.mark.parametrize('where', ['check_state', 'replace'])
def test_a_failed_migration_leaves_the_old_file(tmp_path, monkeypatch, where):
    folder = copy_fixture('full', tmp_path / 'p')
    data = (folder / 'data.db').read_bytes()

    def boom(*_a, **_k):
        raise MigrationError('injected')

    if where == 'replace':
        monkeypatch.setattr(migrate_mod.os, 'replace', boom)
    else:
        monkeypatch.setattr(migrate_mod, 'check_state', boom)
    with pytest.raises(MigrationError, match='injected'):
        migrate_project(folder, stat_files=False)
    assert (folder / 'data.db').read_bytes() == data
    assert leftovers(folder) == []                            # no tmp, backup or report left
    monkeypatch.undo()
    migrate_project(folder, stat_files=False)                 # and it can be done again
    assert detect(folder / 'data.db')[0] == KIND_LAYOUT3


def test_a_killed_attempt_is_cleaned_up_by_the_next(tmp_path):
    """A process killed while building leaves `data.db.migrating` (and the backup): the old
    data.db is intact and the next attempt starts over."""
    folder = copy_fixture('full', tmp_path / 'p')
    (folder / 'data.db.migrating').write_bytes(b'half written')
    report = migrate_project(folder, stat_files=False)
    assert detect(folder / 'data.db')[0] == KIND_LAYOUT3
    assert not (folder / 'data.db.migrating').exists()
    assert report.verification['replay']['rows'] > 0


def test_a_wal_left_next_to_the_file_is_migrated(tmp_path):
    """A v2 file with a non-empty WAL (a crash of the old app): the WAL content is migrated and
    no stale `-wal` stays next to the new file."""
    work = copy_fixture('full', tmp_path / 'work')
    conn = sqlite3.connect(work / 'data.db')
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA wal_autocheckpoint = 0")
    gid = conn.execute("SELECT id FROM property_groups ORDER BY id LIMIT 1").fetchone()[0]
    conn.execute("UPDATE property_groups SET name = 'from the wal' WHERE id = ?", (gid,))
    conn.execute("UPDATE entity_log SET changes = json_set(changes, '$.name', 'from the wal') "
                 "WHERE entity_type = 'group' AND entity_key = ? "
                 "AND json_extract(changes, '$.name') IS NOT NULL", (json.dumps([gid]),))
    conn.commit()
    folder = tmp_path / 'p'
    folder.mkdir()
    for name in ('data.db', 'data.db-wal', 'project.db'):     # copied while the WAL is full
        shutil.copy(work / name, folder / name)
    conn.close()
    assert (folder / 'data.db-wal').stat().st_size > 0

    migrate_project(folder, stat_files=False)
    assert not (folder / 'data.db-wal').exists() or (folder / 'data.db-wal').stat().st_size == 0
    new = open_data_db(folder / 'data.db')
    try:
        assert new.execute("SELECT name FROM property_groups WHERE id = ?", (gid,)).fetchone() == \
            ('from the wal',)
    finally:
        new.close()


def test_a_file_in_use_is_refused(tmp_path):
    folder = copy_fixture('full', tmp_path / 'p')
    conn = sqlite3.connect(folder / 'data.db', isolation_level=None)
    conn.execute("PRAGMA journal_mode = WAL")
    conn.execute("PRAGMA wal_autocheckpoint = 0")
    conn.execute("UPDATE commits SET author = author")       # something in the WAL
    conn.execute("BEGIN")
    conn.execute("SELECT COUNT(*) FROM commits").fetchone()  # a reader holds its snapshot
    try:
        with pytest.raises(MigrationError, match='in use'):
            migrate_project(folder, stat_files=False)
        assert detect(folder / 'data.db')[0] == KIND_V2
        assert not [n for n in leftovers(folder) if n.startswith('data.db.')]
    finally:
        conn.execute("COMMIT")
        conn.close()


def test_needs_migration(tmp_path):
    assert not needs_migration(tmp_path / 'nothing')
    (tmp_path / 'new').mkdir()
    assert not needs_migration(tmp_path / 'new')              # no data.db: a new project
    sqlite3.connect(tmp_path / 'new' / 'data.db').close()
    assert detect(tmp_path / 'new' / 'data.db')[0] == KIND_EMPTY
    assert not needs_migration(tmp_path / 'new')
    for name in ('full', 'empty', 'converted'):
        assert needs_migration(copy_fixture(name, tmp_path / name))
    assert needs_migration(make_v1(tmp_path / 'v1'))
    assert needs_migration(make_old_layout(tmp_path / 'old'))


# --- other sources ---------------------------------------------------------------------------

def test_v1_file(tmp_path):
    folder = make_v1(tmp_path / 'v1')
    assert detect(folder / 'data.db') == (KIND_V1, 1)
    report = migrate_project(folder, stat_files=False)
    assert (report.source_kind, report.source_version) == ('v1', 1)
    assert report.verification['state']['differences'] == 0
    # same result as the v2 file it came from (v1 only lacks `redoable`, taken as 1)
    ref = migrate_file(FIXTURES / 'full' / 'data.db', tmp_path / 'ref.db',
                       project_db=FIXTURES / 'full' / 'project.db', stat_files=False)
    assert ref.counts_after == report.counts_after
    a, b = open_data_db(folder / 'data.db'), open_data_db(tmp_path / 'ref.db')
    try:
        assert result_rows(a) == result_rows(b)
    finally:
        a.close()
        b.close()


def test_old_layout_file(tmp_path):
    """The per-entity-log file is read directly: the same state as when `conversion.py` first
    made it a v2 file (the `converted` fixture) and that file is migrated."""
    folder = make_old_layout(tmp_path / 'old')
    assert detect(folder / 'data.db')[0] == KIND_OLD
    report = migrate_project(folder, stat_files=False)
    assert report.source_kind == 'old'
    assert report.verification['state']['differences'] == 0
    migrate_file(FIXTURES / 'converted' / 'data.db', tmp_path / 'ref.db', stat_files=False)
    a, b = open_data_db(folder / 'data.db'), open_data_db(tmp_path / 'ref.db')
    try:
        assert result_rows(a) == result_rows(b)
        assert a.execute("SELECT COUNT(*) FROM commits").fetchone()[0] == 1   # the baseline only
    finally:
        a.close()
        b.close()


@pytest.mark.parametrize('shape', LEGACY_SHAPES)
def test_legacy_chain(tmp_path, shape):
    """0.x project → vendored migrator (v2 data.db) → layout 3."""
    from panoptic.migration.detect import detect_db
    from panoptic.migration.pipeline import run_pipeline
    from panoptic.migration.report import Report

    db = str(LEGACY / shape / 'panoptic.db')
    target = tmp_path / 'project'
    detection = detect_db(db)
    report = Report(os.path.dirname(db), db, str(target), dry_run=False)
    report.set_detection(detection)
    run_pipeline(detection, db, str(target), report)

    assert needs_migration(target)
    result = migrate_project(target, stat_files=False)
    assert result.verification['state']['differences'] == 0
    assert result.counts_after['instances'] == 12
    assert not needs_migration(target)


# --- conversions -----------------------------------------------------------------------------

@pytest.mark.parametrize('dtype, value, native', [
    ('number', 3, 3), ('number', 2.5, 2.5), ('number', 2549.0, 2549), ('text', 2.0, '2'), ('number', '42', 42), ('number', '-1.5', -1.5),
    ('number', 2 ** 63, _REFUSED), ('number', 'abc', _REFUSED), ('number', True, _REFUSED),
    ('checkbox', True, 1), ('checkbox', False, 0), ('checkbox', 1, 1), ('checkbox', 'true', 1),
    ('checkbox', 'yes', _REFUSED), ('checkbox', 2, _REFUSED),
    ('date', '2024-01-02T03:04:05.678Z', 1704164645678),
    ('date', '2024-01-02T03:04:05.678000+00:00', 1704164645678),   # lossless: read back as …678Z
    ('date', '2024-01-02T03:04:05.678123Z', _REFUSED),             # µs would be lost
    ('date', 'tomorrow', _REFUSED),
    ('color', 5, 5), ('color', 5.0, 5), ('color', '7', 7), ('color', '#fff', _REFUSED),
    ('text', 'a', 'a'), ('text', 12, '12'), ('text', True, 'true'), ('url', [1], '[1]'),
    ('tag', [3, 7], 7), ('tag', 4, 4), ('tag', [], None), ('tag', ['x'], _REFUSED),
    ('number', None, None),
])
def test_convert(dtype, value, native):
    assert convert(dtype, value) == native if native is not _REFUSED else convert(dtype, value) is _REFUSED


def test_text_form_and_sha1():
    assert [text_form(v) for v in ('x', 1, 1.5, False, {'a': 'é'})] == \
        ['x', '1', '1.5', 'false', '{"a": "é"}']
    assert valid_sha1('AB' * 20) == 'ab' * 20
    assert valid_sha1('A') is None and valid_sha1('zz' * 20) is None and valid_sha1(None) is None


def test_timestamp_ms():
    naive = '2024-03-04 05:06:07.891234'
    assert timestamp_ms(naive) == round(datetime.fromisoformat(naive).timestamp() * 1000)   # local
    assert timestamp_ms('2024-01-01T00:00:00+00:00') == 1704067200000
    assert timestamp_ms(None) is None and timestamp_ms('not a date') is None


def test_project_files_follow_the_moved_property_ids(tmp_path):
    """Step 7: project.db (tab states, user defaults) and a plugin's properties.json get the
    migrated property ids; each changed file keeps a backup."""
    import sqlite3
    from panoptic.core.databases.layout3.migrate import move_project_ids
    db = sqlite3.connect(tmp_path / 'project.db')
    db.execute("CREATE TABLE tab_data (id TEXT PRIMARY KEY, user_id TEXT, state JSON, selection JSON)")
    db.execute("CREATE TABLE user_defaults (user_id TEXT, key TEXT, data JSON, PRIMARY KEY (user_id, key))")
    state = {'collections': [{'filterState': {'filter': {'filters': [{'propertyId': 11, 'value': [2]}]}},
                              'sortState': {'sortBy': [12], 'options': {'12': {'direction': 1}}},
                              'groupState': {'groupBy': [11], 'options': {'11': {'type': 1}}}}],
             'visibleProperties': {'1': True, '11': True}, 'propertyOptions': {'12': {'size': 200}},
             'timePropertyId': 12, 'id': 7}
    db.execute("INSERT INTO tab_data VALUES ('t', 'u', ?, NULL)", (json.dumps(state),))
    db.execute("INSERT INTO user_defaults VALUES ('u', 'propertyOrder', ?)",
               (json.dumps({'groups': {'1': 0}, 'properties': {'1': 3, '11': 4}}),))
    db.commit()
    db.close()
    (tmp_path / 'plugin_data' / 'faces').mkdir(parents=True)
    (tmp_path / 'plugin_data' / 'faces' / 'properties.json').write_text(
        json.dumps({'group_id': 1, 'properties': {'persons': 11}}))

    moved = move_project_ids(tmp_path, {1: 10, 11: 1011, 12: 1012}, 'x')

    assert moved == ['project.db', 'plugin_data/faces/properties.json']
    db = sqlite3.connect(tmp_path / 'project.db')
    got = json.loads(db.execute("SELECT state FROM tab_data").fetchone()[0])
    order = json.loads(db.execute("SELECT data FROM user_defaults").fetchone()[0])
    db.close()
    c = got['collections'][0]
    assert c['filterState']['filter']['filters'][0] == {'propertyId': 1011, 'value': [2]}   # tag ids kept
    assert c['sortState'] == {'sortBy': [1012], 'options': {'1012': {'direction': 1}}}
    assert c['groupState'] == {'groupBy': [1011], 'options': {'1011': {'type': 1}}}
    assert got['visibleProperties'] == {'10': True, '1011': True}
    assert got['propertyOptions'] == {'1012': {'size': 200}}
    assert got['timePropertyId'] == 1012 and got['id'] == 7
    assert order == {'groups': {'1': 0}, 'properties': {'10': 3, '1011': 4}}   # group ids kept
    assert json.loads((tmp_path / 'plugin_data' / 'faces' / 'properties.json').read_text()) == \
        {'group_id': 1, 'properties': {'persons': 1011}}
    assert (tmp_path / 'project.db.backup-x').is_file()
    assert (tmp_path / 'plugin_data' / 'faces' / 'properties.json.backup-x').is_file()


def test_a_second_migration_of_the_same_folder_is_refused(tmp_path):
    """Two openers at once must not both migrate: the second is refused, the file untouched."""
    from panoptic.core.databases.layout3.migrate import LOCK, MigrationError, _try_lock, migrate_project
    (tmp_path / 'data.db').write_bytes(b'')
    with open(tmp_path / LOCK, 'a+b') as held:
        assert _try_lock(held)
        with pytest.raises(MigrationError, match='already running'):
            migrate_project(tmp_path)
