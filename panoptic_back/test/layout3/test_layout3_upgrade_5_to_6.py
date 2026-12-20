"""The in-place 5 -> 6 rename (`schema.upgrade_5_to_6`), run by every read-write `open_data_db`
of a `user_version` 5 file. A layout 6 file with every kind of row is turned back into layout 5
by the reverse renames (`to_layout5`), opened, and compared: same result tables, replay equal to
them, a new file's schema, the same id counters.

The same for a layout 6 file under its first names (`files` for the contents, `file_paths` for
the files…, `schema.rename_contents_files`): `to_first_names` turns a file back."""
import json

import pytest

from layout3_harness import Db, to_layout7
from test_layout3_structure import add_sub, import_tree
from panoptic.core.databases.layout3.replay import replay, result_rows
from panoptic.core.databases.layout3 import schema
from panoptic.core.databases.layout3.schema import LayoutVersionError, open_data_db
from panoptic.core.databases.layout3.schema_v7 import DDL_V7
from panoptic.core.databases.layout3.table_ids import (
    FILES, CONTENTS, INSTANCES, PROPERTIES, TAGS,
)
from panoptic.core.databases.layout3.upgrade import fresh_signature, schema_signature
from panoptic.core.databases.layout3.writer import Create, Delete, Value

# indexes and tables layout 6 added after the 5 -> 6 rename shipped: a layout 5 file never had them
_LATER_INDEXES = ('commits_undo', 'commits_redo')
_LATER_TABLES = ('hidden_links', 'file_ids')   # its index goes with it; the file register

# current name -> temporary -> first name (the reverse of `schema.rename_contents_files`)
_FIRST_TABLES = (('contents', '_t_files', 'files'), ('files', '_t_file_paths', 'file_paths'),
                 ('content_ids', '_t_file_ids', 'file_ids'), ('content_values', '_t_fv', 'file_values'),
                 ('content_tag_values', '_t_ftv', 'file_tag_values'))
_FIRST_COLUMNS = (('file_paths', [('content_id', '_t_file_id', 'file_id')]),
                  ('instance_files', [('file_id', '_t_path_id', 'path_id'),
                                      ('content_id', '_t_file_id', 'file_id')]),
                  ('subimages', [('content_id', '_t_file_id', 'file_id')]),
                  ('file_values', [('content_id', '_t_file_id', 'file_id')]),
                  ('file_tag_values', [('content_id', '_t_file_id', 'file_id')]))
# the indexes under their first names: (name, table, columns, where)
_FIRST_INDEXES = (
    ('files_seq', 'files', 'sequence', None),
    ('file_paths_location', 'file_paths', 'folder_id, name', None),
    ('file_paths_file', 'file_paths', 'file_id', None),
    ('file_paths_missing', 'file_paths', 'folder_id', 'status = 1'),
    ('file_paths_seq', 'file_paths', 'sequence', None),
    ('instance_files_file', 'instance_files', 'file_id, instance_id', None),
    ('instance_files_path', 'instance_files', 'path_id', 'path_id IS NOT NULL'),
    ('subimages_file', 'subimages', 'file_id', None),
    ('file_values_seq', 'file_values', 'sequence', None),
    ('file_tag_values_tag', 'file_tag_values', 'tag_id', None),
    ('file_tag_values_seq', 'file_tag_values', 'sequence', None),
)


