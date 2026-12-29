"""Undo, redo, the commit list and the erases of the history."""
import pytest

from live_client import RequestFailed


def test_undo_is_per_user(alice, bob, synced):
    """Each user undoes their own commits, whatever the others did since."""
    pid = alice.new_property()
    a, b, *_ = sorted(alice.replica.instances)
    alice.set_value(pid, a, 'alice')
    bob.set_value(pid, b, 'bob')
    synced(alice, bob)
    alice.undo()
    synced(alice, bob)
    assert bob.value(pid, a) is None and bob.value(pid, b) == 'bob'
    bob.undo()
    synced(alice, bob)
    assert alice.value(pid, b) is None
    with pytest.raises(RequestFailed) as refused:
        bob.undo()
    assert refused.value.status == 400


def test_undo_under_another_users_edit(alice, bob, synced):
    """The last active write of a cell wins: undoing an older one changes nothing on screen,
    undoing the newest shows what is below it."""
    pid = alice.new_property()
    iid = min(alice.replica.instances)
    alice.set_value(pid, iid, 'alice')
    bob.set_value(pid, iid, 'bob')
    alice.undo()
    synced(alice, bob)
    assert alice.value(pid, iid) == 'bob'
    bob.undo()
    synced(alice, bob)
    assert alice.value(pid, iid) is None
    alice.redo()
    synced(alice, bob)
    assert bob.value(pid, iid) == 'alice'


def test_a_new_edit_ends_the_redo(alice, synced):
    pid = alice.new_property()
    iid = min(alice.replica.instances)
    alice.set_value(pid, iid, 'one')
    alice.undo()
    alice.set_value(pid, iid, 'two')
    with pytest.raises(RequestFailed):
        alice.redo()
    synced(alice)
    assert alice.value(pid, iid) == 'two'


def test_history_lists(alice, bob):
    pid = alice.new_property()
    iid = min(alice.replica.instances)
    alice.set_value(pid, iid, 'x')
    bob.set_value(pid, iid, 'y')
    own, everyone = alice.get('/history'), alice.get('/history', scope='all')
    assert len(own['undo']) == 2 and all(c['own'] for c in own['undo'])
    assert own['undo'][-1]['values'] == 1
    assert [c['own'] for c in everyone['undo']][-3:] == [True, True, False]
    undone = alice.undo()
    after = alice.get('/history')
    assert [c['id'] for c in after['redo']] == [undone['id']] and len(after['undo']) == 1


def test_toggle_a_commit_in_the_middle(alice, bob, synced):
    pid = alice.new_property()
    iid, other, *_ = sorted(alice.replica.instances)
    alice.set_value(pid, iid, 'one')
    commit = alice.get('/commits', limit=1)[0]['id']
    alice.set_value(pid, other, 'two')
    alice.post('/set_commit_active', {'id': commit, 'active': False})
    synced(alice, bob)
    assert bob.value(pid, iid) is None and bob.value(pid, other) == 'two'
    alice.post('/set_commit_active', {'id': commit, 'active': True})
    synced(alice, bob)
    assert bob.value(pid, iid) == 'one'


@pytest.mark.parametrize('commit', [0, 99999])
def test_toggle_a_commit_that_cannot_be(alice, commit):
    with pytest.raises(RequestFailed) as refused:
        alice.post('/set_commit_active', {'id': commit, 'active': False})
    assert 400 <= refused.value.status < 500


def test_compact_keeps_the_data_and_ends_the_undo(alice, bob, synced):
    pid = alice.new_property('multi_tags')
    a, b = alice.new_tags(pid, 'a', 'b')
    iid = min(alice.replica.instances)
    alice.set_value(pid, iid, [a, b])
    alice.remove(tags=[b])
    before = synced(alice, bob)
    mark = bob.sock.mark()
    alice.run('data.compact', commit_id=alice.get('/commits', limit=1)[0]['id'])
    assert not synced(alice, bob).diff(before)
    assert any(e['rewritten'] for e in bob.changes('data', mark))
    assert alice.get('/history')['undo'] == []
    alice.set_value(pid, iid, None)
    alice.undo()
    synced(alice, bob)
    assert bob.value(pid, iid) == [a]


@pytest.mark.parametrize('kind', ['vacuum', 'integrity', 'exportMedia', 'eraseDeleted'])
def test_maintenance_changes_nothing_a_client_sees(alice, bob, synced, kind):
    pid = alice.new_property('multi_tags')
    a, b = alice.new_tags(pid, 'a', 'b')
    alice.set_values(pid, {iid: [a, b] for iid in alice.replica.instances})
    alice.remove(tags=[a])
    before = synced(alice, bob)
    result = alice.run(f'data.{kind}')
    assert result['kind'] == 'maintenance'
    if kind == 'integrity':
        assert result['details'] == {'problems': []}
    assert not synced(alice, bob).diff(before)
    # edits go on as before
    alice.set_value(pid, min(alice.replica.instances), None)
    synced(alice, bob)


def test_compact_of_an_unknown_commit_folds_nothing(alice, synced):
    alice.new_property()
    job = alice.start('data.compact', {'commit_id': 10**6}, wait_ms=20_000)['job']
    assert (job['status'], job['error']['name']) == ('failed', 'NotFoundError')
    assert len(alice.get('/history')['undo']) == 1


def test_a_client_ahead_of_the_project_reloads(alice):
    """data.db went back (a restored backup): the client cannot follow by delta."""
    assert alice.get('/delta', since=alice.replica.sequence + 1000) == {'reset': True}
    assert 'reset' not in alice.get('/delta', since=alice.replica.sequence)
