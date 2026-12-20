"""Writer: instance content lists, weighted tag rows, system properties, cell levels, and compaction of weights and subcontents."""
import json
import math

import pytest

from layout3_harness import Db, SHA, Content, add_contents
from test_layout3_structure import add_sub, import_tree, SUB
from panoptic.core.databases.layout3 import codec, compaction
from panoptic.core.databases.layout3.codec import ValueTypeError
from panoptic.core.databases.layout3.errors import WriteError
from panoptic.core.databases.layout3.replay import result_rows
from panoptic.core.databases.layout3.table_ids import (
    SYSTEM_PROPERTY_IDS, SYSTEM_PROPERTY_ROWS,
    CONTENT_TAG_VALUES, CONTENTS, FILES, INSTANCES, PROPERTIES, TAGS,
)
from panoptic.core.databases.layout3.writer import Delete, Create, Update, Value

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
    return rows(db, "SELECT position, content_id, file_id FROM instance_files WHERE instance_id = ? "
                    "ORDER BY position", iid)


def log_of(db, commit_id):
    return sorted(rows(db, "SELECT table_id, k1, k2, k3, op, value, changes FROM entity_log "
                           "WHERE commit_id = ?", commit_id))


# ---------------------------------------------------------------------------------------------
# instances: an ordered image list, written whole

def test_instance_list_rewrite_undo_redo(db):
    assert images_of(db, 1) == [(0, 1, None)]
    seq = db.seq()
    c = db.commit(Update(INSTANCES, 1, {'contents': [[2, None], [1, None], [3, None]]}))
    assert images_of(db, 1) == [(0, 2, None), (1, 1, None), (2, 3, None)]
    assert one(db, "SELECT sequence FROM instances WHERE id = 1") == seq + 1    # stamped
    assert db.dead_rows(seq) == []                                             # no position dead row
    (t, k1, _k2, _k3, op, _v, changes), = log_of(db, c.id)
    assert (t, k1, op) == (INSTANCES, 1, 2) and json.loads(changes) == {'contents': [[2, None], [1, None], [3, None]]}
    db.commit(Update(INSTANCES, 1, {'contents': [[3, None], [2, None]]}))          # remove and reorder
    assert images_of(db, 1) == [(0, 3, None), (1, 2, None)]
    db.check()
    db.undo()
    assert images_of(db, 1) == [(0, 2, None), (1, 1, None), (2, 3, None)]
    db.undo()
    assert images_of(db, 1) == [(0, 1, None)]
    db.redo()
    assert images_of(db, 1) == [(0, 2, None), (1, 1, None), (2, 3, None)]
    # the same list again is a commit: the update asserts it (intent, not diff)
    assert db.commit(Update(INSTANCES, 1, {'contents': [[2, None], [1, None], [3, None]]})) is not None
    # an empty list and an instance created with no list
    db.commit(Update(INSTANCES, 1, {'contents': []}))
    assert images_of(db, 1) == []
    c = db.commit(Create(INSTANCES, -1, {'key': 'empty'}))
    assert images_of(db, c.new_ids[(INSTANCES, -1)]) == []


def test_an_instance_delete_takes_its_list_and_its_undo_brings_it_back(db):
    db.commit(Update(INSTANCES, 2, {'contents': [[2, None], [5, None]]}))
    seq = db.seq()
    db.commit(Delete(INSTANCES, 2))
    assert images_of(db, 2) == [] and db.dead_rows(seq) == [(INSTANCES, 2, 0, 0, seq + 1)]
    db.undo()
    assert images_of(db, 2) == [(0, 2, None), (1, 5, None)]


def test_an_image_is_once_per_instance_and_lists_are_checked(db):
    seq = db.seq()
    for bad in ([[1, None], [1, None]], [[1, None], [999, None]], [[1, 999]], [[0, None]],
                [1], [[1, None, 3]], 'x', [['a', None]]):
        with pytest.raises(WriteError):
            db.commit(Update(INSTANCES, 1, {'files': bad}))
    assert db.seq() == seq
    # an image in any number of instances
    db.commit(Update(INSTANCES, 2, {'contents': [[1, None], [2, None]]}))
    assert one(db, "SELECT count(*) FROM instance_files WHERE content_id = 1") == 2


