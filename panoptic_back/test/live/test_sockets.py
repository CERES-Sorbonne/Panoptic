"""Who a client is and what it is told: sessions, the `changed` events, and what a client does when
it missed some."""
import pytest

from conftest import IDLE_CLOSE
from live_client import RequestFailed
from server_harness import Api, SocketRecorder


def quiet_since(client, mark):
    """`client` was told of no write since `mark`."""
    client.sock.quiet(period=1.2)   # longer than the follower's poll
    return client.changes('data', mark) == []


def refusal(call) -> int:
    with pytest.raises(RequestFailed) as refused:
        call()
    return refused.value.status


def is_open(client, project_id) -> bool:
    return next(p['loaded'] for p in client.get('/projects', project=False) if p['id'] == project_id)


# --- the event of a write --------------------------------------------------------------------

def test_one_event_per_commit_with_its_sequence(alice, bob, synced):
    pid = alice.new_property()
    synced(alice, bob)
    mark = bob.sock.mark()
    done = alice.set_value(pid, min(alice.replica.instances), 'x')
    state = synced(alice, bob)
    bob.sock.quiet(period=1.2)
    event, = bob.changes('data', mark)
    assert event == {'project_id': bob.api.project_id, 'store': 'data', 'sequence': state.sequence,
                     'reset': False, 'rewritten': False}
    assert done['sequence'] == state.sequence


def test_only_the_clients_of_the_project_are_told(alice, new_client, synced, tmp_path):
    other, lobby = new_client(name='other'), new_client(name='lobby')
    pid = other.post('/create_project', {'name': 'other', 'path': str(tmp_path / 'other')}, project=False)['id']
    marks = other.sock.mark(), lobby.sock.mark()
    alice.new_property()
    synced(alice)
    assert quiet_since(other, marks[0]) and quiet_since(lobby, marks[1])
    other.post('/close', {'id': pid}, project=False)


def test_a_client_that_closed_the_project_is_not_told(alice, bob, synced):
    mark = bob.sock.mark()
    bob.post('/close', {'id': bob.api.project_id}, project=False)
    bob.sock.wait_for('connection_state', lambda s: s['connected_project'] is None, since=mark)
    mark = bob.sock.mark()
    alice.new_property()
    synced(alice)   # still open: alice uses it
    assert quiet_since(bob, mark)


def test_users_and_projects_are_announced(alice, bob, users):
    mark = bob.sock.mark()
    dave = users('dave')
    bob.wait_changed('users', mark)
    mark = bob.sock.mark()
    alice.delete(f'/users/{dave}', project=False)
    bob.wait_changed('users', mark)
    mark = bob.sock.mark()
    alice.post('/update_project', {'id': alice.api.project_id, 'name': 'renamed'}, project=False)
    bob.wait_changed('projects', mark)
    assert 'renamed' in {p['name'] for p in bob.get('/projects', project=False)}


# --- sessions --------------------------------------------------------------------------------

def test_a_client_that_was_cut_is_who_it_was(alice, bob, synced):
    """The socket drops, others edit, it comes back: same user, same project, and one delta from
    its own sequence."""
    pid = alice.new_property('multi_tags')
    a, b = alice.new_tags(pid, 'a', 'b')
    first, second, *_ = sorted(alice.replica.instances)
    alice.set_value(pid, first, [a, b])
    synced(alice, bob)
    bob.cut()
    alice.set_value(pid, second, [b])
    alice.remove(tags=[a], instances=[first])
    state = bob.come_back()
    assert (state['user']['id'], state['connected_project']) == (bob.user_id, bob.api.project_id)
    synced(alice, bob)
    assert bob.reloads == 0 and bob.value(pid, second) == [b]
    # it is told of the next writes, and writes as itself
    third = sorted(alice.replica.instances)[-1]
    bob.set_value(pid, third, [b])
    synced(alice, bob)
    assert alice.get('/history', scope='all')['undo'][-1]['author'] == bob.user_id


def test_a_project_nobody_is_on_closes_and_opens_again(alice, new_client, project):
    """Everyone left without closing it. A client back later finds its project all the same."""
    lobby = new_client(name='lobby')
    for client in new_client.clients:   # the one that made the project is still on it
        if client is not lobby:
            client.cut()
    mark = lobby.sock.mark()
    lobby.sock.wait_for('project_progress', lambda p: (p['project_id'], p['kind'], p['status'])
                        == (project, 'close', 'done'), since=mark, timeout=IDLE_CLOSE + 20)
    assert not is_open(lobby, project)
    state = alice.come_back()
    assert (state['user']['id'], state['connected_project']) == (alice.user_id, project)
    assert is_open(lobby, project)
    alice.new_property()


