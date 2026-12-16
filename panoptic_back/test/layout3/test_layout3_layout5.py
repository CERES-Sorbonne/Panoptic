"""Layout 5 writer (sql-changes.md step 2): instance image lists, weighted tag rows and their type
changes, set properties, cell levels, and compaction of weights and subimages."""
import json
import math

import pytest

from layout3_harness import Db, SHA
from test_layout3_structure import add_sub, import_tree, SUB
from panoptic.core.databases.layout3 import codec, compaction
from panoptic.core.databases.layout3.codec import ValueTypeError
from panoptic.core.databases.layout3.errors import ConflictError, WriteError
from panoptic.core.databases.layout3.reader import Reader
from panoptic.core.databases.layout3.replay import result_rows
from panoptic.core.databases.layout3.table_ids import (
    SET_PROPERTY_IDS, SYSTEM_PROPERTY_IDS, SYSTEM_PROPERTY_ROWS,
    FILE_TAG_VALUES, FILES, INSTANCES, PROPERTIES, SUBIMAGES, SUBIMAGE_TAG_VALUES, TAGS, TAG_LISTS,
)
from panoptic.core.databases.layout3.writer import Delete, Image, Create, Update, Value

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
    return rows(db, "SELECT position, file_id, path_id FROM instance_files WHERE instance_id = ? "
                    "ORDER BY position", iid)


def log_of(db, commit_id):
    return sorted(rows(db, "SELECT table_id, k1, k2, k3, op, value, changes FROM entity_log "
                           "WHERE commit_id = ?", commit_id))


# ---------------------------------------------------------------------------------------------
# instances: an ordered image list, written whole

def test_instance_list_rewrite_undo_redo(db):
    assert images_of(db, 1) == [(0, 1, None)]
    seq = db.seq()
    c = db.commit(Update(INSTANCES, 1, {'files': [[2, None], [1, None], [3, None]]}))
    assert images_of(db, 1) == [(0, 2, None), (1, 1, None), (2, 3, None)]
    assert one(db, "SELECT sequence FROM instances WHERE id = 1") == seq + 1    # stamped
    assert db.tombstones(seq) == []                                             # no position tombstone
    (t, k1, _k2, _k3, op, _v, changes), = log_of(db, c.id)
    assert (t, k1, op) == (INSTANCES, 1, 2) and json.loads(changes) == {'files': [[2, None], [1, None], [3, None]]}
    db.commit(Update(INSTANCES, 1, {'files': [[3, None], [2, None]]}))          # remove and reorder
    assert images_of(db, 1) == [(0, 3, None), (1, 2, None)]
    db.check()
    db.undo()
    assert images_of(db, 1) == [(0, 2, None), (1, 1, None), (2, 3, None)]
    db.undo()
    assert images_of(db, 1) == [(0, 1, None)]
    db.redo()
    assert images_of(db, 1) == [(0, 2, None), (1, 1, None), (2, 3, None)]
    # the same list again changes nothing
    assert db.commit(Update(INSTANCES, 1, {'files': [[2, None], [1, None], [3, None]]})) is None
    # an empty list and an instance created with no list
    db.commit(Update(INSTANCES, 1, {'files': []}))
    assert images_of(db, 1) == []
    c = db.commit(Create(INSTANCES, -1, {'key': 'empty'}))
    assert images_of(db, c.new_ids[(INSTANCES, -1)]) == []


def test_an_instance_delete_takes_its_list_and_its_undo_brings_it_back(db):
    db.commit(Update(INSTANCES, 2, {'files': [[2, None], [5, None]]}))
    seq = db.seq()
    db.commit(Delete(INSTANCES, 2))
    assert images_of(db, 2) == [] and db.tombstones(seq) == [(INSTANCES, 2, 0, 0, seq + 1)]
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
    db.commit(Update(INSTANCES, 2, {'files': [[1, None], [2, None]]}))
    assert one(db, "SELECT count(*) FROM instance_files WHERE file_id = 1") == 2