def test_placeholders_in_a_list(db):
    h0, h1 = codec.hash_from_hex(H[0]), codec.hash_from_hex(SHA[0])
    c = db.commit(Content(h0, 1), Content(h1, 1), Create(INSTANCES, -1, {'contents': [(h0, None), (h1, None)]}))
    iid, new = c.new_ids[(INSTANCES, -1)], c.new_ids[(CONTENTS, h0)]
    assert images_of(db, iid) == [(0, new, None), (1, 1, None)]


def test_a_redo_naming_a_deleted_content_leaves_it_out_of_the_list(db):
    """Replay order: the redo is not refused; the list leaves the deleted content out until the
    delete is undone."""
    h = codec.hash_from_hex(H[1])
    img = add_contents(db.writer, [(h, 1)])[h]
    db.commit(Update(INSTANCES, 2, {'contents': [[2, None], [img, None]]}), author='u2')
    db.undo('u2')
    db.writer.delete_contents([img], author='u1')
    assert [c.author for c in db.redo('u2')] == ['u2']
    assert images_of(db, 2) == [(0, 2, None)]
    assert rows(db, "SELECT owner_table, owner_id, table_id, id FROM hidden_links") == \
        [(CONTENTS, img, INSTANCES, 2)]
    db.check()
    db.undo('u1')                       # the delete: the image is back in the list
    assert images_of(db, 2) == [(0, 2, None), (1, img, None)]
    assert rows(db, "SELECT * FROM hidden_links") == []
    db.check()


def test_a_file_delete_keeps_instances_while_its_content_has_another_file(db):
    """A deleted file whose content keeps another file touches no instance: the entries keep
    their content and a hint to the deleted file. The last file takes the content with it."""
    _c, ids = import_tree(db, n=3)
    f1, f2, _f3 = ids['files']
    c1, c2, _c3 = ids['contents']
    dup = db.commit(Create(FILES, -1, {'folder_id': ids['root'], 'content_id': c1, 'name': 'dup.jpg',
                                       'size': 101, 'mtime': 1})).new_ids[(FILES, -1)]
    both = db.commit(Create(INSTANCES, -1, {'contents': [[c1, f1], [c2, f2]]})).new_ids[(INSTANCES, -1)]
    r = db.writer.remove_files(file_ids=[f1], author='u1')
    assert r.instances == [] and r.contents == []
    assert images_of(db, both) == [(0, c1, f1), (1, c2, f2)]     # a hint to a deleted file stays
    # a key rename keeps a hint to a deleted file without refusing it
    assert db.commit(Update(INSTANCES, both, {'key': 'm'})) is not None
    db.undo()
    db.undo()
    r = db.writer.remove_files(file_ids=[f1, dup], author='u1')
    assert r.contents == [c1] and r.instances == [ids['instances'][0]]
    assert images_of(db, both) == [(0, c2, f2)]


# ---------------------------------------------------------------------------------------------
# weighted tag rows (layout §3 notes, weighted tags)

def weighted(db, mode='file', list_id=None):
    c = db.commit(Create(PROPERTIES, -1, {'dtype': 'weighted_multi_tags', 'mode': mode, 'name': 'w',
                                       'tag_list_id': list_id or (db.LIST_I if mode == 'file' else db.LIST_A)}))
    return c.new_ids[(PROPERTIES, -1)]


def wrows(db, pid, table='content_tag_values', col='content_id'):
    return rows(db, f"SELECT {col}, tag_id, weight FROM {table} WHERE deleted = 0 AND property_id = ? ORDER BY 1, 2", pid)


