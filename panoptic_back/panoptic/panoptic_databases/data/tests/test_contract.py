"""One test per rule of the contract that nothing else checks, and per wrong write that must be refused."""
import enum
import itertools
import random
from fractions import Fraction

import pytest

from harness import Db, add_structure, result_rows
from test_stress import Front, loaded
from panoptic.panoptic_databases.data import compaction, resolver
from panoptic.panoptic_databases.data.codec import ValueTypeError
from panoptic.panoptic_databases.data.errors import WriteError
from panoptic.panoptic_databases.data.reader import Reader
from panoptic.panoptic_databases.data.table_ids import (
    CONTENTS, FILES, FILE_SOURCES, FOLDERS, INSTANCE_TAG_VALUES, INSTANCE_VALUES, INSTANCES, PROPERTIES,
    PROPERTY_GROUPS, SYSTEM_PROPERTY_IDS, TAGS, visible_cells, TAG_LISTS,
)
from panoptic.panoptic_databases.data.writer import Create, Delete, Restore, AddTags, RemoveTags, Update, Value

ZONE = {'x0': 0, 'y0': 0, 'x1': 9, 'y1': 9}


@pytest.fixture
def db(tmp_path):
    d = Db(tmp_path / 'data.db')
    add_structure(d.conn)
    yield d
    d.check()
    d.close()


class LikeNumpy:
    """An integer that is not a Python one, as numpy gives."""

    def __init__(self, i):
        self.i = i

    def __int__(self):
        return self.i

    def __index__(self):
        return self.i


def refused(db, *changes, match=None, error=WriteError):
    """The commit is refused and writes nothing."""
    before = list(db.conn.iterdump())
    with pytest.raises(error, match=match):
        db.writer.commit('ui', 'u1', list(changes))
    assert list(db.conn.iterdump()) == before


def parents(db) -> dict:
    return {i: t['parents'] for i, t in Reader(db.conn).tags().items()}


# --- tag loops (rule 11)

def broken_loop(db, a, b, c):
    """a has parent b, b has parent a, hidden because a < b; c has parent b."""
    x = db.commit(Update(TAGS, a, {'parents': [b]}))
    db.flip(x, False)
    db.commit(Update(TAGS, b, {'parents': [a]}))
    db.flip(x, True)
    db.commit(Update(TAGS, c, {'parents': [b]}))
    assert parents(db)[a] == [b] and parents(db)[b] == []


def test_a_write_cannot_close_a_loop_through_a_hidden_link(db):
    """a gets parent c: the link b -> a comes back, and closes a -> c -> b -> a. The
    link hidden would be the older c -> b, not the one added."""
    broken_loop(db, db.A1, db.A2, db.A3)
    refused(db, Update(TAGS, db.A1, {'parents': [db.A3]}), match='inside itself')


def test_a_write_that_only_removes_a_link_is_accepted(db):
    broken_loop(db, db.A1, db.A2, db.A3)
    db.commit(Update(TAGS, db.A1, {'parents': []}))
    assert parents(db)[db.A2] == [db.A1]


def crossing_loops(db, a, b, c):
    """a has parents b and c, b has parent a, hidden, and c has parent b."""
    x = db.commit(Update(TAGS, a, {'parents': [b, c]}))
    db.flip(x, False)
    db.commit(Update(TAGS, b, {'parents': [a]}), Update(TAGS, c, {'parents': [b]}))
    db.flip(x, True)
    assert [parents(db)[t] for t in (a, b, c)] == [[b, c], [], [b]]


def test_removing_a_link_can_hide_another_one(db):
    """Two crossing loops. Without a -> b, the hidden link b -> a comes back and c -> b is the one hidden."""
    a, b, c = db.A1, db.A2, db.A3
    crossing_loops(db, a, b, c)
    shown = lambda: [parents(db)[t] for t in (a, b, c)]
    db.commit(Update(TAGS, a, {'parents': [c]}))
    assert shown() == [[c], [a], []]
    db.commit(Update(TAGS, a, {'parents': []}))   # no loop left: it is back
    assert shown() == [[], [a], [b]]


def test_an_added_link_that_would_be_hidden_is_refused(db):
    """Without a -> b, the hidden link b -> a comes back: the added link c -> b would close a loop."""
    a, b, c = db.A1, db.A2, db.A3
    x = db.commit(Update(TAGS, a, {'parents': [b, c]}))
    db.flip(x, False)
    db.commit(Update(TAGS, b, {'parents': [a]}))
    db.flip(x, True)
    refused(db, Update(TAGS, a, {'parents': [c]}), Update(TAGS, c, {'parents': [b]}), match='inside itself')


def test_an_added_link_outside_the_loop_is_accepted(db):
    """The commit removes a link of a loop, which hides another one, and adds a link that is in no loop."""
    a, b, c = db.A1, db.A2, db.A3
    _c, tag = db.add_tag('t', list_id=db.LIST_A)
    crossing_loops(db, a, b, c)
    db.commit(Update(TAGS, a, {'parents': [c]}), Update(TAGS, tag, {'parents': [a]}))
    assert [parents(db)[t] for t in (a, b, c, tag)] == [[c], [a], [], [a]]
    db.check()


def test_a_hidden_link_that_is_removed_is_forgotten(db):
    """b loses its hidden parent a: its shown parents stay empty, and a -> c -> b is then no loop."""
    a, b, c = db.A1, db.A2, db.A3
    later = db.commit(Update(TAGS, a, {'parents': [c]}), Update(TAGS, c, {'parents': [b]}))
    db.flip(later, False)
    broken_loop(db, a, b, c)
    db.commit(Update(TAGS, c, {'parents': []}))
    db.commit(Update(TAGS, b, {'parents': []}))
    db.check()
    links = Update(TAGS, a, {'parents': [c]}), Update(TAGS, c, {'parents': [b]})
    added = db.commit(*links)
    assert [parents(db)[t] for t in (a, b, c)] == [[c], [], [b]]
    db.flip(added, False)
    db.flip(added, True)
    assert [parents(db)[t] for t in (a, b, c)] == [[c], [], [b]]
    db.check()


def test_deleting_a_tag_of_a_loop_brings_the_hidden_link_back(db):
    a, b, c = db.A1, db.A2, db.A3
    x = db.commit(Update(TAGS, a, {'parents': [b]}))
    db.flip(x, False)
    db.commit(Update(TAGS, b, {'parents': [c]}), Update(TAGS, c, {'parents': [a]}))
    db.flip(x, True)
    assert parents(db)[c] == []
    deleted = db.commit(Delete(TAGS, b))
    assert parents(db)[c] == [a]
    db.check()
    db.flip(deleted, False)
    assert parents(db)[c] == []
    db.check()


def test_two_loops_stay_broken_after_a_commit_on_another_tag(db):
    a, b, m, n = db.A1, db.A2, db.M1, db.M2
    x = db.commit(Update(TAGS, a, {'parents': [b]}), Update(TAGS, m, {'parents': [n]}))
    db.flip(x, False)
    db.commit(Update(TAGS, b, {'parents': [a]}), Update(TAGS, n, {'parents': [m]}))
    db.flip(x, True)
    db.add_tag('other')
    assert [parents(db)[t] for t in (a, b, m, n)] == [[b], [], [n], []]
    db.check()


