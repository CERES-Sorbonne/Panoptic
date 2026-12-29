"""CSV and tag imports, exports, and the secrets of a IIIF source."""
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from live_client import RequestFailed


def import_csv(client, content: str, **options):
    upload = client.upload('data.csv', content.encode())
    checked = client.run('import.check', upload_id=upload, **options)
    client.follow_job('import.csv', upload_id=upload)
    return checked


def test_csv_import_reaches_the_clients_and_undoes(alice, bob, synced):
    before = synced(alice, bob)
    first, second, *_ = sorted(before.instances)
    import_csv(alice, f'id;note[text];kind[multi_tags]\n{first};hello;a,b\n{second};;b\n')
    state = synced(alice, bob)
    props = {p['name']: i for i, p in state.properties.items()}
    names = {t['value']: i for i, t in state.tags.items()}
    assert bob.value(props['note'], first) == 'hello' and bob.value(props['note'], second) is None
    assert bob.value(props['kind'], first) == sorted([names['a'], names['b']])
    alice.undo()
    assert not synced(alice, bob).diff(before)
    alice.redo()
    assert not synced(alice, bob).diff(state)


def test_csv_import_creates_instances(alice, bob, synced):
    before = synced(alice, bob)
    cid = min(before.files)
    path = before.files[cid]['paths'][0]
    new = max(before.instances) + 100
    import_csv(alice, f'id;path\n{new};{path}\n')
    state = synced(alice, bob)
    made, = set(state.instances) - set(before.instances)
    assert state.instances[made]['parents'] == cid


def test_two_users_import_at_the_same_time(alice, bob, new_client, synced):
    """Each upload has its own id: two users, or two tabs of one user, never import each other's."""
    tab = new_client(alice.user_id, 'alice-tab').open(alice.api.project_id)
    rows = sorted(alice.replica.instances)
    clients = {'alice': alice, 'bob': bob, 'tab': tab}
    uploads = {name: c.upload(f'{name}.csv', f'id;by_{name}[text]\n{row};{name}\n'.encode())
               for (name, c), row in zip(clients.items(), rows)}
    for name, client in clients.items():
        client.run('import.check', upload_id=uploads[name])
    jobs = [c.start('import.csv', {'upload_id': uploads[name]})['job']['id'] for name, c in clients.items()]
    for job in jobs:
        assert alice.wait_job(job)['status'] == 'done'
    state = synced(*clients.values())
    props = {p['name']: i for i, p in state.properties.items()}
    for name, row in zip(clients, rows):
        assert {k[1]: v for k, v in state.cells['instance'].items() if k[0] == props[f'by_{name}']} == {row: name}


def test_an_upload_is_its_users_own(alice, bob, synced):
    upload = alice.upload('a.csv', f'id;x[text]\n{min(alice.replica.instances)};A\n'.encode())
    before = synced(alice, bob)
    for client, upload_id in ((bob, upload), (alice, 'never sent')):
        job = client.start('import.check', {'upload_id': upload_id}, wait_ms=20_000)['job']
        assert (job['status'], job['error']['name']) == ('failed', 'NotFoundError')
        with pytest.raises(RequestFailed) as refused:
            client.start('import.csv', {'upload_id': upload_id})
        assert refused.value.status == 404
    assert not synced(alice, bob).diff(before)


def test_tags_import(alice, bob, synced):
    pid = alice.new_property('multi_tags')
    alice.new_tags(pid, 'animal')
    before = synced(alice, bob)
    upload = alice.upload('tags.csv', b'animal;1;\ncat;2;animal\n')
    alice.run('import.tags', upload_id=upload, property_id=pid)
    state = synced(alice, bob)
    tags = {t['value']: t for t in state.tags.values()}
    assert set(tags) == {'animal', 'cat'} and tags['cat']['parents'] == [tags['animal']['id']]
    alice.undo()   # the user's own commit
    assert not synced(alice, bob).diff(before)


def test_export(alice):
    pid = alice.new_property()
    alice.set_value(pid, min(alice.replica.instances), 'exported')
    done = alice.run('export.data', name='out', properties=[pid], copy_images=True)
    assert 'exported' in (Path(done['path']) / 'data.csv').read_text() and done['missing_images'] == 0
    job = alice.start('export.data', {'name': '../out'}, wait_ms=20_000)['job']
    assert job['status'] == 'failed'


@pytest.fixture
def iiif_host():
    """A IIIF host serving one empty manifest."""
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = json.dumps({'id': 'm', 'type': 'Manifest', 'label': {'en': ['m']}, 'items': []}).encode()
            self.send_response(200)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass
    server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f'http://127.0.0.1:{server.server_port}/m'
    server.shutdown()
    server.server_close()


def test_no_answer_holds_the_secrets_of_a_source(alice, bob, iiif_host):
    """A source keeps its credentials for the next scan; no client is ever sent them."""
    since = bob.replica.sequence
    secret = 's3cr3t-token'
    options = {'url': iiif_host, 'auth': {'type': 'bearer', 'token': secret}, 'rate_limit_ms': 0}
    answers = [alice.run('iiif.test', **options)]
    mark = alice.sock.mark()
    answers += [alice.start('import.iiif', options)]
    alice.wait_job(answers[1]['job']['id'], since=mark)
    answers += [bob.get('/state'), bob.get('/delta', since=since), bob.get('/jobs'), bob.get('/panel'),
                bob.get('/history', scope='all')]
    assert all(iiif_host in json.dumps(a) for a in answers[2:4])
    for answer in answers:
        assert secret not in json.dumps(answer)
    assert all(secret not in json.dumps(e) for e in alice.sock.since(0) + bob.sock.since(0))
