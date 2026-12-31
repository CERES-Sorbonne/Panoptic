"""Zones: a cell is the whole list of the zones of a content, each with weighted labels."""
import pytest

from harness import Db
from panoptic.panoptic_databases.data import codec, compaction
from panoptic.panoptic_databases.data.codec import ValueTypeError
from panoptic.panoptic_databases.data.errors import WriteError
from panoptic.panoptic_databases.data.reader import Reader
from panoptic.panoptic_databases.data.table_ids import CONTENT_VALUES, CONTENTS, PROPERTIES, TAG_LISTS, TAGS
from panoptic.panoptic_databases.data.writer import Create, Delete, Restore, AddTags, Value

BOX, BOX2 = (0, 0, 100, 200), (5, 5, 50, 50)


@pytest.fixture
def db(tmp_path):
    d = Db(tmp_path / 'data.db')
    c = d.commit(Create(PROPERTIES, -1, {'dtype': 'zones', 'mode': 'content', 'name': 'found', 'tag_list_id': d.LIST_I}),
                 author=None)
    d.Z = c.new_ids[(PROPERTIES, -1)]
    yield d
    d.check()
    d.close()


def zones(db, content=1):
    col = Reader(db.conn).load_column(db.Z, rows=[content])
    return col.values[0] if col.ids else None


def labels(db):
    return db.conn.execute("SELECT content_id, position, tag_id, weight FROM zone_labels ORDER BY 1, 2, 3").fetchall()


def test_a_cell_is_a_list_of_zones(db):
    polygon = [0, 0, 100, 0, 50, 200]
    db.commit(Value(db.Z, 1, [[*BOX, None, [[db.I1, .95], (db.I2, 1)]], [*BOX, polygon, []]]))
    assert zones(db) == [[*BOX, None, [[db.I1, .95], [db.I2, 1.0]]], [*BOX, polygon, []]]
    assert labels(db) == [(1, 0, db.I1, .95), (1, 0, db.I2, 1.0)]
    assert Reader(db.conn).zones_labelled(db.Z, db.I1, .9) == [(1, 0, .95)]
    assert Reader(db.conn).zones_labelled(db.Z, db.I1, .96) == []


def test_the_order_given_is_kept_and_gives_the_positions(db):
    a, b, c = ([n, 0, 9, 9, None, [[db.I1, .5]]] for n in range(3))
    db.commit(Value(db.Z, 1, [c, a, b]))
    assert zones(db) == [c, a, b] and [r[1] for r in labels(db)] == [0, 1, 2]
    db.commit(Value(db.Z, 1, [b, [*BOX, None, []], c]))
    assert zones(db) == [b, [*BOX, None, []], c] and [r[1] for r in labels(db)] == [0, 2]
    db.undo()
    assert zones(db) == [c, a, b]
    db.commit(Value(db.Z, 1, []))
    assert zones(db) is None and labels(db) == []


def test_every_commit_can_be_switched(db):
    a = db.commit(Value(db.Z, 1, [[*BOX, None, [[db.I1, .5]]]]))
    b = db.commit(Value(db.Z, 1, [*zones(db), [*BOX2, None, [[db.I2, .6]]]]))
    both = zones(db)
    for commit, on, expected in ((a, False, both), (b, False, None), (a, True, both[:1]), (b, True, both)):
        db.writer.set_commit_active(commit.id, on)
        assert zones(db) == expected
        assert [r[1:] for r in labels(db)] == [(n, *label) for n, z in enumerate(expected or []) for label in z[5]]
        db.check()


@pytest.mark.parametrize('cell', [
    'x', [[*BOX, None]], [[0, 0, 10001, 5, None, []]], [[*BOX, [0, 0, 5, 5], []]],
    [[*BOX, None, [[1, 1.5]]]], [[*BOX, None, [1]]], [[0, *BOX, None, []]], [[None, *BOX, None, []]],
    [[True, 0, 100, 200, None, []]], [[*BOX, None, []], [*BOX, None, [[1, .5]]]],
])
def test_a_wrong_cell_is_refused(db, cell):
    with pytest.raises(ValueTypeError):
        db.commit(Value(db.Z, 1, cell))


