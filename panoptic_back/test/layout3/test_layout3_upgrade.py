"""Upgrade of a layout 3 data.db to layout 5 in place (`layout3/upgrade.py`, sql-changes.md step 4).

Layout 3 files are made here by `downgrade`: a layout 5 file written through the writer, turned
back into the layout 3 form (instances with `image_id` / `file_id`, the instance log in that
form, box tables, no weight column, no subimage tables, no set properties). The upgrade must
give back the same log and result tables, plus the set properties, with a new file's schema.
"""
import hashlib
import json
import sqlite3

import pytest

from layout3_harness import Db
from test_layout3_structure import import_tree
from panoptic.core.databases.layout3.migrate import MigrationError, migrate_project, needs_migration
from panoptic.core.databases.layout3.migrate_source import KIND_LAYOUT3, KIND_LAYOUT3_V3, detect
from panoptic.core.databases.layout3.replay import replay, result_rows
from panoptic.core.databases.layout3.schema import open_data_db
from panoptic.core.databases.layout3.table_ids import (
    INSTANCES, PROPERTIES, SET_SYSTEM_KEYS, TAG_LISTS,
)
from panoptic.core.databases.layout3.upgrade import (
    fresh_signature, schema_signature, upgrade_file, upgrade_project,
)
from panoptic.core.databases.layout3.writer import Create, Update, Value, Writer

pytestmark = pytest.mark.skip(reason='migration to layout 5 deferred (step 7)')

# layout 3's own DDL for what layout 5 changed (from a real layout 3 file)
V3_INSTANCES = """CREATE TABLE instances (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  key TEXT NOT NULL UNIQUE,
  image_id INTEGER,
  file_id  INTEGER,
  sequence INTEGER NOT NULL
) STRICT"""
V3_DDL = [
    "CREATE INDEX instances_image ON instances(image_id)",
    "CREATE INDEX instances_file  ON instances(file_id)",
    "CREATE INDEX instances_seq   ON instances(sequence)",
    """CREATE TABLE boxes (
  id INTEGER PRIMARY KEY AUTOINCREMENT, property_id INTEGER NOT NULL, image_id INTEGER NOT NULL,
  x0 INTEGER NOT NULL, y0 INTEGER NOT NULL, x1 INTEGER NOT NULL, y1 INTEGER NOT NULL,
  region BLOB NOT NULL, label TEXT, confidence REAL, color INTEGER, sequence INTEGER NOT NULL
) STRICT""",
    "CREATE INDEX boxes_property ON boxes(property_id, image_id)",
    "CREATE INDEX boxes_image    ON boxes(image_id)",
    "CREATE INDEX boxes_region   ON boxes(region)",
    "CREATE INDEX boxes_seq      ON boxes(sequence)",
    """CREATE TABLE box_values (
  property_id INTEGER NOT NULL, box_id INTEGER NOT NULL, value ANY NOT NULL,
  sequence INTEGER NOT NULL, PRIMARY KEY (property_id, box_id)
) STRICT, WITHOUT ROWID""",
    "CREATE INDEX box_values_seq ON box_values(sequence)",
    """CREATE TABLE box_tag_values (
  property_id INTEGER NOT NULL, box_id INTEGER NOT NULL, tag_id INTEGER NOT NULL,
  sequence INTEGER NOT NULL, PRIMARY KEY (property_id, box_id, tag_id)
) STRICT, WITHOUT ROWID""",
    "CREATE INDEX box_tag_values_tag ON box_tag_values(tag_id)",
    "CREATE INDEX box_tag_values_seq ON box_tag_values(sequence)",
]