def test_the_hidden_links_of_a_deleted_list_go_and_come_back(db):
    broken_loop(db, db.A1, db.A2, db.A3)
    c = db.commit(Delete(TAG_LISTS, db.LIST_A))
    db.check()
    db.flip(c, False)
    assert parents(db)[db.A2] == []
    db.check()


# --- a set replaces everything set before

@pytest.mark.parametrize('weighted', [False, True])
def test_a_set_wins_over_a_hidden_tag(db, weighted):
    """One tag is deleted when the cell is set: it does not come back to the cell with its deletion undone."""
    pid = db.TAGS
    if weighted:
        pid = db.commit(Create(PROPERTIES, -1, {'dtype': 'weighted_multi_tags', 'mode': 'instance',
                                                'tag_list_id': db.LIST_A})).new_ids[(PROPERTIES, -1)]
    cell = lambda *tags: [(t, .5) for t in tags] if weighted else list(tags)
    shown = lambda i: dict(zip(*(lambda c: (c.ids, c.values))(Reader(db.conn).load_column(pid)))).get(i)
    db.commit(Value(pid, 1, cell(db.A1, db.A2)), Value(pid, 2, cell(db.A1, db.A2)))
    deleted = db.commit(Delete(TAGS, db.A1))
    compaction.erase(db.conn, [])   # the hidden cells leave the tables
    c = db.commit(Value(pid, 1, cell(db.A3)))
    db.flip(deleted, False)
    assert shown(1) == cell(db.A3)
    assert shown(2) == cell(db.A1, db.A2)   # not set since: whole again
    db.flip(c, False)
    assert shown(1) == cell(db.A1, db.A2)


def test_a_set_wins_over_an_older_commit_switched_on_later(db):
    old = db.commit(Value(db.TAGS, 1, [db.A1]))
    db.flip(old, False)
    db.commit(Value(db.TAGS, 1, [db.A3]))
    db.flip(old, True)
    assert db.tags(1) == [db.A3]
    cleared = db.commit(Value(db.TAGS, 1, []))
    last = db.commit(Value(db.TAGS, 1, [db.A2]))
    db.flip(cleared, False)
    assert db.tags(1) == [db.A2]
    db.flip(last, False)
    assert db.tags(1) == [db.A3]


def test_adding_one_tag_leaves_the_hidden_ones(db):
    db.commit(Value(db.TAGS, 1, [db.A1, db.A2]))
    deleted = db.commit(Delete(TAGS, db.A1))
    db.commit(RemoveTags(db.TAGS, 1, [db.A2]))
    db.commit(AddTags(db.TAGS, 1, [db.A3]))
    db.flip(deleted, False)
    assert db.tags(1) == [db.A1, db.A3]


# --- one change of an object or a cell in a commit

def weighted_prop(db):
    return db.commit(Create(PROPERTIES, -1, {'dtype': 'weighted_multi_tags', 'mode': 'instance', 'name': 'w',
                                             'tag_list_id': db.LIST_A})).new_ids[(PROPERTIES, -1)]


def tag_weights(db, pid, cell) -> dict:
    return dict(db.conn.execute(
        "SELECT tag_id, weight FROM instance_tag_values WHERE property_id = ? AND instance_id = ? AND deleted = 0"
        + visible_cells(INSTANCE_TAG_VALUES, None), (pid, cell)))


def test_one_weighted_tag_is_added_changed_and_removed(db):
    pid = weighted_prop(db)
    db.commit(Value(pid, 1, [(db.A1, .5), (db.A2, .5)]))
    hidden = db.commit(Delete(TAGS, db.A1))
    changed = db.commit(AddTags(pid, 1, [(db.A2, .9)]))
    db.commit(AddTags(pid, 1, [(db.A3, 1)]))
    db.flip(hidden, False)
    assert tag_weights(db, pid, 1) == {db.A1: .5, db.A2: .9, db.A3: 1.0}
    db.flip(changed, False)
    db.commit(RemoveTags(pid, 1, [db.A3]))
    assert tag_weights(db, pid, 1) == {db.A1: .5, db.A2: .5}
    db.commit(Value(pid, 1, [(db.A1, .1)]))
    db.commit(AddTags(pid, 1, [(db.A1, .2), (db.A3, 0)]))
    assert tag_weights(db, pid, 1) == {db.A1: .2, db.A3: 0.0}


def test_only_the_writer_of_a_property_writes_its_values(db):
    plugin, other = 'plugin:a', 'plugin:b'
    db.commit(Value(db.NUM, 1, 1), Value(db.TAGS, 1, [db.A1]))
    db.commit(*[Update(PROPERTIES, p, {'writer': plugin}) for p in (db.NUM, db.TAGS)])
    for change in (Value(db.NUM, 1, 2), Value(db.NUM, 1, None), Value(db.TAGS, 1, []), AddTags(db.TAGS, 1, [db.A2]),
                   RemoveTags(db.TAGS, 1, [db.A1])):
        refused(db, change, match='only commits of source')
        with pytest.raises(WriteError, match='only commits of source'):
            db.writer.commit(other, 'u1', [change])
    c = db.writer.commit(plugin, 'u1', [Value(db.NUM, 1, 3), AddTags(db.TAGS, 1, [db.A2])])
    assert db.num(1) == 3 and db.tags(1) == [db.A1, db.A2]
    db.flip(c, False)   # a switch is not a write of the values
    assert db.num(1) == 1 and db.tags(1) == [db.A1]
    db.commit(Update(PROPERTIES, db.NUM, {'name': 'mine'}))   # nor is this
    db.commit(Update(PROPERTIES, db.NUM, {'writer': None}), Value(db.NUM, 2, 5))
    assert db.num(2) == 5
    refused(db, Value(SYSTEM_PROPERTY_IDS['width'], 1, 5), match="source 'system'")


def test_the_history_is_read_by_pages(db):
    r = Reader(db.conn)
    made = [db.commit(Value(db.NUM, 1, i)) for i in range(4)]
    made.append(db.writer.commit('plugin:a', None, [Value(db.NUM, 2, 1)], group_id=made[3].id))
    db.flip(made[1], False)
    page = r.commits(limit=2)
    assert [c['id'] for c in page] == [made[4].id, made[3].id]
    assert page[0]['source'] == 'plugin:a' and page[0]['group_id'] == page[1]['group_id'] is not None
    rest = r.commits(before=page[-1]['id'])
    assert [c['id'] for c in rest][:3] == [made[2].id, made[1].id, made[0].id]
    assert rest[-1]['id'] == db.setup   # the first one: the baseline is not listed
    assert [c['active'] for c in rest][:4] == [True, False, True, True]
    assert set(rest[0]) == {'id', 'author', 'source', 'timestamp', 'group_id', 'active', 'switchable'}
    assert rest[0]['author'] == 'u1' and all(c['switchable'] for c in r.commits())
    compaction.compact(db.conn, made[2].id)
    assert {c['id'] for c in r.commits() if c['switchable']} == {made[3].id, made[4].id}
    db.flip(made[4], False)
    assert [c['active'] for c in r.commits(limit=2)] == [False, False]


