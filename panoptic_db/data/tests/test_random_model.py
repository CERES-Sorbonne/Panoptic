"""Random histories of cells and of the objects that own them, against a model that folds every commit from
zero and shares no code with the core. Covers every type with tags, restores, compactions, erases, and clients
that sync often or rarely.

`python test_random_model.py LOW HIGH` runs the seeds from LOW up to HIGH, not included."""
import random
import sys
from collections import Counter
from pathlib import Path

if __name__ == '__main__':
    sys.path[:0] = [str(Path(__file__).parents[3])]

import pytest

from harness import Db
from test_stress import Front, loaded
from panoptic_db.data import compaction, reader, resolver
from panoptic_db.data.codec import ValueTypeError
from panoptic_db.data.errors import WriteError
from panoptic_db.data.reader import Reader
from panoptic_db.data.table_ids import CONTENTS, INSTANCES, PROPERTIES, TABLES, TAG_LISTS, TAGS
from panoptic_db.data.writer import Create, Delete, Restore, AddTags, RemoveTags, Value

STEPS = 70
OBJECTS = (TAG_LISTS, TAGS, PROPERTIES, CONTENTS, INSTANCES)
MULTI = ('multi_tags', 'weighted_multi_tags')
ACTIONS = {'values': 22, 'restore': 10, 'delete': 10, 'create': 8, 'flip': 24, 'compact': 3, 'dead cells': 3,
           'erase one': 2, 'erase all': 1, 'refused': 3}


class Model:
    """`commits`: id -> [active, changes]. A change is `(kind, table, id)` for an object, `('set', property, row,
    value)` or `('add' or 'remove', property, row, tags)` for a cell."""

    def __init__(self):
        self.commits = {}
        self.fields = {}   # (table, id) -> the fields of its create
        self.horizon = 0

    def _by_log(self) -> dict:
        """`{object: alive}` of the objects whose creation is on, whatever their owners."""
        out = {}
        for _id, (on, changes) in sorted(self.commits.items()):
            for kind, *what in changes if on else ():
                key = tuple(what[:2])
                if kind == 'create':
                    out[key] = True
                elif kind in ('delete', 'restore') and key in out:
                    out[key] = kind == 'restore'
        return out

    def _owner(self, key):
        table, fields = key[0], self.fields[key]
        if table == CONTENTS:
            return (CONTENTS, fields['parent_id']) if 'parent_id' in fields else None
        list_id = fields.get({TAGS: 'list_id', PROPERTIES: 'tag_list_id'}.get(table))
        return None if list_id is None else (TAG_LISTS, list_id)

    def alive(self) -> set:
        by_log = self._by_log()
        return {k for k, on in by_log.items() if on and by_log.get(self._owner(k), self._owner(k) is None)}

    def restorable(self) -> set:
        """The deleted objects a restore brings back."""
        by_log = self._by_log()
        return {k for k, on in by_log.items() if not on and by_log.get(self._owner(k), self._owner(k) is None)}

    def undone(self) -> set:
        return self.fields.keys() - self._by_log().keys()

    def row_table(self, pid) -> int:
        return INSTANCES if self.fields[PROPERTIES, pid]['mode'] == 'instance' else CONTENTS

    def cells(self) -> dict:
        """`{(property, row): value}` as a reader sees them."""
        raw = {}
        for _id, (on, changes) in sorted(self.commits.items()):
            for kind, *what in changes if on else ():
                if kind == 'set':
                    pid, row, value = what
                    dtype = self.fields[PROPERTIES, pid]['dtype']
                    if dtype in MULTI:
                        value = dict(value if dtype != 'multi_tags' else ((t, None) for t in value))
                    raw[pid, row] = value
                elif kind == 'add':
                    pid, row, tags = what
                    raw[pid, row] = {**(raw.get((pid, row)) or {}),
                                     **dict(t if isinstance(t, tuple) else (t, None) for t in tags)}
                elif kind == 'remove':
                    pid, row, tags = what
                    raw[pid, row] = {t: w for t, w in (raw.get((pid, row)) or {}).items() if t not in tags}
        alive, out = self.alive(), {}
        for (pid, row), value in raw.items():
            if (PROPERTIES, pid) not in alive or (self.row_table(pid), row) not in alive:
                continue
            dtype = self.fields[PROPERTIES, pid]['dtype']
            if dtype in MULTI:
                shown = sorted((t, w) for t, w in value.items() if (TAGS, t) in alive)
                value = [t for t, _w in shown] if dtype == 'multi_tags' else shown
            elif dtype == 'tag':
                value = value if (TAGS, value) in alive else None
            elif dtype == 'zones' and value:
                value = [[*z[:5], [label for label in z[5] if (TAGS, label[0]) in alive]] for z in value]
            if value not in (None, []):
                out[pid, row] = value
        return out

    def compact(self, horizon) -> None:
        """An undone creation becomes a deleted object: a later restore brings it back, those already logged do not."""
        undone = {k for k in self.undone()
                  if any(i <= horizon and ('create', *k) in changes for i, (_on, changes) in self.commits.items())}
        for c in self.commits.values():
            c[1] = [x for x in c[1] if x[0] not in ('create', 'delete', 'restore') or x[1:] not in undone]
        self.commits.setdefault(0, [True, []])[1].extend(
            (kind, *k) for k in sorted(undone) for kind in ('create', 'delete'))
        self.horizon = horizon

    def erase(self, objects) -> set:
        """Forget `objects` and what belongs to them. Returns them all."""
        gone = set(objects)
        while more := {k for k in self.fields if self._owner(k) in gone} - gone:
            gone |= more

        def without(change):
            kind, *what = change
            if kind in ('create', 'delete', 'restore'):
                return None if tuple(what) in gone else change
            pid, row, value = what[:3]
            if (PROPERTIES, pid) in gone or (self.row_table(pid), row) in gone:
                return None
            if kind == 'remove':
                return kind, pid, row, [t for t in value if (TAGS, t) not in gone]
            dtype = self.fields[PROPERTIES, pid]['dtype']
            if dtype == 'multi_tags':
                value = [t for t in value if (TAGS, t) not in gone]
            elif dtype == 'weighted_multi_tags':
                value = [x for x in value if (TAGS, x[0]) not in gone]
            elif dtype == 'tag':
                value = None if (TAGS, value) in gone else value
            elif dtype == 'zones':
                value = [[*z[:5], [x for x in z[5] if (TAGS, x[0]) not in gone]] for z in value or ()]
            return kind, pid, row, value

        for c in self.commits.values():
            c[1] = [new for x in c[1] if (new := without(x)) is not None]
        for k in gone:
            del self.fields[k]
        return gone


