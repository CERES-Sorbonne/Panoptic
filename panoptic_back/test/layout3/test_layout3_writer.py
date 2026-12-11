"""Layout 3 writer: commits, entity_log, resolver, deletes, tombstones, sequences, groups, ids,
type checks (layout3_plan.md step 3).

Includes the semantics of the former v2 data DB tests for the logged entities, ported to the
layout 3 writer (structural entities, compaction and file values are step 4 or gone).
"""
import json
import random

import pytest

from layout3_harness import Db
from panoptic.core.databases.layout3.codec import ValueTypeError
from panoptic.core.databases.layout3.schema import now_ms, open_data_db
from panoptic.core.databases.layout3.table_ids import (
    IMAGE_VALUES, INSTANCE_TAG_VALUES, INSTANCE_VALUES, PROPERTIES,
    PROPERTY_GROUPS, TAGS, TAG_LISTS,
)
from panoptic.core.databases.layout3.writer import Delete, Row, Value, WriteError, Writer

RESULT_TABLES = ('tag_lists', 'property_groups', 'properties', 'tags', 'instance_values',
                 'image_values', 'instance_tag_values', 'image_tag_values', 'tombstones')


@pytest.fixture
def db(tmp_path):
    d = Db(tmp_path / 'data.db')
    yield d
    d.check()
    d.close()


def log_rows(db, commit_id):
    return sorted(tuple(r) for r in db.conn.execute(
        "SELECT table_id, k1, k2, k3, op, value, changes FROM entity_log WHERE commit_id = ?",
        (commit_id,)))


def new_prop(db, dtype='text', mode='instance', author='u1', **fields):
    c = db.commit(Row(PROPERTIES, -1, {'dtype': dtype, 'mode': mode, 'name': 'p', **fields}),
                  author=author)
    return c, c.new_ids[(PROPERTIES, -1)]


# ---------------------------------------------------------------------------------------------
# commits and log rows

def test_commit_row(db):
    before = now_ms()
    c = db.set_num(1, author='alice')
    row = db.conn.execute("SELECT * FROM commits WHERE id = ?", (c.id,)).fetchone()
    assert row[:3] == (c.id, None, 'ui')
    assert before <= row[3] <= now_ms()          # UTC unix ms
    assert row[4:] == (1, 1, 1, 'alice')         # active, redoable, undoable, author


def test_value_log_rows_are_native_and_every_set_is_op_1(db):
    c1 = db.commit(Value(db.NUM, 1, 5), Value(db.TEXT, 1, 'héllo'), Value(db.DATE, 7, '2024-05-03'))
    assert log_rows(db, c1.id) == sorted([
        (INSTANCE_VALUES, db.NUM, 1, 0, 1, 5, None),
        (INSTANCE_VALUES, db.TEXT, 1, 0, 1, 'héllo', None),
        (IMAGE_VALUES, db.DATE, 7, 0, 1, 1714694400000, None),
    ])
    c2 = db.commit(Value(db.NUM, 1, 6.5), Value(db.TEXT, 1, None))
    assert log_rows(db, c2.id) == sorted([
        (INSTANCE_VALUES, db.NUM, 1, 0, 1, 6.5, None),     # a set on an alive cell: still op 1
        (INSTANCE_VALUES, db.TEXT, 1, 0, 3, None, None),   # None deletes
    ])
    assert db.value(db.DATE, 7) == 1714694400000


def test_multi_tags_log_rows_carry_the_tag_in_k3(db):
    c1 = db.set_tags([db.A1, db.A2])
    c2 = db.set_tags([db.A2, db.A3])
    assert log_rows(db, c1.id) == [(INSTANCE_TAG_VALUES, db.TAGS, 1, db.A1, 1, None, None),
                                   (INSTANCE_TAG_VALUES, db.TAGS, 1, db.A2, 1, None, None)]
    assert log_rows(db, c2.id) == [(INSTANCE_TAG_VALUES, db.TAGS, 1, db.A1, 3, None, None),
                                   (INSTANCE_TAG_VALUES, db.TAGS, 1, db.A3, 1, None, None)]


def test_schema_rows_log_partial_diffs_without_id(db):
    c1 = db.commit(Row(TAGS, -1, {'list_id': db.LIST_A, 'value': 'x', 'color': None,
                                  'parents': [db.A1]}))
    tag = c1.new_ids[(TAGS, -1)]
    # op 1: the non-NULL fields given, `id` not repeated (it is k1); parents a JSON array
    assert log_rows(db, c1.id) == [(TAGS, tag, 0, 0, 1, None,
                                    json.dumps({'list_id': db.LIST_A, 'value': 'x',
                                                'parents': [db.A1]}, separators=(',', ':')))]
    c2 = db.commit(Row(TAGS, tag, {'list_id': db.LIST_A, 'value': 'x', 'color': 4,
                                   'parents': [db.A1, db.A2]}))
    # op 2: only what differs, parents whole
    assert log_rows(db, c2.id) == [(TAGS, tag, 0, 0, 2, None,
                                    json.dumps({'color': 4, 'parents': [db.A1, db.A2]},
                                               separators=(',', ':')))]
    c3 = db.delete(TAGS, tag)
    assert log_rows(db, c3.id) == [(TAGS, tag, 0, 0, 3, None, None)]
    db.undo()
    assert db.row('tags', tag)[1:4] == (db.LIST_A, f'[{db.A1},{db.A2}]', 'x')