def test_a_tag_is_once_in_a_cell(db):
    pid = weighted_prop(db)
    refused(db, Value(db.TAGS, 1, [db.A1, db.A2, db.A1]), match='twice', error=ValueTypeError)
    refused(db, Value(pid, 1, [(db.A1, .9), (db.A1, .4)]), match='twice', error=ValueTypeError)
    refused(db, AddTags(db.TAGS, 1, [db.A1, db.A1]), match='twice', error=ValueTypeError)
    db.commit(Value(db.TAGS, 1, [db.A1]))
    db.commit(AddTags(db.TAGS, 1, [db.A1]))
    assert db.tags(1) == [db.A1]


def test_deleting_twice_is_accepted_and_deleting_the_unknown_refused(db):
    created = db.commit(Create(TAGS, 50, {'list_id': db.conn.execute("SELECT id FROM tag_lists").fetchone()[0]}))
    db.flip(created, False)
    db.commit(Delete(TAGS, db.A3), Delete(INSTANCES, 4), Delete(CONTENTS, 4))
    again = [Delete(TAGS, db.A3), Delete(INSTANCES, 4), Delete(CONTENTS, 4), Delete(TAGS, 50)]
    db.commit(*again)
    db.commit(*again)
    for table in (TAGS, INSTANCES, CONTENTS, PROPERTIES, FILES):
        refused(db, Delete(INSTANCES, 5), Delete(table, 10 ** 6), match='does not exist')


def test_a_text_enum_is_stored_as_its_text(db):
    class Kind(str, enum.Enum):
        A = 'a'
    db.commit(Value(db.TEXT, 1, Kind.A))
    assert db.value(db.TEXT, 1) == 'a'


def test_wrong_values_give_a_clear_error(db):
    lone, big = '\ud800', 2 ** 70
    zones = db.commit(Create(PROPERTIES, -1, {'dtype': 'zones', 'mode': 'content', 'name': 'z', 'tag_list_id': db.LIST_I})
                      ).new_ids[(PROPERTIES, -1)]
    refused(db, Update(TAGS, db.A1, {'color': big}), match='64-bit')
    for number in (10 ** 400, Fraction(10 ** 400, 3)):
        refused(db, Value(db.NUM, 1, number), error=ValueTypeError)
        refused(db, Value(weighted_prop(db), 1, [(db.A1, number)]), error=ValueTypeError)
    for labels in ('', 0, False, {}):
        refused(db, Value(zones, 1, [[0, 0, 9, 9, None, labels]]), error=ValueTypeError)
    refused(db, Create(TAGS, 900, {'value': 'x'}), match='required')
    refused(db, Create(PROPERTIES, 900, {'dtype': 'tag', 'mode': 'instance'}), match='needs a tag list')
    value = [Value(db.NUM, 1, 1)]
    w = db.writer
    for call in (lambda: w.commit(lone, None, value), lambda: w.commit('ui', lone, value),
                 lambda: w.commit('ui', None, value, group_id=big), lambda: w.set_commit_active(big, True),
                 lambda: w.set_commit_active(1, 'off'), lambda: compaction.erase(db.conn, [(TAGS, db.A1, 0, 0)]),
                 lambda: compaction.erase(db.conn, [5])):
        with pytest.raises(WriteError):
            call()


def test_a_reader_that_missed_an_erase_loads_again(db):
    r = Reader(db.conn)
    seq = r.sequence()
    db.commit(Delete(INSTANCES, 3))
    assert [d[:2] for d in r.changes_since(seq).dead_rows] == [(INSTANCES, 3)]
    compaction.erase(db.conn, [(INSTANCES, 3)])
    assert r.changes_since(seq) is None and r.changes_since(r.sequence()) is not None
    assert r.changes_since(0) is not None and r.changes_since(r.sequence() + 1) is None


def test_a_tag_without_parents_has_an_empty_list(db):
    db.commit(Create(TAGS, 900, {'list_id': db.LIST_A}))
    c = db.commit(Update(TAGS, 900, {'parents': [db.A1]}))
    db.flip(c, False)
    db.commit(Update(TAGS, db.A2, {'parents': None}))
    assert {p for p, in db.conn.execute("SELECT parents FROM tags WHERE id IN (900, ?)", (db.A2,))} == {'[]'}


def test_one_invalid_change_refuses_the_whole_commit(db):
    """Whatever its kind and its place in the commit (rule 3)."""
    db.commit(Delete(TAGS, db.A3))
    good = [Value(db.NUM, 3, 5), AddTags(db.TAGS, 2, [db.A1]), Update(PROPERTIES, db.TEXT, {'name': 'new'}),
            Update(INSTANCES, 4, {'contents': [5]})]
    unknown = 10 ** 6
    for bad in (Create(TAGS, unknown, {'value': 'no list'}), Update(PROPERTIES, db.NUM, {'unknown': 1}),
                Update(TAGS, db.A3, {'value': 'deleted'}), Update(TAGS, unknown, {'value': 'unknown'}),
                Update(TAGS, db.A1, {'parents': [db.A3]}), Value(db.NUM, 1, '12'), Value(db.NUM, unknown, 1), Value(unknown, 1, 1),
                Value(db.MONO, 1, db.A3), AddTags(db.TAGS, 1, [db.A3]), 'not a change'):
        for place in (0, 2, 4):
            refused(db, *good[:place], bad, *good[place:], error=(WriteError, ValueTypeError))
    assert db.commit(*good)
    for kind in (Delete, Restore):
        good = [kind(INSTANCES, 4), kind(TAGS, db.A1), kind(CONTENTS, 2), kind(PROPERTIES, db.NUM)]
        for bad in (kind(PROPERTIES, 17), kind(INSTANCES, 'x'), kind(INSTANCES, unknown), 'not a change'):
            for place in (0, 2, 4):
                refused(db, *good[:place], bad, *good[place:])
        assert db.commit(*good)


def test_a_commit_holds_one_kind_of_change(db):
    writes = [Create(TAG_LISTS, 900, {'name': 'x'}), Update(TAGS, db.A1, {'value': 'x'}), Value(db.NUM, 1, 5),
              AddTags(db.TAGS, 1, [db.A1]), RemoveTags(db.TAGS, 1, [db.A1]),
              Create(CONTENTS, 900, {'hash': b'\x01ab'})]
    delete, restore = Delete(INSTANCES, 5), Restore(INSTANCES, 6)
    for a, b in [(delete, restore), *((w, x) for w in writes for x in (delete, restore))]:
        refused(db, a, b, match='only deletes')
        refused(db, b, a, match='only deletes')


