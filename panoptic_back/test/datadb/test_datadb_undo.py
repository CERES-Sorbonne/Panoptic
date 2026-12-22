"""Writer: undo / redo stacks.

Undo is LIFO over
your own active commits and redo its mirror, per author (`author` None is its own stack); a
new edit ends the author's undone branch. A value write and a row update log the intent, not
the diff: a write that sets what is already there is a commit (it asserts it), so it outlives
the undo of an older write. Only a payload that names nothing to log makes no commit.
Compaction is tested in test_datadb_compaction.py.
"""
import random

import pytest

from datadb_harness import Db, ids
from panoptic_datadb.table_ids import INSTANCES, INSTANCE_VALUES, PROPERTIES, TAGS
from panoptic_datadb.writer import Create, Update, Value


@pytest.fixture
def db(tmp_path):
    d = Db(tmp_path / 'data.db')
    yield d
    d.check()
    d.close()


# ---------------------------------------------------------------------------------------------
# stack basics

def test_nothing_to_undo_or_redo_on_an_untouched_history(db):
    assert db.undo() == []
    assert db.redo() == []
    assert db.stacks() == ([], [])


def test_undo_is_lifo_over_your_own_commits(db):
    a, b, c = db.set_num(1), db.set_num(2), db.set_num(3)
    assert db.num() == 3
    assert ids(db.undo()) == c.id and db.num() == 2
    assert ids(db.undo()) == b.id and db.num() == 1
    assert ids(db.undo()) == a.id and db.num() is None
    assert db.undo() == []


def test_redo_mirrors_undo(db):
    a, b, c = db.set_num(1), db.set_num(2), db.set_num(3)
    db.undo(); db.undo()
    assert db.num() == 1
    assert ids(db.redo()) == b.id and db.num() == 2
    assert ids(db.redo()) == c.id and db.num() == 3
    assert db.redo() == []
    assert db.stacks() == ([a.id, b.id, c.id], [])


def test_undo_all_then_redo_all_round_trips(db):
    db.set_num(1); db.set_tags([db.A1, db.A2]); db.rename_prop('renamed'); db.set_num(7)
    before = (db.num(), db.tags(), db.prop_name())
    while db.undo():
        pass
    assert (db.num(), db.tags(), db.prop_name()) == (None, [], 'num')
    while db.redo():
        pass
    assert (db.num(), db.tags(), db.prop_name()) == before


def test_stacks_track_each_toggle(db):
    a, b, c = db.set_num(1), db.set_num(2), db.set_num(3)
    assert db.stacks() == ([a.id, b.id, c.id], [])
    db.undo()
    assert db.stacks() == ([a.id, b.id], [c.id])
    db.undo()
    assert db.stacks() == ([a.id], [b.id, c.id])
    db.redo()
    assert db.stacks() == ([a.id, b.id], [c.id])


def test_undo_never_reaches_the_baseline(db):
    db.set_num(1)
    db.undo()
    assert db.undo() == []
    assert db.writer.set_commit_active(0, False) == []
    assert db.conn.execute("SELECT active FROM commits WHERE id = 0").fetchone() == (1,)


# ---------------------------------------------------------------------------------------------
# per-author stacks

def test_undo_only_touches_your_own_commits(db):
    mine = db.set_num(1, author='u1')
    theirs = db.set_num(2, author='u2')
    assert ids(db.undo('u1')) == mine.id       # not the newer commit of u2
    assert db.num() == 2                        # u2's value still wins
    assert db.undo('u1') == []
    assert ids(db.undo('u2')) == theirs.id
    assert db.num() is None


def test_redo_only_touches_your_own_commits(db):
    db.set_num(1, author='u1')
    db.set_num(2, author='u2')
    db.undo('u2')
    assert db.redo('u1') == []
    assert db.redo('u2') != []
    assert db.num() == 2


def test_authorless_commits_are_their_own_stack(db):
    db.set_num(5, author=None)
    assert db.stacks('u1') == ([], [])
    assert db.undo('u1') == []
    assert db.stacks(None)[0][-1] != db.setup       # the setup commit is on it too
    assert db.undo(None) != []
    assert db.num() is None


# ---------------------------------------------------------------------------------------------
# a new edit ends the undone branch

def test_new_edit_after_an_undo_clears_the_redo_stack(db):
    db.set_num(1)
    undone = ids(db.undo())
    assert db.stacks() == ([], [undone])
    fresh = db.set_num(9)
    assert db.stacks() == ([fresh.id], [])
    assert db.redo() == []
    assert db.conn.execute("SELECT redoable FROM commits WHERE id = ?", (undone,)).fetchone() == (0,)