def test_weighted_rows_op_1_3_and_undo(db):
    w = weighted(db)
    c1 = db.commit(Value(w, 1, [(db.I1, 0.5), [db.I2, 1]]))
    assert wrows(db, w) == [(1, db.I1, 0.5), (1, db.I2, 1.0)]
    assert [(r[0], r[3], r[4], r[5]) for r in log_of(db, c1.id)] == [
        (CONTENT_TAG_VALUES, db.I1, 1, 0.5), (CONTENT_TAG_VALUES, db.I2, 1, 1.0)]
    c2 = db.commit(Value(w, 1, [(db.I1, 0.75), (db.I2, 1.0)]))               # a weight changes
    # every row of the list is asserted with its weight (op 1), changed or not
    assert [(r[3], r[4], r[5]) for r in log_of(db, c2.id)] == [(db.I1, 1, 0.75), (db.I2, 1, 1.0)]
    c3 = db.commit(Value(w, 1, [(db.I1, 0.75)]))                             # a row goes
    assert [(r[3], r[4], r[5]) for r in log_of(db, c3.id)] == [(db.I1, 1, 0.75), (db.I2, 3, None)]
    assert wrows(db, w) == [(1, db.I1, 0.75)]
    db.check()
    db.undo()
    assert wrows(db, w) == [(1, db.I1, 0.75), (1, db.I2, 1.0)]
    db.undo()
    assert wrows(db, w) == [(1, db.I1, 0.5), (1, db.I2, 1.0)]
    db.check()
    db.redo()
    assert wrows(db, w) == [(1, db.I1, 0.75), (1, db.I2, 1.0)]
    assert db.commit(Value(w, 1, [(db.I1, 0.75), (db.I2, 1.0)])) is not None  # asserted again
    db.commit(Value(w, 1, None))
    assert wrows(db, w) == []
    db.undo()
    # at the subcontent level and on instances
    _c, sub = add_sub(db)
    db.commit(Value(w, sub, [(db.I2, 0.125)], level=SUB))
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
        db.commit(Value(db.IMG_TAGS, 1, [(db.I1, 0.5)]))                     # multi_tags: no weight
    assert db.seq() == seq

# ---------------------------------------------------------------------------------------------
# system properties (layout §3 notes, reserved system ids): protected

def test_system_properties_are_protected(db):
    pid = SYSTEM_PROPERTY_IDS['width']
    seq = db.seq()
    for fields in ({'dtype': 'text'}, {'mode': 'instance'}, {'system_key': None},
                   {'system_key': 'x'}, {'name': 'w'}):
        with pytest.raises(WriteError, match='system rows'):
            db.commit(Update(PROPERTIES, pid, fields))
    with pytest.raises(WriteError, match='system rows'):
        db.commit(Delete(PROPERTIES, pid))
    with pytest.raises(WriteError, match='set once, at creation'):
        db.commit(Update(PROPERTIES, db.NUM, {'system_key': 'width'}))
    with pytest.raises(WriteError, match='system property'):
        db.commit(Create(PROPERTIES, -1, {'dtype': 'number', 'mode': 'file', 'system_key': 'width'}))
    # a no-op re-send of a system row is not a change
    p = SYSTEM_PROPERTY_ROWS[0]
    db.commit(Update(PROPERTIES, p.id, {'name': p.name, 'dtype': p.dtype}))
    assert db.seq() == seq


def test_image_system_properties_take_image_cells_only(db):
    width = SYSTEM_PROPERTY_IDS['width']   # created with the file
    _c, sub = add_sub(db)
    db.commit(Value(width, 1, 640))
    with pytest.raises(WriteError):
        db.commit(Value(width, sub, 64, level=SUB))
    with pytest.raises(WriteError):
        db.commit(Value(width, sub, 64))                    # whatever the level given
    # a plain image property takes both levels
    db.commit(Value(db.DATE, 1, '2024-01-01'), Value(db.DATE, sub, '2024-01-02', level=SUB))


# ---------------------------------------------------------------------------------------------
# compaction of weights, subcontents and instance lists (layout §7 rule 11)