# ---------------------------------------------------------------------------------------------
# the resolver (ported from the v2 data DB tests)

def test_property_cycle_with_undo(db):
    _, pid = new_prop(db, name='color')
    c2 = db.rename_prop('color_renamed', pid=pid)
    assert db.prop_name(pid) == 'color_renamed'
    db.flip(c2, False)
    assert db.prop_name(pid) == 'color'
    db.flip(c2, True)
    assert db.prop_name(pid) == 'color_renamed'
    c3 = db.delete(PROPERTIES, pid)
    assert db.row('properties', pid) is None
    db.flip(c3, False)
    assert db.prop_name(pid) == 'color_renamed'


def test_undo_creation_removes_entity_despite_later_update(db):
    """Causal existence: disabling the create while a later update stays active deletes the
    entity; the update neither keeps a stale row nor brings it back."""
    c1, pid = new_prop(db, name='color')
    db.rename_prop('renamed', pid=pid, author='u2')
    db.flip(c1, False)
    assert db.row('properties', pid) is None
    db.flip(c1, True)
    assert db.prop_name(pid) == 'renamed'


def test_nonsequential_value_undo(db):
    db.set_num(1)
    c2, c3 = db.set_num(2), db.set_num(3)
    db.flip(c2, False)
    assert db.num() == 3                          # the middle commit was not the winner
    db.flip(c3, False)
    assert db.num() == 1
    db.flip(c2, True)
    assert db.num() == 2


def test_mono_tag_cell_through_nonsequential_undo(db):
    """A `tag` cell is one value: the newest active write wins, whatever the undo order."""
    _, c2, c3 = db.set_mono(db.M1), db.set_mono(db.M2), db.set_mono(db.M3)
    db.flip(c2, False); assert db.mono() == db.M3
    db.flip(c3, False); assert db.mono() == db.M1
    db.flip(c2, True); assert db.mono() == db.M2
    db.flip(c3, True); assert db.mono() == db.M3
    assert db.conn.execute("SELECT count(*) FROM instance_values WHERE property_id = ?",
                           (db.MONO,)).fetchone() == (1,)


def test_per_field_collateral_minimal(db):
    c, tag = db.add_tag('a')
    db.commit(Row(TAGS, tag, {'color': 1}), author='t')
    ca = db.commit(Row(TAGS, tag, {'color': 9}), author='A')
    db.commit(Row(TAGS, tag, {'value': 'b', 'color': 9}), author='B')
    assert db.row('tags', tag)[3:5] == ('b', 9)
    db.flip(ca, False)                            # undo only the color change
    assert db.row('tags', tag)[3:5] == ('b', 1)


def test_parents_are_one_field_last_writer_wins(db):
    """`tags.parents` is logged whole, like every field (01 §3): undoing an older parents
    change shadowed by a newer one changes nothing (v2 kept a per-element OR-set)."""
    c, tag = db.add_tag('x')
    a = db.commit(Row(TAGS, tag, {'parents': [db.A1]}), author='A')
    b = db.commit(Row(TAGS, tag, {'parents': [db.A1, db.A2]}), author='B')
    db.flip(a, False)
    assert json.loads(db.row('tags', tag)[2]) == [db.A1, db.A2]
    db.flip(b, False)
    assert json.loads(db.row('tags', tag)[2]) == []
    db.flip(a, True)
    assert json.loads(db.row('tags', tag)[2]) == [db.A1]


def test_revert_property_creation_with_dependent_data(db):
    """Reverting a property creation while another author added a tag list, tags, values and
    a rename: the property and its values vanish, redo brings everyone's work back."""
    c = db.commit(Row(TAG_LISTS, -1, {'name': 'L'}),
                  Row(PROPERTIES, -1, {'dtype': 'multi_tags', 'mode': 'instance', 'name': 'p',
                                       'tag_list_id': -1}), author='A')
    pid, lst = c.new_ids[(PROPERTIES, -1)], c.new_ids[(TAG_LISTS, -1)]
    _, tag = db.add_tag('foo', author='B', list_id=lst)
    db.set(pid, 1, [tag], author='B')
    db.rename_prop('renamed', pid=pid, author='B')
    assert db.tags(prop=pid) == [tag]
    db.flip(c, False)
    assert db.row('properties', pid) is None and db.tags(prop=pid) == []
    assert db.row('tags', tag) is None            # its list's creation is undone too
    db.flip(c, True)
    assert db.prop_name(pid) == 'renamed'
    assert db.tags(prop=pid) == [tag]


