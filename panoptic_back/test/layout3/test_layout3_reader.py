"""Reader: column loads, identity, schema and structure reads, changes since a
sequence in one snapshot, dead-cell erase.

Structural rows are inserted with plain SQL by the layout §3 DDL.
"""
import sqlite3

import pytest

from layout3_harness import SHA, Db, add_structure
from panoptic.core.databases.layout3 import codec
from panoptic.core.databases.layout3.reader import Reader, ReaderError, erase_dead_cells
from panoptic.core.databases.layout3.schema import open_data_db, write_transaction
from panoptic.core.databases.layout3.table_ids import (
    SYSTEM_PROPERTY_IDS, SYSTEM_PROPERTY_ROWS,
    CONTENT_VALUES, INSTANCE_TAG_VALUES, INSTANCE_VALUES, PROPERTIES, TAGS, TAG_LISTS,
)
from panoptic.core.databases.layout3.writer import Delete, Create, Update, Value

@pytest.fixture
def db(tmp_path):
    d = Db(tmp_path / 'data.db')
    add_structure(d.conn)
    yield d
    d.close()


# ---------------------------------------------------------------------------------------------
# columns

def test_scalar_columns_are_native_per_dtype(db):
    r = Reader(db.conn)
    db.commit(Value(db.NUM, 2, 1.5), Value(db.NUM, 1, 7), Value(db.TEXT, 3, ''),
              Value(db.DATE, 2, '2024-05-03T14:00:00.250Z'))
    col = r.load_column(db.NUM)
    assert (col.dtype, col.mode, col.ids, col.values) == ('number', 'instance', [1, 2], [7, 1.5])
    assert [type(v) for v in col.values] == [int, float]
    assert r.load_column(db.TEXT).values == ['']          # '' is a value (05 §3.2)
    date = r.load_column(db.DATE)
    assert (date.mode, date.ids, date.values) == ('file', [2], [codec.parse_date('2024-05-03T14:00:00.250Z')])


def test_tag_and_multi_tags_columns(db):
    r = Reader(db.conn)
    db.commit(Value(db.TAGS, 3, [db.A2, db.A1]), Value(db.TAGS, 1, [db.A3]),
              Value(db.MONO, 2, db.M2), Value(db.IMG_TAGS, 4, [db.I1, db.I2]))
    tags = r.load_column(db.TAGS)
    assert tags.ids == [1, 3]
    assert tags.values == [[db.A3], sorted([db.A1, db.A2])]
    assert (r.load_column(db.MONO).ids, r.load_column(db.MONO).values) == ([2], [db.M2])
    img = r.load_column(db.IMG_TAGS)
    assert (img.mode, img.ids, img.values) == ('file', [4], [[db.I1, db.I2]])


def test_column_subset_of_rows(db):
    r = Reader(db.conn)
    db.commit(*[Value(db.NUM, i, i * 10) for i in range(1, 5)],
              Value(db.TAGS, 1, [db.A1]), Value(db.TAGS, 2, [db.A2]))
    col = r.load_column(db.NUM, rows=[4, 2, 99])
    assert (col.ids, col.values) == ([2, 4], [20, 40])
    assert r.load_column(db.TAGS, rows=[2]).values == [[db.A2]]
    assert r.load_column(db.NUM, rows=[]).ids == []


def test_wrong_stored_type_is_skipped_and_counted(db):
    """An outside writer's value of the wrong SQLite type is no value (note 05 §3.2)."""
    r = Reader(db.conn)
    db.commit(Value(db.NUM, 1, 5))
    db.conn.execute("INSERT INTO instance_values (property_id, instance_id, value, sequence) VALUES (?, 2, 'twelve', 1), (?, 3, X'00', 1)",
                    (db.NUM, db.NUM))
    db.conn.execute("INSERT INTO instance_values (property_id, instance_id, value, sequence) VALUES (?, 1, 2, 1)", (db.TEXT,))
    col = r.load_column(db.NUM, count_skipped=True)
    assert (col.ids, col.values, col.skipped) == ([1], [5], 2)
    assert r.load_column(db.TEXT, count_skipped=True).skipped == 1
    assert r.load_column(db.NUM).skipped == 0              # not counted unless asked


def test_checkbox_and_tag_cells_need_their_exact_type(db):
    r = Reader(db.conn)
    c = db.commit(Create(PROPERTIES, -1, {'dtype': 'checkbox', 'mode': 'instance', 'name': 'cb'}))
    cb = c.new_ids[(PROPERTIES, -1)]
    db.commit(Value(cb, 1, True), Value(cb, 2, False))
    db.conn.execute("INSERT INTO instance_values (property_id, instance_id, value, sequence) VALUES (?, 3, 2, 1), (?, 4, 1.0, 1)", (cb, cb))
    db.conn.execute("INSERT INTO instance_values (property_id, instance_id, value, sequence) VALUES (?, 3, 0, 1)", (db.MONO,))
    col = r.load_column(cb, count_skipped=True)
    assert (col.ids, col.values, col.skipped) == ([1, 2], [1, 0], 2)
    assert r.load_column(db.MONO, count_skipped=True).skipped == 1   # tag ids start at 1


