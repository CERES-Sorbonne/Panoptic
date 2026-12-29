"""One test per rule of the contract that nothing else checks, and per wrong write that must be refused."""
import itertools
import json
import random
from fractions import Fraction
from types import SimpleNamespace

import pytest

from harness import Db, add_structure, result_rows
from test_stress import Front, loaded
from panoptic_db.data import codec, compaction, resolver
from panoptic_db.data.codec import ValueTypeError
from panoptic_db.data.errors import WriteError
from panoptic_db.data.reader import Reader
from panoptic_db.data.table_ids import (
    CONTENTS, FILES, FILE_SOURCES, FOLDERS, INSTANCE_TAG_VALUES, INSTANCE_VALUES, INSTANCES, PROPERTIES,
    PROPERTY_GROUPS, SYSTEM_PROPERTY_IDS, TAGS, visible_cells, TAG_LISTS,
)
from panoptic_db.data.writer import Create, Delete, Restore, TagRow, Update, Value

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
    return {i: json.loads(p or '[]') for i, p in db.conn.execute("SELECT id, parents FROM tags WHERE deleted = 0")}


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
    """a gets parent c: the link b -> a comes back, and closes a -> c -> b -> a. The resolver would cut the
    older link c -> b, not the one added."""
    broken_loop(db, db.A1, db.A2, db.A3)
    refused(db, Update(TAGS, db.A1, {'parents': [db.A3]}), match='inside itself')


def test_a_write_that_only_removes_a_link_is_accepted(db):
    broken_loop(db, db.A1, db.A2, db.A3)
    db.commit(Update(TAGS, db.A1, {'parents': []}))
    assert parents(db)[db.A2] == [db.A1]


def test_removing_a_link_can_hide_another_one(db):
    """Two crossing loops. Without a -> b, the hidden link b -> a comes back and c -> b is the one hidden."""
    a, b, c = db.A1, db.A2, db.A3
    x = db.commit(Update(TAGS, a, {'parents': [b, c]}))
    db.flip(x, False)
    db.commit(Update(TAGS, b, {'parents': [a]}), Update(TAGS, c, {'parents': [b]}))
    db.flip(x, True)
    shown = lambda: [parents(db)[t] for t in (a, b, c)]
    assert shown() == [[b, c], [], [b]]
    db.commit(Update(TAGS, a, {'parents': [c]}))
    assert shown() == [[c], [a], []]
    db.commit(Update(TAGS, a, {'parents': []}))   # no loop left: it is back
    assert shown() == [[], [a], [b]]


def test_an_added_link_outside_the_loop_is_accepted(db):
    """The commit removes a link of a loop, which cuts another one, and adds a link that is in no loop."""
    broken_loop(db, db.A1, db.A2, db.A3)
    _c, tag = db.add_tag('t', list_id=db.LIST_A)
    db.commit(Update(TAGS, db.A1, {'parents': []}), Update(TAGS, tag, {'parents': [db.A3]}))
    assert parents(db)[db.A2] == [db.A1] and parents(db)[tag] == [db.A3]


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
    db.commit(TagRow(db.TAGS, 1, db.A2, add=False), TagRow(db.TAGS, 1, db.A3))
    db.flip(deleted, False)
    assert db.tags(1) == [db.A1, db.A3]


# --- several changes of a cell in one commit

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
    changed = db.commit(TagRow(pid, 1, db.A2, weight=.9))
    db.commit(TagRow(pid, 1, db.A3, weight=1))
    db.flip(hidden, False)
    assert tag_weights(db, pid, 1) == {db.A1: .5, db.A2: .9, db.A3: 1.0}
    db.flip(changed, False)
    db.commit(TagRow(pid, 1, db.A3, add=False))
    assert tag_weights(db, pid, 1) == {db.A1: .5, db.A2: .5}
    db.commit(Value(pid, 1, [(db.A1, .1)]), TagRow(pid, 1, db.A1, weight=.2), TagRow(pid, 1, db.A3, weight=0))
    assert tag_weights(db, pid, 1) == {db.A1: .2, db.A3: 0.0}