def test_placeholders_in_a_list(db):
    h0, h1 = codec.hash_from_hex(H[0]), codec.hash_from_hex(SHA[0])
    c = db.commit(Image(h0, 1), Image(h1, 1), Create(INSTANCES, -1, {'files': [(h0, None), (h1, None)]}))
    iid, new = c.new_ids[(INSTANCES, -1)], c.image_ids[h0]
    assert images_of(db, iid) == [(0, new, None), (1, 1, None)]


def test_a_redo_naming_a_purged_image_leaves_it_out_of_the_list(db):
    """Replay order: the redo is not refused; the list leaves the purged image out until the
    purge is undone."""
    h = codec.hash_from_hex(H[1])
    img = db.writer.add_files([(h, 1)])[h]
    db.commit(Update(INSTANCES, 2, {'files': [[2, None], [img, None]]}), author='u2')
    db.undo('u2')
    db.writer.purge_files([img], author='u1')
    assert [c.author for c in db.redo('u2')] == ['u2']
    assert images_of(db, 2) == [(0, 2, None)]
    assert rows(db, "SELECT owner_table, owner_id, table_id, id FROM hidden_links") == \
        [(FILES, img, INSTANCES, 2)]
    db.check()
    db.undo('u1')                       # the purge: the image is back in the list
    assert images_of(db, 2) == [(0, 2, None), (1, img, None)]
    assert rows(db, "SELECT * FROM hidden_links") == []
    db.check()


def test_remove_files_deletes_an_instance_only_when_every_entry_is_among_the_files(db):
    _c, ids = import_tree(db, n=3)
    f1, f2, f3 = ids['file_paths']
    i1, i2, i3 = ids['files']
    both = db.commit(Create(INSTANCES, -1, {'files': [[i1, f1], [i2, f2]]})).new_ids[(INSTANCES, -1)]
    mixed = db.commit(Create(INSTANCES, -1, {'files': [[i1, f1], [i3, None]]})).new_ids[(INSTANCES, -1)]
    r = db.writer.remove_files(path_ids=[f1], author='u1')
    assert both not in r.instances and mixed not in r.instances and ids['instances'][0] in r.instances
    assert images_of(db, mixed) == [(0, i1, f1), (1, i3, None)]     # a hint to a deleted file stays
    db.undo()
    r = db.writer.remove_files(path_ids=[f1, f2], author='u1')
    assert both in r.instances and mixed not in r.instances
    # a key rename keeps a hint to a deleted file without refusing it
    assert db.commit(Update(INSTANCES, mixed, {'key': 'm'})) is not None


# ---------------------------------------------------------------------------------------------
# weighted tag rows (01 §3 notes, weighted tags)

def weighted(db, mode='file', list_id=None):
    c = db.commit(Create(PROPERTIES, -1, {'dtype': 'weighted_multi_tags', 'mode': mode, 'name': 'w',
                                       'tag_list_id': list_id or (db.LIST_I if mode == 'file' else db.LIST_A)}))
    return c.new_ids[(PROPERTIES, -1)]


def wrows(db, pid, table='file_tag_values', col='file_id'):
    return rows(db, f"SELECT {col}, tag_id, weight FROM {table} WHERE property_id = ? ORDER BY 1, 2", pid)


