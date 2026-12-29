"""Instance lists, weighted tags, system properties, tag loops, and what a delete takes with it."""
import json
import math

import pytest

from harness import Db, SHA, Content, add_contents
from test_structure import add_sub, import_tree
from panoptic_db.data import codec
from panoptic_db.data import compaction
from panoptic_db.data.codec import ValueTypeError
from panoptic_db.data.errors import WriteError
from panoptic_db.data.replay import result_rows
from panoptic_db.data.table_ids import (
    SYSTEM_PROPERTY_ROWS, SYSTEM_PROPERTY_IDS,
    CONTENT_TAG_VALUES, CONTENTS, FILES, INSTANCES, PROPERTIES, TAGS,
)
from panoptic_db.data.writer import Delete, Create, Update, Value

H = ['%040x' % (0xdef000 + i) for i in range(10)]


@pytest.fixture
def db(tmp_path):
    d = Db(tmp_path / 'data.db')
    yield d
    d.check()
    d.close()


def rows(db, sql, *params):
    return db.conn.execute(sql, params).fetchall()


def one(db, sql, *params):
    r = db.conn.execute(sql, params).fetchone()
    return None if r is None else r[0]


def images_of(db, iid):
    return rows(db, "SELECT position, content_id FROM instance_contents WHERE instance_id = ? "
                    "ORDER BY position", iid)


def log_of(db, commit_id):
    return sorted(rows(db, "SELECT table_id, k1, k2, k3, op, value, changes FROM entity_log "
                           "WHERE commit_id = ?", commit_id))


# instances: ordered content lists

def test_instance_list_rewrite_undo_redo(db):
    assert images_of(db, 1) == [(0, 1)]
    seq = db.seq()
    c = db.commit(Update(INSTANCES, 1, {'contents': [2, 1, 3]}))
    assert images_of(db, 1) == [(0, 2), (1, 1), (2, 3)]
    assert one(db, "SELECT sequence FROM instances WHERE id = 1") == seq + 1
    assert db.dead_rows(seq) == []  # no row per position
    (t, k1, _k2, _k3, op, _v, changes), = log_of(db, c.id)
    assert (t, k1, op) == (INSTANCES, 1, 2) and json.loads(changes) == {'contents': [2, 1, 3]}
    db.commit(Update(INSTANCES, 1, {'contents': [3, 2]}))          # remove and reorder
    assert images_of(db, 1) == [(0, 3), (1, 2)]
    db.check()
    db.undo()
    assert images_of(db, 1) == [(0, 2), (1, 1), (2, 3)]
    db.undo()
    assert images_of(db, 1) == [(0, 1)]
    db.redo()
    assert images_of(db, 1) == [(0, 2), (1, 1), (2, 3)]
    # the same list again is still a commit
    assert db.commit(Update(INSTANCES, 1, {'contents': [2, 1, 3]})) is not None
    # an empty list, and an instance created with none
    db.commit(Update(INSTANCES, 1, {'contents': []}))
    assert images_of(db, 1) == []
    c = db.commit(Create(INSTANCES, -1, {}))
    assert images_of(db, c.new_ids[(INSTANCES, -1)]) == []


def test_an_instance_delete_takes_its_list_and_its_undo_brings_it_back(db):
    db.commit(Update(INSTANCES, 2, {'contents': [2, 5]}))
    seq = db.seq()
    db.commit(Delete(INSTANCES, 2))
    assert images_of(db, 2) == [] and db.dead_rows(seq) == [(INSTANCES, 2, 0, 0, seq + 1)]
    db.undo()
    assert images_of(db, 2) == [(0, 2), (1, 5)]


def test_an_image_is_once_per_instance_and_lists_are_checked(db):
    seq = db.seq()
    for bad in ([1, 1], [1, 999], [0], [None], 'x', ['a']):
        with pytest.raises(WriteError) as e:
            db.writer.commit('ui', 'u1', [Update(INSTANCES, 1, {'contents': bad})])
        assert 'unknown field' not in str(e.value)
    assert db.seq() == seq
    # a content can be in any number of instances
    db.commit(Update(INSTANCES, 2, {'contents': [1, 2]}))
    assert one(db, "SELECT count(*) FROM instance_contents WHERE content_id = 1") == 2