def test_only_the_writer_of_a_property_writes_its_values(db):
    plugin, other = 'plugin:a', 'plugin:b'
    db.commit(Value(db.NUM, 1, 1), Value(db.TAGS, 1, [db.A1]))
    db.commit(*[Update(PROPERTIES, p, {'writer': plugin}) for p in (db.NUM, db.TAGS)])
    for change in (Value(db.NUM, 1, 2), Value(db.NUM, 1, None), Value(db.TAGS, 1, []), TagRow(db.TAGS, 1, db.A2),
                   TagRow(db.TAGS, 1, db.A1, add=False)):
        refused(db, change, match='only commits of source')
        with pytest.raises(WriteError, match='only commits of source'):
            db.writer.commit(other, 'u1', [change])
    c = db.writer.commit(plugin, 'u1', [Value(db.NUM, 1, 3), TagRow(db.TAGS, 1, db.A2)])
    assert db.num(1) == 3 and db.tags(1) == [db.A1, db.A2]
    db.flip(c, False)   # a switch is not a write of the values
    assert db.num(1) == 1 and db.tags(1) == [db.A1]
    db.commit(Update(PROPERTIES, db.NUM, {'name': 'mine'}), Delete(INSTANCES, 1))   # nor is this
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
    db.commit(Value(db.TAGS, 1, [db.A1]), TagRow(db.TAGS, 1, db.A1))
    db.commit(TagRow(db.TAGS, 1, db.A1))
    assert db.tags(1) == [db.A1]


def test_a_tag_row_adds_or_removes(db):
    for add in ('no', None, 1, 0):
        refused(db, TagRow(db.TAGS, 1, db.A1, add=add), match='adds')


def test_the_weight_of_a_tag_row_is_checked(db):
    pid = weighted_prop(db)
    for weight in (None, 2, -1, True, 'x', float('nan')):
        refused(db, TagRow(pid, 1, db.A1, weight=weight), error=ValueTypeError)
    refused(db, TagRow(pid, 1, db.A1, add=False, weight=.5), match='takes a weight')
    refused(db, TagRow(db.TAGS, 1, db.A1, weight=.5), match='takes a weight')


def test_the_changes_of_a_cell_in_one_commit_apply_in_order(db):
    """Every sequence of 3 changes gives the same cell in one commit and in three."""
    a, b = db.A1, db.A2
    kinds = [lambda c: Value(db.TAGS, c, [a]), lambda c: Value(db.TAGS, c, []),
             lambda c: TagRow(db.TAGS, c, a), lambda c: TagRow(db.TAGS, c, b),
             lambda c: TagRow(db.TAGS, c, a, add=False)]
    for steps in itertools.product(kinds, repeat=3):
        db.commit(Value(db.TAGS, 1, [b, db.A3]), Value(db.TAGS, 2, [b, db.A3]))
        db.commit(*(step(1) for step in steps))
        for step in steps:
            db.commit(step(2))
        assert db.tags(1) == db.tags(2)


def test_a_change_that_a_later_one_replaces_must_be_valid(db):
    dead = db.A3
    db.commit(Delete(TAGS, dead))
    good = Value(db.TAGS, 1, [db.A1])
    for bad in (0, '', 5, 'ab', ['x'], [1.0], {db.A1: 1}, [[db.A1, .5]], [dead]):
        refused(db, Value(db.TAGS, 1, bad), good, error=ValueTypeError)
        refused(db, Value(db.TAGS, 1, bad), TagRow(db.TAGS, 1, db.A1), error=ValueTypeError)
    for add in (True, False):
        refused(db, TagRow(db.TAGS, 1, dead, add=add), good, error=ValueTypeError)
    refused(db, Value(db.NUM, 1, 'x'), Value(db.NUM, 1, 1), error=ValueTypeError)
    refused(db, Value(db.MONO, 1, dead), Value(db.MONO, 1, None), error=ValueTypeError)


def test_an_update_that_a_later_one_replaces_must_be_valid(db):
    db.commit(Delete(TAGS, db.A3), Update(TAGS, db.A2, {'parents': [db.A1]}))
    list_id = db.conn.execute("SELECT list_id FROM tags WHERE id = ?", (db.A1,)).fetchone()[0]
    for bad, good in (({'parents': [db.A3]}, {'parents': []}), ({'parents': [db.A1]}, {'parents': []}),
                      ({'parents': [db.A2]}, {'parents': []}), ({'list_id': 99}, {'list_id': list_id})):
        refused(db, Update(TAGS, db.A1, bad), Update(TAGS, db.A1, good))
    refused(db, Update(INSTANCES, 1, {'contents': [10 ** 6]}), Update(INSTANCES, 1, {'contents': [1]}))
    refused(db, Update(PROPERTIES, 17, {'name': 'x'}), Update(PROPERTIES, 17, {'name': 'width'}))
    db.commit(Update(TAGS, db.A1, {'value': 'one'}), Update(TAGS, db.A1, {'value': 'two'}))
    assert db.conn.execute("SELECT value FROM tags WHERE id = ?", (db.A1,)).fetchone()[0] == 'two'