# ---------------------------------------------------------------------------------------------
# deletes, undeletes and tombstones

def test_delete_and_undelete_of_a_property_with_its_values(db):
    db.commit(*[Value(db.NUM, i, i * 10) for i in range(1, 6)])
    db.set_num(99, instance=1, author='u2')
    seq = db.seq()
    c = db.delete(PROPERTIES, db.NUM)
    # one log row, one tombstone: the property's stands for its values (owned rows)
    assert log_rows(db, c.id) == [(PROPERTIES, db.NUM, 0, 0, 3, None, None)]
    assert db.tombstones(seq) == [(PROPERTIES, db.NUM, 0, 0, db.seq())]
    assert db.writer.last_counts['owned_deletes'] == 5
    assert [db.num(i) for i in range(1, 6)] == [None] * 5
    # a value of a dead property cannot be written; undoing a commit that set one writes nothing
    with pytest.raises(WriteError):
        db.set_num(1)
    seq = db.seq()
    db.undo('u2')
    assert db.writer.last_counts == {'upserts': 0, 'deletes': 0, 'tombstones': 0, 'owned_deletes': 0}
    assert db.tombstones(seq) == []
    # undo of the delete: the row comes back with its old id, its values from entity_log
    db.undo('u1')
    assert db.prop_name() == 'num'
    assert [db.num(i) for i in range(1, 6)] == [10, 20, 30, 40, 50]   # u2's 99 is undone
    assert {r[0] for r in db.conn.execute(
        "SELECT sequence FROM instance_values WHERE property_id = ?", (db.NUM,))} == {db.seq()}
    db.redo('u2')
    assert db.num(1) == 99


def test_undo_of_a_property_creation_tombstones_only_the_property(db):
    c, pid = new_prop(db, dtype='number')
    db.commit(*[Value(pid, i, i) for i in range(1, 4)], author='u2')
    seq = db.seq()
    db.flip(c, False)
    assert db.tombstones(seq) == [(PROPERTIES, pid, 0, 0, db.seq())]


def test_value_delete_tombstones_the_cell(db):
    db.set_num(1); db.set_tags([db.A1, db.A2])
    seq = db.seq()
    db.commit(Value(db.NUM, 1, None), Value(db.TAGS, 1, [db.A2]))
    s = db.seq()
    assert db.tombstones(seq) == [(INSTANCE_VALUES, db.NUM, 1, 0, s),
                                  (INSTANCE_TAG_VALUES, db.TAGS, 1, db.A1, s)]


def test_tag_delete_and_undelete_through_multi_tags_and_tag_cells(db):
    db.commit(Value(db.TAGS, 1, [db.A1, db.A2]), Value(db.TAGS, 2, [db.A1]),
              Value(db.IMG_TAGS, 1, [db.I1, db.I2]), Value(db.IMG_MONO, 1, db.I1),
              Value(db.IMG_MONO, 2, db.I2))
    seq = db.seq()
    c = db.commit(Delete(TAGS, db.A1), Delete(TAGS, db.I1))
    assert log_rows(db, c.id) == [(TAGS, db.A1, 0, 0, 3, None, None),
                                  (TAGS, db.I1, 0, 0, 3, None, None)]
    s = db.seq()
    assert db.tombstones(seq) == [(TAGS, db.A1, 0, 0, s), (TAGS, db.I1, 0, 0, s)]
    assert (db.tags(1), db.tags(2), db.image_tags(1)) == ([db.A2], [], [db.I2])
    assert (db.value(db.IMG_MONO, 1), db.value(db.IMG_MONO, 2)) == (None, db.I2)
    assert db.writer.last_counts['owned_deletes'] == 4
    db.undo()
    assert (db.tags(1), db.tags(2), db.image_tags(1)) == ([db.A1, db.A2], [db.A1], [db.I1, db.I2])
    assert (db.value(db.IMG_MONO, 1), db.value(db.IMG_MONO, 2)) == (db.I1, db.I2)
    assert db.tombstones(s) == []


def test_a_tag_cell_whose_tag_is_dead_is_empty_and_does_not_fall_back(db):
    c, tag = db.add_tag('new', list_id=db.LIST_M)
    db.set_mono(db.M1)
    db.set_mono(tag, author='u2')
    db.flip(c, False)                             # the tag's creation is undone
    assert db.mono() is None                      # not M1
    db.flip(c, True)
    assert db.mono() == tag
    db.undo('u2')
    assert db.mono() == db.M1


