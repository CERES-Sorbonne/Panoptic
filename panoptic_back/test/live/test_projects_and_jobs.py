"""The life of a project (create, import, delete), and the jobs and tasks that run in it."""
import pytest

from live_client import RequestFailed


def ids_of(client):
    return {p['id'] for p in client.get('/projects', project=False)}


def test_deleting_a_project_takes_its_clients_off(new_client, users, tmp_path):
    owner, guest = new_client(users('owner')), new_client(users('guest'))
    path = tmp_path / 'doomed'
    pid = owner.post('/create_project', {'name': 'doomed', 'path': str(path)}, project=False)['id']
    guest.open(pid)
    marks = owner.sock.mark(), guest.sock.mark()
    owner.post('/delete_project', {'id': pid}, project=False)
    for client, mark in zip((owner, guest), marks):
        client.sock.wait_for('connection_state', lambda s: s['connected_project'] is None, since=mark)
        client.wait_changed('projects', mark)
    assert pid not in ids_of(owner) and (path / 'data.db').exists()
    with pytest.raises(RequestFailed) as refused:
        guest.get('/state')
    assert refused.value.status == 404

    # the files are still there: the project can be imported again, then deleted with them
    again = owner.post('/import_project', {'path': str(path)}, project=False)['id']
    owner.api.project_id = again
    assert owner.get('/state')['properties']
    owner.post('/delete_project', {'id': again, 'delete_files': True}, project=False)
    assert not (path / 'data.db').exists()
    with pytest.raises(RequestFailed) as refused:
        owner.post('/delete_project', {'id': again}, project=False)
    assert refused.value.status == 404


def test_a_job_gives_its_result(alice):
    answer = alice.start('count.levels', wait_ms=20_000, origin='here')
    assert answer['job']['origin'] == 'here' and answer['job']['status'] == 'done'
    assert answer['job']['user_id'] == alice.user_id
    assert answer['result']['values']['instances'] == 4


#: what a job refuses at once, and how
REFUSED = {
    'unknown action': (404, 'nope', {}),
    'unknown input': (400, 'count.levels', {'x': 1}),
    'wrong type': (400, 'thumbnails.generate', {'type_ids': 'all'}),
    'missing input': (400, 'import.folder', {}),
    'unknown image type': (404, 'thumbnails.generate', {'type_ids': [99999]}),
}


@pytest.mark.parametrize('case', REFUSED)
def test_a_job_that_cannot_start_is_refused(alice, case):
    status, action, inputs = REFUSED[case]
    with pytest.raises(RequestFailed) as refused:
        alice.post('/jobs', {'action': action, 'context': {'ui_inputs': inputs}})
    assert refused.value.status == status, refused.value


def test_a_finished_job_can_be_read_and_removed(alice, bob):
    mark = bob.sock.mark()
    job = alice.start('atlas.generate')['job']['id']
    bob.wait_job(job, since=mark)
    url = alice.job_url(job)
    assert bob.get(url)['status'] == 'done' and bob.get(f'{url}/result') is None
    with pytest.raises(RequestFailed) as refused:   # it no longer runs
        alice.post(f'{url}/stop')
    assert refused.value.status == 409
    alice.delete(url)
    assert job not in {j['id'] for j in bob.get('/jobs')}
    for call in (lambda: bob.get(url), lambda: bob.get(f'{url}/result'), lambda: bob.delete(url),
                 lambda: bob.post(f'{url}/stop')):
        with pytest.raises(RequestFailed) as refused:
            call()
        assert refused.value.status == 404


def test_the_finished_jobs_leave_the_list_of_everyone(alice, bob):
    alice.follow_job('atlas.generate')
    assert bob.get('/jobs')
    mark = bob.sock.mark()
    alice.delete('/jobs')
    bob.sock.wait_for('jobs', lambda p: p['jobs'] == [], since=mark)
    assert bob.get('/jobs') == []


def test_a_tree_and_its_score(alice, outside):
    """A result in bytes is read by its job; the tree it names is scored by its key."""
    import httpx
    contents = sorted(alice.replica.files)
    vid = outside('add_vectors', content_ids=contents)
    answer = alice.start('dendro.tree', {'vector_type_id': vid, 'content_ids': contents}, wait_ms=30_000)
    assert (answer['job']['status'], answer['job']['result_kind'], answer['result']) == ('done', 'binary', None)
    url = f"{alice.job_url(answer['job']['id'])}/result"
    tree = alice.api.request('GET', url, project=True)
    assert isinstance(tree, httpx.Response) and tree.status_code == 200 and tree.content
    score = alice.api.request('POST', '/dendro/score', project=True,
                              json={'key': tree.headers['X-Dendro-Key'], 'pos': [[0, 1]]})
    assert score.status_code == 200 and score.content
