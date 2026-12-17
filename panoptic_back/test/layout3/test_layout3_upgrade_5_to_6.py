"""The in-place 5 -> 6 rename (`schema.upgrade_5_to_6`), run by every read-write `open_data_db`
of a `user_version` 5 file. A layout 6 file with every kind of row is turned back into layout 5
by the reverse renames (`to_layout5`), opened, and compared: same result tables, replay equal to
them, a new file's schema, the same id counters."""
import json

import pytest

from layout3_harness import Db
from test_layout3_structure import add_sub, import_tree
from panoptic.core.databases.layout3.replay import replay, result_rows
from panoptic.core.databases.layout3.schema import LayoutVersionError, open_data_db
from panoptic.core.databases.layout3.table_ids import (
    FILE_PATHS, FILES, INSTANCES, PROPERTIES, SET_PROPERTY_IDS, SYSTEM_KEY_FILE_SETS, TAGS,
)
from panoptic.core.databases.layout3.upgrade import fresh_signature, schema_signature
from panoptic.core.databases.layout3.writer import Create, Value

# indexes and tables layout 6 added after the 5 -> 6 rename shipped: a layout 5 file never had them
_LATER_INDEXES = ('commits_undo', 'commits_redo', 'entity_log_hash')
_LATER_TABLES = ('hidden_links',)   # its index goes with it


def to_layout5(conn):
    conn.execute("BEGIN")
    seq = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'files'").fetchone()[0]
    for name in _LATER_INDEXES:
        conn.execute(f"DROP INDEX {name}")
    for name in _LATER_TABLES:
        conn.execute(f"DROP TABLE {name}")
    conn.execute("ALTER TABLE files RENAME TO files_v6")
    conn.execute("CREATE TABLE images (id INTEGER PRIMARY KEY AUTOINCREMENT, hash BLOB NOT NULL UNIQUE, "
                 "size INTEGER NOT NULL, sequence INTEGER NOT NULL) STRICT")
    conn.execute("CREATE INDEX images_seq ON images(sequence)")
    conn.execute("INSERT INTO images SELECT id, hash, size, sequence FROM files_v6")
    conn.execute("DROP TABLE files_v6")
    conn.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = 'images'", (seq,))
    for sql in (
        "ALTER TABLE file_paths RENAME TO files", "ALTER TABLE files RENAME COLUMN file_id TO image_id",
        "ALTER TABLE instance_files RENAME TO instance_images",
        "ALTER TABLE instance_images RENAME COLUMN file_id TO image_id",
        "ALTER TABLE instance_images RENAME COLUMN path_id TO file_id",
        "ALTER TABLE subimages RENAME COLUMN file_id TO image_id",
        # layout 5 had the scan tables, under its own column names
        "CREATE TABLE pending_changes (id INTEGER PRIMARY KEY, scan_id INTEGER NOT NULL, "
        "file_id INTEGER NOT NULL, old_image_id INTEGER NOT NULL, decision INTEGER, "
        "sequence INTEGER NOT NULL) STRICT",
        "ALTER TABLE file_values RENAME TO image_values",
        "ALTER TABLE image_values RENAME COLUMN file_id TO image_id",
        "ALTER TABLE file_tag_values RENAME TO image_tag_values",
        "ALTER TABLE image_tag_values RENAME COLUMN file_id TO image_id",
        "UPDATE properties SET mode = 'image' WHERE mode = 'file'",
        "UPDATE properties SET system_key = 'image_sets' WHERE system_key = 'file_sets'",
    ):
        conn.execute(sql)
    for t, k1, k2, k3, cid, text in conn.execute(
            "SELECT table_id, k1, k2, k3, commit_id, changes FROM entity_log WHERE changes IS NOT NULL").fetchall():
        ch = json.loads(text)
        if t == INSTANCES:
            ch = {('images' if k == 'files' else k): v for k, v in ch.items()}
        elif t == FILE_PATHS:
            ch = {('image_id' if k == 'file_id' else k): v for k, v in ch.items()}
        elif t == FILES:
            ch.pop('kind', None)
        elif t == PROPERTIES:
            if ch.get('mode') == 'file':
                ch['mode'] = 'image'
            if ch.get('system_key') == 'file_sets':
                ch['system_key'] = 'image_sets'
        conn.execute("UPDATE entity_log SET changes = ? WHERE table_id = ? AND k1 = ? AND k2 = ? AND k3 = ? "
                     "AND commit_id = ?", (json.dumps(ch, separators=(',', ':')), t, k1, k2, k3, cid))
    conn.execute("PRAGMA user_version = 5")
    conn.execute("COMMIT")


def test_a_layout5_file_opens_as_the_same_layout6_file(tmp_path):
    db = Db(tmp_path / 'data.db')
    _c, ids = import_tree(db, n=6, author='u1')
    img = ids['files'][0]
    db.commit(Value(db.DATE, img, '2024-03-03'), Value(db.IMG_TAGS, img, [db.I1]), author='u1')
    _c, sub = add_sub(db, image=img)
    db.commit(Value(db.IMG_TAGS, sub, [db.I2], level='subimage'), author='u1')
    s = db.commit(Create(TAGS, -1, {'list_id': 2, 'value': 'set A', 'parents': []}), author='u1')
    set_tag = s.new_ids[(TAGS, -1)]
    db.commit(Value(SET_PROPERTY_IDS[SYSTEM_KEY_FILE_SETS], img, [set_tag]), author='u1')
    db.writer.remove_files(path_ids=[ids['file_paths'][1]], author='u2')   # a purge row in the log
    db.undo('u1')
    db.redo('u1')
    before = result_rows(db.conn)
    seqs = dict(db.conn.execute("SELECT name, seq FROM sqlite_sequence"))
    assert replay(db.conn) == before
    to_layout5(db.conn)
    db.close()

    conn = open_data_db(tmp_path / 'data.db', create=False)      # upgrades 5 -> 6 in place
    try:
        assert result_rows(conn) == before
        assert replay(conn) == before
        sig, want = schema_signature(conn), fresh_signature()
        assert sorted(k for k in want.keys() | sig.keys() if want.get(k) != sig.get(k)) == []
        assert dict(conn.execute("SELECT name, seq FROM sqlite_sequence")) == seqs
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == 'ok'
    finally:
        conn.close()


def test_a_readonly_open_of_a_layout5_file_is_refused(tmp_path):
    db = Db(tmp_path / 'data.db')
    to_layout5(db.conn)
    db.close()
    with pytest.raises(LayoutVersionError, match='5'):
        open_data_db(tmp_path / 'data.db', create=False, readonly=True)


def test_a_layout6_file_gets_the_tables_and_indexes_added_since_at_open(tmp_path):
    db = Db(tmp_path / 'data.db')
    for name in _LATER_INDEXES:
        db.conn.execute(f"DROP INDEX {name}")
    for name in _LATER_TABLES:
        db.conn.execute(f"DROP TABLE {name}")
    db.close()
    conn = open_data_db(tmp_path / 'data.db', create=False)
    try:
        have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'index')")}
        assert set(_LATER_INDEXES) | set(_LATER_TABLES) | {'hidden_links_row'} <= have
        assert schema_signature(conn) == fresh_signature()
    finally:
        conn.close()