def test_an_object_or_a_cell_is_changed_once_in_a_commit(db):
    """The same for every object: it is for the caller to find that two files hold one content."""
    for table, i in ((TAGS, db.A1), (INSTANCES, 1), (PROPERTIES, db.NUM)):
        for change in (Update(table, i, {}), Delete(table, i), Restore(table, i)):
            refused(db, change, change, match='twice in the same commit')
    refused(db, Create(TAGS, 900, {'list_id': db.LIST_A}), Update(TAGS, 900, {'value': 'x'}), match='twice')
    for same in (Create(CONTENTS, 900, {'hash': b'\x01ab'}), Create(INSTANCES, 900, {'contents': [1]})):
        refused(db, same, same, match='twice')
    changes = [Value(db.TAGS, 1, [db.A1]), Value(db.TAGS, 1, None), AddTags(db.TAGS, 1, [db.A2]),
               RemoveTags(db.TAGS, 1, [db.A3])]
    for a in changes:
        for b in changes:
            refused(db, a, b, match='twice in the same commit')
    refused(db, Value(db.NUM, 1, 1), Value(db.NUM, 1, 1), match='twice in the same commit')
    db.commit(*(type(c)(c.property_id, row, getattr(c, 'value', None) if isinstance(c, Value) else c.tags)
                for row, c in enumerate(changes, 1)))   # four cells
    assert len(db.writer.register_contents([b'\x01ab', b'\x01ab'])) == 1   # how the caller finds it


def test_the_order_of_the_changes_does_not_count(db):
    """An object the commit creates can be used before its create."""
    changes = [Value(900, 901, [902]), Create(INSTANCES, 901, {'contents': [1]}), Create(TAGS, 902, {'list_id': 903}),
               Create(PROPERTIES, 900, {'dtype': 'multi_tags', 'mode': 'instance', 'tag_list_id': 903}),
               Create(TAG_LISTS, 903, {'name': 'l'})]
    db.commit(*changes)
    assert db.tags(901, prop=900) == [902]


def test_a_file_named_before_its_folder_in_a_deleted_source_is_refused(db):
    source = db.commit(Create(FILE_SOURCES, -1, {'dtype': 'local', 'root_url': '/x'})).new_ids[(FILE_SOURCES, -1)]
    db.commit(Delete(FILE_SOURCES, source))
    refused(db, Create(FILES, 900, {'folder_id': 901, 'content_id': 1, 'name': 'a'}),
            Create(FOLDERS, 901, {'source_id': source, 'name': ''}), match='not an alive file_sources')


def test_a_cleared_cell_always_makes_a_commit(db):
    """Also when it was never written: it wins over an older commit switched on later."""
    old = db.commit(Value(db.NUM, 1, 5), Value(db.TAGS, 1, [db.A1]))
    db.flip(old, False)
    assert db.commit(Value(db.NUM, 1, None), Value(db.TAGS, 1, [])) is not None
    db.flip(old, True)
    assert db.num(1) is None and db.tags(1) == []


def test_tags_added_and_removed_are_checked(db):
    pid = weighted_prop(db)
    for weight in (None, 2, -1, True, 'x', float('nan')):
        refused(db, AddTags(pid, 1, [(db.A1, weight)]), error=ValueTypeError)
    refused(db, AddTags(pid, 1, [db.A1]), error=ValueTypeError)
    refused(db, RemoveTags(pid, 1, [(db.A1, .5)]), match='weight', error=ValueTypeError)
    refused(db, AddTags(db.TAGS, 1, [(db.A1, .5)]), match='weight', error=ValueTypeError)
    for change in (AddTags, RemoveTags):
        refused(db, change(db.TAGS, 1, None), match='got None')
        refused(db, change(db.MONO, 1, [db.M1]), match='multi_tags')
        for tags in ([True], ['1'], [1.0], [None], [0], db.A1, 'ab', [db.M1], [10 ** 6]):
            refused(db, change(db.TAGS, 1, tags), error=ValueTypeError)
        assert db.commit(change(db.TAGS, 1, [])) is None   # nothing to write
        refused(db, change(db.TAGS, 10 ** 6, []), match='not alive')


def test_several_tags_are_added_and_removed_at_once(db):
    db.commit(AddTags(db.TAGS, 1, [db.A1, db.A2]), AddTags(db.TAGS, 2, [db.A3]))
    c = db.commit(RemoveTags(db.TAGS, 1, [db.A1, db.A3]))
    assert (db.tags(1), db.tags(2)) == ([db.A2], [db.A3])
    db.flip(c, False)
    assert db.tags(1) == [db.A1, db.A2]


def test_a_field_fixed_at_creation_is_refused_in_an_update(db):
    for table, i, fields in ((TAGS, db.A1, {'list_id': db.LIST_A}), (PROPERTIES, db.TAGS, {'mode': 'instance'}),
                             (PROPERTIES, db.TAGS, {'dtype': 'multi_tags'}),
                             (PROPERTIES, db.TAGS, {'tag_list_id': db.LIST_A})):
        refused(db, Update(table, i, fields), match='set once')   # also with the same value


def test_a_hidden_parent_sent_again_is_refused(db):
    broken_loop(db, db.A1, db.A2, db.A3)
    refused(db, Update(TAGS, db.A2, {'parents': [db.A1]}), match='inside itself')
    db.commit(Update(TAGS, db.A1, {'parents': [db.A2]}))   # this one is shown
    db.commit(Update(TAGS, db.A2, {'value': 'x'}))
    assert parents(db)[db.A2] == []