def test_placeholders_in_a_list(db):
    h0, h1 = codec.hash_from_hex(H[0]), codec.hash_from_hex(SHA[0])
    c = db.commit(Content(h0), Content(h1), Create(INSTANCES, -1, {'contents': [h0, h1]}))
    iid, new = c.new_ids[(INSTANCES, -1)], c.new_ids[(CONTENTS, h0)]
    assert images_of(db, iid) == [(0, new), (1, 1)]


def test_a_redo_naming_a_deleted_content_leaves_it_out_of_the_list(db):
    """The deleted content is left out of the list until its delete is undone."""
    h = codec.hash_from_hex(H[1])
    img = add_contents(db.writer, [h])[h]
    db.commit(Update(INSTANCES, 2, {'contents': [2, img]}), author='u2')
    db.undo('u2')
    db.remove(contents=[img], author='u1')
    assert [c.author for c in db.redo('u2')] == ['u2']
    assert images_of(db, 2) == [(0, 2)]
    assert rows(db, "SELECT owner_table, owner_id, table_id, id FROM hidden_links") == \
        [(CONTENTS, img, INSTANCES, 2)]
    db.check()
    db.undo('u1')  # the delete
    assert images_of(db, 2) == [(0, 2), (1, img)]
    assert rows(db, "SELECT * FROM hidden_links") == []
    db.check()


def test_a_deleted_file_changes_no_instance(db):
    _c, ids = import_tree(db, n=3)
    f1 = ids['files'][0]
    c1, c2, _c3 = ids['contents']
    both = db.commit(Create(INSTANCES, -1, {'contents': [c1, c2]})).new_ids[(INSTANCES, -1)]
    r = db.remove(files=[f1], author='u1')
    assert r.instances == [] and r.contents == []
    assert images_of(db, both) == [(0, c1), (1, c2)]
    assert db.commit(Update(INSTANCES, both, {'contents': [c2, c1]})) is not None


# weighted tags

def weighted(db, mode='content', list_id=None):
    c = db.commit(Create(PROPERTIES, -1, {'dtype': 'weighted_multi_tags', 'mode': mode, 'name': 'w',
                                       'tag_list_id': list_id or (db.LIST_I if mode == 'content' else db.LIST_A)}))
    return c.new_ids[(PROPERTIES, -1)]


def wrows(db, pid, table='content_tag_values', col='content_id'):
    return rows(db, f"SELECT {col}, tag_id, weight FROM {table} WHERE deleted = 0 AND property_id = ? ORDER BY 1, 2", pid)


def test_weighted_rows_and_undo(db):
    w = weighted(db)
    c1 = db.commit(Value(w, 1, [(db.I1, 0.5), [db.I2, 1]]))
    assert wrows(db, w) == [(1, db.I1, 0.5), (1, db.I2, 1.0)]
    assert [(r[0], r[3], r[4], r[5]) for r in log_of(db, c1.id)] == [
        (CONTENT_TAG_VALUES, db.I1, 1, 0.5), (CONTENT_TAG_VALUES, db.I2, 1, 1.0)]
    c2 = db.commit(Value(w, 1, [(db.I1, 0.75), (db.I2, 1.0)]))               # a weight changes
    # every tag of the list is logged with its weight, changed or not
    assert [(r[3], r[4], r[5]) for r in log_of(db, c2.id)] == [(0, 4, None), (db.I1, 1, 0.75), (db.I2, 1, 1.0)]
    c3 = db.commit(Value(w, 1, [(db.I1, 0.75)]))  # a tag goes
    assert [(r[3], r[4], r[5]) for r in log_of(db, c3.id)] == [(0, 4, None), (db.I1, 1, 0.75)]
    assert wrows(db, w) == [(1, db.I1, 0.75)]
    db.check()
    db.undo()
    assert wrows(db, w) == [(1, db.I1, 0.75), (1, db.I2, 1.0)]
    db.undo()
    assert wrows(db, w) == [(1, db.I1, 0.5), (1, db.I2, 1.0)]
    db.check()
    db.redo()
    assert wrows(db, w) == [(1, db.I1, 0.75), (1, db.I2, 1.0)]
    assert db.commit(Value(w, 1, [(db.I1, 0.75), (db.I2, 1.0)])) is not None
    db.commit(Value(w, 1, None))
    assert wrows(db, w) == []
    db.undo()
    # on subcontents and on instances
    _c, sub = add_sub(db)
    db.commit(Value(w, sub, [(db.I2, 0.125)]))
    assert [r for r in wrows(db, w) if r[0] == sub] == [(sub, db.I2, 0.125)]
    wi = weighted(db, mode='instance')
    db.commit(Value(wi, 3, [(db.A3, 0.0)]))
    assert wrows(db, wi, 'instance_tag_values', 'instance_id') == [(3, db.A3, 0.0)]