def test_compaction_folds_weights_subcontents_and_lists(db, tmp_path):
    w = weighted(db)
    db.commit(Value(w, 1, [(db.I1, 0.5), (db.I2, 0.25)]))
    db.commit(Value(w, 1, [(db.I1, 0.75)]))
    _c, sub = add_sub(db)
    _c, gone = add_sub(db, parent=2)
    db.commit(Value(w, sub, [(db.I2, 0.125)], level=SUB), Value(db.IMG_TAGS, sub, [db.I1], level=SUB))
    db.commit(Delete(CONTENTS, gone))
    db.commit(Update(INSTANCES, 3, {'contents': [[3, None], [4, None]]}))
    db.commit(Update(INSTANCES, 3, {'contents': [[4, None], [3, None]]}))
    h = db.commit_ids()[-1]
    db.commit(Value(w, 1, [(db.I1, 0.0)]), author='u2')                     # above H
    before = result_rows(db.conn)
    compaction.compact(db.conn, h)
    assert result_rows(db.conn) == before
    assert rows(db, "SELECT k1, k2, k3, commit_id <= ?, op, value FROM entity_log WHERE table_id = 5 AND k1 = ? "
                    "AND k2 = 1 ORDER BY commit_id", h, w) == [(w, 1, db.I1, 1, 1, 0.75), (w, 1, db.I1, 0, 1, 0.0)]   # asserted: op 1
    assert rows(db, "SELECT k1, k2, k3, op, value FROM entity_log WHERE table_id = 5 AND k2 = ?", sub) == sorted(
        [(w, sub, db.I2, 1, 0.125), (db.IMG_TAGS, sub, db.I1, 1, None)])
    # the deleted subcontent stays as a marker (op 3) until `erase_deleted`
    assert rows(db, "SELECT k1, commit_id <= ?, op FROM entity_log WHERE table_id = 14 AND k1 IN (?, ?) ORDER BY k1",
                h, sub, gone) == [(sub, 1, 1), (gone, 1, 3)]
    assert json.loads(one(db, "SELECT changes FROM entity_log WHERE table_id = 10 AND k1 = 3")) == {
        'key': '3', 'contents': [[4, None], [3, None]]}
    db.undo('u2')
    assert wrows(db, w) == [(1, db.I1, 0.75), (sub, db.I2, 0.125)]


# ---------------------------------------------------------------------------------------------
# tag tree (layout §3 notes, tag cycles)

def _tags(db, list_id, *names):
    c = db.commit(*(Create(TAGS, -i, {'list_id': list_id, 'value': n}) for i, n in enumerate(names, 1)))
    return [c.new_ids[(TAGS, -i)] for i in range(1, len(names) + 1)]


def test_an_undo_or_redo_that_makes_a_tag_cycle_cuts_it_by_lowest_id(db):
    """The cycle rule (layout §3 notes): an undo or redo that closes a cycle is not refused; the
    lowest id keeps its link, the link closing the cycle is cut until the cycle opens."""
    a, b = _tags(db, db.LIST_I, 'a', 'b')
    assert a < b

    def parents(t):
        return json.loads(one(db, "SELECT parents FROM tags WHERE id = ?", t) or '[]')

    db.commit(Update(TAGS, b, {'parents': [a]}), author='u1')
    db.commit(Update(TAGS, b, {'parents': []}), author='u1')            # b back to the root
    db.commit(Update(TAGS, a, {'parents': [b]}), author='u2')           # a under b
    db.undo('u1')                                                    # b under a again: a cycle
    assert (parents(a), parents(b)) == ([b], [])                     # a keeps its link
    db.check()
    db.undo('u2')                                                    # a back to the root
    assert (parents(a), parents(b)) == ([], [a])                     # b's link is back
    db.check()
    # redo: u1 moves b under a, undoes it, u2 moves a under b, u1 redoes
    db.commit(Update(TAGS, b, {'parents': []}), author='u1')
    db.commit(Update(TAGS, b, {'parents': [a]}), author='u1')
    db.undo('u1')
    db.commit(Update(TAGS, a, {'parents': [b]}), author='u2')
    db.redo('u1')
    assert (parents(a), parents(b)) == ([b], [])
    db.check()


def test_tag_row_edits_are_decided_in_the_transaction(db):
    from panoptic.core.databases.layout3.writer import TagRow
    mp = db.IMG_TAGS
    (a,) = _tags(db, db.LIST_I, 'a')
    db.commit(Value(mp, 1, [a]))
    c = db.commit(TagRow(mp, 1, a), TagRow(mp, 2, a))                # 1 already in: asserted
    assert [(r[1], r[2], r[3], r[4]) for r in log_of(db, c.id)] == [(mp, 1, a, 1), (mp, 2, a, 1)]
    c = db.commit(TagRow(mp, 3, a, add=False))                       # absent: asserted removed
    assert [(r[2], r[4]) for r in log_of(db, c.id)] == [(3, 3)]
    c = db.commit(TagRow(mp, 1, a, add=False))
    assert [(r[2], r[4]) for r in log_of(db, c.id)] == [(1, 3)]
    # after a whole-cell write in the same commit, the edit applies to that cell
    db.commit(Value(mp, 3, []), TagRow(mp, 3, a))
    assert rows(db, "SELECT content_id FROM content_tag_values WHERE deleted = 0 AND property_id = ? ORDER BY content_id", mp) == [(2,), (3,)]
    with pytest.raises(WriteError, match='multi_tags'):
        db.commit(TagRow(db.IMG_MONO, 1, db.I1))
    db.undo()
    assert rows(db, "SELECT content_id FROM content_tag_values WHERE deleted = 0 AND property_id = ?", mp) == [(2,)]