def test_tag_cell_switching_to_a_dead_tag_gets_a_tombstone(db):
    """The stored row holds an alive tag, the resolved value a dead one: the stored row is not
    covered by the dead tag's tombstone, so it gets its own."""
    c, tag = db.add_tag('new', list_id=db.LIST_M)
    db.set_mono(tag, author='u2')
    db.set_mono(db.M1, author='u3')
    db.flip(c, False)
    assert db.mono() == db.M1
    seq = db.seq()
    db.undo('u3')                                 # back to the dead tag: empty
    assert db.mono() is None
    assert db.tombstones(seq) == [(INSTANCE_VALUES, db.MONO, 1, 0, db.seq())]


def test_tag_list_delete_takes_its_tags_and_their_rows(db):
    db.set_tags([db.A1, db.A3])
    seq = db.seq()
    db.delete(TAG_LISTS, db.LIST_A)
    assert db.tombstones(seq) == [(TAG_LISTS, db.LIST_A, 0, 0, db.seq())]
    assert {db.A1, db.A2, db.A3} & set(db.tag_ids()) == set()
    assert db.tags() == []
    db.undo()
    assert {db.A1, db.A2, db.A3} <= set(db.tag_ids())
    assert db.tags() == [db.A1, db.A3]


def test_property_group_delete_and_undo(db):
    c = db.commit(Row(PROPERTY_GROUPS, -1, {'name': 'g'}))
    gid = c.new_ids[(PROPERTY_GROUPS, -1)]
    db.commit(Row(PROPERTIES, db.NUM, {'property_group_id': gid}))
    db.delete(PROPERTY_GROUPS, gid)
    assert db.row('property_groups', gid) is None
    with pytest.raises(WriteError):               # a reference must name an alive row
        db.commit(Row(PROPERTIES, db.TEXT, {'property_group_id': gid}))
    db.undo()
    assert db.row('property_groups', gid) == (gid, 'g', db.seq())


# ---------------------------------------------------------------------------------------------
# `tag` <-> `multi_tags` (01 §4: the rows move between tables)

def test_tag_to_multi_tags_and_back(db):
    db.commit(Value(db.MONO, 1, db.M1), Value(db.MONO, 2, db.M2))
    seq = db.seq()
    c = db.commit(Row(PROPERTIES, db.MONO, {'dtype': 'multi_tags'}))
    s = db.seq()
    assert db.tags(1, prop=db.MONO) == [db.M1] and db.tags(2, prop=db.MONO) == [db.M2]
    assert db.mono(1) is None
    assert db.tombstones(seq) == [(INSTANCE_VALUES, db.MONO, 1, 0, s),
                                  (INSTANCE_VALUES, db.MONO, 2, 0, s)]
    db.set(db.MONO, 1, [db.M1, db.M3])
    db.commit(Row(PROPERTIES, db.MONO, {'dtype': 'tag'}))
    assert db.mono(1) == db.M3                    # several tags: the highest id
    assert db.tags(1, prop=db.MONO) == []
    db.undo(); db.undo()
    assert db.tags(1, prop=db.MONO) == [db.M1]
    db.flip(c, False)
    assert (db.mono(1), db.mono(2)) == (db.M1, db.M2)
    assert db.tags(1, prop=db.MONO) == []


def test_kind_change_undone_out_of_order_drops_the_rows_of_the_other_kind(db):
    db.set_mono(db.M1)
    c = db.commit(Row(PROPERTIES, db.MONO, {'dtype': 'multi_tags'}), author='u2')
    db.set(db.MONO, 2, [db.M2], author='u3')      # a multi_tags row by someone else
    db.flip(c, False)                             # the property is `tag` again
    assert db.tags(2, prop=db.MONO) == []
    assert (db.mono(1), db.mono(2)) == (db.M1, None)
    db.flip(c, True)
    assert db.tags(1, prop=db.MONO) == [db.M1] and db.tags(2, prop=db.MONO) == [db.M2]


# ---------------------------------------------------------------------------------------------
# groups

def test_a_group_is_undone_and_redone_as_one(db):
    a = db.set_num(1)
    b = db.commit(Value(db.TEXT, 1, 'x'), group_id=a.id)
    assert b.group_id == a.id
    assert db.conn.execute("SELECT group_id FROM commits WHERE id = ?", (a.id,)).fetchone() == (a.id,)
    c = db.commit(Value(db.NUM, 2, 2), group_id=b.id)   # joining through any member
    assert c.group_id == a.id
    assert sorted(x.id for x in db.undo()) == [a.id, b.id, c.id]
    assert (db.num(1), db.value(db.TEXT, 1), db.num(2)) == (None, None, None)
    assert db.stacks() == ([], [a.id, b.id, c.id])
    assert sorted(x.id for x in db.redo()) == [a.id, b.id, c.id]
    assert (db.num(1), db.value(db.TEXT, 1), db.num(2)) == (1, 'x', 2)
    assert sorted(x.id for x in db.flip(b, False)) == [a.id, b.id, c.id]