def test_weighted_rows_op_1_2_3_and_undo(db):
    w = weighted(db)
    c1 = db.commit(Value(w, 1, [(db.I1, 0.5), [db.I2, 1]]))
    assert wrows(db, w) == [(1, db.I1, 0.5), (1, db.I2, 1.0)]
    assert [(r[0], r[3], r[4], r[5]) for r in log_of(db, c1.id)] == [
        (FILE_TAG_VALUES, db.I1, 1, 0.5), (FILE_TAG_VALUES, db.I2, 1, 1.0)]
    c2 = db.commit(Value(w, 1, [(db.I1, 0.75), (db.I2, 1.0)]))               # a weight changes
    assert [(r[3], r[4], r[5]) for r in log_of(db, c2.id)] == [(db.I1, 2, 0.75)]
    c3 = db.commit(Value(w, 1, [(db.I1, 0.75)]))                             # a row goes
    assert [(r[3], r[4], r[5]) for r in log_of(db, c3.id)] == [(db.I2, 3, None)]
    assert wrows(db, w) == [(1, db.I1, 0.75)]
    db.check()
    db.undo()
    assert wrows(db, w) == [(1, db.I1, 0.75), (1, db.I2, 1.0)]
    db.undo()
    assert wrows(db, w) == [(1, db.I1, 0.5), (1, db.I2, 1.0)]
    db.check()
    db.redo()
    assert wrows(db, w) == [(1, db.I1, 0.75), (1, db.I2, 1.0)]
    assert db.commit(Value(w, 1, [(db.I1, 0.75), (db.I2, 1.0)])) is None     # nothing changes
    db.commit(Value(w, 1, None))
    assert wrows(db, w) == []
    db.undo()
    # at the subimage level and on instances
    _c, sub = add_sub(db)
    db.commit(Value(w, sub, [(db.I2, 0.125)], level=SUB))
    assert wrows(db, w, 'subimage_tag_values', 'subimage_id') == [(sub, db.I2, 0.125)]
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


def test_multi_tags_to_weighted_and_back_in_the_commit_of_the_type_change(db):
    db.commit(Value(db.IMG_TAGS, 1, [db.I1, db.I2]), Value(db.IMG_TAGS, 2, [db.I2]))
    _c, sub = add_sub(db)
    db.commit(Value(db.IMG_TAGS, sub, [db.I1], level=SUB))
    assert {r[2] for r in wrows(db, db.IMG_TAGS)} == {None}
    c = db.commit(Update(PROPERTIES, db.IMG_TAGS, {'dtype': 'weighted_multi_tags'}))
    assert wrows(db, db.IMG_TAGS) == [(1, db.I1, 1.0), (1, db.I2, 1.0), (2, db.I2, 1.0)]
    assert wrows(db, db.IMG_TAGS, 'subimage_tag_values', 'subimage_id') == [(sub, db.I1, 1.0)]
    log = log_of(db, c.id)
    assert sorted((r[0], r[4], r[5]) for r in log if r[0] != PROPERTIES) == sorted(
        [(FILE_TAG_VALUES, 2, 1.0)] * 3 + [(SUBIMAGE_TAG_VALUES, 2, 1.0)])
    db.commit(Value(db.IMG_TAGS, 1, [(db.I1, 0.3), (db.I2, 1.0)]))
    db.check()
    db.undo()
    db.undo()                                                              # the type change
    assert {r[2] for r in wrows(db, db.IMG_TAGS)} == {None}
    db.check()
    db.redo()
    db.redo()
    assert wrows(db, db.IMG_TAGS)[0] == (1, db.I1, 0.3)
    # back to multi_tags drops the weights (op 2 with a NULL value)
    c = db.commit(Update(PROPERTIES, db.IMG_TAGS, {'dtype': 'multi_tags'}))
    assert {r[5] for r in log_of(db, c.id) if r[0] != PROPERTIES} == {None}
    assert {r[2] for r in wrows(db, db.IMG_TAGS)} == {None}
    db.undo()
    assert wrows(db, db.IMG_TAGS)[0] == (1, db.I1, 0.3)
    # tag <-> weighted_multi_tags is refused (go through multi_tags)
    with pytest.raises(WriteError, match='cannot change'):
        db.commit(Update(PROPERTIES, db.IMG_MONO, {'dtype': 'weighted_multi_tags'}))
    with pytest.raises(WriteError, match='cannot change'):
        db.commit(Update(PROPERTIES, db.IMG_TAGS, {'dtype': 'tag'}))
    # tag <-> multi_tags still works
    db.commit(Value(db.MONO, 1, db.M1))
    db.commit(Update(PROPERTIES, db.MONO, {'dtype': 'multi_tags'}))
    assert db.tags(1, db.MONO) == [db.M1]
    db.undo()
    assert db.mono(1) == db.M1