# --- a delete is never refused: what uses a deleted content follows it -------------------------

def _uses(db, content_id, instances):
    return (rows(db, "SELECT id, deleted FROM contents WHERE id = ?", content_id),
            rows(db, "SELECT id, deleted FROM files WHERE content_id = ? ORDER BY id", content_id),
            [(i, one(db, "SELECT deleted FROM instances WHERE id = ?", i), images_of(db, i))
             for i in instances])


def test_a_content_delete_leaves_its_instances_and_an_empty_one_is_deleted(db):
    db.commit(Update(INSTANCES, 2, {'contents': [[2, None], [5, None]]}))
    before = _uses(db, 5, [2, 5])
    db.commit(Delete(CONTENTS, 5))
    assert images_of(db, 2) == [(0, 2, None)]
    assert one(db, "SELECT deleted FROM instances WHERE id = 5") == 1 and images_of(db, 5) == []
    assert one(db, "SELECT deleted FROM contents WHERE id = 5") == 1
    db.undo()
    assert _uses(db, 5, [2, 5]) == before
    db.redo()
    assert images_of(db, 2) == [(0, 2, None)] and one(db, "SELECT deleted FROM instances WHERE id = 5") == 1


def test_a_content_delete_takes_its_files(db):
    _c, ids = import_tree(db, n=2)
    content, file = ids['contents'][0], ids['files'][0]
    before = _uses(db, content, ids['instances'])
    db.writer.remove(contents=[content], author='u1')
    assert _uses(db, content, ids['instances'])[1] == [(file, 1)]
    assert one(db, "SELECT deleted FROM instances WHERE id = ?", ids['instances'][0]) == 1
    db.undo()
    assert _uses(db, content, ids['instances']) == before


def test_a_file_delete_deletes_its_content_when_no_file_is_left_even_in_an_instance(db):
    _c, ids = import_tree(db, n=2)
    (c1, c2), (f1, f2), (i1, i2) = ids['contents'], ids['files'], ids['instances']
    db.commit(Update(INSTANCES, i2, {'contents': [[c2, f2], [c1, f1]]}))
    before = _uses(db, c1, [i1, i2])
    db.writer.remove(files=[f1], author='u1')
    assert one(db, "SELECT deleted FROM contents WHERE id = ?", c1) == 1
    assert one(db, "SELECT deleted FROM instances WHERE id = ?", i1) == 1
    assert images_of(db, i2) == [(0, c2, f2)]
    db.undo()
    assert _uses(db, c1, [i1, i2]) == before


def test_a_content_written_into_an_instance_and_deleted_in_one_commit_is_left_out(db):
    db.commit(Update(INSTANCES, 2, {'contents': [[2, None], [5, None]]}), Delete(CONTENTS, 5))
    assert images_of(db, 2) == [(0, 2, None)]


def test_a_file_pointed_to_another_content_takes_the_content_it_leaves(db):
    _c, ids = import_tree(db, n=2)
    (c1, c2), (f1, _f2), (i1, _i2) = ids['contents'], ids['files'], ids['instances']
    db.commit(Update(FILES, f1, {'content_id': c2}))
    assert one(db, "SELECT deleted FROM contents WHERE id = ?", c1) == 1
    assert one(db, "SELECT deleted FROM instances WHERE id = ?", i1) == 1
    db.undo()
    assert one(db, "SELECT content_id FROM files WHERE id = ?", f1) == c1
    assert one(db, "SELECT deleted FROM contents WHERE id = ?", c1) == 0


def test_a_value_on_a_row_the_commit_deletes_is_dropped(db):
    c = db.commit(Delete(CONTENTS, 5), Value(db.NUM, 5, 3), Value(db.NUM, 4, 7))
    assert one(db, "SELECT deleted FROM instances WHERE id = 5") == 1
    assert db.num(4) == 7
    assert one(db, "SELECT count(*) FROM entity_log WHERE commit_id = ? AND table_id = 1 AND k2 = 5",
               c.id) == 0