def test_weights_are_checked(db):
    w = weighted(db)
    seq = db.seq()
    for bad in ([(db.I1, 1.5)], [(db.I1, -0.1)], [(db.I1, math.nan)], [(db.I1, None)], [db.I1],
                [(db.I1, True)], [(db.I1, 0.5), (db.I1, 0.6)], [(db.A1, 0.5)], 'x'):
        with pytest.raises(ValueTypeError):
            db.commit(Value(w, 1, bad))
    with pytest.raises(ValueTypeError, match='no weight'):
        db.commit(Value(db.IMG_TAGS, 1, [(db.I1, 0.5)]))  # multi_tags take no weight
    assert db.seq() == seq

# system properties

def test_system_properties_are_protected(db):
    pid = SYSTEM_PROPERTY_IDS['width']
    seq = db.seq()
    for fields in ({'dtype': 'text'}, {'mode': 'instance'}, {'writer': None}, {'name': 'w'}):
        with pytest.raises(WriteError, match='system rows'):
            db.commit(Update(PROPERTIES, pid, fields))
    with pytest.raises(WriteError, match='system rows'):
        db.commit(Delete(PROPERTIES, pid))
    # sending the same values again writes nothing
    p = SYSTEM_PROPERTY_ROWS[0]
    db.commit(Update(PROPERTIES, p.id, {'name': p.name, 'dtype': p.dtype}))
    assert db.seq() == seq


def test_a_subcontent_has_no_built_in_value(db):
    width = SYSTEM_PROPERTY_IDS['width']
    _c, sub = add_sub(db)
    db.commit(Value(width, 1, 640), source='system')
    with pytest.raises(WriteError, match='subcontent'):
        db.commit(Value(width, sub, 64), source='system')
    # another property takes both
    db.commit(Value(db.DATE, 1, '2024-01-01'), Value(db.DATE, sub, '2024-01-02'))


# compaction

def test_compaction_folds_weights_subcontents_and_lists(db, tmp_path):
    w = weighted(db)
    db.commit(Value(w, 1, [(db.I1, 0.5), (db.I2, 0.25)]))
    db.commit(Value(w, 1, [(db.I1, 0.75)]))
    _c, sub = add_sub(db)
    _c, gone = add_sub(db, parent=2)
    db.commit(Value(w, sub, [(db.I2, 0.125)]), Value(db.IMG_TAGS, sub, [db.I1]))
    db.commit(Delete(CONTENTS, gone))
    db.commit(Update(INSTANCES, 3, {'contents': [3, 4]}))
    db.commit(Update(INSTANCES, 3, {'contents': [4, 3]}))
    h = db.commit_ids()[-1]
    db.commit(Value(w, 1, [(db.I1, 0.0)]), author='u2')  # above H
    before = result_rows(db.conn)
    compaction.compact(db.conn, h)
    assert result_rows(db.conn) == before
    assert rows(db, "SELECT k1, k2, k3, commit_id <= ?, op, value FROM entity_log WHERE table_id = 5 AND k1 = ? "
                    "AND k2 = 1 ORDER BY commit_id, k3", h, w) == [
                        (w, 1, db.I1, 1, 1, 0.75), (w, 1, 0, 0, 4, None), (w, 1, db.I1, 0, 1, 0.0)]
    assert rows(db, "SELECT k1, k2, k3, op, value FROM entity_log WHERE table_id = 5 AND k2 = ?", sub) == sorted(
        [(w, sub, db.I2, 1, 0.125), (db.IMG_TAGS, sub, db.I1, 1, None)])
    # the deleted subcontent keeps a marker
    assert rows(db, "SELECT k1, commit_id <= ?, op FROM entity_log WHERE table_id = 14 AND k1 IN (?, ?) ORDER BY k1",
                h, sub, gone) == [(sub, 1, 1), (gone, 1, 3)]
    assert json.loads(one(db, "SELECT changes FROM entity_log WHERE table_id = 10 AND k1 = 3")) == {
        'contents': [4, 3]}
    db.undo('u2')
    assert wrows(db, w) == [(1, db.I1, 0.75), (sub, db.I2, 0.125)]