def downgrade(conn) -> None:
    """Turn a layout 5 file with no subimage and no weight into the layout 3 form."""
    conn.execute("BEGIN IMMEDIATE")
    sets = conn.execute("SELECT id, tag_list_id FROM properties WHERE system_key IN (?, ?, ?)",
                        tuple(SET_SYSTEM_KEYS)).fetchall()
    for pid, lid in sets:
        conn.execute("DELETE FROM properties WHERE id = ?", (pid,))
        conn.execute("DELETE FROM tag_lists WHERE id = ?", (lid,))
        conn.execute("DELETE FROM entity_log WHERE (table_id = ? AND k1 = ?) OR (table_id = ? AND k1 = ?)",
                     (PROPERTIES, pid, TAG_LISTS, lid))
    for table in ('subimages', 'subimage_values', 'subimage_tag_values'):
        conn.execute(f"DROP TABLE {table}")
    for iid, cid, text in conn.execute("SELECT k1, commit_id, changes FROM entity_log "
                                       "WHERE table_id = ? AND changes IS NOT NULL", (INSTANCES,)).fetchall():
        ch = json.loads(text)
        if 'images' not in ch:
            continue
        images = ch.pop('images')
        assert len(images) <= 1, "layout 3 has one image per instance"
        ch['image_id'], ch['file_id'] = images[0] if images else (None, None)
        conn.execute("UPDATE entity_log SET changes = ? WHERE table_id = ? AND k1 = ? AND commit_id = ?",
                     (json.dumps(ch, separators=(',', ':')), INSTANCES, iid, cid))
    seq = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'instances'").fetchone()
    conn.execute("DROP INDEX instances_seq")
    conn.execute("ALTER TABLE instances RENAME TO instances_l5")
    conn.execute(V3_INSTANCES)
    conn.execute("INSERT INTO instances (id, key, image_id, file_id, sequence) "
                 "SELECT i.id, i.key, ii.image_id, ii.file_id, i.sequence FROM instances_l5 i "
                 "LEFT JOIN instance_images ii ON ii.instance_id = i.id AND ii.position = 0")
    conn.execute("DROP TABLE instances_l5")
    conn.execute("DROP TABLE instance_images")
    if seq:
        conn.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = 'instances'", seq)
    for table in ('image_tag_values', 'instance_tag_values'):
        conn.execute(f"ALTER TABLE {table} DROP COLUMN weight")
    for statement in V3_DDL:
        conn.execute(statement)
    conn.execute("PRAGMA user_version = 3")
    conn.execute("COMMIT")


def snapshot(conn):
    """The log (changes parsed) and the result tables, set properties and their lists left out."""
    sets = conn.execute("SELECT id, tag_list_id FROM properties WHERE system_key IN (?, ?, ?)",
                        tuple(SET_SYSTEM_KEYS)).fetchall()
    skip = {(PROPERTIES, p) for p, _ in sets} | {(TAG_LISTS, lst) for _, lst in sets}
    log = sorted((t, k1, k2, k3, c, op, v, json.loads(ch) if ch else None)
                 for t, k1, k2, k3, c, op, v, ch in conn.execute("SELECT * FROM entity_log")
                 if (t, k1) not in skip)
    tables = result_rows(conn)
    for name in ('properties', 'tag_lists'):
        ids = {k for t, k in skip if (t == PROPERTIES) == (name == 'properties')}
        tables = {**tables, name: {r for r in tables[name] if r[0] not in ids}} if name in tables else tables
    return log, tables


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def history(tmp_path):
    """A layout 3 data.db with history: instances with and without file hints, hint changes
    (one undone), values, tags, a deleted property. Returns (path, snapshot before, info)."""
    db = Db(tmp_path / 'data.db')
    _c, ids = import_tree(db)
    iid, img = ids['instances'][0], ids['images'][0]
    hint_off = db.commit(Update(INSTANCES, iid, {'images': [[img, None]]}))
    db.set_num(5)
    db.set_tags([db.A1, db.A2])
    undone = db.commit(Update(INSTANCES, ids['instances'][1], {'images': [[ids['images'][1], None]]}))
    db.undo()
    db.commit(Update(INSTANCES, ids['instances'][2], {'key': 'renamed'}))
    gone = db.commit(Create(PROPERTIES, -1, {'dtype': 'text', 'mode': 'instance', 'name': 'gone'}))
    gone_id = gone.new_ids[(PROPERTIES, -1)]
    db.commit(Value(gone_id, 1, 'x'))
    db.delete(PROPERTIES, gone_id)
    db.check()
    before = snapshot(db.conn)
    downgrade(db.conn)
    # layout 3 logged partial updates: make the hint change a `file_id`-only row
    db.conn.execute("UPDATE entity_log SET changes = ? WHERE table_id = ? AND k1 = ? AND commit_id = ?",
                    ('{"file_id":null}', INSTANCES, iid, hint_off.id))
    db.close()
    info = {'iid': iid, 'img': img, 'file': ids['files'][0], 'hint_off': hint_off.id,
            'undone': undone.id, 'max_property': gone_id,
            'max_list': max(db.LIST_A, db.LIST_M, db.LIST_I)}
    return tmp_path / 'data.db', before, info