def test_deleting_twice_is_accepted_and_deleting_the_unknown_refused(db):
    created = db.commit(Create(TAGS, 50, {'list_id': db.conn.execute("SELECT id FROM tag_lists").fetchone()[0]}))
    db.flip(created, False)
    db.commit(Delete(TAGS, db.A3), Delete(INSTANCES, 4), Delete(CONTENTS, 4))
    again = [Delete(TAGS, db.A3), Delete(INSTANCES, 4), Delete(CONTENTS, 4), Delete(TAGS, 50)]
    db.commit(*again)
    db.commit(*again, Value(db.NUM, 1, 5))
    for table in (TAGS, INSTANCES, CONTENTS, PROPERTIES, FILES):
        refused(db, Value(db.NUM, 1, 6), Delete(table, 10 ** 6), match='does not exist')


def test_a_subcontent_goes_with_its_parent_in_the_same_commit(db):
    sub = db.writer.reserve_ids('contents', 1)[0]
    db.commit(Create(CONTENTS, sub, {'parent_id': 1, **ZONE}))
    refused(db, Delete(CONTENTS, 1), Update(INSTANCES, 2, {'contents': [2, sub]}), match='not alive')
    refused(db, Delete(CONTENTS, 1), Create(INSTANCES, 900, {'contents': [sub]}), match='not alive')
    db.commit(Delete(CONTENTS, 2), Update(INSTANCES, 2, {'contents': [sub]}))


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
    refused(db, Create(TAGS, 900, {'value': 'x'}), Update(TAGS, 900, {'list_id': db.LIST_A}), match='required')
    refused(db, Create(PROPERTIES, 900, {'dtype': 'tag', 'mode': 'instance'}),
            Update(PROPERTIES, 900, {'tag_list_id': db.LIST_A}), match='set once')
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
    good = [Value(db.NUM, 1, 5), TagRow(db.TAGS, 2, db.A1), Update(PROPERTIES, db.TEXT, {'name': 'new'}),
            Delete(INSTANCES, 4)]
    unknown = 10 ** 6
    for bad in (Create(TAGS, unknown, {'value': 'no list'}), Update(PROPERTIES, db.NUM, {'unknown': 1}),
                Update(TAGS, db.A3, {'value': 'deleted'}), Update(TAGS, unknown, {'value': 'unknown'}),
                Update(TAGS, db.A1, {'parents': [db.A3]}), Delete(PROPERTIES, 17), Delete(INSTANCES, 'x'),
                Value(db.NUM, 1, '12'), Value(db.NUM, unknown, 1), Value(unknown, 1, 1), Value(db.MONO, 1, db.A3),
                TagRow(db.TAGS, 1, db.A3), 'not a change'):
        for place in (0, 2, 4):
            refused(db, *good[:place], bad, *good[place:], error=(WriteError, ValueTypeError))
    assert db.commit(*good)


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
        some = rng.sample(alive_tags, rng.randrange(len(alive_tags) + 1) if kind == 'set' else 1)
        value = {t: rng.choice([0.0, .25, .5, 1.0]) if pid == weighted else None for t in some}
        if kind == 'set':
            write = Value(pid, row, list(value.items()) if pid == weighted else some)
        else:
            write = TagRow(pid, row, some[0], kind == 'add', value[some[0]] if kind == 'add' else None)
        return write, (kind, (pid, row), value)

    for _ in range(120):
        step = rng.choices(['values', 'delete', 'flip', 'compact', 'erase', 'vacuum'], [30, 8, 30, 3, 5, 5])[0]
        gone = deleted()
        alive_tags = [t for t in tags if (TAGS, t) not in gone]
        alive_rows = [i for i in rows if (INSTANCES, i) not in gone]
        open_ = [i for i in commits if i > frozen]
        if step == 'values' and alive_tags and alive_rows:
            pairs = [random_change(alive_tags, alive_rows) for _ in range(rng.choice([1, 1, 2, 3, 5]))]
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
        elif step == 'vacuum':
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

@pytest.mark.parametrize('tag', [True, '1', 1.0, None, 0])
def test_the_tag_of_a_tag_row_is_checked(db, tag):
    for add in (True, False):
        refused(db, TagRow(db.TAGS, 1, tag, add=add), error=ValueTypeError)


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