@pytest.mark.parametrize('seed', range(16))
def test_sets_and_tag_edits_follow_the_commit_order(tmp_path, monkeypatch, seed):
    """Random commits of sets, adds and removes, mixed with deletes, groups, switches, compactions and erases,
    against a plain model. A client that follows the changes ends with the same cells."""
    if seed % 2:   # read the log by ranges, as a large switch does
        monkeypatch.setattr(resolver, '_RANGE_MIN', 1)
        monkeypatch.setattr(resolver, '_RANGE_SHARE', 100)
    rng = random.Random(seed)
    db = Db(tmp_path / 'data.db')
    weighted = weighted_prop(db)
    client = Front(db.conn)
    tags, rows = [db.A1, db.A2, db.A3], (1, 2)
    commits = {}   # id -> [active, changes]; a change is ('delete', object) or (kind, cell, {tag: weight})
    frozen = 0

    def deleted() -> set:
        return {c[1] for on, changes in commits.values() if on for c in changes if c[0] == 'delete'}

    def model(cell):
        shown = {}
        for on, changes in commits.values():
            for kind, *args in changes if on else ():
                if kind != 'delete' and args[0] == cell:
                    shown = {'set': args[1], 'add': shown | args[1],
                             'remove': {t: w for t, w in shown.items() if t not in args[1]}}[kind]
        gone = deleted()
        return {} if (INSTANCES, cell[1]) in gone else {t: w for t, w in shown.items() if (TAGS, t) not in gone}

    def random_change(alive_tags, alive_rows):
        kind, pid, row = rng.choice(['set', 'add', 'remove']), rng.choice([db.TAGS, weighted]), rng.choice(alive_rows)
        some = rng.sample(alive_tags, rng.randrange(len(alive_tags) + 1))
        value = {t: rng.choice([0.0, .25, .5, 1.0]) if pid == weighted else None for t in some}
        sent = list(value.items()) if pid == weighted and kind != 'remove' else some
        write = {'set': Value, 'add': AddTags, 'remove': RemoveTags}[kind](pid, row, sent)
        return write, (kind, (pid, row), value)

    for _ in range(120):
        step = rng.choices(['values', 'delete', 'flip', 'compact', 'erase', 'dead cells'], [30, 8, 30, 3, 5, 5])[0]
        gone = deleted()
        alive_tags = [t for t in tags if (TAGS, t) not in gone]
        alive_rows = [i for i in rows if (INSTANCES, i) not in gone]
        open_ = [i for i in commits if i > frozen]
        if step == 'values' and alive_tags and alive_rows:
            made = [random_change(alive_tags, alive_rows) for _ in range(rng.choice([1, 1, 2, 3, 5]))]
            pairs = list({change[1]: (write, change) for write, change in made}.values())   # a cell once
            active = [i for i in open_ if commits[i][0] and
                      db.conn.execute("SELECT 1 FROM commits WHERE id = ?", (i,)).fetchone()]
            group = rng.choice(active) if active and rng.random() < .2 else None
            c = db.writer.commit('ui', 'u1', [write for write, _ in pairs], group_id=group)
            if c is not None:
                commits[c.id] = [True, [change for _, change in pairs]]
        elif step == 'delete':
            t, i = rng.choice([(TAGS, t) for t in alive_tags] + [(INSTANCES, i) for i in alive_rows] or [(None, None)])
            if t is not None:
                commits[db.commit(Delete(t, i)).id] = [True, [('delete', (t, i))]]
        elif step == 'flip' and open_:
            i = rng.choice(open_)
            on = not commits[i][0]
            for c in db.writer.set_commit_active(i, on):
                commits[c.id][0] = on
        elif step == 'compact' and open_:
            frozen = compaction.compact(db.conn, rng.choice(open_)) or frozen
        elif step == 'erase':
            dead = [o for o in gone if o[0] == TAGS]
            if dead:
                tag = rng.choice(sorted(dead))
                compaction.erase(db.conn, [tag])
                tags.remove(tag[1])
                for c in commits.values():
                    c[1] = [(k, a[0], {t: w for t, w in a[1].items() if t != tag[1]}) if k != 'delete' else (k, *a)
                            for k, *a in c[1] if a != [tag]]
                    c[1] = [x for x in c[1] if x[0] in ('delete', 'set') or x[2]]
                new = db.writer.reserve_ids('tags', 1)[0]
                db.commit(Create(TAGS, new, {'list_id': db.LIST_A, 'value': 'new'}))
                tags.append(new)
        elif step == 'dead cells':
            compaction.erase(db.conn, [])   # only what no reader sees
        for pid in (db.TAGS, weighted):
            for row in rows:
                assert tag_weights(db, pid, row) == model((pid, row)), (step, pid, row, commits)
        if rng.random() < .5:
            client.sync()
            assert client.parts['cells'] == loaded(db.conn)['cells'], step
        db.check()
    db.close()


# --- wrong writes

@pytest.mark.parametrize('i', [LikeNumpy(1), 1.0, '1', True])
def test_an_id_is_a_python_integer(db, i):
    c = db.set_num(5)
    refused(db, Delete(TAGS, i))
    refused(db, Update(TAGS, i, {'value': 'x'}))
    refused(db, Value(db.NUM, i, 3))
    refused(db, Value(i, 1, 3))
    refused(db, Create(FOLDERS, 900, {'source_id': i, 'name': 'x'}))
    with pytest.raises(WriteError):
        db.writer.set_commit_active(LikeNumpy(c.id), False)
    with pytest.raises(WriteError):
        db.writer.commit('ui', 'u1', [Value(db.NUM, 1, 3)], group_id=LikeNumpy(c.id))
    with pytest.raises(WriteError):
        db.writer.reserve_ids('tags', LikeNumpy(1))
    assert db.num() == 5


def test_numpy_integers_are_refused(db):
    np = pytest.importorskip('numpy')
    refused(db, Delete(TAGS, np.int64(1)))
    with pytest.raises(WriteError):
        db.writer.set_commit_active(np.int64(1), False)


@pytest.mark.parametrize('pid', [1, *SYSTEM_PROPERTY_IDS.values(), 100])
def test_no_commit_touches_a_property_id_up_to_100(db, pid):
    refused(db, Create(PROPERTIES, pid, {'dtype': 'number', 'mode': 'instance', 'name': 'x'}))
    refused(db, Update(PROPERTIES, pid, {'name': 'x'}), match='1-100')
    refused(db, Delete(PROPERTIES, pid), match='1-100')


def test_wrong_arguments_of_a_commit_are_refused(db):
    refused(db, Create(TAGS, 900, None), match='dict')
    refused(db, Create(CONTENTS, 900, None), match='dict')
    for source, author in ((5, 'u1'), (None, 'u1'), ('ui', 5)):
        with pytest.raises(WriteError):
            db.writer.commit(source, author, [Value(db.NUM, 1, 3)])


def test_what_an_instance_holds_is_checked(db):
    sub = db.writer.reserve_ids('contents', 1)[0]
    db.commit(Create(CONTENTS, sub, {'parent_id': 1, **ZONE}))
    refused(db, Create(INSTANCES, 900, {'contents': [1, 1]}), match='twice')
    refused(db, Create(INSTANCES, 900, {'contents': [999]}), match='alive')


def test_where_a_folder_and_a_file_go_is_checked(db):
    c = db.commit(Create(FILE_SOURCES, -1, {'dtype': 'local', 'root_url': '/other'}),
                  Create(FOLDERS, -1, {'source_id': -1, 'name': ''}))
    source, root = c.new_ids[(FILE_SOURCES, -1)], c.new_ids[(FOLDERS, -1)]
    other = db.conn.execute("SELECT id FROM folders WHERE source_id != ?", (source,)).fetchone()[0]
    refused(db, Create(FOLDERS, 900, {'source_id': source, 'parent': other, 'name': 'x'}), match='another file source')
    sub = db.writer.reserve_ids('contents', 1)[0]
    db.commit(Create(CONTENTS, sub, {'parent_id': 1, **ZONE}))
    refused(db, Create(FILES, 900, {'folder_id': root, 'content_id': sub, 'name': 'x'}), match='subcontent')


# --- erase and compact

def test_an_erase_leaves_what_is_not_deleted(db):
    db.set_num(5)
    before = result_rows(db.conn)
    assert compaction.erase(db.conn, [(PROPERTIES, db.NUM), (INSTANCES, 1), (TAGS, db.A1)]).count == 0
    assert result_rows(db.conn) == before


def test_erasing_a_content_erases_its_subcontents(db):
    sub = db.writer.reserve_ids('contents', 1)[0]
    db.commit(Create(CONTENTS, sub, {'parent_id': 1, **ZONE}))
    db.commit(Delete(CONTENTS, 1))
    compaction.erase(db.conn, [(CONTENTS, 1)])
    for sql in ("SELECT id FROM contents WHERE id IN (1, ?)", "SELECT content_id FROM content_zones WHERE content_id IN (1, ?)",
                f"SELECT k1 FROM entity_log WHERE table_id = {CONTENTS} AND k1 IN (1, ?)"):
        assert db.conn.execute(sql, (sub,)).fetchall() == []
    db.check()