# the subimage tables of layout 6, under their current names
V6_SUBIMAGE_DDL = (
    "CREATE TABLE subimages (id INTEGER PRIMARY KEY AUTOINCREMENT, content_id INTEGER NOT NULL, "
    "x0 INTEGER NOT NULL, y0 INTEGER NOT NULL, x1 INTEGER NOT NULL, y1 INTEGER NOT NULL, "
    "sequence INTEGER NOT NULL) STRICT",
    "CREATE INDEX subimages_content ON subimages(content_id)",
    "CREATE INDEX subimages_seq ON subimages(sequence)",
    "CREATE TABLE subimage_values (property_id INTEGER NOT NULL, subimage_id INTEGER NOT NULL, "
    "value ANY NOT NULL, sequence INTEGER NOT NULL, PRIMARY KEY (property_id, subimage_id)) STRICT, WITHOUT ROWID",
    "CREATE INDEX subimage_values_seq ON subimage_values(sequence)",
    "CREATE TABLE subimage_tag_values (property_id INTEGER NOT NULL, subimage_id INTEGER NOT NULL, "
    "tag_id INTEGER NOT NULL, sequence INTEGER NOT NULL, weight REAL, "
    "PRIMARY KEY (property_id, subimage_id, tag_id)) STRICT, WITHOUT ROWID",
    "CREATE INDEX subimage_tag_values_tag ON subimage_tag_values(tag_id)",
    "CREATE INDEX subimage_tag_values_seq ON subimage_tag_values(sequence)",
)


def to_layout6(conn):
    """Turn a layout 8 file (through `to_layout7`) whose subcontents all sit on root contents into layout 6, inside the
    caller's transaction: each subcontent becomes a subimage of the same id (tables 8, 6, 7),
    `content_zones` goes and the contents counter is set back to the last root content."""
    to_layout7(conn)
    for sql in V6_SUBIMAGE_DDL:
        conn.execute(sql)
    zones = dict(conn.execute("SELECT content_id, parent_id FROM content_zones"))
    assert not set(zones.values()) & set(zones), "layout 6 has no nested subimage"
    rect = {r[0]: r[1:] for r in conn.execute("SELECT content_id, x0, y0, x1, y1 FROM content_zones")}
    for cid, seq in conn.execute("SELECT id, sequence FROM contents WHERE hash IS NULL").fetchall():
        conn.execute("INSERT INTO subimages VALUES (?, ?, ?, ?, ?, ?, ?)", (cid, zones[cid], *rect[cid], seq))
    conn.execute("CREATE TEMP TABLE z (cid INTEGER PRIMARY KEY, parent INTEGER)")
    conn.executemany("INSERT INTO temp.z VALUES (?, ?)", list(zones.items()))
    for cid, commit_id, text in conn.execute(
            f"SELECT k1, commit_id, changes FROM entity_log WHERE table_id = {CONTENTS} "
            "AND k1 IN (SELECT cid FROM temp.z)").fetchall():
        ch = None if text is None else json.dumps(dict(zip(('x0', 'y0', 'x1', 'y1'), rect[cid])),
                                                  separators=(',', ':'))
        conn.execute(f"UPDATE entity_log SET table_id = 8, k1 = ?, k2 = ?, changes = ? WHERE table_id = {CONTENTS} "
                     "AND k1 = ? AND commit_id = ?", (zones[cid], cid, ch, cid, commit_id))
    conn.execute(f"UPDATE tombstones SET table_id = 8, k2 = k1, k1 = (SELECT parent FROM temp.z WHERE cid = k1) "
                 f"WHERE table_id = {CONTENTS} AND k1 IN (SELECT cid FROM temp.z)")
    for new, old, table in ((2, 6, 'subimage_values'), (5, 7, 'subimage_tag_values')):
        conn.execute(f"UPDATE entity_log SET table_id = {old} WHERE table_id = {new} AND k2 IN (SELECT cid FROM temp.z)")
        conn.execute(f"UPDATE tombstones SET table_id = {old} WHERE table_id = {new} AND k2 IN (SELECT cid FROM temp.z)")
    conn.execute("INSERT INTO subimage_values SELECT property_id, content_id, value, sequence FROM content_values "
                 "WHERE content_id IN (SELECT cid FROM temp.z)")
    conn.execute("INSERT INTO subimage_tag_values SELECT property_id, content_id, tag_id, sequence, weight "
                 "FROM content_tag_values WHERE content_id IN (SELECT cid FROM temp.z)")
    for table in ('content_values', 'content_tag_values', 'contents'):
        col = 'id' if table == 'contents' else 'content_id'
        conn.execute(f"DELETE FROM {table} WHERE {col} IN (SELECT cid FROM temp.z)")
    if zones:
        last = conn.execute(f"SELECT max(k1) FROM entity_log WHERE table_id = {CONTENTS}").fetchone()[0]
        conn.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = 'contents'", (last,))
        conn.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = 'subimages'", (max(zones),))
    conn.execute("DROP TABLE temp.z")
    conn.execute("DROP TABLE content_zones")
    conn.execute("PRAGMA user_version = 6")