def test_the_property_and_the_tags_are_checked(db):
    for fields in ({'mode': 'instance', 'tag_list_id': db.LIST_I}, {'mode': 'content'}):
        with pytest.raises(WriteError):
            db.commit(Create(PROPERTIES, -1, {'dtype': 'zones', 'name': 'x', **fields}))
    with pytest.raises(ValueTypeError, match='tag list'):   # a tag of another list
        db.commit(Value(db.Z, 1, [[*BOX, None, [[db.A1, .5]]]]))
    with pytest.raises(WriteError):
        db.commit(AddTags(db.Z, 1, [db.I1]))


def test_a_deleted_tag_hides_its_labels(db):
    db.commit(Value(db.Z, 1, [[*BOX, None, [[db.I1, .5], [db.I2, .6]]]]))
    r = Reader(db.conn)
    db.commit(Delete(TAGS, db.I1))
    assert zones(db) == [[*BOX, None, [[db.I2, .6]]]] and r.zones_labelled(db.Z, db.I1) == []
    seq = r.sequence()
    db.undo()
    whole = [[*BOX, None, [[db.I1, .5], [db.I2, .6]]]]
    assert zones(db) == whole
    assert [row[:3] for row in r.changes_since(seq).values[CONTENT_VALUES]] == [(db.Z, 1, whole)]


@pytest.mark.parametrize('compacted', [False, True])
def test_an_erased_tag_leaves_every_list(db, compacted):
    db.commit(Value(db.Z, 1, [[*BOX, None, [[db.I1, .5], [db.I2, .6]]]]))
    last = db.commit(Value(db.Z, 1, [[*BOX2, None, [[db.I1, .7]]]]))
    db.commit(Delete(TAGS, db.I1))
    if compacted:
        compaction.compact(db.conn, last.id - 1)
    compaction.erase(db.conn)
    assert zones(db) == [[*BOX2, None, []]]       # the zone stays
    assert db.I1 not in [r[2] for r in labels(db)]
    db.commit(Create(TAGS, db.I1, {'list_id': db.LIST_I, 'value': 'new'}))
    db.writer.set_commit_active(last.id, False)
    assert zones(db) == [[*BOX, None, [[db.I2, .6]]]]   # the new tag gets nothing of the old one


@pytest.mark.parametrize('table, name', [(CONTENTS, 'content'), (PROPERTIES, 'Z'), (TAG_LISTS, 'LIST_I')])
def test_zones_follow_their_owners(db, table, name):
    db.commit(Value(db.Z, 1, [[*BOX, None, [[db.I1, .5]]]]))
    before = zones(db), labels(db)
    db.commit(Delete(table, 1 if name == 'content' else getattr(db, name)))
    assert Reader(db.conn).zones_labelled(db.Z, db.I1) == []
    db.check()
    db.undo()
    assert (zones(db), labels(db)) == before
    db.redo()
    compaction.erase(db.conn)
    assert labels(db) == [] and db.conn.execute(
        "SELECT count(*) FROM entity_log WHERE table_id = ? AND k1 = ?", (CONTENT_VALUES, db.Z)).fetchone() == (0,)


def test_a_tag_that_comes_back_does_not_send_the_cells_of_a_deleted_property(db):
    db.commit(Value(db.Z, 1, [[*BOX, None, [[db.I1, .5]]]]))
    db.commit(Delete(PROPERTIES, db.Z), Delete(TAGS, db.I1))
    seq = Reader(db.conn).sequence()
    db.commit(Restore(TAGS, db.I1))
    assert Reader(db.conn).changes_since(seq).values[CONTENT_VALUES] == []


def test_the_text_that_is_stored(db):
    """Never to change: it is in the files."""
    assert codec.encode_zones([[*BOX, None, [[7, .5]]]]) == '[[0,0,100,200,null,[[7,0.5]]]]'
