"""Random edits by several clients. After each round every client must show the project as a fresh
load does, and undoing everything must bring the start back.

    PANOPTIC_LIVE_SEED=7 pytest live/test_random_edits.py      replay one run
    PANOPTIC_LIVE_STEPS=500 pytest live/test_random_edits.py   a longer one
"""
import os
import random
import threading

import pytest

from live_client import LEVEL_OF_MODE, RequestFailed, column

SEEDS = [int(os.environ['PANOPTIC_LIVE_SEED'])] if 'PANOPTIC_LIVE_SEED' in os.environ else [1, 2, 3]
STEPS = int(os.environ.get('PANOPTIC_LIVE_STEPS', 40))
DTYPES = {'text': lambda r: r.choice(['a', 'é', '']), 'number': lambda r: r.choice([0, -1.5, 12]),
          'checkbox': lambda r: r.choice([True, False]), 'date': lambda r: '2024-01-02T03:04:05Z',
          'url': lambda r: 'https://x.org', 'color': lambda r: r.randrange(12)}


class Editor:
    """Draws edits from what its client shows. An edit another user made impossible meanwhile may
    be refused (4xx); a server error never is."""

    def __init__(self, client, rng):
        self.client, self.rng, self.refused, self.done = client, rng, 0, []

    @property
    def state(self):
        return self.client.replica

    def user_properties(self, *dtypes):
        return [i for i, p in self.state.properties.items()
                if not p['system_key'] and (not dtypes or p['dtype'] in dtypes)]

    def step(self):
        edit = self.rng.choices(
            [self.add_property, self.add_tag, self.set_values, self.set_tags, self.rename, self.group,
             self.delete_tag, self.delete_property, self.merge, self.delete_instance, self.add_instance,
             self.undo, self.redo],
            [3, 5, 10, 10, 3, 2, 2, 1, 1, 1, 2, 6, 4])[0]
        try:
            edit()
            self.done.append(edit.__name__)
        except IndexError:
            pass   # nothing to draw from yet
        except RequestFailed as e:
            assert 400 <= e.status < 500, f'{edit.__name__} after {self.done[-15:]}: {e}'
            self.refused += 1

    def add_property(self):
        dtype = self.rng.choice([*DTYPES, 'tag', 'multi_tags', 'multi_tags'])
        self.client.new_property(dtype, self.rng.choice(['id', 'sha1']), f'{dtype} {self.rng.random():.4f}')

    def add_tag(self):
        pid = self.rng.choice(self.user_properties('tag', 'multi_tags'))
        siblings = [i for i, t in self.state.tags.items() if t['list_id'] == pid]
        parents = self.rng.sample(siblings, min(len(siblings), self.rng.randrange(2)))
        self.client.commit(tags=[{'id': -1, 'property_id': pid, 'value': f't{self.rng.random():.6f}',
                                  'color': 1, 'parents': parents}])

    def rows_of(self, pid):
        return sorted(self.state.rows[self.level(pid)])

    def level(self, pid):
        return LEVEL_OF_MODE[self.state.properties[pid]['mode']]

    def write(self, pid, values: dict):
        self.client.commit(values=[column(pid, self.level(pid), values)])

    def set_values(self):
        pid = self.rng.choice(self.user_properties(*DTYPES))
        draw = DTYPES[self.state.properties[pid]['dtype']]
        rows = self.rng.sample(self.rows_of(pid), 2)
        self.write(pid, {i: draw(self.rng) if self.rng.random() < .8 else None for i in rows})

    def set_tags(self):
        pid = self.rng.choice(self.user_properties('tag', 'multi_tags'))
        tags = [i for i, t in self.state.tags.items() if t['list_id'] == pid]
        most = 1 if self.state.properties[pid]['dtype'] == 'tag' else 3
        rows = self.rng.sample(self.rows_of(pid), 2)
        self.write(pid, {i: self.rng.sample(tags, min(len(tags), self.rng.randint(0, most))) or None
                         for i in rows})

    def rename(self):
        pid = self.rng.choice(self.user_properties())
        self.client.commit(properties=[{'id': pid, 'name': f'n{self.rng.random():.4f}'}])

    def group(self):
        groups = list(self.state.property_groups)
        if len(groups) > 2:
            self.client.remove(property_groups=[self.rng.choice(groups)])
        else:
            pid = self.rng.choice(self.user_properties())
            self.client.commit(property_groups=[{'id': -1, 'name': 'g'}],
                               properties=[{'id': pid, 'property_group_id': -1}])

    def delete_tag(self):
        self.client.remove(tags=[self.rng.choice(list(self.state.tags))])

    def delete_property(self):
        self.client.remove(properties=[self.rng.choice(self.user_properties())])

    def merge(self):
        first = self.rng.choice(list(self.state.tags))
        same = [i for i, t in self.state.tags.items()
                if t['list_id'] == self.state.tags[first]['list_id'] and i != first]
        self.client.commit(merge_tags=[first, self.rng.choice(same)])

    def delete_instance(self):
        if len(self.state.instances) > 3:
            self.client.remove(instances=[self.rng.choice(list(self.state.instances))])

    def add_instance(self):
        self.client.new_instances(self.rng.choice(list(self.state.files)))

    def undo(self):
        self.client.undo()

    def redo(self):
        self.client.redo()