def to_first_names(conn, odd_json=False):
    """Turn a current layout 8 file into a layout 6 one under the first names, inside the caller's
    transaction. `odd_json`: one instance log row gets JSON with spaces before its colons."""
    to_layout6(conn)
    tables = [t for t, _tmp, _new in _FIRST_TABLES] + ['instance_files', 'subimages']
    for (name,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'index' AND sql IS NOT NULL AND tbl_name IN "
            "(SELECT value FROM json_each(?))", (json.dumps(tables),)).fetchall():
        conn.execute(f"DROP INDEX {name}")
    for old, tmp, _new in _FIRST_TABLES:
        conn.execute(f"ALTER TABLE {old} RENAME TO {tmp}")
    for _old, tmp, new in _FIRST_TABLES:
        conn.execute(f"ALTER TABLE {tmp} RENAME TO {new}")
    for table, columns in _FIRST_COLUMNS:
        for old, tmp, _new in columns:
            conn.execute(f"ALTER TABLE {table} RENAME COLUMN {old} TO {tmp}")
        for _old, tmp, new in columns:
            conn.execute(f"ALTER TABLE {table} RENAME COLUMN {tmp} TO {new}")
    for name, table, cols, where in _FIRST_INDEXES:
        unique = 'UNIQUE ' if name in ('file_paths_location', 'instance_files_file') else ''
        conn.execute(f"CREATE {unique}INDEX {name} ON {table}({cols})" + (f" WHERE {where}" if where else ""))
    for t, k1, k2, k3, cid, text in conn.execute(
            "SELECT table_id, k1, k2, k3, commit_id, changes FROM entity_log WHERE changes IS NOT NULL "
            f"AND table_id IN ({INSTANCES}, {FILES})").fetchall():
        old = {INSTANCES: ('contents', 'files'), FILES: ('content_id', 'file_id')}[t]
        ch = {(old[1] if k == old[0] else k): v for k, v in json.loads(text).items()}
        conn.execute("UPDATE entity_log SET changes = ? WHERE table_id = ? AND k1 = ? AND k2 = ? AND k3 = ? "
                     "AND commit_id = ?", (json.dumps(ch, separators=(',', ':')), t, k1, k2, k3, cid))
    if odd_json:
        t, k1, k2, k3, cid, text = conn.execute(
            "SELECT table_id, k1, k2, k3, commit_id, changes FROM entity_log WHERE table_id = ? "
            "AND changes LIKE '%\"files\":%' LIMIT 1", (INSTANCES,)).fetchone()
        conn.execute("UPDATE entity_log SET changes = ? WHERE table_id = ? AND k1 = ? AND k2 = ? AND k3 = ? "
                     "AND commit_id = ?", (json.dumps(json.loads(text), separators=(' , ', ' : ')),
                                           t, k1, k2, k3, cid))


def to_layout5(conn):
    conn.execute("BEGIN")
    to_first_names(conn)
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
        elif t == FILES:
            ch = {('image_id' if k == 'file_id' else k): v for k, v in ch.items()}
        elif t == CONTENTS:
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


def _history(tmp_path):
    """A layout 6 file with every kind of row and a history; returns (db, result rows, counters)."""
    db = Db(tmp_path / 'data.db')
    _c, ids = import_tree(db, n=6, author='u1')
    img = ids['contents'][0]
    db.commit(Value(db.DATE, img, '2024-03-03'), Value(db.IMG_TAGS, img, [db.I1]), author='u1')
    _c, sub = add_sub(db, parent=img)
    db.commit(Value(db.IMG_TAGS, sub, [db.I2], level='subcontent'), author='u1')
    _c, gone = add_sub(db, parent=img, coords=(5, 5, 9, 9))
    db.commit(Value(db.DATE, gone, '2024-05-05', level='subcontent'), author='u1')
    db.commit(Delete(CONTENTS, gone), author='u1')               # a dead subcontent: dead row, log
    db.writer.remove_files(file_ids=[ids['files'][1]], author='u2')   # a delete row in the log
    db.undo('u1')
    db.redo('u1')
    before = result_rows(db.conn)
    seqs = dict(db.conn.execute("SELECT name, seq FROM sqlite_sequence"))
    assert replay(db.conn) == before
    return db, before, seqs