class Run:
    def __init__(self, path, seed):
        self.db = Db(path)
        self.conn = self.db.conn
        self.rng = random.Random(seed)
        self.model = Model()
        self.made = 0
        self.fronts = [(Front(self.conn), chance) for chance in (1, .12, .03)]
        lists = [self.new(TAG_LISTS, name='l') for _ in range(2)]
        self.commit(lists)
        a, b = (c[0].id for c in lists)
        self.commit([self.new(TAGS, list_id=a, value='a') for _ in range(3)]
                    + [self.new(TAGS, list_id=b, value='b') for _ in range(2)])
        self.commit([self.property('multi_tags', 'instance', a), self.property('weighted_multi_tags', 'instance', a),
                     self.property('multi_tags', 'content', b), self.property('tag', 'instance', a),
                     self.property('zones', 'content', a), self.property('number', 'instance')])
        self.commit([self.new(INSTANCES), self.new(INSTANCES), self.content(), self.content()])

    # Each write is a pair: what the core gets, and the change of the model.

    def new(self, table, **fields):
        i, = self.db.writer.reserve_ids(TABLES[table].table, 1)
        self.model.fields[table, i] = fields
        return Create(table, i, fields), ('create', table, i)

    def property(self, dtype, mode, list_id=None):
        return self.new(PROPERTIES, dtype=dtype, mode=mode, name='p', **({'tag_list_id': list_id} if list_id else {}))

    def content(self):
        self.made += 1
        roots = [i for i in self.ids(CONTENTS) if 'parent_id' not in self.model.fields[CONTENTS, i]]
        if roots and self.rng.random() < .4:
            return self.new(CONTENTS, parent_id=self.rng.choice(roots), x0=self.made, y0=0, x1=9000, y1=9000)
        return self.new(CONTENTS, hash=b'\x01' + b'%020d' % self.made)

    def ids(self, table, alive=None) -> list[int]:
        return sorted(i for t, i in (self.model.alive() if alive is None else alive) if t == table)

    def commit(self, pairs, group=None) -> None:
        c = self.db.writer.commit('ui', None, [write for write, _ in pairs], group_id=group)
        if c is not None:
            self.model.commits[c.id] = [True, [change for _, change in pairs]]
        else:   # accepted, with nothing to log
            before = self.model.cells()
            self.model.commits[10 ** 9] = [True, [change for _, change in pairs]]
            assert self.model.cells() == before
            del self.model.commits[10 ** 9]

    def refused(self, *writes) -> None:
        with pytest.raises((WriteError, ValueTypeError)):
            self.db.writer.commit('ui', None, list(writes))

    def cell_writes(self, n, alive=None) -> list:
        rng, fields = self.rng, self.model.fields
        out, pids, seen = [], self.ids(PROPERTIES, alive), set()   # a cell is changed once
        for _ in range(n if pids else 0):
            pid = rng.choice(pids)
            dtype, list_id = fields[PROPERTIES, pid]['dtype'], fields[PROPERTIES, pid].get('tag_list_id')
            rows = self.ids(self.model.row_table(pid), alive)
            tags = [t for t in self.ids(TAGS, alive) if fields[TAGS, t]['list_id'] == list_id]
            if not rows:
                continue
            row = rng.choice(rows)
            if (pid, row) in seen:
                continue
            seen.add((pid, row))
            weight = lambda: rng.choice([0.0, .25, .5, 1.0])
            some = rng.sample(tags, rng.randrange(min(3, len(tags)) + 1))
            if dtype in MULTI and tags and rng.random() < .55:
                some = some or [rng.choice(tags)]
                if rng.random() < .55:
                    given = some if dtype == 'multi_tags' else [(t, weight()) for t in some]
                    out.append((AddTags(pid, row, given), ('add', pid, row, given)))
                else:
                    out.append((RemoveTags(pid, row, some), ('remove', pid, row, some)))
                continue
            value = {'multi_tags': some, 'weighted_multi_tags': [(t, weight()) for t in some],
                     'tag': rng.choice([None, *tags]), 'number': rng.choice([None, 1, 2, 3]),
                     'zones': [[k, 0, 500, 500, None, [[t, weight()] for t in some]]
                               for k in range(rng.randrange(3))]}[dtype]
            out.append((Value(pid, row, value), ('set', pid, row, value)))
        return out

    # The actions

    def step(self, action) -> None:
        rng, model = self.rng, self.model
        alive = model.alive()
        if action == 'values':
            open_ = [i for i, (on, _c) in model.commits.items() if on and i > model.horizon and self.logged(i)]
            pairs = self.cell_writes(rng.choice([1, 1, 1, 2, 3, 5]))
            if pairs:
                self.commit(pairs, rng.choice(open_) if open_ and rng.random() < .25 else None)
        elif action == 'delete':
            # sometimes one already hidden
            pool = sorted(model.fields if rng.random() < .15 else alive)
            weights = {TAGS: 8, INSTANCES: 3, CONTENTS: 2, PROPERTIES: 2, TAG_LISTS: 1}
            if pool:
                key, = rng.choices(pool, [weights[t] for t, _i in pool])
                self.commit([(Delete(*key), ('delete', *key))])
        elif action == 'restore':
            self.restore(alive)
        elif action == 'create':
            lists = self.ids(TAG_LISTS)
            what = rng.random()
            if not lists or what < .05:
                self.commit([self.new(TAG_LISTS, name='n')])
            elif what < .5:
                self.commit([self.new(TAGS, list_id=rng.choice(lists), value='n')])
            elif what < .65:
                self.commit([self.property(rng.choice([*MULTI, 'tag']), rng.choice(['instance', 'content']),
                                           rng.choice(lists))])
            else:
                self.commit([self.new(INSTANCES) if what < .85 else self.content()])
        elif action == 'flip':
            open_ = [i for i in model.commits if i > model.horizon and self.logged(i)]
            if open_:
                i = rng.choice(open_[-14:] if rng.random() < .7 else open_)
                on = not model.commits[i][0]
                for c in self.db.flip(i, on):
                    model.commits[c.id][0] = on
        elif action == 'compact':
            open_ = [i for i in model.commits if i > model.horizon]
            if open_:
                horizon = compaction.compact(self.conn, rng.choice(open_), batch_size=rng.choice([1, 3, 5000]))
                if horizon:
                    model.compact(horizon)
        elif action == 'dead cells':
            compaction.erase(self.conn, [])
        elif action.startswith('erase'):
            dead = sorted(model.fields.keys() - alive)
            if dead:
                keys = dead if action == 'erase all' else [rng.choice(dead)]
                compaction.erase(self.conn, None if action == 'erase all' else keys)
                model.erase(keys)
        elif action == 'refused':
            self.refuse(alive)

    def logged(self, commit_id) -> bool:
        return self.conn.execute("SELECT 1 FROM entity_log WHERE commit_id = ?", (commit_id,)).fetchone() is not None

    def restore(self, alive) -> None:
        rng, model = self.rng, self.model
        undone = sorted(model.undone())
        if undone and rng.random() < .3:
            self.refused(Restore(*rng.choice(undone)))
        pool = sorted(model.restorable() | (alive if rng.random() < .1 else set()))
        if not pool:
            return
        keys = rng.sample(pool, rng.choice([1, 1, min(3, len(pool))]))
        self.commit([(Restore(*k), ('restore', *k)) for k in keys])
        self.commit(self.cell_writes(rng.choice([0, 1, 3])))

    def refuse(self, alive) -> None:
        """A hidden object cannot be used by a write."""
        rng, fields = self.rng, self.model.fields
        multi = [p for p in self.ids(PROPERTIES) if fields[PROPERTIES, p]['dtype'] == 'multi_tags']
        if not multi:
            return
        pid = rng.choice(multi)
        table = self.model.row_table(pid)
        hidden = [i for t, i in fields if t == table and (t, i) not in alive] + [10 ** 6]
        self.refused(Value(pid, rng.choice(hidden), []))
        for row in self.ids(table)[:1]:
            tag = rng.choice([i for t, i in fields if t == TAGS and (t, i) not in alive] + [10 ** 6])
            self.refused(Value(pid, row, [tag]))
            self.refused(rng.choice([AddTags, RemoveTags])(pid, row, [tag]))
        if len(alive) > 1:
            a, b = rng.sample(sorted(alive), 2)
            self.refused(Delete(*a), Delete(*a))
            self.refused(Delete(*a), Restore(*b))

    # The checks

    def check(self) -> None:
        self.db.check()
        model, r = self.model, Reader(self.conn)
        want, got = model.cells(), {}
        for pid, p in r.properties().items():
            if (PROPERTIES, pid) not in model.fields:
                continue
            column = r.load_column(pid)
            got.update({(pid, row): value for row, value in zip(column.ids, column.values)})
            if p['dtype'] in (*MULTI, 'tag'):
                tags = {'tag': lambda v: [v], 'multi_tags': list, 'weighted_multi_tags': dict}[p['dtype']]
                assert r.tag_counts(pid) == Counter(t for v in column.values for t in tags(v))
            if p['dtype'] == 'zones':
                labels = {(row, n, label[0], label[1]) for (q, row), zones in want.items() if q == pid
                          for n, z in enumerate(zones) for label in z[5]}
                assert labels == {(row, n, t, w) for table, t in model.fields if table == TAGS
                                  for row, n, w in r.zones_labelled(pid, t)}
        assert got == want
        restorable = model.restorable()
        for table in OBJECTS:
            assert [x['id'] for x in r.deleted(table, limit=10 ** 6)] == sorted(
                (i for t, i in restorable if t == table), reverse=True)
        for front, chance in self.fronts:
            if self.rng.random() < chance:
                front.sync()
                assert front.parts == loaded(self.conn), f'client that syncs {chance} of the time'