def test_joining_an_undone_or_unknown_commit_is_refused(db):
    a = db.set_num(1)
    db.undo()
    with pytest.raises(WriteError):
        db.commit(Value(db.NUM, 2, 2), group_id=a.id)
    with pytest.raises(WriteError):
        db.commit(Value(db.NUM, 3, 2), group_id=9999)


def test_a_commit_with_undoable_0_never_flips_nor_its_group(db):
    a = db.set_num(1)
    b = db.commit(Value(db.NUM, 2, 2), group_id=a.id)
    db.conn.execute("UPDATE commits SET undoable = 0 WHERE id = ?", (b.id,))   # as rule 8 would
    seq = db.seq()
    assert db.undo() == []                        # a is picked, but its group holds b
    assert db.flip(a, False) == [] and db.flip(b, False) == []
    assert (db.num(1), db.num(2)) == (1, 2) and db.seq() == seq


# ---------------------------------------------------------------------------------------------
# sequences: every write takes exactly one, and stamps every row it writes with it

def _max_sequences(db):
    return {t: db.conn.execute(f"SELECT coalesce(max(sequence), 0) FROM {t}").fetchone()[0]
            for t in RESULT_TABLES}


def test_every_write_takes_exactly_one_sequence(db):
    writes = [
        lambda: db.set_num(1),
        lambda: db.commit(Value(db.NUM, 2, 5), Value(db.TAGS, 1, [db.A1]), Row(TAGS, -1, {
            'list_id': db.LIST_A, 'value': 'z'})),
        lambda: db.delete(TAGS, db.A1),
        lambda: db.undo(),
        lambda: db.redo(),
        lambda: db.delete(PROPERTIES, db.TAGS),
        lambda: db.undo(),
        lambda: db.writer.reserve_ids('tags', 3),
    ]
    for write in writes:
        seq = db.seq()
        before = _max_sequences(db)
        write()
        assert db.seq() == seq + 1
        after = _max_sequences(db)
        for table in RESULT_TABLES:
            # rows the write touched carry its sequence, and nothing carries a later one
            assert after[table] in (before[table], seq + 1) or after[table] < seq, table
        db.check()


def test_a_refused_write_takes_no_sequence_and_writes_nothing(db):
    seq, commits = db.seq(), db.commit_ids()
    with pytest.raises(ValueTypeError):
        db.commit(Value(db.NUM, 1, 3), Value(db.NUM, 2, '12'))
    assert db.seq() == seq and db.commit_ids() == commits
    assert db.num(1) is None


# ---------------------------------------------------------------------------------------------
# ids (01 §7 rule 4)

def test_reserve_ids_inserts_the_missing_sqlite_sequence_row(tmp_path):
    conn = open_data_db(tmp_path / 'ids.db')
    w = Writer(conn)
    # commits, and the system properties / tag lists created with the file (ids <= 1000)
    assert sorted(conn.execute("SELECT name FROM sqlite_sequence").fetchall()) == \
        [('commits',), ('properties',), ('tag_lists',)]
    assert w.reserve_ids('tags', 3) == range(1, 4)
    assert conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'tags'").fetchone() == (3,)
    assert w.reserve_ids('tags', 2) == range(4, 6)
    # a table with rows but no sqlite_sequence row starts above its largest id
    conn.execute("INSERT INTO images (id, hash, size, sequence) VALUES (7, x'01', 0, 0)")
    conn.execute("DELETE FROM sqlite_sequence WHERE name = 'images'")
    assert w.reserve_ids('images', 1) == range(8, 9)
    assert w.reserve_ids('properties', 0) == range(1001, 1001)
    # properties / tag_lists never hand out a reserved id, even with the counter row gone
    conn.execute("DELETE FROM sqlite_sequence WHERE name IN ('properties', 'tag_lists')")
    assert w.reserve_ids('properties', 1) == range(1001, 1002)
    conn.execute("UPDATE sqlite_sequence SET seq = 5 WHERE name = 'properties'")
    assert w.reserve_ids('properties', 1) == range(1001, 1002)
    assert w.reserve_ids('tag_lists', 1) == range(1001, 1002)
    with pytest.raises(WriteError):
        w.reserve_ids('commits', 1)
    with pytest.raises(WriteError):
        w.reserve_ids('tags', -1)
    conn.close()