def test_downgraded_file_is_layout3(history):
    path, _before, _info = history
    assert detect(path) == (KIND_LAYOUT3_V3, None)
    assert needs_migration(path.parent)


def test_upgrade_gives_back_the_log_and_the_result_tables(history):
    path, before, info = history
    report = upgrade_file(path)
    conn = open_data_db(path)
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 6
        assert schema_signature(conn) == fresh_signature()
        assert replay(conn) == result_rows(conn)
        assert snapshot(conn) == before
        # the partial row got the image from the rows before it
        ch = conn.execute("SELECT changes FROM entity_log WHERE table_id = ? AND k1 = ? AND commit_id = ?",
                          (INSTANCES, info['iid'], info['hint_off'])).fetchone()[0]
        assert json.loads(ch) == {'images': [[info['img'], None]]}
        assert conn.execute("SELECT COUNT(*) FROM instance_images").fetchone()[0] == \
            conn.execute("SELECT COUNT(*) FROM instances").fetchone()[0]
    finally:
        conn.close()
    assert report.changes['instance_log_rows_completed_from_earlier_rows'] == 1
    assert report.verification['replay']['rows'] > 0


def test_schema_equals_a_new_file_as_sqlite_master(history, tmp_path):
    path, _before, _info = history
    upgrade_file(path)
    fresh = open_data_db(tmp_path / 'fresh.db')
    conn = open_data_db(path)
    try:
        names = lambda c: sorted(c.execute("SELECT type, name, tbl_name FROM sqlite_master "
                                           "WHERE name NOT LIKE 'sqlite_stat%'").fetchall())
        assert names(conn) == names(fresh)
        assert schema_signature(conn) == schema_signature(fresh)
    finally:
        conn.close()
        fresh.close()


def test_set_properties_get_ids_above_every_existing_one(history):
    path, _before, info = history
    report = upgrade_file(path)
    conn = open_data_db(path)
    try:
        sets = conn.execute("SELECT id, tag_list_id, system_key, sequence FROM properties "
                            "WHERE system_key IS NOT NULL ORDER BY id").fetchall()
        assert {s[2] for s in sets} == set(SET_SYSTEM_KEYS)
        assert all(pid > info['max_property'] for pid, *_ in sets)   # above the deleted one too
        assert all(lid > info['max_list'] for _p, lid, *_ in sets)
        assert len({s[3] for s in sets}) == 1                        # one new sequence
        assert sets[0][3] == conn.execute("SELECT id FROM sequence").fetchone()[0]
        logged = conn.execute("SELECT DISTINCT commit_id, op FROM entity_log WHERE table_id = ? "
                              "AND k1 IN (?, ?, ?)", (PROPERTIES, *[s[0] for s in sets])).fetchall()
        assert logged == [(0, 1)]
        assert report.changes['set_properties_created'] == {s[2]: s[0] for s in sets}
    finally:
        conn.close()


def test_undo_redo_after_the_upgrade(history):
    path, _before, info = history
    upgrade_file(path)
    conn = open_data_db(path)
    w = Writer(conn)
    hint = lambda: conn.execute("SELECT image_id, file_id FROM instance_images WHERE instance_id = ?",
                                (info['iid'],)).fetchall()
    try:
        assert hint() == [(info['img'], None)]
        w.set_commit_active(info['hint_off'], False)          # the rewritten partial row
        assert hint() == [(info['img'], info['file'])]
        assert replay(conn) == result_rows(conn)
        w.set_commit_active(info['hint_off'], True)
        assert hint() == [(info['img'], None)]
        other = lambda: conn.execute("SELECT file_id FROM instance_images WHERE instance_id = ?",
                                     (info['iid'] + 1,)).fetchall()
        assert other() == [(info['file'] + 1,)]
        w.set_commit_active(info['undone'], True)             # the commit undone before the upgrade
        assert other() == [(None,)]
        assert replay(conn) == result_rows(conn)
        w.set_commit_active(info['undone'], False)
        assert other() == [(info['file'] + 1,)]
        assert w.undo('u1') and replay(conn) == result_rows(conn)
        assert w.redo('u1') and replay(conn) == result_rows(conn)
        # new writes on the upgraded file, sets included
        sets = dict(conn.execute("SELECT system_key, tag_list_id FROM properties WHERE system_key IS NOT NULL"))
        c = w.commit('ui', 'u1', [Update(INSTANCES, info['iid'], {'images': [[info['img'], info['file']]]})])
        assert c is not None and hint() == [(info['img'], info['file'])]
        assert sets.keys() == set(SET_SYSTEM_KEYS)
        assert replay(conn) == result_rows(conn)
    finally:
        conn.close()