# tag parents

def _tags(db, list_id, *names):
    c = db.commit(*(Create(TAGS, -i, {'list_id': list_id, 'value': n}) for i, n in enumerate(names, 1)))
    return [c.new_ids[(TAGS, -i)] for i in range(1, len(names) + 1)]


def test_an_undo_or_redo_that_makes_a_tag_cycle_cuts_it_by_lowest_id(db):
    """Not refused: the lowest id keeps its link, and the link that closes the loop is cut until the
    loop opens."""
    a, b = _tags(db, db.LIST_I, 'a', 'b')
    assert a < b

    def parents(t):
        return json.loads(one(db, "SELECT parents FROM tags WHERE id = ?", t) or '[]')

    db.commit(Update(TAGS, b, {'parents': [a]}), author='u1')
    db.commit(Update(TAGS, b, {'parents': []}), author='u1')            # b back to the root
    db.commit(Update(TAGS, a, {'parents': [b]}), author='u2')           # a under b
    db.undo('u1')  # b under a again: a loop
    assert (parents(a), parents(b)) == ([b], [])                     # a keeps its link
    db.check()
    db.undo('u2')                                                    # a back to the root
    assert (parents(a), parents(b)) == ([], [a])                     # b's link is back
    db.check()
    # the same with a redo
    db.commit(Update(TAGS, b, {'parents': []}), author='u1')
    db.commit(Update(TAGS, b, {'parents': [a]}), author='u1')
    db.undo('u1')
    db.commit(Update(TAGS, a, {'parents': [b]}), author='u2')
    db.redo('u1')
    assert (parents(a), parents(b)) == ([b], [])
    db.check()


def test_tag_row_edits_are_decided_in_the_transaction(db):
    from panoptic_db.data.writer import TagRow
    mp = db.IMG_TAGS
    (a,) = _tags(db, db.LIST_I, 'a')
    db.commit(Value(mp, 1, [a]))
    c = db.commit(TagRow(mp, 1, a), TagRow(mp, 2, a))  # already there: logged again
    assert [(r[1], r[2], r[3], r[4]) for r in log_of(db, c.id)] == [(mp, 1, a, 1), (mp, 2, a, 1)]
    c = db.commit(TagRow(mp, 3, a, add=False))  # absent: logged as removed
    assert [(r[2], r[4]) for r in log_of(db, c.id)] == [(3, 3)]
    c = db.commit(TagRow(mp, 1, a, add=False))
    assert [(r[2], r[4]) for r in log_of(db, c.id)] == [(1, 3)]
    # an edit applies after a whole-cell write of the same commit
    db.commit(Value(mp, 3, []), TagRow(mp, 3, a))
    assert rows(db, "SELECT content_id FROM content_tag_values WHERE deleted = 0 AND property_id = ? ORDER BY content_id", mp) == [(2,), (3,)]
    with pytest.raises(WriteError, match='multi_tags'):
        db.commit(TagRow(db.IMG_MONO, 1, db.I1))
    db.undo()
    assert rows(db, "SELECT content_id FROM content_tag_values WHERE deleted = 0 AND property_id = ?", mp) == [(2,)]


# what a content or file delete takes with it

def _uses(db, content_id, instances):
    return (rows(db, "SELECT id, deleted FROM contents WHERE id = ?", content_id),
            rows(db, "SELECT id, deleted FROM files WHERE content_id = ? ORDER BY id", content_id),
            [(i, one(db, "SELECT deleted FROM instances WHERE id = ?", i), images_of(db, i))
             for i in instances])