def test_new_rows_take_ids_after_the_reserved_ones(db):
    reserved = db.writer.reserve_ids('properties', 2)
    c, pid = new_prop(db)
    assert pid == reserved[-1] + 1
    # a reserved id can be used for a new row
    c2 = db.commit(Row(PROPERTIES, reserved[0], {'dtype': 'number', 'mode': 'image', 'name': 'r'}))
    assert db.prop_name(reserved[0]) == 'r' and c2.new_ids == {}
    # an id never handed out is refused
    with pytest.raises(WriteError):
        db.commit(Row(PROPERTIES, pid + 100, {'dtype': 'number', 'mode': 'image'}))
    # AUTOINCREMENT still goes on above everything
    db.conn.execute("BEGIN IMMEDIATE")
    db.conn.execute("INSERT INTO tag_lists (name, sequence) VALUES ('raw', 0)")
    raw = db.conn.execute("SELECT max(id) FROM tag_lists").fetchone()[0]
    db.conn.execute("ROLLBACK")
    assert raw == db.LIST_I + 1


def test_placeholders_name_the_same_new_row_across_the_commit(db):
    c = db.commit(Row(TAG_LISTS, -1, {'name': 'L'}),
                  Row(PROPERTIES, -1, {'dtype': 'tag', 'mode': 'instance', 'tag_list_id': -1}),
                  Row(TAGS, -1, {'list_id': -1, 'value': 'p'}),
                  Row(TAGS, -2, {'list_id': -1, 'value': 'c', 'parents': [-1]}),
                  Value(-1, 3, -2))
    lst, pid, parent, child = (c.new_ids[k] for k in
                               [(TAG_LISTS, -1), (PROPERTIES, -1), (TAGS, -1), (TAGS, -2)])
    assert db.row('properties', pid)[5] == lst
    assert db.row('tags', child)[1:3] == (lst, f'[{parent}]')
    assert db.value(pid, 3) == child
    with pytest.raises(WriteError):
        db.commit(Value(-5, 1, 1))                # a placeholder no row of the commit creates


def test_a_dead_entity_cannot_be_written_back(db):
    c, pid = new_prop(db)
    db.delete(PROPERTIES, pid)
    with pytest.raises(WriteError):
        db.rename_prop('back', pid=pid)
    db.flip(c, False)                             # creation undone: still dead with history
    with pytest.raises(WriteError):
        db.commit(Row(PROPERTIES, pid, {'dtype': 'text', 'mode': 'instance'}))


# ---------------------------------------------------------------------------------------------
# type checks (01 §7 rule 9)

@pytest.mark.parametrize('prop, value', [
    ('NUM', '12'), ('NUM', True), ('TEXT', 3), ('DATE', 'not a date'), ('DATE', 12),
])
def test_values_are_checked_against_the_property_type(db, prop, value):
    with pytest.raises(ValueTypeError):
        db.set(getattr(db, prop), 1, value)


def test_tags_must_be_alive_in_the_property_tag_list(db):
    with pytest.raises(ValueTypeError):
        db.set_mono(db.A1)                        # a tag of another list
    with pytest.raises(ValueTypeError):
        db.set_tags([db.A1, db.M1])
    with pytest.raises(ValueTypeError):
        db.set_tags([9999])
    db.delete(TAGS, db.A2)
    with pytest.raises(ValueTypeError):
        db.set_tags([db.A2])
    with pytest.raises(ValueTypeError):
        db.set_tags('a1')


def test_values_need_an_alive_property(db):
    with pytest.raises(WriteError):
        db.set(9999, 1, 1)
    with pytest.raises(WriteError):
        db.commit(Delete(PROPERTIES, db.NUM), Value(db.NUM, 1, 1))
    with pytest.raises(WriteError):
        db.set(db.NUM, 0, 1)                      # ids start at 1


def test_schema_writes_are_checked(db):
    bad = [
        Row(PROPERTIES, db.NUM, {'mode': 'image'}),           # a property keeps its mode
        Row(PROPERTIES, db.NUM, {'dtype': 'text'}),           # only tag <-> multi_tags
        Row(PROPERTIES, db.MONO, {'tag_list_id': db.LIST_A}),  # its tag list stays
        Row(TAGS, db.A1, {'list_id': db.LIST_M}),             # a tag stays in its list
        Row(PROPERTIES, db.NUM, {'colour': 1}),               # unknown field
        Row(PROPERTIES, -1, {'dtype': 'number'}),             # no mode
        Row(PROPERTIES, -1, {'dtype': 'nope', 'mode': 'image'}),
        Row(PROPERTIES, -1, {'dtype': 'box', 'mode': 'instance'}),
        Row(TAGS, -1, {'list_id': 9999}),                     # dangling reference
        Row(TAGS, -1, {'parents': 'x'}),
        Row(TAGS, -1, {'color': '#fff'}),
        Row(14, -1, {}),                                      # images: Image writes
    ]
    for write in bad:
        with pytest.raises(WriteError):
            db.commit(write)
    with pytest.raises(WriteError):
        db.commit(Row(PROPERTIES, db.MONO, {'dtype': 'multi_tags'}), Value(db.MONO, 1, [db.M1]))


