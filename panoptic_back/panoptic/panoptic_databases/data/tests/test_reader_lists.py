"""Reader: instance lists, subcontents and weighted tags."""
import pytest

from harness import Db
from test_structure import add_sub
from panoptic.panoptic_databases.data.reader import Reader, ReaderError
from panoptic.panoptic_databases.data.table_ids import (
    CONTENT_TAG_VALUES, CONTENT_VALUES, CONTENTS, INSTANCES, PROPERTIES,
)
from panoptic.panoptic_databases.data.writer import Delete, Create, Update, Value


@pytest.fixture
def db(tmp_path):
    d = Db(tmp_path / 'data.db')
    yield d
    d.close()


def weighted(db, mode='content'):
    c = db.commit(Create(PROPERTIES, -1, {'dtype': 'weighted_multi_tags', 'mode': mode, 'name': 'w',
                                       'tag_list_id': db.LIST_I if mode == 'content' else db.LIST_A}))
    return c.new_ids[(PROPERTIES, -1)]


# instance lists

def test_instance_lists_and_their_re_read_after_a_change(db):
    r = Reader(db.conn)
    db.commit(Update(INSTANCES, 2, {'contents': [5, 2, 7]}))
    assert r.instance_contents([2]).lists() == {2: [5, 2, 7]}
    s = r.sequence()
    db.commit(Update(INSTANCES, 2, {'contents': [7, 5]}))     # reorder and remove
    ch = r.changes_since(s)
    assert [i['id'] for i in ch.instances] == [2]
    assert ch.instance_lists == {2: [7, 5]}                # the whole list, in order
    # a deleted instance loses its list; its undo brings it back
    s = r.sequence()
    db.delete(INSTANCES, 2)
    assert r.changes_since(s).instance_lists == {2: None}
    s = r.sequence()
    db.undo()
    assert r.changes_since(s).instance_lists == {2: [7, 5]}


# subcontents

def test_subcontent_rows_columns_and_deltas(db):
    r = Reader(db.conn)
    _c, s1 = add_sub(db, parent=1, info={'label': 'face', 'n': [1, None]})
    _c, s2 = add_sub(db, parent=1, coords=(10, 10, 20, 20), polygon=[10, 10, 20, 10, 15, 20])
    _c, s3 = add_sub(db, parent=3)
    assert [x['id'] for x in r.subcontents(parent_ids=[1])] == [s1, s2]
    assert r.subcontents(ids=[s3])[0] | {'sequence': 0} == {
        'id': s3, 'parent_id': 3, 'info': None, 'x0': 0, 'y0': 0, 'x1': 100, 'y1': 200,
        'polygon': None, 'sequence': 0}
    assert r.subcontents(ids=[s2])[0]['polygon'] == [10, 10, 20, 10, 15, 20]
    assert r.subcontents(ids=[s1])[0]['info'] == {'label': 'face', 'n': [1, None]}
    s = r.sequence()
    db.commit(Value(db.DATE, s1, '2024-01-01T00:00:00.000Z'), Value(db.DATE, 1, '2020-01-01T00:00:00.000Z'),
              Value(db.IMG_TAGS, s2, [db.I1, db.I2]))
    assert r.load_column(db.DATE).ids == [1, s1]
    assert r.load_column(db.DATE, roots_only=True).ids == [1]
    assert r.load_column(db.IMG_TAGS).values == [[db.I1, db.I2]]
    assert r.load_column(db.IMG_TAGS, roots_only=True).ids == []
    assert r.tag_counts(db.IMG_TAGS) == {db.I1: 1, db.I2: 1} and r.tag_counts(db.IMG_TAGS, roots_only=True) == {}
    with pytest.raises(ReaderError):
        r.load_column(db.NUM, roots_only=True)                             # instance property
    ch = r.changes_since(s)
    assert sorted(v[:2] for v in ch.values[CONTENT_VALUES]) == [(db.DATE, 1), (db.DATE, s1)]
    assert ch.tag_cells == {(CONTENT_TAG_VALUES, db.IMG_TAGS, s2): [db.I1, db.I2]}
    assert ch.subcontents == []
    s = r.sequence()
    _c, s4 = add_sub(db, parent=2)
    db.commit(Delete(CONTENTS, s3))
    ch = r.changes_since(s)
    assert [x['id'] for x in ch.subcontents] == [s4]
    assert [t[:3] for t in ch.dead_rows] == [(CONTENTS, s3, 0)]
    # a deleted parent takes its subcontents
    s = r.sequence()
    db.commit(Delete(CONTENTS, 1))
    assert sorted(t[1] for t in r.changes_since(s).dead_rows) == [1, s1, s2]
    assert [x['id'] for x in r.subcontents()] == [s4]


# weighted columns

def test_weighted_load_and_delta(db):
    r = Reader(db.conn)
    w = weighted(db)
    db.commit(Value(w, 1, [(db.I1, 0.25), (db.I2, 1.0)]), Value(w, 3, [(db.I2, 0.5)]))
    col = r.load_column(w)
    assert (col.ids, col.values) == ([1, 3], [[(db.I1, 0.25), (db.I2, 1.0)], [(db.I2, 0.5)]])
    db.conn.execute("UPDATE content_tag_values SET weight = 3.0 WHERE property_id = ? AND content_id = 3", (w,))
    col = r.load_column(w, count_skipped=True)
    assert (col.ids, col.skipped) == ([1], 1)                             # a bad weight is no value
    assert r.load_column(db.IMG_TAGS).values == []
    s = r.sequence()
    db.commit(Value(w, 1, [(db.I1, 0.75)]))  # I1 changed, I2 removed
    ch = r.changes_since(s)
    assert [x[:4] for x in ch.tag_rows[CONTENT_TAG_VALUES]] == [(w, 1, db.I1, 0.75)]
    assert ch.tag_cells == {(CONTENT_TAG_VALUES, w, 1): [(db.I1, 0.75)]}
    db.commit(Value(db.IMG_TAGS, 2, [db.I1]))
    assert r.changes_since(s + 1).tag_rows[CONTENT_TAG_VALUES][0][3] is None  # multi_tags: no weight


# tag members

def test_tag_members_are_one_covering_range(db):
    for table, col in (('content_tag_values', 'content_id'), ('instance_tag_values', 'instance_id')):
        plan = ' '.join(row[3] for row in db.conn.execute(
            f"EXPLAIN QUERY PLAN SELECT {col} FROM {table} WHERE tag_id = ? AND property_id = ? AND deleted = 0",
            (db.I1, db.IMG_TAGS)))
        assert f'{table} USING COVERING INDEX {table}_tag (tag_id=? AND property_id=?)' in plan, plan