def test_refused_with_box_rows_file_untouched(history):
    path, _before, _info = history
    conn = sqlite3.connect(str(path), isolation_level=None)
    conn.execute("INSERT INTO boxes (property_id, image_id, x0, y0, x1, y1, region, sequence) "
                 "VALUES (1, 1, 0, 0, 10, 10, x'00', 1)")
    conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    conn.close()
    digest = file_hash(path)
    with pytest.raises(MigrationError, match='boxes'):
        upgrade_project(path.parent)
    assert file_hash(path) == digest
    assert detect(path) == (KIND_LAYOUT3_V3, None)
    assert not list(path.parent.glob('data.db.backup-*'))
    assert not list(path.parent.glob('data.db.migration-*'))


@pytest.mark.parametrize('table', ['box_values', 'box_tag_values'])
def test_refused_with_box_value_rows(history, table):
    path, _before, _info = history
    conn = sqlite3.connect(str(path), isolation_level=None)
    cols = "(property_id, box_id, value, sequence) VALUES (1, 1, 1, 1)" if table == 'box_values' \
        else "(property_id, box_id, tag_id, sequence) VALUES (1, 1, 1, 1)"
    conn.execute(f"INSERT INTO {table} {cols}")
    conn.close()
    with pytest.raises(MigrationError, match=table):
        upgrade_file(path)
    assert detect(path) == (KIND_LAYOUT3_V3, None)


def test_refused_with_box_history(history):
    path, _before, _info = history
    conn = sqlite3.connect(str(path), isolation_level=None)
    conn.execute("INSERT INTO entity_log (table_id, k1, k2, k3, commit_id, op) VALUES (8, 1, 1, 0, 1, 3)")
    conn.close()
    with pytest.raises(MigrationError, match='box history'):
        upgrade_file(path)
    assert detect(path) == (KIND_LAYOUT3_V3, None)


def test_migrate_project_upgrades_with_backup_and_report(history):
    path, before, _info = history
    folder = path.parent
    digest = file_hash(path)
    report = migrate_project(folder)
    assert detect(path) == (KIND_LAYOUT3, None)
    assert not needs_migration(folder)
    backup = folder / report.backup
    assert backup.is_file() and backup.name.startswith('data.db.backup-')
    assert detect(backup) == (KIND_LAYOUT3_V3, None)
    # the backup holds the layout 3 content (WAL folded in)
    b = sqlite3.connect(str(backup))
    assert b.execute("PRAGMA journal_mode").fetchone()[0] == 'delete'
    assert b.execute("SELECT COUNT(*) FROM instances").fetchone()[0] == len(before[1]['instances'])
    b.close()
    report_path = folder / f"{report.backup.replace('.backup-', '.migration-')}.json"
    saved = json.loads(report_path.read_text())
    assert saved['source_kind'] == KIND_LAYOUT3_V3 and saved['verification']['replay']['rows'] > 0
    assert saved['counts_after']['instance_images'] == saved['counts_before']['instances']
    assert digest != file_hash(path)
    with pytest.raises(MigrationError, match='already layout 5'):
        migrate_project(folder)


def test_a_failed_check_rolls_back(history, monkeypatch):
    path, _before, _info = history
    import panoptic.core.databases.layout3.upgrade as upgrade

    def broken(conn):
        raise MigrationError("injected")
    monkeypatch.setattr(upgrade, 'check_replay', broken)
    with pytest.raises(MigrationError, match='injected'):
        upgrade_project(path.parent)
    assert detect(path) == (KIND_LAYOUT3_V3, None)
    conn = sqlite3.connect(str(path))
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    conn.close()
    assert 'boxes' in tables and 'instance_images' not in tables
    assert not list(path.parent.glob('data.db.backup-*'))


def test_check_project_lists_a_layout3_file_as_openable(history):
    from panoptic.core.project.conversion import MIGRATED_WHEN_OPENED, STATUS_OK, check_project
    path, _before, _info = history
    (path.parent / 'project.db').write_bytes(b'')
    assert check_project(path.parent).status == STATUS_OK
    assert check_project(path.parent).reason == MIGRATED_WHEN_OPENED