def test_a_superseded_commit_never_comes_back_through_redo(db):
    db.set_num(1)
    db.set_num(2)
    db.undo()                     # back to 1
    db.set_num(3)                 # new branch: the commit that set 2 is gone for good
    assert db.redo() == []
    assert db.num() == 3
    db.undo()
    assert db.num() == 1          # not 2
    db.undo()
    assert db.num() is None


def test_removing_a_tag_twice_around_an_undo_leaves_no_dead_undo(db):
    db.set(db.IMG_TAGS, 1, [db.I1])
    assert db.image_tags() == [db.I1]
    db.set(db.IMG_TAGS, 1, [])
    db.undo()
    assert db.image_tags() == [db.I1]
    db.set(db.IMG_TAGS, 1, [])
    assert db.redo() == []
    db.undo()
    assert db.image_tags() == [db.I1]
    assert db.shadowed_commits() == []


def test_undoing_the_new_edit_puts_it_back_on_the_redo_stack(db):
    db.set_num(1)
    db.undo()
    fresh = db.set_num(9)
    assert ids(db.undo()) == fresh.id
    assert db.stacks() == ([], [fresh.id])
    assert ids(db.redo()) == fresh.id
    assert db.num() == 9


def test_discarding_is_per_author(db):
    db.set_num(1, author='u1')
    db.undo('u1')
    c = db.set_num(2, author='u2')
    assert db.redo('u1') != []                  # u1's redo survives u2's work
    assert db.stacks('u2') == ([c.id], [])


def test_only_the_discarded_branch_leaves_the_stack(db):
    keep = db.set_num(1)
    db.set_num(2)
    db.undo()
    fresh = db.set_num(3)
    assert db.stacks() == ([keep.id, fresh.id], [])


# ---------------------------------------------------------------------------------------------
# intent, not diff: a write that sets what is already there is a commit of its own

def test_setting_the_same_value_asserts_it(db):
    first = db.set_num(5)
    second = db.set_num(5)
    assert second is not None
    assert db.commit_ids() == [db.setup, first.id, second.id]
    db.undo()
    assert db.num() == 5          # the first write still holds
    db.undo()
    assert db.num() is None


def test_two_users_setting_the_same_value_both_have_to_undo(db):
    a = db.set_num(5, author='u1')
    db.set_num(5, author='u2')
    db.flip(a, False)
    assert db.num() == 5          # u2 asked for 5 too


def test_two_users_adding_the_same_tag_both_have_to_undo(db):
    from panoptic_datadb.writer import TagRow
    a = db.set_tags([db.A1], author='u1')
    db.set_tags([db.A1], author='u2')
    db.flip(a, False)
    assert db.tags() == [db.A1]
    b = db.commit(TagRow(db.TAGS, 1, db.A2), author='u1')
    db.commit(TagRow(db.TAGS, 1, db.A2), author='u2')
    db.flip(b, False)
    assert db.tags() == [db.A1, db.A2]


def test_two_users_renaming_the_same_way_both_have_to_undo(db):
    a = db.rename_prop('x', author='u1')
    db.rename_prop('x', author='u2')
    db.flip(a, False)
    assert db.prop_name() == 'x'


def test_setting_the_same_value_on_a_cleared_cell_does_commit(db):
    db.set_num(5)
    db.undo()
    assert db.set_num(5) is not None
    assert db.num() == 5


def test_a_re_sent_mode_is_not_logged(db):
    """Fields that only make sense as a change (`_LOGGED_ON_CHANGE`) are not asserted."""
    from panoptic_datadb.writer import Update
    from panoptic_datadb.table_ids import PROPERTIES
    c = db.commit(Update(PROPERTIES, db.NUM, {'mode': 'instance', 'dtype': 'number', 'name': 'z'}))
    assert db.conn.execute("SELECT changes FROM entity_log WHERE commit_id = ?",
                           (c.id,)).fetchone() == ('{"name":"z"}',)
    assert db.commit(Update(PROPERTIES, db.NUM, {'mode': 'instance'})) is None


def test_deleting_what_is_already_deleted_makes_no_commit(db):
    _, tag = db.add_tag()
    first = db.delete(TAGS, tag)
    assert first is not None
    assert db.delete(TAGS, tag) is None
    assert db.stacks()[0][-1] == first.id
    db.undo()
    assert db.row('tags', tag) is not None


def test_an_empty_tag_set_on_an_empty_cell_makes_no_commit(db):
    db.set_tags([db.A1])
    db.set_tags([])
    before = db.commit_ids()
    assert db.set_tags([]) is None              # the whole set: no stored tag to remove
    assert db.commit_ids() == before
    assert db.set(db.NUM, 1, None) is not None  # clearing an empty cell asserts it empty