def test_an_out_of_order_type_change_normalizes_the_weights(db):
    db.commit(Value(db.IMG_TAGS, 1, [db.I1]), author='u1')
    change = db.commit(Update(PROPERTIES, db.IMG_TAGS, {'dtype': 'weighted_multi_tags'}), author='u1')
    db.commit(Value(db.IMG_TAGS, 2, [(db.I2, 0.5)]), author='u2')
    db.flip(change, False)                       # back to multi_tags: u2's weight is dropped
    assert {r[2] for r in wrows(db, db.IMG_TAGS)} == {None}
    db.check()
    db.flip(change, True)
    assert wrows(db, db.IMG_TAGS) == [(1, db.I1, 1.0), (2, db.I2, 0.5)]


# ---------------------------------------------------------------------------------------------
# sets (01 §3 notes, sets): found by system_key, protected

def set_props(db):
    return {k: (pid, lst) for k, pid, lst in rows(
        db, "SELECT system_key, id, tag_list_id FROM properties WHERE system_key LIKE '%_sets'")}


def test_set_properties_are_protected(db):
    sets = set_props(db)
    assert set(sets) == {'instance_sets', 'file_sets', 'subimage_sets'}
    seq = db.seq()
    for key, (pid, lst) in sets.items():
        assert (pid, lst) == (SET_PROPERTY_IDS[key], SYSTEM_PROPERTY_ROWS[pid - 1].tag_list_id)
        for fields in ({'dtype': 'weighted_multi_tags'}, {'mode': 'instance' if key != 'instance_sets' else 'file'},
                       {'tag_list_id': db.LIST_A}, {'system_key': None}, {'system_key': 'x'}, {'name': 'Runs'}):
            with pytest.raises(WriteError, match='system rows'):
                db.commit(Update(PROPERTIES, pid, fields))
        with pytest.raises(WriteError, match='system rows'):
            db.commit(Delete(PROPERTIES, pid))
        with pytest.raises(WriteError, match='system rows'):
            db.commit(Delete(TAG_LISTS, lst))
        with pytest.raises(WriteError, match='system rows'):
            db.commit(Update(TAG_LISTS, lst, {'name': 'x'}))
    with pytest.raises(WriteError, match='system property'):
        db.commit(Create(PROPERTIES, -1, {'dtype': 'multi_tags', 'mode': 'file', 'system_key': 'file_sets'}))
    with pytest.raises(WriteError, match='system property'):
        db.commit(Update(PROPERTIES, db.NUM, {'system_key': 'instance_sets'}))
    with pytest.raises(WriteError, match='system property'):
        db.commit(Create(PROPERTIES, -1, {'dtype': 'number', 'mode': 'file', 'system_key': 'width'}))
    # a no-op re-send of a system row is not a change
    p = SYSTEM_PROPERTY_ROWS[0]
    db.commit(Update(PROPERTIES, p.id, {'name': p.name, 'dtype': p.dtype}))
    assert db.seq() == seq


def test_sets_are_tags_and_memberships_are_tag_rows(db):
    sets = set_props(db)
    (ip, il), (mp, ml), (sp, sl) = sets['instance_sets'], sets['file_sets'], sets['subimage_sets']
    c = db.commit(Create(TAGS, -1, {'list_id': ml, 'value': 'run 1'}), Create(TAGS, -2, {'list_id': sl, 'value': 'faces'}),
                  Create(TAGS, -3, {'list_id': il, 'value': 'train'}))
    run, faces, train = (c.new_ids[(TAGS, -i)] for i in (1, 2, 3))
    _c, sub = add_sub(db)
    db.commit(Value(mp, 1, [run]), Value(mp, 2, [run]), Value(sp, sub, [faces], level=SUB),
              Value(ip, 4, [train]))
    assert rows(db, "SELECT file_id, weight FROM file_tag_values WHERE tag_id = ? AND property_id = ? "
                    "ORDER BY file_id", run, mp) == [(1, None), (2, None)]
    assert rows(db, "SELECT subimage_id FROM subimage_tag_values WHERE property_id = ?", sp) == [(sub,)]
    # deleting a set hides its memberships (they stay, 01 §3 hidden rows); its undo shows them
    db.commit(Delete(TAGS, run))
    assert Reader(db.conn).set_members('file_sets', run, direct=True) == []
    assert one(db, "SELECT count(*) FROM file_tag_values WHERE property_id = ?", mp) == 2
    db.undo()
    assert one(db, "SELECT count(*) FROM file_tag_values WHERE property_id = ?", mp) == 2
    # levels: image_sets on images only, subimage_sets on subimages only
    with pytest.raises(WriteError, match='file cells only'):
        db.commit(Value(mp, sub, [run], level=SUB))
    with pytest.raises(WriteError, match='subimage cells only'):
        db.commit(Value(sp, 1, [faces]))
    with pytest.raises(WriteError, match='no .subimage. cells'):
        db.commit(Value(ip, sub, [train], level=SUB))
    with pytest.raises(ValueTypeError):
        db.commit(Value(mp, 1, [(run, 0.5)]))                                # sets carry no weight