@pytest.fixture
def furnished(project, new_client):
    """Properties and tags of another user, so there is something to edit, that no editor undoes."""
    client = new_client(name='furnisher').open(project)
    for mode in ('id', 'sha1'):
        client.new_property('text', mode)
        client.new_tags(client.new_property('multi_tags', mode), 'a', 'b', 'c')


def undo_all(client):
    while True:
        try:
            client.undo()
        except RequestFailed as e:
            assert e.status in (400, 409), e
            return e.status


@pytest.mark.parametrize('seed', SEEDS)
def test_clients_stay_in_step(furnished, alice, bob, synced, seed):
    """Two users take turns; both follow after each edit."""
    rng = random.Random(seed)
    editors = [Editor(alice, rng), Editor(bob, rng)]
    for step in range(STEPS):
        editor = rng.choice(editors)
        editor.step()
        if step % 5 == 4:
            synced(alice, bob)
        else:   # the next edit is drawn from an up to date copy
            editor.client.follow(alice.get('/state')['sequence'])
    synced(alice, bob)
    assert sum(len(e.done) for e in editors) > STEPS / 2


@pytest.mark.parametrize('seed', SEEDS)
def test_undoing_everything_brings_the_start_back(furnished, alice, bob, synced, seed):
    rng = random.Random(seed)
    before = synced(alice, bob)
    editor = Editor(alice, rng)
    for _ in range(STEPS // 2):
        editor.step()
        synced(alice)
    after = synced(alice, bob)
    if alice.get('/history')['redo']:   # what is undone already must not come back below
        alice.new_property(name='ends the redo')
        after = synced(alice, bob)
    assert undo_all(alice) == 400
    assert not synced(alice, bob).diff(before)
    while alice.get('/history')['redo']:
        alice.redo()
    assert not synced(alice, bob).diff(after)


@pytest.mark.parametrize('seed', SEEDS)
def test_concurrent_edits(furnished, alice, bob, new_client, project, synced, seed):
    """Four clients write at the same time, without waiting for each other: every write is
    whole, no request ends in a server error, and everyone ends on the same state."""
    clients = [alice, bob] + [new_client(name=f'c{n}').open(project) for n in range(2)]
    editors = [Editor(c, random.Random(seed * 100 + n)) for n, c in enumerate(clients)]
    errors = []

    def run(editor):
        try:
            for _ in range(STEPS // 2):
                editor.step()
                editor.client.follow_received()
        except BaseException as e:
            errors.append(e)
    threads = [threading.Thread(target=run, args=(e,)) for e in editors]
    for t in threads:
        t.start()
    for t in threads:
        t.join(120)
    assert not errors, errors
    synced(*clients)