def test_a_content_delete_keeps_its_instances_even_with_no_content_left(db):
    db.commit(Update(INSTANCES, 2, {'contents': [2, 5]}))
    db.set_num(7, instance=5)
    before = _uses(db, 5, [2, 5])
    d = db.commit(Delete(CONTENTS, 5))
    assert log_of(db, d.id) == [(CONTENTS, 5, 0, 0, 3, None, None)]  # nothing else is deleted
    assert images_of(db, 2) == [(0, 2)]
    assert one(db, "SELECT deleted FROM instances WHERE id = 5") == 0 and images_of(db, 5) == []
    assert db.num(5) == 7
    assert one(db, "SELECT deleted FROM contents WHERE id = 5") == 1
    db.undo()
    assert _uses(db, 5, [2, 5]) == before
    db.redo()
    assert compaction.erase(db.conn).content_ids == (5,)  # the erase keeps it too
    assert images_of(db, 2) == [(0, 2)]
    assert one(db, "SELECT deleted FROM instances WHERE id = 5") == 0 and db.num(5) == 7


def test_a_content_delete_hides_its_files(db):
    _c, ids = import_tree(db, n=2)
    content, file = ids['contents'][0], ids['files'][0]
    before = _uses(db, content, ids['instances'])
    db.remove(contents=[content], author='u1')
    assert _uses(db, content, ids['instances'])[1] == [(file, 1)]
    assert one(db, "SELECT deleted FROM instances WHERE id = ?", ids['instances'][0]) == 0
    db.undo('u1')
    assert _uses(db, content, ids['instances']) == before


def test_a_file_delete_keeps_its_content_and_instances_when_no_file_is_left(db):
    """The content is known and keeps its values, with no file."""
    _c, ids = import_tree(db, n=2)
    c1, f1, i1 = ids['contents'][0], ids['files'][0], ids['instances'][0]
    db.commit(Value(db.DATE, c1, '2024-01-01'))
    d = db.remove(files=[f1], author='u1')
    assert log_of(db, d.commit.id) == [(FILES, f1, 0, 0, 3, None, None)]
    compaction.erase(db.conn)
    assert one(db, "SELECT count(*) FROM files WHERE id = ?", f1) == 0
    assert one(db, "SELECT deleted FROM contents WHERE id = ?", c1) == 0
    assert db.value(db.DATE, c1) == codec.parse_date('2024-01-01')
    assert images_of(db, i1) == [(0, c1)]


def test_a_commit_cannot_use_a_content_it_deletes(db):
    _c, ids = import_tree(db, n=2)
    for w in (Update(INSTANCES, 2, {'contents': [2, 5]}),
              Create(INSTANCES, -1, {'contents': [5]}),
              Create(FILES, -1, {'folder_id': ids['root'], 'content_id': 5, 'name': 'x.jpg'})):
        with pytest.raises(WriteError):
            db.commit(w, Delete(CONTENTS, 5))


def test_a_value_on_a_row_the_commit_deletes_is_refused(db):
    for value in (3, None):
        with pytest.raises(WriteError, match='not alive'):
            db.commit(Delete(INSTANCES, 5), Value(db.NUM, 5, value), Value(db.NUM, 4, 7))
    assert one(db, "SELECT deleted FROM instances WHERE id = 5") == 0
    assert db.num(4) is None
    with pytest.raises(WriteError, match='not alive'):
        db.commit(Delete(CONTENTS, 5), Value(db.DATE, 5, '2024-05-03'))


def test_a_value_on_a_subcontent_of_a_content_the_commit_deletes_is_refused(db):
    zone = {'parent_id': 5, 'x0': 0, 'y0': 0, 'x1': 5000, 'y1': 5000}
    sub = db.commit(Create(CONTENTS, -1, zone)).new_ids[(CONTENTS, -1)]
    with pytest.raises(WriteError, match='not alive'):
        db.commit(Delete(CONTENTS, 5), Value(db.DATE, sub, '2024-05-03'))
    db.commit(Delete(CONTENTS, 4), Value(db.DATE, sub, '2024-05-03'))   # another content: accepted