def test_column_of_unknown_or_dead_property_is_refused(db):
    r = Reader(db.conn)
    with pytest.raises(ReaderError):
        r.load_column(999)
    db.delete(PROPERTIES, db.NUM)
    with pytest.raises(ReaderError):
        r.load_column(db.NUM)
    with pytest.raises(ReaderError, match='system property'):
        r.load_column(SYSTEM_PROPERTY_IDS['id'])   # created with the file


# ---------------------------------------------------------------------------------------------
# identity, schema, structure

def test_instance_image_map_and_hashes(db):
    r = Reader(db.conn)
    db.conn.execute("INSERT INTO instances (id, key, sequence) VALUES (9, 'clone', 9), (10, 'none', 9)")
    db.conn.execute("INSERT INTO instance_files VALUES (9, 1, 3, NULL), (9, 0, 1, NULL)")
    # Db makes instances 1..8 on images 1..8; 9 holds images 1 then 3; 10 has no list
    m = r.instance_files()
    assert m.instance_ids == [*range(1, 10)]
    assert m.offsets == [*range(0, 9), 10]
    assert m.content_ids == [*range(1, 9), 1, 3]               # position order
    assert m.lists()[9] == [(1, None), (3, None)] and 10 not in m.lists()
    assert r.instance_files(ids=[9, 2]).lists() == {2: [(2, 2)], 9: [(1, None), (3, None)]}
    assert r.instances(ids=[10])[0]['contents'] == []
    assert r.content_hashes([1, 3]) == {1: SHA[0], 3: SHA[2]}
    assert r.content_ids([SHA[1], SHA[3], 'f' * 40]) == {SHA[1]: 2, SHA[3]: 4}


def test_hash_of_another_algorithm_is_left_out(db):
    db.conn.execute("INSERT INTO contents (kind, id, hash, size, sequence) VALUES (1, 20, X'02AABB', 0, 1)")
    assert 20 not in Reader(db.conn).content_hashes()


def test_schema_reads(db):
    r = Reader(db.conn)
    props = r.properties()
    assert props[db.TAGS]['tag_list_id'] == db.LIST_A and props[db.NUM]['mode'] == 'instance'
    db.commit(Update(TAGS, db.A2, {'parents': [db.A1]}))
    tags = r.tags()
    assert tags[db.A2]['parents'] == [db.A1] and tags[db.A1]['parents'] == []
    assert set(r.tag_lists()) == {db.LIST_A, db.LIST_M, db.LIST_I}
    assert r.property_groups() == {}


def test_folder_paths_from_root_url_and_names(tmp_path):
    conn = open_data_db(tmp_path / 'data.db')
    with write_transaction(conn) as (cur, seq):
        cur.execute("INSERT INTO file_sources (id, dtype, name, root_url, metadata, sequence) "
                    "VALUES (1, 'local', 'a', '/data/photos/', '{\"sync_status\": {\"s\": 1}}', ?), "
                    "(2, 'iiif', 'manifest', 'https://ex.org/m.json', NULL, ?)", (seq, seq))
        cur.execute("INSERT INTO folders (id, source_id, parent, name, status, sequence) VALUES "
                    "(1, 1, NULL, '', 0, ?), (2, 1, 1, '2024', 0, ?), (3, 1, 2, 'summer', 0, ?), "
                    "(4, 2, NULL, '', 0, ?), (5, 9, NULL, '', 0, ?), (6, 1, 77, 'orphan', 0, ?), "
                    "(7, 1, 8, 'x', 0, ?), (8, 1, 7, 'y', 0, ?)", (seq,) * 8)
    r = Reader(conn)
    sources = r.file_sources()
    assert sources[1]['metadata'] == {'sync_status': {'s': 1}}
    paths = {fid: f['path'] for fid, f in r.folders().items()}
    assert paths == {1: '/data/photos/', 2: '/data/photos/2024', 3: '/data/photos/2024/summer',
                     4: 'https://ex.org/m.json', 5: None, 6: None, 7: None, 8: None}


def test_structure_reads_filter(db):
    r = Reader(db.conn)
    assert [f['id'] for f in r.files(folder_ids=[2])] == [2, 4]
    assert [f['id'] for f in r.files(ids=[3, 4], folder_ids=[1])] == [3]
    assert [i['id'] for i in r.instances(file_ids=[2, 3])] == [2, 3]
    assert r.instances(ids=[1])[0] == {'id': 1, 'key': '1', 'contents': [(1, 1)],
                                       'sequence': r.instances(ids=[1])[0]['sequence']}