def test_an_unchanged_cell_is_logged_beside_a_change(db):
    db.set_num(5)
    c = db.commit(Value(db.NUM, 1, 5), Value(db.NUM, 2, 8))
    assert c is not None
    assert (db.num(1), db.num(2)) == (5, 8)
    assert db.conn.execute("SELECT count(*) FROM entity_log WHERE commit_id = ?",
                           (c.id,)).fetchone() == (2,)
    db.undo()
    assert (db.num(1), db.num(2)) == (5, None)


def test_every_undo_in_a_long_session_does_something(db):
    db.set_num(1); db.set_num(2)
    db.set_tags([db.A1]); db.set_tags([db.A1, db.A2]); db.set_tags([db.A2])
    db.undo(); db.set_tags([db.A1, db.A3])
    db.rename_prop('x'); db.rename_prop('y')
    db.undo(); db.undo(); db.redo()
    db.set_mono(db.M1); db.set_mono(db.M2)
    db.set_num(3)
    end = db.state()
    undone = db.walk_undo()
    assert undone == sorted(undone, reverse=True)
    assert db.walk_redo() == sorted(undone)
    assert db.state() == end


# ---------------------------------------------------------------------------------------------
# what the stacks do to real data

def test_tag_assignment_round_trip(db):
    a1, a2 = db.A1, db.A2
    db.set_tags([a1]); db.set_tags([a1, a2]); db.set_tags([a2])
    assert db.tags() == [a2]
    db.undo(); assert db.tags() == [a1, a2]
    db.undo(); assert db.tags() == [a1]
    db.undo(); assert db.tags() == []
    db.redo(); assert db.tags() == [a1]
    db.redo(); assert db.tags() == [a1, a2]
    db.redo(); assert db.tags() == [a2]


def test_mono_tag_round_trip(db):
    db.set_mono(db.M1); db.set_mono(db.M2); db.set_mono(db.M3)
    assert db.mono() == db.M3
    db.undo(); assert db.mono() == db.M2
    db.undo(); assert db.mono() == db.M1
    db.redo(); assert db.mono() == db.M2
    db.redo(); assert db.mono() == db.M3


def test_undo_of_a_tag_deletion_restores_its_assignments(db):
    db.set_tags([db.A1])
    db.delete(TAGS, db.A1)
    assert db.tags() == []
    db.undo()
    assert db.tags() == [db.A1]
    assert db.row('tags', db.A1) is not None


def test_undo_of_a_property_creation_hides_its_values_and_redo_restores_them(db):
    create = db.commit(Create(PROPERTIES, -1, {'dtype': 'text', 'mode': 'instance', 'name': 'p'}))
    pid = create.new_ids[(PROPERTIES, -1)]
    db.set(pid, 1, 'hello', author='u2')
    db.flip(create, False)
    assert db.row('properties', pid) is None
    assert db.value(pid, 1) is None
    db.flip(create, True)
    assert db.prop_name(pid) == 'p'
    assert db.value(pid, 1) == 'hello'


# ---------------------------------------------------------------------------------------------
# the commit timeline

def test_timeline_disable_puts_a_commit_on_the_redo_stack(db):
    a = db.set_num(1)
    db.set_num(2)
    db.flip(a, False)
    assert db.stacks()[1] == [a.id]
    assert ids(db.redo()) == a.id


def test_flipping_to_the_current_state_writes_nothing(db):
    a = db.set_num(1)
    seq = db.seq()
    assert db.flip(a, True) == []
    assert db.writer.set_commit_active(999, False) == []
    assert db.seq() == seq


# ---------------------------------------------------------------------------------------------
# several users at once

def test_users_undo_their_own_work_independently(db):
    db.set_num(1, author='u1', instance=1)
    db.set_num(2, author='u2', instance=2)
    db.rename_prop('from-u1', author='u1')
    db.undo('u1')
    assert db.prop_name() == 'num'
    assert (db.num(1), db.num(2)) == (1, 2)
    db.undo('u2')
    assert (db.num(1), db.num(2)) == (1, None)
    db.undo('u1')
    assert (db.num(1), db.num(2)) == (None, None)


def test_two_users_deleting_the_same_cell_both_have_to_undo(db):
    db.set(db.IMG_TAGS, 1, [db.I1])
    first = db.set(db.IMG_TAGS, 1, [], author='u1')
    db.flip(first, False)                       # u2 still sees the tag
    second = db.set(db.IMG_TAGS, 1, [], author='u2')
    db.flip(first, True)                        # ...and u1's delete lands after all
    assert second is not None and second.id != first.id
    assert db.image_tags() == []
    db.undo('u2')
    assert db.image_tags() == []                # u1's delete still holds
    db.undo('u1')
    assert db.image_tags() == [db.I1]