def run(folder, seed, steps=STEPS) -> None:
    r = Run(folder / 'data.db', seed)
    try:
        r.check()
        for n in range(steps):
            action, = r.rng.choices(list(ACTIONS), list(ACTIONS.values()))
            try:
                r.step(action)
                r.check()
            except Exception as e:
                e.add_note(f'seed {seed}, step {n}: {action}')
                raise
    finally:
        r.db.close()


def set_paths(patch, seed) -> None:
    """The seeds take in turn the reads made for few rows and those made for many."""
    if seed % 2:
        patch.setattr(resolver, '_RANGE_MIN', 1)
        patch.setattr(resolver, '_RANGE_SHARE', 10 ** 9)
    if seed % 4 >= 2:
        patch.setattr(reader, '_BORN_BY_INDEX', 0)


@pytest.mark.parametrize('seed', range(16))
def test_random_cells_and_owners(tmp_path, monkeypatch, seed):
    set_paths(monkeypatch, seed)
    run(tmp_path, seed)


if __name__ == '__main__':
    import tempfile
    import traceback
    failed = []
    for s in range(int(sys.argv[1]), int(sys.argv[2])):
        with tempfile.TemporaryDirectory() as d, pytest.MonkeyPatch.context() as patch:
            set_paths(patch, s)
            try:
                run(Path(d), s)
            except Exception:
                failed.append(s)
                traceback.print_exc()
    print('failed seeds:', failed)