# ---------------------------------------------------------------------------------------------
# changes since

def test_changes_since_values_deletes_and_tag_cells(db):
    r = Reader(db.conn)
    db.commit(Value(db.NUM, 1, 1), Value(db.TAGS, 1, [db.A1, db.A2]), Value(db.TEXT, 2, 'x'))
    s = r.sequence()
    db.commit(Value(db.NUM, 1, None), Value(db.TAGS, 1, [db.A2]), Value(db.TEXT, 3, 'y'),
              Value(db.IMG_MONO, 2, db.I1))
    ch = r.changes_since(s)
    assert ch.since == s and ch.sequence == r.sequence() == s + 1
    assert sorted(t[:4] for t in ch.dead_rows) == sorted([
        (INSTANCE_VALUES, db.NUM, 1, 0), (INSTANCE_TAG_VALUES, db.TAGS, 1, db.A1)])
    assert [v[:3] for v in ch.values[INSTANCE_VALUES]] == [(db.TEXT, 3, 'y')]
    assert [v[:3] for v in ch.values[CONTENT_VALUES]] == [(db.IMG_MONO, 2, db.I1)]
    # the multi_tags cell touched (a dead row, no new row) comes whole
    assert ch.tag_cells == {(INSTANCE_TAG_VALUES, db.TAGS, 1): [db.A2]}
    assert ch.small == {}                  # no schema change in the window
    assert ch.instances == [] and ch.files == []


def test_changes_since_reads_small_tables_whole_when_changed(db):
    r = Reader(db.conn)
    s = r.sequence()
    db.rename_prop('renamed')
    ch = r.changes_since(s)
    assert set(ch.small) == {'properties'}
    assert len(ch.small['properties']) == 7 + len(SYSTEM_PROPERTY_ROWS)   # whole (7 + the system rows)
    s = r.sequence()
    db.delete(TAG_LISTS, db.LIST_M)                  # a dead row, no live row left
    ch = r.changes_since(s)
    assert 'tag_lists' in ch.small and db.LIST_M not in ch.small['tag_lists']
    assert r.tags_of_lists([db.LIST_M]) == {db.M1, db.M2, db.M3}


def test_changes_since_structural_rows(db):
    r = Reader(db.conn)
    s = r.sequence()
    with write_transaction(db.conn) as (cur, seq):
        cur.execute("INSERT INTO contents (kind, id, hash, size, sequence) VALUES (1, 9, ?, 1, ?)",
                    (codec.hash_from_hex(SHA[8]), seq))
        cur.execute("INSERT INTO files (id, folder_id, content_id, name, size, mtime, created_at, "
                    "status, sequence) VALUES (9, 2, 9, 'n.jpg', 0, 0, 0, 0, ?)", (seq,))
        cur.execute("INSERT INTO instances (id, key, sequence) VALUES (9, '9', ?)", (seq,))
        cur.execute("INSERT INTO instance_files VALUES (9, 0, 9, 9)")
        cur.execute("UPDATE file_sources SET name = 'renamed', sequence = ? WHERE id = 1", (seq,))
    ch = r.changes_since(s)
    assert [x['id'] for x in ch.contents] == [9]
    assert [x['id'] for x in ch.files] == [9]
    assert [x['id'] for x in ch.instances] == [9]
    assert ch.instances[0]['contents'] == [(9, 9)] and ch.instance_lists == {9: [(9, 9)]}
    assert ch.small['file_sources'][1]['name'] == 'renamed'


def test_deleted_then_set_again_is_only_a_row(db):
    """Readers rule 2: a cell that died and came back in the window is one row, alive (the dead
    row is the same row, alive again): no delete."""
    r = Reader(db.conn)
    db.set_num(1)
    s = r.sequence()
    db.set_num(None)
    db.set_num(2)
    ch = r.changes_since(s)
    assert ch.dead_rows == []
    assert [v[:3] for v in ch.values[INSTANCE_VALUES]] == [(db.NUM, 1, 2)]