def test_a_layout5_file_opens_as_the_same_layout6_file(tmp_path):
    db, before, seqs = _history(tmp_path)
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
    later_tables = ('hidden_links',)   # `_LATER_TABLES` under the current names
    for name in _LATER_INDEXES:
        db.conn.execute(f"DROP INDEX {name}")
    for name in later_tables:
        db.conn.execute(f"DROP TABLE {name}")
    db.close()
    conn = open_data_db(tmp_path / 'data.db', create=False)
    try:
        have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'index')")}
        assert set(_LATER_INDEXES) | set(later_tables) | {'hidden_links_row'} <= have
        assert schema_signature(conn) == fresh_signature()
    finally:
        conn.close()


@pytest.mark.parametrize('odd_json', [False, True])
def test_a_layout6_file_under_its_first_names_opens_as_the_same_file(tmp_path, odd_json):
    db, before, seqs = _history(tmp_path)
    counts = {t: db.conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
              for t in ('contents', 'files', 'instance_files', 'content_values',
                        'content_tag_values', 'entity_log')}
    log = sorted(db.conn.execute("SELECT table_id, k1, k2, k3, commit_id, op, value, changes FROM entity_log"))
    db.conn.execute("BEGIN")
    to_first_names(db.conn, odd_json=odd_json)
    db.conn.execute("COMMIT")
    db.close()

    for _ in range(2):   # the second open finds the current names and changes nothing
        conn = open_data_db(tmp_path / 'data.db', create=False)
        try:
            names = {r[0] for r in conn.execute("SELECT name FROM sqlite_master")}
            assert not names & {'file_paths', 'file_ids', 'file_values', 'file_tag_values',
                                'file_paths_location', 'instance_files_path'}
            assert {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in counts} == counts
            assert result_rows(conn) == before
            assert replay(conn) == before
            sig, want = schema_signature(conn), fresh_signature()
            assert sorted(k for k in want.keys() | sig.keys() if want.get(k) != sig.get(k)) == []
            assert dict(conn.execute("SELECT name, seq FROM sqlite_sequence")) == seqs
            assert conn.execute("PRAGMA integrity_check").fetchone()[0] == 'ok'
            now = sorted(conn.execute("SELECT table_id, k1, k2, k3, commit_id, op, value, changes FROM entity_log"))
            assert [r[:7] + (json.loads(r[7]) if r[7] else None,) for r in now] == \
                [r[:7] + (json.loads(r[7]) if r[7] else None,) for r in log]
            if not odd_json:
                assert now == log   # the text replace keeps the key order and the form
        finally:
            conn.close()


def test_the_first_names_rename_is_one_transaction(tmp_path, monkeypatch):
    from panoptic.core.databases.layout3 import schema
    db, _before, _seqs = _history(tmp_path)
    db.conn.execute("BEGIN")
    to_first_names(db.conn)
    db.conn.execute("COMMIT")
    db.close()

    def boom(*a, **kw):
        raise RuntimeError('boom')
    monkeypatch.setattr(schema, '_rename_log_field', boom)
    with pytest.raises(RuntimeError):
        open_data_db(tmp_path / 'data.db', create=False)
    import sqlite3
    raw = sqlite3.connect(tmp_path / 'data.db')
    names = {r[0] for r in raw.execute("SELECT name FROM sqlite_master")}
    raw.close()
    assert {'file_paths', 'file_ids', 'file_values', 'instance_files_path'} <= names
    assert not names & {'contents', 'content_ids', '_tmp_contents', '_tmp_files'}