# ---------------------------------------------------------------------------------------------
# randomized: commits and flips, then the result tables against a full replay

def _random_write(db, rng, state):
    props = [r[0] for r in db.conn.execute("SELECT id FROM properties")]
    tags = [r[0] for r in db.conn.execute("SELECT id FROM tags")]
    kind = rng.choices(['value', 'tags', 'mono', 'img', 'prop', 'tag', 'del_tag', 'del_prop',
                        'del_list', 'rename', 'convert', 'parents', 'wconvert'],
                       weights=[8, 6, 4, 4, 1, 2, 1, 1, 0.3, 2, 0.5, 1, 0.5])[0]
    rows = range(1, 5)
    alive = lambda pid: pid in props
    if kind == 'value' and alive(db.NUM):
        return [Value(db.NUM, rng.choice(rows), rng.choice([None, 1, 2, 3.5]))]
    if kind == 'tags' and alive(db.TAGS):
        mine = [t for t in tags if db.row('tags', t)[1] == db.LIST_A]
        return [Value(db.TAGS, rng.choice(rows), rng.sample(mine, rng.randrange(len(mine) + 1)))]
    if kind == 'mono' and alive(db.MONO):
        mine = [t for t in tags if db.row('tags', t)[1] == db.LIST_M]
        dtype = db.row('properties', db.MONO)[1]
        if dtype == 'tag':
            return [Value(db.MONO, rng.choice(rows), rng.choice(mine + [None]))]
        return [Value(db.MONO, rng.choice(rows), rng.sample(mine, rng.randrange(len(mine) + 1)))]
    if kind == 'img':
        mine = [t for t in tags if db.row('tags', t)[1] == db.LIST_I]
        out = []
        if alive(db.IMG_MONO):
            out.append(Value(db.IMG_MONO, rng.choice(rows), rng.choice(mine + [None])))
        if alive(db.IMG_TAGS):
            cell = rng.sample(mine, rng.randrange(len(mine) + 1))
            if db.row('properties', db.IMG_TAGS)[1] == 'weighted_multi_tags':
                cell = [(t, rng.choice([0.0, 0.25, 1.0])) for t in cell]
            out.append(Value(db.IMG_TAGS, rng.choice(rows), cell))
        return out
    if kind == 'prop':
        return [Row(PROPERTIES, -1, {'dtype': 'number', 'mode': 'instance', 'name': 'r'}),
                Value(-1, rng.choice(rows), rng.randrange(5))]
    if kind == 'tag':
        lists = [r[0] for r in db.conn.execute("SELECT id FROM tag_lists")]
        if lists:
            return [Row(TAGS, -1, {'list_id': rng.choice(lists), 'value': 'n'})]
    if kind == 'del_tag' and tags:
        return [Delete(TAGS, rng.choice(tags))]
    if kind == 'del_prop' and props:
        return [Delete(PROPERTIES, rng.choice(props))]
    if kind == 'del_list':
        return [Delete(TAG_LISTS, rng.choice([db.LIST_A, db.LIST_M, db.LIST_I]))]
    if kind == 'rename' and props:
        return [Row(PROPERTIES, rng.choice(props), {'name': f'n{rng.randrange(3)}'})]
    if kind == 'convert' and alive(db.MONO):
        dtype = db.row('properties', db.MONO)[1]
        return [Row(PROPERTIES, db.MONO, {'dtype': 'multi_tags' if dtype == 'tag' else 'tag'})]
    if kind == 'wconvert' and alive(db.IMG_TAGS):
        dtype = db.row('properties', db.IMG_TAGS)[1]
        return [Row(PROPERTIES, db.IMG_TAGS, {'dtype': 'weighted_multi_tags' if dtype == 'multi_tags'
                                              else 'multi_tags'})]
    if kind == 'parents' and tags:
        return [Row(TAGS, rng.choice(tags), {'parents': rng.sample(tags, rng.randrange(3) if len(tags) > 2 else 0)})]
    return []


@pytest.mark.parametrize('seed', range(25))
def test_random_history_matches_a_full_replay(tmp_path, seed):
    rng = random.Random(seed)
    db = Db(tmp_path / f'r{seed}.db')
    authors = ['u1', 'u2', None]
    try:
        for step in range(120):
            seq = db.seq()
            action = rng.choices(['write', 'undo', 'redo', 'flip'], weights=[6, 2, 2, 1])[0]
            author = rng.choice(authors)
            if action == 'write':
                writes = _random_write(db, rng, None)
                group = None
                if rng.random() < 0.15:
                    active = [r[0] for r in db.conn.execute(
                        "SELECT id FROM commits WHERE active = 1 AND id > 0")]
                    group = rng.choice(active) if active else None
                try:
                    done = db.commit(*writes, author=author, group_id=group) is not None
                except (WriteError, ValueTypeError):
                    done = False
            elif action == 'undo':
                done = db.undo(author) != []
            elif action == 'redo':
                done = db.redo(author) != []
            else:
                cid = rng.choice(db.commit_ids())
                done = db.flip(cid, rng.random() < 0.5) != []
            assert db.seq() == seq + (1 if done else 0), f'seed {seed} step {step}'
            db.check()
        # undo everything that can be undone, per author, then check again
        for author in authors:
            while db.undo(author):
                pass
        db.check()
    finally:
        db.close()