def test_changes_since_reads_one_snapshot_while_a_writer_commits(db, tmp_path, monkeypatch):
    """Readers rule 1: a write committed in the middle of `changes_since` is not seen, and the
    returned sequence is the one of the rows read; the next catch-up gets the write."""
    r = Reader(db.conn)
    db.commit(Value(db.NUM, 1, 1))
    s = r.sequence()
    db.commit(Value(db.NUM, 2, 2))           # in the window
    other = Db.__new__(Db)
    other.conn = open_data_db(tmp_path / 'data.db')
    from panoptic.core.databases.layout3.writer import Writer
    other.writer = Writer(other.conn)
    real = Reader._touched_tag_cells
    wrote = []

    def write_in_the_middle(self, ch):
        if not wrote:
            # values, tag rows and dead rows are already read; structure and schema are not
            c = other.writer.commit('ui', 'bob', [Value(db.NUM, 3, 3), Value(db.NUM, 1, None),
                                                  Value(db.TAGS, 2, [db.A1]),
                                                  Update(PROPERTIES, db.TEXT, {'name': 'late'})])
            with write_transaction(other.conn) as (cur, seq):
                cur.execute("UPDATE instance_files SET file_id = NULL WHERE instance_id = 4")
                cur.execute("UPDATE instances SET sequence = ? WHERE id = 4", (seq,))
            wrote.append(c)
        return real(self, ch)

    monkeypatch.setattr(Reader, '_touched_tag_cells', write_in_the_middle)
    ch = r.changes_since(s)
    monkeypatch.undo()
    assert wrote
    assert ch.sequence == s + 1                 # the sequence of what was read
    assert [v[:3] for v in ch.values[INSTANCE_VALUES]] == [(db.NUM, 2, 2)]
    assert ch.dead_rows == [] and ch.tag_cells == {} and ch.instances == [] and ch.small == {}
    stamps = [t[4] for t in ch.dead_rows] + [v[3] for rows in ch.values.values() for v in rows]
    assert max(stamps) <= ch.sequence
    # the next catch-up, from the returned sequence, gets the write and nothing twice
    nxt = r.changes_since(ch.sequence)
    assert nxt.sequence == ch.sequence + 2
    assert sorted(v[:3] for v in nxt.values[INSTANCE_VALUES]) == [(db.NUM, 3, 3)]
    assert [t[:4] for t in nxt.dead_rows] == [(INSTANCE_VALUES, db.NUM, 1, 0)]
    assert nxt.tag_cells == {(INSTANCE_TAG_VALUES, db.TAGS, 2): [db.A1]}
    assert [i['id'] for i in nxt.instances] == [4]
    assert nxt.small['properties'][db.TEXT]['name'] == 'late'
    other.conn.close()


def test_snapshot_is_reentrant_and_stable(db, tmp_path):
    r = Reader(db.conn)
    other = open_data_db(tmp_path / 'data.db')
    from panoptic.core.databases.layout3.writer import Writer
    with r.snapshot() as seq:
        Writer(other).commit('ui', 'bob', [Value(db.NUM, 1, 5)])
        with r.snapshot() as inner:
            assert inner == seq
            assert r.load_column(db.NUM).ids == []
    assert r.load_column(db.NUM).ids == [1]
    other.close()


# ---------------------------------------------------------------------------------------------
# dead-cell erase

def test_erase_dead_cells_at_open_and_below_a_sequence(db):
    r = Reader(db.conn)
    db.set_num(1)
    db.set_num(None)
    mid = r.sequence()
    db.set_tags([db.A1])
    db.set_tags([])
    assert len(db.dead_rows()) == 2
    assert erase_dead_cells(db.conn, below=mid + 1) == 1
    assert [t[0] for t in db.dead_rows()] == [INSTANCE_TAG_VALUES]
    seq = r.sequence()
    assert erase_dead_cells(db.conn) == 1
    assert db.dead_rows() == [] and r.sequence() == seq      # not a data change: no sequence
    with r.snapshot():
        with pytest.raises(RuntimeError):
            erase_dead_cells(db.conn)


def test_tag_cells_of_a_dead_tag_stay_hidden(db):
    """`hidden_cells` reads the dead tags (`tags_dead`); with no dead tag in the property's list
    `load_column` adds no filter, and the column is the same."""
    db.set_mono(db.M1, instance=1)
    db.set_mono(db.M2, instance=2)
    db.set_tags([db.A1, db.A2], instance=1)
    r = Reader(db.conn)
    before = r.load_column(db.MONO), r.load_column(db.TAGS)
    db.delete(TAGS, db.A3)            # another list: MONO keeps its fast path
    assert (r.load_column(db.MONO).ids, r.load_column(db.MONO).values) == (before[0].ids, before[0].values)
    db.delete(TAGS, db.M1)
    db.delete(TAGS, db.A1)
    mono, tags = r.load_column(db.MONO), r.load_column(db.TAGS)
    assert (mono.ids, mono.values) == ([2], [db.M2])
    assert (tags.ids, tags.values) == ([1], [[db.A2]])
    db.undo()
    db.undo()
    assert r.load_column(db.MONO).values == before[0].values
    assert r.load_column(db.TAGS).values == before[1].values