def test_a_request_of_an_unknown_client_is_refused(alice, server):
    """It is not taken for the default user: a client opens its socket first. A script sends no
    connection id."""
    stranger = Api(server.url, 'never connected')
    script = Api(server.url, None)
    try:
        for api, status in ((stranger, 401), (script, 200)):
            api.project_id = alice.api.project_id
            assert api.pget('/history').status_code == status
            assert api.ppost('/commit', json={}).status_code == status
        assert script.post('/connect_user', json={'user_id': alice.user_id}).status_code == 400
    finally:
        stranger.close()
        script.close()


def test_two_tabs_on_one_connection(alice, server):
    second = SocketRecorder(server.url, alice.api.connection_id)
    second.connect()

    def told(mark=0):
        return second.wait_for('changed', lambda e: e['store'] == 'data', since=mark, timeout=10)
    try:
        alice.new_property()
        told()
        # one of the two leaves: the connection stays on the project
        alice.sock.disconnect()
        mark = second.mark()
        alice.new_property(name='again')
        told(mark)
    finally:
        second.disconnect()


def test_switching_user_reaches_the_connection(alice, users):
    mark = alice.sock.mark()
    carol = users('carol')
    alice.post('/connect_user', {'user_id': carol}, project=False)
    state = alice.sock.wait_for('connection_state', lambda s: s['user']['id'] == carol, since=mark)
    assert state['connected_project'] == alice.api.project_id
    alice.new_property()
    assert alice.get('/history')['undo'][-1]['author'] == carol
    mark = alice.sock.mark()
    alice.post('/disconnect_user', project=False)
    alice.sock.wait_for('connection_state', lambda s: s['user']['id'] == 'default', since=mark)
    assert refusal(lambda: alice.post('/connect_user', {'user_id': 'nobody'}, project=False)) == 404


def test_the_client_of_a_deleted_user_is_the_default_one(alice, bob):
    mark = alice.sock.mark()
    bob.delete(f'/users/{alice.user_id}', project=False)
    state = alice.sock.wait_for('connection_state', lambda s: s['user']['id'] == 'default', since=mark)
    assert state['connected_project'] == alice.api.project_id


def test_requests_on_a_closed_project_are_refused(new_client, tmp_path):
    only = new_client(name='only')
    pid = only.post('/create_project', {'name': 'closing', 'path': str(tmp_path / 'closing')}, project=False)['id']
    only.api.project_id = pid
    assert only.get('/state')
    only.post('/close', {'id': pid}, project=False)
    assert refusal(lambda: only.get('/state')) == refusal(lambda: only.commit()) == 404


# --- writers outside the backend -------------------------------------------------------------

def test_a_write_of_another_process_reaches_the_clients(alice, bob, synced, outside):
    pid = alice.new_property('number', 'sha1')
    synced(alice, bob)
    cid = min(alice.replica.files)
    mark = bob.sock.mark()
    outside('set_values', property_id=pid, values={cid: 7})
    synced(alice, bob)
    assert bob.value(pid, cid) == 7 and len(bob.changes('data', mark)) == 1


def test_subimages_of_another_process(alice, bob, synced, outside):
    cid = min(alice.replica.files)
    ids = outside('add_subimages', rects=[[cid, 0, 0, .5, .5], [cid, .5, .5, 1, 1]], labels=['eye', 'nose'])
    state = synced(alice, bob)
    assert {state.rows['subimage'][i]['labels'] for i in ids} == {'eye', 'nose'}
    outside('delete_subimages', ids=ids[:1])
    assert list(synced(alice, bob).rows['subimage']) == ids[1:]


# --- the erase of the dead cells -------------------------------------------------------------

def test_only_the_clients_of_a_project_hold_its_dead_cells(alice, bob, synced):
    """`/delta` asked by a script is answered, but the backend does not wait for it before it
    erases what every client has seen."""
    pid = alice.new_property()
    iid = min(alice.replica.instances)
    alice.set_value(pid, iid, 'x')
    synced(alice, bob)
    script = Api(alice.api.base_url, None)
    script.project_id = alice.api.project_id
    old = bob.replica.sequence
    try:
        assert script.pget('/delta', params={'since': old}).status_code == 200
        alice.set_value(pid, iid, None)
        synced(alice, bob)
        assert 'reset' not in script.pget('/delta', params={'since': old}).json()
    finally:
        script.close()
    synced(alice, bob)
    assert alice.reloads == bob.reloads == 0