def test_one_users_edit_does_not_disturb_the_others_stack(db):
    a = db.set_num(1, author='u1')
    db.undo('u1')
    for i in range(3):
        db.set_num(10 + i, author='u2')
    assert db.stacks('u1') == ([], [a.id])
    assert ids(db.redo('u1')) == a.id


# ---------------------------------------------------------------------------------------------
# randomized sessions against a reference model

class Model:
    """What the stacks and the cell value should be, without SQL."""

    def __init__(self, first_id):
        self.commits = []          # {'id', 'author', 'value', 'active', 'redoable'}
        self.next_id = first_id

    def value(self):
        live = [c for c in self.commits if c['active']]
        return max(live, key=lambda c: c['id'])['value'] if live else None

    def edit(self, author, value):
        for c in self.commits:
            if c['author'] == author and not c['active']:
                c['redoable'] = False
        self.commits.append({'id': self.next_id, 'author': author, 'value': value,
                             'active': True, 'redoable': True})
        self.next_id += 1
        return self.commits[-1]['id']

    def undo(self, author):
        live = [c for c in self.commits if c['active'] and c['author'] == author]
        if not live:
            return None
        c = max(live, key=lambda c: c['id'])
        c['active'], c['redoable'] = False, True
        return c['id']

    def redo(self, author):
        dead = [c for c in self.commits
                if not c['active'] and c['redoable'] and c['author'] == author]
        if not dead:
            return None
        c = min(dead, key=lambda c: c['id'])
        c['active'] = True
        return c['id']

    def stacks(self, author):
        mine = sorted((c for c in self.commits if c['author'] == author), key=lambda c: c['id'])
        return ([c['id'] for c in mine if c['active']],
                [c['id'] for c in mine if not c['active'] and c['redoable']])


@pytest.mark.parametrize('seed', range(12))
def test_random_session_matches_the_model(tmp_path, seed):
    rng = random.Random(seed)
    db = Db(tmp_path / f'fuzz{seed}.db')
    model = Model(db.setup + 1)
    authors = ['u1', 'u2']
    try:
        for step in range(60):
            author = rng.choice(authors)
            action = rng.choices(['edit', 'undo', 'redo'], weights=[5, 3, 3])[0]
            if action == 'edit':
                value = rng.randrange(4)
                got = db.set_num(value, author=author)
                assert (got.id if got else None) == model.edit(author, value), f'step {step}'
            elif action == 'undo':
                assert ids(db.undo(author)) == model.undo(author), f'step {step} undo'
            else:
                assert ids(db.redo(author)) == model.redo(author), f'step {step} redo'
            assert db.num() == model.value(), f'step {step} value'
            for a in authors:
                assert db.stacks(a) == model.stacks(a), f'step {step} stacks {a}'
        db.check()
        for author in authors:
            while db.undo(author):
                pass
        assert db.num() is None
        db.check()
    finally:
        db.close()


@pytest.mark.parametrize('seed', range(8))
def test_random_session_undoes_all_the_way_back(tmp_path, seed):
    """Undoing everything returns to the start, every step visible, and redoing everything
    returns to where the undos began."""
    rng = random.Random(seed)
    db = Db(tmp_path / f'rewind{seed}.db')
    try:
        for _ in range(40):
            action = rng.choices(['num', 'tags', 'mono', 'rename', 'undo', 'redo'],
                                 weights=[4, 4, 2, 2, 3, 2])[0]
            if action == 'num':
                db.set_num(rng.randrange(4))
            elif action == 'tags':
                db.set_tags(sorted(rng.sample([db.A1, db.A2, db.A3], rng.randrange(4))))
            elif action == 'mono':
                db.set_mono(rng.choice([db.M1, db.M2, db.M3, None]))
            elif action == 'rename':
                db.rename_prop(f'n{rng.randrange(3)}')
            elif action == 'undo':
                db.undo()
            else:
                db.redo()
        db.walk_redo(visible=False)
        end = db.state()
        undone = db.walk_undo(visible=False)   # a re-assert's undo shows nothing
        assert (db.num(), db.tags(), db.mono(), db.prop_name()) == (None, [], None, 'num')
        assert db.walk_redo(visible=False) == sorted(undone)
        assert db.state() == end
        db.check()
    finally:
        db.close()


def test_a_cell_emptied_while_its_owner_was_gone_is_sent(db):
    """The value undone, then the instance deleted and brought back: a reader from before the undo
    sees an alive instance, and learns from the dead cell that it holds no value."""
    from panoptic_datadb.reader import Reader
    db.set_num(5)
    seq = db.seq()
    db.undo()
    db.delete(INSTANCES, 1)
    db.undo()
    changes = Reader(db.conn).changes_since(seq)
    assert (INSTANCE_VALUES, db.NUM, 1, 0) in {row[:4] for row in changes.dead_rows}