def test_two_creates_of_a_content_in_one_commit_must_be_the_same(db):
    """An import can find one image twice; two hashes for one id are a mistake."""
    i = db.writer.reserve_ids('contents', 1)[0]
    refused(db, Create(CONTENTS, i, {'hash': b'\x01ab'}), Create(CONTENTS, i, {'hash': b'\x01cd'}), match='twice')
    same = Create(CONTENTS, i, {'hash': b'\x01ab'})
    db.commit(same, same)
    assert db.conn.execute("SELECT hash FROM contents WHERE id = ?", (i,)).fetchone() == (b'\x01ab',)


def test_no_zone_in_a_content_deleted_by_the_same_commit(db):
    sub = db.writer.reserve_ids('contents', 1)[0]
    refused(db, Delete(CONTENTS, 1), Create(CONTENTS, sub, {'parent_id': 1, **ZONE}), match='not alive')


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


def test_an_undone_creation_is_not_restored(db):
    c, tag = db.add_tag()
    db.flip(c, False)
    refused(db, Value(db.NUM, 1, 6), Restore(TAGS, tag), match='creation is switched off')
    assert Reader(db.conn).deleted(TAGS) == []


def test_compaction_does_not_bring_back_an_undone_creation(db):
    """Its creation is switched off below the horizon, a restore stays above it."""
    c, tag = db.add_tag()
    d = db.delete(TAGS, tag)
    r = db.commit(Restore(TAGS, tag), Value(db.NUM, 1, 6))
    db.flip(c, False)
    compaction.compact(db.conn, d.id)
    assert db.row('tags', tag) is None
    db.check()
    db.flip(r, False)
    db.flip(r, True)
    assert db.row('tags', tag) is None
    db.commit(Restore(TAGS, tag))   # its creation is no longer known as switched off
    assert db.row('tags', tag) is not None
    db.check()


def test_what_a_restore_refuses(db):
    db.delete(TAGS, db.A1)
    db.commit(Delete(TAG_LISTS, db.LIST_A))
    refused(db, Restore(TAGS, db.A1), match='not an alive tag_lists')
    assert Reader(db.conn).deleted(TAGS) == []   # hidden with its list
    refused(db, Restore(TAG_LISTS, db.LIST_A), Delete(TAG_LISTS, db.LIST_A), match='same commit')
    refused(db, Restore(TAG_LISTS, db.LIST_A), Update(TAG_LISTS, db.LIST_A, {'name': 'x'}), match='same commit')
    refused(db, Restore(PROPERTIES, 17), match='1-100')
    refused(db, Restore(4, 1), match='not written by Restore')
    # with its list, and used by the same commit
    db.commit(Value(db.TAGS, 1, [db.A1, db.A2]), Restore(TAGS, db.A1), Restore(TAG_LISTS, db.LIST_A))
    assert db.tags() == [db.A1, db.A2]
    db.check()


def test_a_restored_content_can_be_the_parent_of_a_new_subcontent(db):
    db.delete(CONTENTS, 1)
    a, b = db.writer.reserve_ids('contents', 2)
    db.commit(Restore(CONTENTS, 1), Create(CONTENTS, a, {'parent_id': 1, **ZONE}))
    h = Reader(db.conn).content_hashes()[a]
    db.commit(Delete(CONTENTS, a))
    refused(db, Create(CONTENTS, b, {'parent_id': 1, **ZONE}))   # the same zone, so the same hash
    assert Reader(db.conn).deleted(CONTENTS)[0]['id'] == a and h


def test_a_restore_that_closes_a_loop_of_tags_is_refused(db):
    db.commit(Update(TAGS, db.A1, {'parents': [db.A2]}), Update(TAGS, db.A3, {'parents': [db.A1]}))
    db.delete(TAGS, db.A1)
    db.commit(Update(TAGS, db.A2, {'parents': [db.A3]}))   # A2 > A3 > A1 (deleted) > A2
    refused(db, Restore(TAGS, db.A1), match='inside itself')


def test_an_empty_root_url_or_writer_is_refused(db):
    refused(db, Create(FILE_SOURCES, 900, {'dtype': 'local', 'root_url': ''}), match='empty')
    refused(db, Update(PROPERTIES, db.NUM, {'writer': ''}), match='empty')
    db.commit(Update(PROPERTIES, db.NUM, {'writer': None}))


# --- the example of the contract

@pytest.fixture
def merged(db):
    """Tags A and B merged into A, in one commit: A set on the cell of B, B deleted."""
    a, tag_a = db.add_tag('A', list_id=db.LIST_M)
    b, tag_b = db.add_tag('B', list_id=db.LIST_M)
    db.set_mono(tag_a, instance=1)
    on_b = db.set_mono(tag_b, instance=2)
    db.commit(Value(db.MONO, 2, tag_a), Delete(TAGS, tag_b))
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