# ---------------------------------------------------------------------------------------------
# plugin commits (01 §7 rule 10, layout3_plan.md step 7b)

def test_plugin_commit_open_flush_apply(db):
    w = db.writer
    seq0 = db.seq()
    cid = w.open_plugin_commit('plugin:p', 'alice')
    assert db.conn.execute("SELECT active, redoable, undoable, author FROM commits WHERE id = ?",
                           (cid,)).fetchone() == (0, 0, 1, 'alice')
    new_ids = w.flush_plugin_commit(cid, [Row(PROPERTIES, -1, {'dtype': 'number', 'mode': 'instance',
                                                                'name': 'score'}),
                                          Value(-1, 1, 4.5), Value(db.NUM, 1, 7)])
    pid = new_ids[(PROPERTIES, -1)]
    # the flush writes the log only: no sequence, no result row
    assert db.seq() == seq0 and db.num() is None and db.row('properties', pid) is None
    assert len(log_rows(db, cid)) == 3
    assert db.undo('alice') == [] and db.redo('alice') == []   # an open commit is never flipped
    c = w.apply_plugin_commit(cid)
    assert c.id == cid and c.active == 1 and db.seq() == seq0 + 1
    assert db.num() == 7 and db.value(pid, 1) == 4.5
    # undone and redone as any commit of its author
    assert [x.id for x in db.undo('alice')] == [cid] and db.num() is None
    assert [x.id for x in db.redo('alice')] == [cid] and db.num() == 7


def test_plugin_commit_user_edit_during_the_call_wins(db):
    w = db.writer
    cid = w.open_plugin_commit('plugin:p', None)
    db.set_num(1, author='u1')                   # newer than the plugin's commit
    w.flush_plugin_commit(cid, [Value(db.NUM, 1, 2)])
    w.apply_plugin_commit(cid)
    assert db.num() == 1


def test_plugin_commit_refusals_and_drop(db):
    w = db.writer
    cid = w.open_plugin_commit('plugin:p', None)
    with pytest.raises(ValueTypeError):
        w.flush_plugin_commit(cid, [Value(db.NUM, 1, 'text')])   # rule 9, nothing written
    assert log_rows(db, cid) == []
    w.flush_plugin_commit(cid, [Value(db.NUM, 1, 3)])
    with pytest.raises(WriteError):
        w.flush_plugin_commit(cid, [Value(db.NUM, 1, 4)])         # one flush per commit
    assert w.drop_plugin_commit(cid) is True
    assert db.conn.execute("SELECT COUNT(*) FROM commits WHERE id = ?", (cid,)).fetchone()[0] == 0
    assert log_rows(db, cid) == [] and db.num() is None
    # an empty call: applying drops its commit
    cid = w.open_plugin_commit('plugin:p', None)
    assert w.apply_plugin_commit(cid) is None
    assert db.conn.execute("SELECT COUNT(*) FROM commits WHERE id = ?", (cid,)).fetchone()[0] == 0
    # an applied commit is no longer open
    c = db.set_num(5)
    assert w.drop_plugin_commit(c.id) is False
    with pytest.raises(WriteError):
        w.flush_plugin_commit(c.id, [Value(db.NUM, 1, 6)])


def test_open_plugin_commit_is_not_flipped_by_the_timeline(db):
    w = db.writer
    cid = w.open_plugin_commit('plugin:p', 'alice')
    with pytest.raises(WriteError):
        w.set_commit_active(cid, True)
    assert db.conn.execute("SELECT active, redoable FROM commits WHERE id = ?",
                           (cid,)).fetchone() == (0, 0)
    w.flush_plugin_commit(cid, [Value(db.NUM, 1, 3)])
    assert w.apply_plugin_commit(cid).active == 1 and db.num() == 3
    # an undone commit whose redo was cleared still flips through the timeline
    db.undo('alice')
    db.set_num(4, instance=2, author='alice')
    assert db.conn.execute("SELECT active, redoable FROM commits WHERE id = ?",
                           (cid,)).fetchone() == (0, 0)
    assert [c.id for c in w.set_commit_active(cid, True)] == [cid] and db.num() == 3