def test_an_erased_tag_leaves_the_parents_of_the_others(db):
    db.commit(Update(TAGS, db.A2, {'parents': [db.A1, db.A3]}))
    db.delete(TAGS, db.A1)
    compaction.erase(db.conn)
    db.commit(Create(TAGS, db.A1, {'list_id': db.LIST_A, 'value': 'new'}))   # the id is free again
    assert parents(db)[db.A2] == [db.A3]


@pytest.mark.parametrize('rebuild', [False, True])
def test_a_large_erase_does_the_same(tmp_path, monkeypatch, rebuild):
    """Above some size, the erase copies the log instead of deleting its rows, and scans whole tables."""
    if rebuild:
        monkeypatch.setattr(compaction, 'REBUILD_LOG_MIN_KEYS', 0)
        monkeypatch.setattr(compaction, 'REBUILD_LOG_OVER', 0)
        monkeypatch.setattr(compaction, 'SCAN_ROWS_OVER', 0)
    db = Db(tmp_path / 'data.db')
    copies = []
    whole = compaction._rebuild_log_without_gone
    monkeypatch.setattr(compaction, '_rebuild_log_without_gone', lambda cur: (copies.append(1), whole(cur)))
    for i in (1, 2, 3):
        db.set_num(i, instance=i)
        db.set_tags([db.A1, db.A2], instance=i)
    objects = lambda: [(n, sql and sql.replace('"', '')) for n, sql in db.conn.execute(
        "SELECT name, sql FROM sqlite_master ORDER BY name")]   # SQLite quotes a renamed table
    before = objects()
    db.commit(Delete(INSTANCES, 1), Delete(INSTANCES, 2), Delete(TAGS, db.A1))
    compaction.erase(db.conn)
    assert bool(copies) == rebuild
    assert objects() == before
    assert (db.num(3), db.tags(3)) == (3, [db.A2])
    assert db.conn.execute("SELECT COUNT(*) FROM entity_log WHERE table_id IN (?, ?) AND k2 IN (1, 2)",
                           (INSTANCE_VALUES, INSTANCE_TAG_VALUES)).fetchone() == (0,)
    db.check()
    db.close()


def test_a_property_does_not_go_back_to_an_older_group(db):
    """Its group is erased: it has none, also after its next change."""
    c = db.commit(Create(PROPERTY_GROUPS, -1, {'name': 'g1'}), Create(PROPERTY_GROUPS, -2, {'name': 'g2'}))
    g1, g2 = c.new_ids[(PROPERTY_GROUPS, -1)], c.new_ids[(PROPERTY_GROUPS, -2)]
    db.commit(Update(PROPERTIES, db.NUM, {'property_group_id': g1}))
    db.commit(Update(PROPERTIES, db.NUM, {'property_group_id': g2}))
    client = Front(db.conn)
    db.delete(PROPERTY_GROUPS, g2)
    client.sync()   # the client is told that the property has left the group
    assert client.parts == loaded(db.conn)
    compaction.erase(db.conn)
    db.check()
    db.rename_prop('renamed')
    assert Reader(db.conn).property(db.NUM)['property_group_id'] is None


def test_no_commit_is_left_empty(db):
    """A row left in its commit by a compaction can go in a later one, or with an erased tag."""
    db.set_num(1)
    compaction.compact(db.conn, 10 ** 9)
    db.set_num(2)
    compaction.compact(db.conn, 10 ** 9)
    db.set_mono(db.M1)
    compaction.compact(db.conn, 10 ** 9)
    db.delete(TAGS, db.M1)
    compaction.erase(db.conn)
    assert db.conn.execute("SELECT id FROM commits WHERE id > 0 AND id NOT IN "
                           "(SELECT commit_id FROM entity_log)").fetchall() == []


@pytest.mark.parametrize('clean', ['compact', 'erase', 'erase the tag'])
def test_a_client_never_keeps_an_older_tag(db, clean):
    """The cell goes from M1 to M2, then M2 is deleted: a client that saw only M1 must learn it."""
    db.set_mono(db.M1)
    client = Front(db.conn)
    db.set_mono(db.M2)
    db.delete(TAGS, db.M2)
    if clean == 'compact':
        compaction.compact(db.conn, db.commit_ids()[0])
    else:
        compaction.erase(db.conn, None if clean == 'erase the tag' else [])
    client.sync()
    assert client.parts == loaded(db.conn)


def test_a_client_never_keeps_a_removed_tag(db):
    """The same in a cell of several tags: the tag is removed, deleted, and then comes back."""
    db.set_tags([db.A1])
    db.set_tags([db.A1], instance=2)   # so that the cleaning has a cell of the tag to remove
    client = Front(db.conn)
    compaction.compact(db.conn, db.set_tags([]).id)
    gone = db.delete(TAGS, db.A1)
    compaction.erase(db.conn, [])
    db.flip(gone, False)
    client.sync()
    assert client.parts == loaded(db.conn)


# --- what the reader shows

def test_a_deleted_group_or_parent_is_not_shown_and_cannot_be_sent(db):
    c = db.commit(Create(PROPERTY_GROUPS, -1, {'name': 'g'}))
    g = c.new_ids[(PROPERTY_GROUPS, -1)]
    db.commit(Update(PROPERTIES, db.NUM, {'property_group_id': g}), Update(TAGS, db.A2, {'parents': [db.A1]}))
    db.commit(Delete(PROPERTY_GROUPS, g), Delete(TAGS, db.A1))
    r = Reader(db.conn)
    assert r.property(db.NUM)['property_group_id'] is None and r.properties()[db.NUM]['property_group_id'] is None
    assert r.tags()[db.A2]['parents'] == []
    # a property or tag that held them can still be changed, without sending them, and gets them back
    db.commit(Update(PROPERTIES, db.NUM, {'name': 'n'}), Update(TAGS, db.A2, {'value': 'v'}))
    refused(db, Update(PROPERTIES, db.NUM, {'property_group_id': g}), match='alive')
    refused(db, Update(TAGS, db.A2, {'parents': [db.A1]}), match='alive')
    db.commit(Restore(PROPERTY_GROUPS, g), Restore(TAGS, db.A1))
    assert r.property(db.NUM)['property_group_id'] == g and r.tags()[db.A2]['parents'] == [db.A1]
    db.commit(Delete(PROPERTY_GROUPS, g), Delete(TAGS, db.A1))
    refused(db, Update(PROPERTIES, db.TEXT, {'property_group_id': g}), match='alive')
    refused(db, Update(TAGS, db.A3, {'parents': [db.A1]}), match='alive')


def test_a_commit_is_not_its_own_group(db):
    following = db.conn.execute("SELECT seq + 1 FROM sqlite_sequence WHERE name = 'commits'").fetchone()[0]
    with pytest.raises(WriteError, match='no such commit'):
        db.commit(Value(db.NUM, 1, 2), group_id=following)