def test_image_system_properties_take_image_cells_only(db):
    width = SYSTEM_PROPERTY_IDS['width']   # created with the file (step 7)
    _c, sub = add_sub(db)
    db.commit(Value(width, 1, 640))
    with pytest.raises(WriteError, match='file cells only'):
        db.commit(Value(width, sub, 64, level=SUB))
    # a plain image property takes both levels
    db.commit(Value(db.DATE, 1, '2024-01-01'), Value(db.DATE, sub, '2024-01-02', level=SUB))


# ---------------------------------------------------------------------------------------------
# compaction of weights, subimages and instance lists (01 §7 rule 11)

def test_compaction_folds_weights_subimages_and_lists(db, tmp_path):
    w = weighted(db)
    db.commit(Value(w, 1, [(db.I1, 0.5), (db.I2, 0.25)]))
    db.commit(Value(w, 1, [(db.I1, 0.75)]))
    _c, sub = add_sub(db)
    _c, gone = add_sub(db, image=2)
    db.commit(Value(w, sub, [(db.I2, 0.125)], level=SUB), Value(db.IMG_TAGS, sub, [db.I1], level=SUB))
    db.commit(Delete(SUBIMAGES, gone))
    db.commit(Update(INSTANCES, 3, {'files': [[3, None], [4, None]]}))
    db.commit(Update(INSTANCES, 3, {'files': [[4, None], [3, None]]}))
    h = db.commit_ids()[-1]
    db.commit(Value(w, 1, [(db.I1, 0.0)]), author='u2')                     # above H
    before = result_rows(db.conn)
    compaction.compact(db.conn, h)
    assert result_rows(db.conn) == before
    assert rows(db, "SELECT k1, k2, k3, commit_id, op, value FROM entity_log WHERE table_id = 5 AND k1 = ? "
                    "ORDER BY commit_id", w) == [(w, 1, db.I1, 0, 1, 0.75), (w, 1, db.I1, db.commit_ids()[-1], 2, 0.0)]
    assert rows(db, "SELECT k1, k2, k3, op, value FROM entity_log WHERE table_id = 7") == sorted(
        [(w, sub, db.I2, 1, 0.125), (db.IMG_TAGS, sub, db.I1, 1, None)])
    # the deleted subimage stays as a marker (op 3) until `erase_deleted`
    assert rows(db, "SELECT k1, k2, commit_id, op FROM entity_log WHERE table_id = 8") == [(1, sub, 0, 1), (2, gone, 0, 3)]
    assert json.loads(one(db, "SELECT changes FROM entity_log WHERE table_id = 10 AND k1 = 3")) == {
        'key': '3', 'files': [[4, None], [3, None]]}
    db.undo('u2')
    assert wrows(db, w) == [(1, db.I1, 0.75)]


# ---------------------------------------------------------------------------------------------
# set tree (01 §3 notes, sets: one parent at most)

def _sets(db, list_id, *names):
    c = db.commit(*(Create(TAGS, -i, {'list_id': list_id, 'value': n}) for i, n in enumerate(names, 1)))
    return [c.new_ids[(TAGS, -i)] for i in range(1, len(names) + 1)]