def test_a_compacted_commit_takes_no_group(db):
    a = db.set_num(1)
    compaction.compact(db.conn, a.id)
    with pytest.raises(WriteError, match='compacted'):
        db.commit(Value(db.NUM, 1, 2), group_id=a.id)


def test_the_cells_of_a_deleted_property_follow_the_switches(db):
    """They stay in their tables, hidden. A client that saw none of it, or only a part, gets them right."""
    a, b = db.set_num(1), db.set_tags([db.A1, db.A2])
    c, d = db.set_num(2, instance=2), db.set_tags([db.A3], instance=2)
    late, seen = Front(db.conn), Front(db.conn)
    gone = db.commit(Delete(PROPERTIES, db.NUM), Delete(PROPERTIES, db.TAGS))
    seen.sync()
    assert seen.parts == loaded(db.conn) and not seen.parts['cells']
    for x in (a, b):
        db.flip(x, False)
    db.delete(INSTANCES, 2)
    db.check()
    ch = Reader(db.conn).changes_since(late.sequence)
    assert not any(ch.values.values()) and not any(ch.tag_rows.values())
    seen.sync()
    db.flip(gone, False)
    assert db.num(1) is None and db.tags(1) == [] and db.num(2) is None
    for front in (late, seen):
        front.sync()
        assert front.parts == loaded(db.conn)
    db.check()
    db.undo('u1')   # the delete of the instance
    assert (db.num(2), db.tags(2)) == (2, [db.A3])
    db.check()


@pytest.mark.parametrize('info', ['face', [1], 5, {1: 'a'}, {'a': float('nan')}, {'a': b'x'}, {'a': (1, 2)}, {'a': '\ud800'}])
def test_the_info_of_a_subcontent_is_a_json_object(db, info):
    a, b = db.writer.reserve_ids('contents', 2)
    refused(db, Create(CONTENTS, a, {'parent_id': 1, **ZONE, 'info': info}), match='JSON object')
    refused(db, Create(CONTENTS, a, {'hash': b'\x01' * 21, 'info': {}}), match='takes no zone')
    db.commit(Create(CONTENTS, a, {'parent_id': 1, **ZONE, 'info': {'label': 'été'}}))
    assert Reader(db.conn).subcontents()[0]['info'] == {'label': 'été'}
    refused(db, Create(CONTENTS, b, {'parent_id': 1, **ZONE, 'info': {}}))   # not part of the hash


# --- restore

def test_a_restore_wins_over_every_older_delete(db):
    db.set_tags([db.A1, db.A2])
    alice, bob = db.delete(TAGS, db.A1), db.delete(TAGS, db.A1, author='u2')
    carol = db.commit(Restore(TAGS, db.A1), author='u3')
    assert db.tags() == [db.A1, db.A2]
    for c in (alice, bob):
        db.flip(c, False)
        db.flip(c, True)
        assert db.tags() == [db.A1, db.A2]
    db.flip(carol, False)
    assert db.tags() == [db.A2]
    db.flip(carol, True)
    db.delete(TAGS, db.A1)
    assert db.tags() == [db.A2]
    db.check()


def test_a_compacted_delete_can_be_restored_and_an_erased_object_cannot(db):
    db.set_num(5)
    c = db.delete(INSTANCES, 1)
    compaction.compact(db.conn, c.id)
    assert db.flip(c, False) == [] and [x['id'] for x in Reader(db.conn).deleted(INSTANCES)] == [1]
    back = db.commit(Restore(INSTANCES, 1))
    assert db.num() == 5 and Reader(db.conn).deleted(INSTANCES) == []
    db.flip(back, False)
    compaction.erase(db.conn, [(INSTANCES, 1)])
    refused(db, Restore(INSTANCES, 1), match='does not exist')


def test_a_late_client_sees_empty_a_cell_undone_while_its_content_was_deleted(db):
    value = db.commit(Value(db.DATE, 1, '2020-01-01'))
    late = Front(db.conn)
    deleted = db.commit(Delete(CONTENTS, 1))
    db.flip(value, False)
    db.flip(deleted, False)
    late.sync()
    assert late.parts == loaded(db.conn)


def test_a_folder_hidden_by_its_parent_is_not_in_the_deleted_ones(db):
    add_structure(db.conn)
    root, sub = db.conn.execute("SELECT parent, id FROM folders WHERE name = 'sub'").fetchone()
    parent = db.commit(Delete(FOLDERS, root))
    db.commit(Delete(FOLDERS, sub))
    assert [f['id'] for f in Reader(db.conn).deleted(FOLDERS)] == [root]
    db.flip(parent, False)   # the subfolder is deleted by itself: no hidden link is left
    assert [f['id'] for f in Reader(db.conn).deleted(FOLDERS)] == [sub]
    db.check()


def test_an_undone_creation_is_restored_like_a_delete(db):
    """Two contents imported together: one comes back alone, with the updates and values it had."""
    c = db.commit(Create(TAGS, 900, {'list_id': db.LIST_A, 'value': 'a'}), Create(TAGS, 901, {'list_id': db.LIST_A}),
                  Create(CONTENTS, 900, {'hash': b'\x01ab'}), Create(CONTENTS, 901, {'hash': b'\x01ac'}))
    db.commit(Update(TAGS, 900, {'color': 7}), Value(db.TAGS, 1, [900, 901]), Value(db.DATE, 900, '2024-01-01'))
    db.flip(c, False)
    assert {t['id'] for t in Reader(db.conn).deleted(TAGS)} == {900, 901}
    refused(db, Create(CONTENTS, 902, {'hash': b'\x01ab'}))
    back = db.commit(Restore(TAGS, 900), Restore(CONTENTS, 900))
    tag = Reader(db.conn).tags()[900]
    assert (tag['value'], tag['color']) == ('a', 7) and db.tags() == [900] and db.value(db.DATE, 900) is not None
    assert db.conn.execute("SELECT id FROM contents WHERE deleted = 0 AND id >= 900").fetchall() == [(900,)]
    db.flip(c, True)
    assert db.tags() == [900, 901]
    db.flip(c, False)
    db.flip(back, False)
    assert db.tags() == []


def test_the_last_active_create_delete_or_restore_decides(db):
    c = db.commit(Create(TAGS, 900, {'list_id': db.LIST_A}))
    d, r = db.delete(TAGS, 900), db.commit(Restore(TAGS, 900))
    steps = {c.id: True, d.id: True, r.id: True}
    for on in itertools.product((True, False), repeat=3):
        for commit, active in zip((c, d, r), on):
            if steps[commit.id] != active:
                db.flip(commit, active)
                steps[commit.id] = active
        last = next((kind for kind, active in reversed([*zip('cdr', on)]) if active), None)
        assert (900 in Reader(db.conn).tags()) == (last in ('c', 'r')), on
        db.check()


def test_an_empty_update_writes_nothing(db):
    assert db.commit(Update(TAGS, db.A1, {})) is None
    db.commit(Delete(TAG_LISTS, db.LIST_A))
    refused(db, Update(TAGS, db.A1, {}), match='not alive')


def test_compaction_keeps_an_undone_creation_deleted(db):
    c, tag = db.add_tag()
    db.flip(c, False)
    compaction.compact(db.conn, c.id)
    assert db.row('tags', tag) is None and [t['id'] for t in Reader(db.conn).deleted(TAGS)] == [tag]
    db.commit(Restore(TAGS, tag))
    assert db.row('tags', tag) is not None


def test_compaction_does_not_bring_back_an_undone_update(db):
    """Its creation is off at the horizon: once restored, it has the updates that were on, not the others."""
    c = db.commit(Create(TAGS, 900, {'list_id': db.LIST_A, 'value': 'created'}),
                  Create(PROPERTY_GROUPS, 900, {'name': 'created'}))
    db.commit(Update(TAGS, 900, {'color': 7}))
    undone = db.commit(Update(TAGS, 900, {'value': 'undone', 'parents': [db.A1]}),
                       Update(PROPERTY_GROUPS, 900, {'name': 'undone'}))
    db.flip(undone, False)
    db.flip(c, False)
    compaction.compact(db.conn, undone.id)
    db.commit(Restore(TAGS, 900), Restore(PROPERTY_GROUPS, 900))
    tag = Reader(db.conn).tags()[900]
    assert (tag['value'], tag['color'], tag['parents']) == ('created', 7, [])
    assert Reader(db.conn).property_groups()[900]['name'] == 'created'


def test_what_a_restore_refuses(db):
    db.delete(TAGS, db.A1)
    db.commit(Delete(TAG_LISTS, db.LIST_A))
    refused(db, Restore(TAGS, db.A1), match='not an alive tag_lists')
    assert Reader(db.conn).deleted(TAGS) == []   # hidden with its list
    refused(db, Restore(PROPERTIES, 17), match='1-100')
    refused(db, Restore(4, 1), match='not written by Restore')
    db.commit(Restore(TAGS, db.A1), Restore(TAG_LISTS, db.LIST_A))   # with its list
    db.commit(Value(db.TAGS, 1, [db.A1, db.A2]))
    assert db.tags() == [db.A1, db.A2]
    db.check()


def test_a_restore_looks_at_all_that_the_object_belongs_to(db):
    """The folder of the file is not deleted itself: it is hidden with its source."""
    source, folder, file = 900, 900, 900
    db.commit(Create(FILE_SOURCES, source, {'dtype': 'local', 'root_url': '/x'}),
              Create(FOLDERS, folder, {'source_id': source, 'name': ''}),
              Create(FILES, file, {'folder_id': folder, 'content_id': 1, 'name': 'a'}))
    db.delete(FILES, file)
    db.delete(FILE_SOURCES, source)
    refused(db, Restore(FILES, file), match='not an alive folders')
    db.commit(Restore(FILES, file), Restore(FILE_SOURCES, source))
    assert [f['id'] for f in Reader(db.conn).files(ids=[file])] == [file]


def test_the_hash_of_a_deleted_content_is_bytes(db):
    db.commit(Create(CONTENTS, 900, {'hash': b'\x01ab'}))
    db.delete(CONTENTS, 900)
    assert Reader(db.conn).deleted(CONTENTS)[0]['hash'] == b'\x01ab'


def test_a_restored_content_can_be_the_parent_of_a_new_subcontent(db):
    db.delete(CONTENTS, 1)
    a, b = db.writer.reserve_ids('contents', 2)
    db.commit(Restore(CONTENTS, 1))
    db.commit(Create(CONTENTS, a, {'parent_id': 1, **ZONE}))
    h = Reader(db.conn).content_hashes()[a]
    db.commit(Delete(CONTENTS, a))
    refused(db, Create(CONTENTS, b, {'parent_id': 1, **ZONE}))   # the same zone, so the same hash
    assert Reader(db.conn).deleted(CONTENTS)[0]['id'] == a and h


def test_a_restore_that_makes_a_loop_of_tags_is_accepted_and_the_loop_broken(db):
    db.commit(Update(TAGS, db.A1, {'parents': [db.A2]}), Update(TAGS, db.A3, {'parents': [db.A1]}))
    db.delete(TAGS, db.A1)
    db.commit(Update(TAGS, db.A2, {'parents': [db.A3]}))
    db.commit(Restore(TAGS, db.A1))   # A1 > A2 > A3 > A1
    assert [parents(db)[t] for t in (db.A1, db.A2, db.A3)] == [[db.A2], [db.A3], []]


def test_a_restore_in_a_very_deep_folder(db):
    c = db.commit(Create(FILE_SOURCES, -1, {'dtype': 'local', 'root_url': '/deep'}))
    source, first, last = c.new_ids[(FILE_SOURCES, -1)], 5000, 6200
    db.commit(Create(FOLDERS, first, {'source_id': source, 'name': ''}),
              *[Create(FOLDERS, i, {'source_id': source, 'parent': i - 1, 'name': 'a'}) for i in range(first + 1, last)])
    c = db.commit(Delete(FOLDERS, last - 1))
    db.commit(Restore(FOLDERS, last - 1))
    assert last - 1 in Reader(db.conn).folders()


def test_an_empty_root_url_or_writer_is_refused(db):
    refused(db, Create(FILE_SOURCES, 900, {'dtype': 'local', 'root_url': ''}), match='empty')
    refused(db, Update(PROPERTIES, db.NUM, {'writer': ''}), match='empty')
    db.commit(Update(PROPERTIES, db.NUM, {'writer': None}))


# --- the example of the contract

@pytest.fixture
def merged(db):
    """Tags A and B merged into A, in one group: A set on the cell of B, then B deleted."""
    a, tag_a = db.add_tag('A', list_id=db.LIST_M)
    b, tag_b = db.add_tag('B', list_id=db.LIST_M)
    db.set_mono(tag_a, instance=1)
    on_b = db.set_mono(tag_b, instance=2)
    put = db.commit(Value(db.MONO, 2, tag_a))
    db.commit(Delete(TAGS, tag_b), group_id=put.id)
    assert (db.mono(1), db.mono(2)) == (tag_a, tag_a)
    return a, tag_a, b, tag_b, on_b


def test_merge_then_the_creation_of_a_off(db, merged):
    a, _tag_a, _b, tag_b, _on_b = merged
    db.flip(a, False)
    assert Reader(db.conn).load_column(db.MONO).ids == [] and tag_b not in db.tag_ids()


def test_merge_then_the_creation_of_b_off(db, merged):
    _a, tag_a, b, _tag_b, _on_b = merged
    before = loaded(db.conn)
    db.flip(b, False)
    assert loaded(db.conn) == before and db.mono(2) == tag_a


def test_merge_then_a_cell_of_b_on_again(db):
    _c, tag_a = db.add_tag('A', list_id=db.LIST_M)
    _c, tag_b = db.add_tag('B', list_id=db.LIST_M)
    on_b = db.set_mono(tag_b, instance=2)
    db.flip(on_b, False)
    db.commit(Delete(TAGS, tag_b))   # the merge: no cell holds B
    db.flip(on_b, True)
    assert Reader(db.conn).load_column(db.MONO).ids == []