def test_a_set_has_one_parent_of_its_own_list_and_no_cycle(db):
    sets = set_props(db)
    ml, sl = sets['file_sets'][1], sets['subimage_sets'][1]
    a, b, c = _sets(db, ml, 'a', 'b', 'c')
    (other,) = _sets(db, sl, 'other')
    db.commit(Update(TAGS, b, {'parents': [a]}), Update(TAGS, c, {'parents': [b]}))
    seq = db.seq()
    with pytest.raises(ConflictError, match='one parent at most'):
        db.commit(Update(TAGS, c, {'parents': [a, b]}))
    with pytest.raises(ConflictError, match='one parent at most'):
        db.commit(Create(TAGS, -1, {'list_id': ml, 'value': 'd', 'parents': [a, b]}))
    with pytest.raises(WriteError, match='in another tag list'):
        db.commit(Update(TAGS, c, {'parents': [other]}))
    with pytest.raises(WriteError, match='in another tag list'):
        db.commit(Update(TAGS, c, {'parents': [db.A1]}))
    with pytest.raises(ConflictError, match='under itself'):
        db.commit(Update(TAGS, a, {'parents': [c]}))
    with pytest.raises(WriteError, match='its own parent'):
        db.commit(Update(TAGS, a, {'parents': [a]}))
    assert db.seq() == seq
    # a normal tag list keeps several parents
    db.commit(Update(TAGS, db.A3, {'parents': [db.A1, db.A2]}))


def test_an_undo_or_redo_that_makes_a_set_cycle_cuts_it_by_lowest_id(db):
    """The cycle rule (01 §3 notes): an undo or redo that closes a cycle is not refused; the
    lowest id keeps its link, the link closing the cycle is cut until the cycle opens."""
    ml = set_props(db)['file_sets'][1]
    a, b = _sets(db, ml, 'a', 'b')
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


def test_set_members_include_sub_sets(db):
    mp, ml = set_props(db)['file_sets']
    a, b, c = _sets(db, ml, 'a', 'b', 'c')
    db.commit(Update(TAGS, b, {'parents': [a]}), Update(TAGS, c, {'parents': [b]}))
    db.commit(Value(mp, 1, [a]), Value(mp, 2, [b]), Value(mp, 3, [b, c]), Value(mp, 4, [c]))
    r = Reader(db.conn)
    assert r.set_members('file_sets', a) == [1, 2, 3, 4]
    assert r.set_members('file_sets', a, direct=True) == [1]
    assert r.set_members('file_sets', b) == [2, 3, 4]
    assert r.set_members('file_sets', c, direct=True) == [3, 4]


def test_tag_row_edits_are_decided_in_the_transaction(db):
    from panoptic.core.databases.layout3.writer import TagRow
    mp, ml = set_props(db)['file_sets']
    (a,) = _sets(db, ml, 'a')
    db.commit(Value(mp, 1, [a]))
    c = db.commit(TagRow(mp, 1, a), TagRow(mp, 2, a))                # 1 already in: skipped
    assert [(r[1], r[2], r[3], r[4]) for r in log_of(db, c.id)] == [(mp, 2, a, 1)]
    assert db.commit(TagRow(mp, 3, a, add=False)) is None            # absent: nothing
    c = db.commit(TagRow(mp, 1, a, add=False))
    assert [(r[2], r[4]) for r in log_of(db, c.id)] == [(1, 3)]
    # after a whole-cell write in the same commit, the edit applies to that cell
    db.commit(Value(mp, 3, []), TagRow(mp, 3, a))
    assert rows(db, "SELECT file_id FROM file_tag_values WHERE property_id = ? ORDER BY file_id", mp) == [(2,), (3,)]
    with pytest.raises(WriteError, match='multi_tags'):
        db.commit(TagRow(db.IMG_MONO, 1, db.I1))
    db.undo()
    assert rows(db, "SELECT file_id FROM file_tag_values WHERE property_id = ?", mp) == [(2,)]
