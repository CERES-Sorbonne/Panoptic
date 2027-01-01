"""Imports and resyncs of local and IIIF sources: a source that cannot be read, credentials and
connection options, unreadable images, the routes."""
import json
import os
import shutil
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

from panoptic.core.actions.job import CANCELLED, DONE, FAILED, job_status, job_view
from panoptic.core.file_source import iiif_reader
from panoptic.core.file_source.base import ScanError
from panoptic.core.file_source.iiif_config import IIIFAuth, IIIFSourceConfig
from panoptic.core.file_source.iiif_reader import IIIFFileSourceReader, IIIFHttp
from panoptic.core.file_source.local_reader import LocalFileSourceReader
from panoptic.core.project.project import Project
from panoptic.core.task.import_source_task import ImportSourceTask
from panoptic.core.task.task import Task, TaskCancelled
from panoptic.panoptic_databases.project.reader import Reader as ProjectReader
from route_client import ProjectClient

PICTURES = sorted((Path(__file__).parent / 'data' / 'images').rglob('number_*.png'))


@pytest.fixture
def client(project):
    return ProjectClient(project)


class Host:
    """A IIIF host: `docs` (path → JSON document), `images` (path → bytes). `fail`: path → HTTP
    status. `redirect`: path → URL. `token`: when set, required as a bearer token."""

    def __init__(self):
        self.docs, self.images, self.fail, self.redirect = {}, {}, {}, {}
        self.token = None
        self.seen: list[tuple[str, dict]] = []
        host = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                host.seen.append((self.path, dict(self.headers)))
                status, body = 200, b''
                if self.path in host.fail:
                    status = host.fail[self.path]
                elif host.token and self.headers.get('Authorization') != f'Bearer {host.token}':
                    status = 401
                elif self.path in host.docs:
                    body = json.dumps(host.docs[self.path]).encode()
                elif self.path in host.images:
                    body = host.images[self.path]
                else:
                    status = 404
                if self.path in host.redirect:
                    status = 302
                self.send_response(status)
                if self.path in host.redirect:
                    self.send_header('Location', host.redirect[self.path])
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *args):
                pass

        self.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        self.url = f'http://127.0.0.1:{self.server.server_port}'
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def manifest(self, name: str, pictures: list[int], label: str | None = None) -> dict:
        """Serve a manifest of `pictures` (indexes in PICTURES) and return its reference."""
        items = []
        for i in pictures:
            path = f'/{name}/{i}.png'
            self.images[path] = PICTURES[i].read_bytes()
            items.append({'id': f'{self.url}/{name}/canvas{i}', 'type': 'Canvas', 'items': [
                {'items': [{'body': {'id': self.url + path, 'type': 'Image'}}]}]})
        ref = {'id': f'{self.url}/{name}', 'type': 'Manifest', 'label': {'en': [label or name]}}
        self.docs[f'/{name}'] = {**ref, 'items': items}
        return ref

    def collection(self, name: str, children: list[dict]) -> str:
        self.docs[f'/{name}'] = {'id': f'{self.url}/{name}', 'type': 'Collection',
                                 'label': {'en': [name]}, 'items': children}
        return f'{self.url}/{name}'

    def stop(self):
        self.server.shutdown()
        self.server.server_close()


@pytest.fixture
def host(monkeypatch):
    monkeypatch.setattr(iiif_reader, 'INIT_BACKOFF', 0.01)
    monkeypatch.setattr(iiif_reader.random, 'uniform', lambda a, b: 0)
    h = Host()
    yield h
    h.stop()


def fast(**kw) -> IIIFSourceConfig:
    return IIIFSourceConfig(rate_limit_ms=0, **kw)


def ended(task):
    assert task.wait(60)
    return job_status(task)


def import_folder(project, root) -> Task:
    return project.task_manager.add_task(project.import_task(LocalFileSourceReader(project, str(root))))


def import_iiif(project, url, config=None) -> Task:
    config = config if isinstance(config, IIIFSourceConfig) else IIIFSourceConfig.from_dict(config)
    return project.task_manager.add_task(project.import_task(IIIFFileSourceReader(project, url, config)))


def resync(project, source_id):
    task = project.task_manager.add_task(project.import_task(project.source_reader(source_id)))
    return task, ended(task)


def source(project, dtype='iiif') -> int:
    with project.data.reader() as r:
        return next(i for i, s in r.file_sources().items() if s['dtype'] == dtype)


def access(project, dtype='iiif') -> IIIFSourceConfig:
    with project.conns.project() as conn:
        kept = ProjectReader(conn).source_access(source(project))
        return IIIFSourceConfig.from_access(kept, kept.host)


def last_scan(project, dtype='local') -> dict:
    return project.interface.source_status(source(project, dtype))['last_scan']


def statuses(project) -> dict[str, int]:
    """File name → 0 present, 1 missing."""
    with project.data.reader() as r:
        files, sources = r.files(), list(r.file_sources())
    missing = {f for s in sources for f in project.interface.source_status(s)['missing']}
    return {f['name'].rsplit('/', 1)[-1]: int(f['id'] in missing) for f in files}


def pictures(root: Path, layout: dict[str, list[int]]) -> Path:
    for rel, indexes in layout.items():
        (root / rel).mkdir(parents=True, exist_ok=True)
        for i in indexes:
            shutil.copy(PICTURES[i], root / rel / f'{i}.png')
    return root


# --- a source that cannot be read ----------------------------------------------------------------

def test_resync_of_a_missing_folder_fails(project, tmp_path):
    root = pictures(tmp_path / 'imgs', {'.': [0], 'sub': [1]})
    assert ended(import_folder(project, root)) == DONE
    shutil.move(root, tmp_path / 'unplugged')

    task, status = resync(project, source(project, 'local'))
    assert status == FAILED and str(root) in task.job.error.message
    assert task.state.detail == task.job.error.message
    assert statuses(project) == {'0.png': 0, '1.png': 0}   # it says nothing of the files
    assert str(root) in last_scan(project)['error'] and last_scan(project)['result'] is None

    shutil.move(tmp_path / 'unplugged', root)
    _, status = resync(project, source(project, 'local'))
    assert status == DONE and statuses(project) == {'0.png': 0, '1.png': 0}
    assert last_scan(project)['error'] is None and last_scan(project)['result']['missing'] == 0


def test_import_of_an_unknown_folder_fails_and_makes_nothing(project, tmp_path):
    task = import_folder(project, tmp_path / 'nowhere')
    assert ended(task) == FAILED
    with project.data.reader() as r:
        assert not r.file_sources() and not r.folders()


@pytest.mark.skipif(os.name == 'nt' or os.geteuid() == 0, reason='needs folder permissions')
def test_unreadable_folders_are_not_missing(project, tmp_path):
    root = pictures(tmp_path / 'imgs', {'open': [0, 1], 'shut': [2], 'shut/deep': [3]})
    assert ended(import_folder(project, root)) == DONE
    (root / 'open' / '1.png').unlink()
    os.chmod(root / 'shut', 0)
    try:
        task, status = resync(project, source(project, 'local'))
        assert status == DONE and '1 folders could not be read' in task.state.detail
        assert statuses(project) == {'0.png': 0, '1.png': 1, '2.png': 0, '3.png': 0}
        result = last_scan(project)['result']
        assert (result['unread_folders'], result['missing']) == (1, 1)

        os.chmod(root, 0)   # the root itself
        task, status = resync(project, source(project, 'local'))
        assert status == FAILED and statuses(project)['0.png'] == 0
    finally:
        os.chmod(root, 0o755)
        os.chmod(root / 'shut', 0o755)


def test_iiif_host_down_marks_nothing_missing(project, host):
    host.manifest('m', [0, 1])
    assert ended(import_iiif(project, f'{host.url}/m', fast())) == DONE
    assert statuses(project) == {'0.png': 0, '1.png': 0}
    host.stop()
    task, status = resync(project, source(project))
    assert status == FAILED and f'{host.url}/m' in task.job.error.message
    assert statuses(project) == {'0.png': 0, '1.png': 0}
    assert last_scan(project, 'iiif')['error']


@pytest.mark.parametrize('answer', [{'error': 'maintenance'}, ['not', 'a', 'manifest']])
def test_iiif_answer_that_is_no_manifest(project, host, answer):
    host.manifest('m', [0])
    assert ended(import_iiif(project, f'{host.url}/m', fast())) == DONE
    host.docs['/m'] = answer
    task, status = resync(project, source(project))
    assert status == FAILED and 'not a IIIF' in task.job.error.message
    assert statuses(project) == {'0.png': 0}


@pytest.mark.parametrize('label', ['b', 'another name'])
def test_iiif_unreadable_manifest_is_not_missing(project, host, label):
    """The manifest that cannot be read keeps its files, even when its reference has another
    label than the document; the ones that can are reconciled."""
    refs = [host.manifest('a', [0, 1]), host.manifest('b', [2]),
            host.manifest('c', [3], label='b' if label == 'b' else 'c')]
    refs[1]['label'] = {'en': [label]}
    url = host.collection('col', refs)
    assert ended(import_iiif(project, url, fast())) == DONE

    def folders():
        with project.data.reader() as r:
            return set(r.folders())
    before = folders()

    host.fail['/b'] = 500
    host.docs['/a']['items'].pop()   # 1.png left the manifest
    task, status = resync(project, source(project))
    assert status == DONE and '1 folders could not be read' in task.state.detail
    if label == 'b':   # the label says which folder it is: nothing is made twice
        assert folders() == before
    assert statuses(project) == {'0.png': 0, '1.png': 1, '2.png': 0, '3.png': 0}
    assert last_scan(project, 'iiif')['result']['unread_folders'] == 1


def test_stopping_a_scan_changes_nothing(project, tmp_path, host, monkeypatch):
    root = pictures(tmp_path / 'imgs', {'.': [0], 'sub': [1]})
    assert ended(import_folder(project, root)) == DONE
    url = host.collection('col', [host.manifest('m', [2])])
    assert ended(import_iiif(project, url, fast())) == DONE
    def commits():
        with project.data.reader() as r:
            return len(r.commits())
    known = (commits(), statuses(project))

    for reader in (LocalFileSourceReader(project, str(root)), IIIFFileSourceReader(project, url, fast())):
        task = ImportSourceTask(project, reader)
        task.stop()
        with pytest.raises(TaskCancelled):
            task.start()
    assert (commits(), statuses(project)) == known

    # through the queue, while the host makes it wait
    host.fail['/col'] = 503
    monkeypatch.setattr(iiif_reader, 'INIT_BACKOFF', 30)
    task = project.task_manager.add_task(project.import_task(project.source_reader(source(project))))
    while not task.state.running:
        time.sleep(0.01)
    time.sleep(0.2)
    t0 = time.monotonic()
    project.task_manager.stop_task(task.id)
    assert ended(task) == CANCELLED and time.monotonic() - t0 < 5
    assert statuses(project) == known[1]


# --- credentials, options ------------------------------------------------------------------------

def test_iiif_reimport_uses_and_stores_new_credentials(project, host, tmp_path):
    host.manifest('m', [0])
    url = f'{host.url}/m'
    host.token = 'old-token'
    auth = lambda token: {'auth': {'type': 'bearer', 'token': token}}
    assert ended(import_iiif(project, url, {**auth('old-token'), 'rate_limit_ms': 1})) == DONE

    host.token = 'new-token'
    assert resync(project, source(project))[1] == FAILED
    task = import_iiif(project, url, auth('wrong'))
    assert ended(task) == FAILED and '401' in task.job.error.message
    assert access(project).auth.token == 'old-token'   # a refused one is not kept

    assert ended(import_iiif(project, url, auth('new-token'))) == DONE
    assert access(project).auth.token == 'new-token'
    assert access(project).rate_limit_ms == 1             # not given: kept
    assert ended(import_iiif(project, url)) == DONE        # nothing given: the stored ones
    assert statuses(project) == {'0.png': 0}

    project.close()
    again = Project(project.folder)
    again.start()
    try:
        assert resync(again, source(again))[1] == DONE
        ref = f'{host.url}/m/0.png'
        assert again.source_reader(source(again)).fetch_bytes(ref) == PICTURES[0].read_bytes()
        host.token = None
        assert ended(import_iiif(again, url, {'auth': {'type': 'none'}})) == DONE
        assert access(again).auth.token is None
    finally:
        again.close()


def test_answers_never_give_the_credentials(project, client, host):
    host.manifest('m', [0])
    body = {'url': f'{host.url}/m', 'auth': {'type': 'basic', 'username': 'me', 'password': 's3cret'},
            'headers': {'X-Key': 'k3y'}, 'rate_limit_ms': 0}
    probe = client.run('iiif.test', body)['value']
    assert probe['success'] and probe['itemCount'] == 1
    run = {'action': 'import.iiif', 'context': {'ui_inputs': body}, 'wait_ms': 30_000}
    answers = [client.post('/jobs', json=run) for _ in range(2)]
    answers += [client.get(url) for url in ('/jobs', '/state', '/delta?since=0', f'/sources/{source(project)}')]
    for r in answers:
        assert r.status_code == 200 and 's3cret' not in r.text and 'k3y' not in r.text
    shown = client.ok('GET', f'/sources/{source(project)}')['access']
    assert (shown['auth'], shown['username'], shown['headers']) == ('basic', 'me', ['X-Key'])
    stored = access(project)
    assert stored.auth.password == 's3cret' and stored.headers == {'X-Key': 'k3y'}


@pytest.mark.parametrize('root, url, extra, trusted', [
    ('https://a.org/m', 'https://a.org/i.jpg', None, True),
    ('https://a.org/m', 'https://A.org:443/i.jpg', None, True),
    ('https://a.org/m', 'https://a.org:8443/i.jpg', None, False),
    ('https://a.org/m', 'https://images.a.org/i.jpg', None, True),
    ('https://a.org/m', 'https://nota.org/i.jpg', None, False),
    ('https://iiif.a.org/m', 'https://a.org/i.jpg', None, False),
    ('https://iiif.a.org/m', 'https://a.org/i.jpg', ['a.org'], True),
    ('https://iiif.a.org/m', 'https://images.a.org/i.jpg', ['a.org'], True),
    ('https://a.org/m', 'http://a.org/i.jpg', ['a.org'], False),         # in clear
    ('http://a.org/m', 'https://a.org/i.jpg', None, True),
    ('', 'https://a.org/i.jpg', [''], False),
])
def test_iiif_hosts_that_get_the_credentials(root, url, extra, trusted):
    assert IIIFSourceConfig(auth_hosts=extra).trusts(url, root) is trusted


def test_iiif_credentials_stay_on_the_host_of_the_source(host):
    """Another host named by the manifest, or reached by a redirect, does not get them."""
    other = Host()
    try:
        host.docs['/m'], other.docs['/i'] = {'id': 'm'}, {'id': 'i'}
        host.redirect['/away'] = f'{other.url}/i'
        config = fast(auth=IIIFAuth(type='custom', token='s3cret'),
                      headers={'X-Key': 'k3y', 'User-Agent': 'mine'})
        http = IIIFHttp(config, f'{host.url}/m')
        for url in (f'{host.url}/m', f'{other.url}/i', f'{host.url}/away'):
            http.get(url)
        http.close()
        assert all(h['X-API-Key'] == 's3cret' and h['X-Key'] == 'k3y' and h['User-Agent'] == 'mine'
                   for _path, h in host.seen) and len(host.seen) == 2
        assert len(other.seen) == 2
        for _path, h in other.seen:
            assert not {'x-api-key', 'x-key'} & {k.lower() for k in h}
            assert h['User-Agent'] == iiif_reader.HTTP_HEADERS['User-Agent']
        other.fail['/i'] = 403
        http = IIIFHttp(config, f'{host.url}/m')
        with pytest.raises(ScanError, match='does not get its credentials'):
            http.get_json(f'{other.url}/i')
        http.close()
    finally:
        other.stop()


def test_iiif_test_says_why(client, host):
    host.fail['/m'] = 403
    r = client.run('iiif.test', {'url': f'{host.url}/m'})['value']
    assert r['success'] is False and '403' in r['error']


def test_iiif_connection_options(host, tmp_path, monkeypatch):
    made = []
    real = iiif_reader.httpx.Client
    monkeypatch.setattr(iiif_reader.httpx, 'Client', lambda **kw: made.append(kw) or real(**kw))
    IIIFHttp(IIIFSourceConfig()).close()
    IIIFHttp(IIIFSourceConfig(ssl_verify=False)).close()
    assert [kw['verify'] for kw in made] == [True, False]

    import certifi
    one = tmp_path / 'ca.pem'
    pem = Path(certifi.where()).read_text(encoding='utf-8')
    one.write_text(pem[pem.index('-----BEGIN'):pem.index('-----END CERTIFICATE-----') + 26])
    IIIFHttp(IIIFSourceConfig(custom_ca_path=str(one))).close()
    assert made[-1]['verify'].cert_store_stats()['x509'] >= 1
    with pytest.raises(ScanError):
        IIIFHttp(IIIFSourceConfig(custom_ca_path=str(tmp_path / 'none.pem')))
    with pytest.raises(ScanError):
        IIIFHttp(IIIFSourceConfig(proxy_url='nonsense'))

    # the requests go through the proxy: this host plays it
    host.docs['http://museum.example/m'] = {'id': 'x', 'type': 'Manifest'}
    http = IIIFHttp(fast(proxy_url=host.url))
    assert http.get_json('http://museum.example/m')['id'] == 'x'
    http.close()


def test_iiif_rate_limit(host):
    host.manifest('m', [0])
    for ms, low, high in ((0, 0, 0.5), (200, 0.6, 3)):
        http = IIIFHttp(IIIFSourceConfig(rate_limit_ms=ms))
        t0 = time.monotonic()
        for _ in range(4):
            http.get(f'{host.url}/m')
        assert low <= time.monotonic() - t0 < high
        http.close()


# --- images that cannot be read ------------------------------------------------------------------

def test_corrupt_local_image_is_failed_and_kept(project, tmp_path):
    root = pictures(tmp_path / 'imgs', {'.': [0, 1]})
    (root / 'text.png').write_bytes(b'not an image')
    raw = PICTURES[2].read_bytes()
    (root / 'cut.png').write_bytes(raw[:len(raw) // 2])
    task = import_folder(project, root)
    assert ended(task) == DONE
    assert (task.state.done, task.state.failed) == (4, 2)
    assert '2 unreadable images' in task.state.detail and 'text.png' in task.state.detail
    assert set(statuses(project)) == {'0.png', '1.png', 'text.png', 'cut.png'}


def test_iiif_error_page_is_not_an_image(project, host):
    """An answer that is no image is not kept: the next resync asks again."""
    host.manifest('m', [0, 1])
    good, host.images['/m/1.png'] = host.images['/m/1.png'], b'<html>quota exceeded</html>'
    task = import_iiif(project, f'{host.url}/m', fast())
    assert ended(task) == DONE and task.state.failed == 1
    assert statuses(project) == {'0.png': 0}
    host.images['/m/1.png'] = good
    assert resync(project, source(project))[1] == DONE
    assert statuses(project) == {'0.png': 0, '1.png': 0}


def test_deleted_files_are_not_missing(project, client, tmp_path):
    root = pictures(tmp_path / 'imgs', {'.': [0], 'sub': [1]})
    assert ended(import_folder(project, root)) == DONE
    sid = source(project, 'local')
    (root / '0.png').unlink()
    shutil.rmtree(root / 'sub')
    assert resync(project, sid)[1] == DONE
    assert len(client.ok('GET', f'/sources/{sid}')['missing']) == 2
    with project.data.reader() as r:
        sub, = (i for i, f in r.folders().items() if f['name'] == 'sub')
    client.ok('POST', '/commit', json={'delete': {'folders': [sub]}})
    assert len(client.ok('GET', f'/sources/{sid}')['missing']) == 1


def _content_rows(client) -> set[int]:
    response = client.request('GET', '/rows/content')
    assert response.status_code == 200
    lines = [json.loads(line) for line in response.text.splitlines()]
    return {i for part in lines[1:] for i in part['ids']}


def test_deleting_a_source_hides_the_contents_only_there(project, client, tmp_path):
    first = pictures(tmp_path / 'first', {'.': [0, 1]})
    second = pictures(tmp_path / 'second', {'.': [1, 2]})
    assert ended(import_folder(project, first)) == DONE
    assert ended(import_folder(project, second)) == DONE
    with project.data.reader() as r:
        sources = {s['root_url']: i for i, s in r.file_sources().items()}
        files = r.files()
        paths = r.file_paths(files)
        by_path = {paths[f['id']]: f['content_id'] for f in files}
        contents = set(r.content_hashes())
    unique, shared = by_path[str(first / '0.png')], by_path[str(second / '1.png')]
    assert len(contents) == 3
    instance = client.ok('POST', '/commit', json={'instances': [{'id': -1, 'contents': [unique]}]})['ids']['instances']['-1']
    seq = client.ok('GET', '/state')['sequence']
    client.ok('POST', '/commit', json={'delete': {'sources': [sources[str(first)]]}})
    with project.data.reader() as r:
        assert set(r.content_hashes()) == contents - {unique}
        assert len(r.files()) == 2 and r.content_hashes().get(shared) is not None
        assert r.instances(ids=[instance])[0]['contents'] == []
    delta = client.ok('GET', f'/delta?since={seq}')
    assert set(delta['deleted']['content']) == {unique}
    assert _content_rows(client) == contents - {unique}

    client.ok('POST', '/undo')
    with project.data.reader() as r:
        assert set(r.content_hashes()) == contents and len(r.files()) == 4
        assert r.instances(ids=[instance])[0]['contents'] == [unique]
    client.ok('POST', '/redo')
    with project.data.reader() as r:
        assert set(r.content_hashes()) == contents - {unique}
    client.run('data.eraseDeleted')
    with project.data.reader() as r:
        assert set(r.content_hashes()) == contents - {unique}
    with project.conns.data() as conn:
        assert conn.execute('SELECT count(*) FROM contents WHERE id = ?', (unique,)).fetchone()[0] == 0


def test_deleting_several_sources_hides_contents_shared_only_by_them(project, client, tmp_path):
    first = pictures(tmp_path / 'first', {'.': [0, 1]})
    second = pictures(tmp_path / 'second', {'.': [1, 2]})
    assert ended(import_folder(project, first)) == DONE
    assert ended(import_folder(project, second)) == DONE
    with project.data.reader() as r:
        sources = [i for i, s in r.file_sources().items() if s['root_url'] in (str(first), str(second))]
    client.ok('POST', '/commit', json={'delete': {'sources': sources}})
    assert not _content_rows(client)


def test_deleting_a_source_after_a_folder_delete_hides_its_contents(project, client, tmp_path):
    root = pictures(tmp_path / 'imgs', {'.': [0], 'sub': [1]})
    assert ended(import_folder(project, root)) == DONE
    with project.data.reader() as r:
        sid = source(project, 'local')
        sub, = (i for i, f in r.folders().items() if f['name'] == 'sub')
        gone = r.files(folder_ids=[sub])[0]['content_id']
    client.ok('POST', '/commit', json={'delete': {'folders': [sub]}})
    with project.data.reader() as r:
        assert gone in r.content_hashes()   # deleting a folder leaves its contents
    client.ok('POST', '/commit', json={'delete': {'sources': [sid]}})
    with project.data.reader() as r:
        assert gone not in r.content_hashes()


def test_restoring_a_source_alone_does_not_restore_its_contents(project, client, tmp_path):
    root = pictures(tmp_path / 'imgs', {'.': [0]})
    assert ended(import_folder(project, root)) == DONE
    with project.data.reader() as r:
        sid = source(project, 'local')
        content, = r.content_hashes()
    client.ok('POST', '/commit', json={'delete': {'sources': [sid]}})
    client.ok('POST', '/commit', json={'restore': {'sources': [sid]}})
    with project.data.reader() as r:
        assert sid in r.file_sources() and content not in r.content_hashes() and not r.files()


def test_missing_files_on_rescan_keep_their_contents(project, client, tmp_path):
    first = pictures(tmp_path / 'imgs', {'.': [0, 1]})
    second = pictures(tmp_path / 'second', {'.': [1]})
    assert ended(import_folder(project, first)) == DONE
    assert ended(import_folder(project, second)) == DONE
    (first / '0.png').unlink()
    sid = source(project, 'local')
    assert resync(project, sid)[1] == DONE
    with project.data.reader() as r:
        files = r.files()
        paths = r.file_paths(files)
        missing = next(f['content_id'] for f in files if paths[f['id']] == str(first / '0.png'))
        shared = next(f['content_id'] for f in files if paths[f['id']] == str(first / '1.png'))
        assert len(r.content_hashes()) == 2 and len(r.files()) == 3
    assert len(project.interface.source_status(sid)['missing']) == 1
    client.ok('POST', '/commit', json={'delete': {'sources': [sid]}})
    with project.data.reader() as r:
        assert set(r.content_hashes()) == {shared}
        assert missing not in r.content_hashes()


# --- the source a job tells -------------------------------------------------------------------------

def test_an_import_tells_its_source(project, client, tmp_path, host):
    root = pictures(tmp_path / 'imgs', {'.': [0], 'sub': [1]})
    gate = threading.Event()

    class Hold(Task):
        def start(self):
            gate.wait(30)

    def start(action, **inputs):
        return client.ok('POST', '/jobs', json={'action': action, 'context': {'ui_inputs': inputs}})['job']

    project.task_manager.add_task(Hold())
    try:
        first = start('import.folder', path=str(root) + '/')
        inside = start('import.folder', path=str(root / 'sub'))
        assert first['source'] == {'id': None, 'dtype': 'local', 'root': str(root)}
        assert inside['source'] == {'id': None, 'dtype': 'local', 'root': str(root / 'sub')}
    finally:
        gate.set()
    done = [ended(project.actions.job(j['id'])) for j in (first, inside)]
    assert done == [DONE, DONE]
    sid = source(project, 'local')
    told = {j['id']: j['source'] for j in client.ok('GET', '/jobs')}
    assert told[first['id']]['id'] == told[inside['id']]['id'] == sid
    assert start('import.resync', source_id=sid)['source'] == {'id': sid, 'dtype': 'local', 'root': str(root)}

    url = f'{host.url}/none'
    job = start('import.iiif', url=url)
    assert ended(project.actions.job(job['id'])) == FAILED
    told = {j['id']: j['source'] for j in client.ok('GET', '/jobs')}
    assert told[job['id']] == {'id': None, 'dtype': 'iiif', 'root': url}


# --- the delete action ----------------------------------------------------------------------------

def test_deleting_a_source_is_a_task_with_progress(project, client, tmp_path, monkeypatch):
    from panoptic.core.task import delete_source_task
    monkeypatch.setattr(delete_source_task, 'BATCH_SIZE', 2)
    root = pictures(tmp_path / 'imgs', {'.': [0, 1, 2, 3]})
    assert ended(import_folder(project, root)) == DONE
    sid = source(project, 'local')
    seq = client.ok('GET', '/state')['sequence']
    changes = []
    unsubscribe = project.conns.data_follower.subscribe(changes.append)
    try:
        started = client.ok('POST', '/jobs', json={
            'action': 'source.delete', 'context': {'ui_inputs': {'source_id': sid}}})
        job = started['job']
        assert job['action'] == 'source.delete' and job['key'] == 'DeleteSourceTask'
        assert job['source'] == {'id': sid, 'dtype': 'local', 'root': str(root)}
        assert ended(project.actions.job(job['id'])) == DONE
        view = job_view(project.actions.job(job['id']))
        assert view['status'] == DONE and view['done'] == view['total'] == 6
        # The batches are only intermediate: one notification for the soft delete, then one reset
        # because the scoped erase bumped the sequence and the erasure horizon.
        final_seq = client.ok('GET', '/state')['sequence']
        assert len(changes) == 2 and not changes[0].reset and changes[1].reset
        assert changes[1].sequence == final_seq
        delta = client.ok('GET', f'/delta?since={seq}')
        assert delta == {'reset': True, 'sequence': final_seq}
        with project.data.reader() as r:
            assert not r.file_sources() and not r.content_hashes() and not r.files()
        with project.conns.data() as conn:
            for table in ('file_sources', 'folders', 'files', 'contents'):
                assert conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0
        with project.conns.media() as conn:
            from panoptic.panoptic_databases.media.reader import Reader as MediaReader
            assert MediaReader(conn).content_ids() == []
    finally:
        unsubscribe()
    # The permanent path leaves nothing to undo.
    assert client.post('/undo').status_code == 400
    assert client.post('/jobs', json={
        'action': 'source.delete', 'context': {'ui_inputs': {'source_id': 999}}}).status_code == 404


# --- the resync action ----------------------------------------------------------------------------

def test_one_resync_of_a_source_at_a_time(project, client, tmp_path):
    root = pictures(tmp_path / 'imgs', {'.': [0]})
    assert ended(import_folder(project, root)) == DONE
    sid = source(project, 'local')
    gate = threading.Event()

    def resync_job(source_id):
        return client.post('/jobs', json={'action': 'import.resync', 'context': {'ui_inputs': {'source_id': source_id}}})

    class Hold(Task):
        def start(self):
            gate.wait(30)

    project.task_manager.add_task(Hold())
    try:
        for _ in range(3):
            assert resync_job(sid).status_code == 200
        jobs = [j for j in project.actions.jobs() if j.job.action == 'import.resync']
        assert len(jobs) == 1
    finally:
        gate.set()
    assert ended(jobs[0]) == DONE
    resync_job(sid)   # done: another one may run
    jobs = [j for j in project.actions.jobs() if j.job.action == 'import.resync']
    assert len(jobs) == 2 and ended(jobs[1]) == DONE
    assert resync_job(999).status_code == 404


# --- the permanent delete, the retry action and crash recovery ------------------------------------

def test_deleting_a_source_purges_media_vectors_and_project_data(project, client, tmp_path):
    from panoptic.panoptic_databases.media.reader import Reader as MediaReader
    from panoptic.panoptic_databases.project.reader import SourceAccess
    from panoptic.panoptic_databases.project.writer import Writer as ProjectWriter
    from panoptic.panoptic_databases.vectors.reader import Reader as VectorsReader
    from panoptic.panoptic_databases.vectors.writer import Writer as VectorsWriter

    root = pictures(tmp_path / 'imgs', {'.': [0, 1]})
    assert ended(import_folder(project, root)) == DONE
    sid = source(project, 'local')
    with project.data.reader() as r:
        content_ids = sorted(r.content_hashes())
        file_ids = sorted(f['id'] for f in r.files())
    with project.conns.project() as conn:
        writer = ProjectWriter(conn)
        writer.set_source_access(sid, SourceAccess(host='example.test',
                                                    auth={'type': 'bearer', 'token': 'secret'}))
        scan = writer.start_scan(sid)
        writer.finish_scan(scan, missing=[file_ids[0]], found=[], result={'new': 0})
    with project.conns.vectors() as conn:
        writer = VectorsWriter(conn)
        vector_type = writer.add_type('test', {})
        writer.put_vectors(vector_type, {c: b'\x00\x00\x80?' for c in content_ids})
    with project.conns.media() as conn:
        assert all(c in MediaReader(conn).content_ids() for c in content_ids)
    # another deleted object, not tied to the source: it must stay listed and restorable
    pid = client.ok('POST', '/commit', json={
        'properties': [{'id': -1, 'name': 'keep', 'dtype': 'text', 'mode': 'instance'}]})['ids']['properties']['-1']
    client.ok('POST', '/commit', json={'delete': {'properties': [pid]}})
    seq = client.ok('GET', '/state')['sequence']

    client.run('source.delete', {'source_id': sid})

    with project.data.reader() as r:
        assert not r.file_sources() and not r.content_hashes() and not r.files()
    with project.conns.data() as conn:
        for table in ('file_sources', 'folders', 'files', 'contents'):
            assert conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0
    with project.conns.media() as conn:
        assert MediaReader(conn).content_ids() == []
    with project.conns.vectors() as conn:
        assert VectorsReader(conn).content_ids() == []
        assert VectorsReader(conn).types()[vector_type].vector_count == 0
    with project.conns.project() as conn:
        reader = ProjectReader(conn)
        assert reader.source_access(sid) is None
        assert reader.scans(sid) == [] and reader.missing_files(sid) == []
    assert client.ok('GET', f'/delta?since={seq}')['reset'] is True
    assert [d['id'] for d in client.ok('GET', '/deleted/properties')] == [pid]
    client.ok('POST', '/commit', json={'restore': {'properties': [pid]}})
    assert pid in {p['id'] for p in client.ok('GET', '/state')['properties']}


def test_source_purge_action_erases_a_soft_deleted_source(project, client, tmp_path):
    root = pictures(tmp_path / 'imgs', {'.': [0, 1]})
    assert ended(import_folder(project, root)) == DONE
    sid = source(project, 'local')
    client.ok('POST', '/commit', json={'delete': {'sources': [sid]}})
    with project.data.reader() as r:
        assert not r.file_sources() and not r.content_hashes()
    with project.conns.data() as conn:
        assert conn.execute('SELECT deleted FROM file_sources WHERE id = ?', (sid,)).fetchone() == (1,)
        assert conn.execute('SELECT count(*) FROM contents WHERE deleted = 1').fetchone()[0] == 2
    seq = client.ok('GET', '/state')['sequence']
    done = client.run('source.purge', {'source_id': sid})
    assert done['kind'] == 'maintenance' and done['count'] == 3 and done['reload'] is True
    with project.data.reader() as r:
        assert not r.file_sources() and not r.content_hashes() and not r.files()
    with project.conns.data() as conn:
        for table in ('file_sources', 'folders', 'files', 'contents'):
            assert conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0
    assert client.ok('GET', f'/delta?since={seq}')['reset'] is True
    # already gone: nothing to do, no reload
    again = client.run('source.purge', {'source_id': sid})
    assert again['count'] == 0 and again['reload'] is False
    # an alive source is refused
    from panoptic.models.action_models import ActionContext
    root2 = pictures(tmp_path / 'imgs2', {'.': [2]})
    assert ended(import_folder(project, root2)) == DONE
    alive = source(project, 'local')
    job = project.actions.start('source.purge', ActionContext(ui_inputs={'source_id': alive}), user_id='alice')
    assert job.wait(60) and job_status(job) == FAILED and 'not deleted' in job.job.error.message
    assert source(project, 'local') == alive


def test_a_source_delete_that_fails_before_erase_resumes_on_open(tmp_path, monkeypatch):
    from panoptic.core.actions.job import FAILED, job_status
    from panoptic.core.project.project import Project, create_project
    from panoptic.core.project import data_queries
    from panoptic.models.action_models import ActionContext
    from panoptic.panoptic_databases.data import compaction
    from panoptic.panoptic_databases.media.reader import Reader as MediaReader

    folder = tmp_path / 'crash_before'
    create_project(folder, 'Test')
    p = Project(folder)
    p.start()
    try:
        root = pictures(tmp_path / 'imgs', {'.': [0, 1, 2]})
        assert ended(import_folder(p, root)) == DONE
        sid = source(p, 'local')
        with p.data.reader() as r:
            contents = data_queries.contents_only_in_sources(r.conn, [sid])
        original = compaction.erase_source

        def fail_erase(conn, source_id, content_ids=None):
            raise RuntimeError('crash before erase')
        monkeypatch.setattr(compaction, 'erase_source', fail_erase)
        task = p.actions.start('source.delete', ActionContext(ui_inputs={'source_id': sid}), user_id='alice')
        assert task.wait(60) and job_status(task) == FAILED and 'crash before erase' in task.job.error.message
        with p.conns.project() as conn:
            pending = ProjectReader(conn).settings('system').get('purge_sources')
        assert pending == {str(sid): sorted(contents)}
        with p.conns.data() as conn:
            assert conn.execute('SELECT deleted FROM file_sources WHERE id = ?', (sid,)).fetchone() == (1,)
            assert conn.execute('SELECT count(*) FROM contents WHERE deleted = 1').fetchone()[0] == len(contents)
        with p.data.reader() as r:
            assert not r.file_sources() and not r.content_hashes() and not r.files()
        with p.conns.media() as conn:
            assert set(MediaReader(conn).content_ids()) == set(contents)
        monkeypatch.setattr(compaction, 'erase_source', original)
        p.close()
        p = None
        with Project(folder) as reopened:
            with reopened.data.reader() as r:
                assert not r.file_sources() and not r.content_hashes() and not r.files()
            with reopened.conns.data() as conn:
                for table in ('file_sources', 'folders', 'files', 'contents'):
                    assert conn.execute(f'SELECT count(*) FROM {table}').fetchone()[0] == 0
            with reopened.conns.media() as conn:
                assert MediaReader(conn).content_ids() == []
            with reopened.conns.project() as conn:
                assert ProjectReader(conn).settings('system').get('purge_sources') is None
    finally:
        if p is not None:
            p.close()


def test_a_source_delete_that_fails_after_erase_finishes_cleanup_on_open(tmp_path, monkeypatch):
    from panoptic.core.actions.job import FAILED, job_status
    from panoptic.core.project.project import Project, create_project
    from panoptic.models.action_models import ActionContext
    from panoptic.panoptic_databases.media.reader import Reader as MediaReader
    from panoptic.panoptic_databases.project.reader import SourceAccess
    from panoptic.panoptic_databases.project.writer import Writer as ProjectWriter
    from panoptic.panoptic_databases.vectors.reader import Reader as VectorsReader
    from panoptic.panoptic_databases.vectors.writer import Writer as VectorsWriter

    folder = tmp_path / 'crash_after'
    create_project(folder, 'Test')
    p = Project(folder)
    p.start()
    try:
        root_a = pictures(tmp_path / 'a', {'.': [0, 1]})
        root_b = pictures(tmp_path / 'b', {'.': [2]})
        assert ended(import_folder(p, root_a)) == DONE
        assert ended(import_folder(p, root_b)) == DONE
        with p.data.reader() as r:
            sources = {s['root_url']: i for i, s in r.file_sources().items()}
            files = r.files()
            paths = r.file_paths(files)
            a_sid, b_sid = sources[str(root_a)], sources[str(root_b)]
            a_contents = sorted({f['content_id'] for f in files if paths[f['id']].startswith(str(root_a))})
            b_contents = sorted({f['content_id'] for f in files if paths[f['id']].startswith(str(root_b))})
            a_files = sorted(f['id'] for f in files if paths[f['id']].startswith(str(root_a)))
            b_files = sorted(f['id'] for f in files if paths[f['id']].startswith(str(root_b)))
        with p.conns.project() as conn:
            writer = ProjectWriter(conn)
            for sid, missing in ((a_sid, a_files[:1]), (b_sid, b_files[:1])):
                writer.set_source_access(sid, SourceAccess(host=f'{sid}.test'))
                scan = writer.start_scan(sid)
                writer.finish_scan(scan, missing=missing, found=[], result={'new': 0})
        with p.conns.vectors() as conn:
            writer = VectorsWriter(conn)
            vector_type = writer.add_type('test', {})
            writer.put_vectors(vector_type, {c: b'\x00\x00\x80?' for c in a_contents + b_contents})

        def fail_cleanup(source_id, erased):
            raise RuntimeError('crash after erase')
        monkeypatch.setattr(p.erasure, '_cleanup_source', fail_cleanup)
        task = p.actions.start('source.delete', ActionContext(ui_inputs={'source_id': a_sid}), user_id='alice')
        assert task.wait(60) and job_status(task) == FAILED and 'crash after erase' in task.job.error.message
        with p.conns.data() as conn:
            assert conn.execute('SELECT 1 FROM file_sources WHERE id = ?', (a_sid,)).fetchone() is None
            assert conn.execute('SELECT count(*) FROM contents WHERE id IN (SELECT value FROM json_each(?))',
                                (json.dumps(a_contents),)).fetchone()[0] == 0
        with p.conns.media() as conn:
            assert set(a_contents) <= set(MediaReader(conn).content_ids())
        with p.conns.vectors() as conn:
            assert set(a_contents) <= set(VectorsReader(conn).content_ids())
        with p.conns.project() as conn:
            assert ProjectReader(conn).settings('system').get('purge_sources') == {str(a_sid): a_contents}
        p.close()
        p = None
        with Project(folder) as reopened:
            with reopened.data.reader() as r:
                assert a_sid not in r.file_sources() and b_sid in r.file_sources()
                assert set(r.content_hashes()) == set(b_contents)
                assert {f['id'] for f in r.files()} == set(b_files)
            with reopened.conns.media() as conn:
                media_ids = set(MediaReader(conn).content_ids())
                assert not media_ids & set(a_contents) and set(b_contents) <= media_ids
            with reopened.conns.vectors() as conn:
                assert set(VectorsReader(conn).content_ids()) == set(b_contents)
            with reopened.conns.project() as conn:
                reader = ProjectReader(conn)
                assert reader.source_access(a_sid) is None
                assert reader.scans(a_sid) == [] and reader.missing_files(a_sid) == []
                assert reader.source_access(b_sid) is not None
                assert len(reader.scans(b_sid)) == 1 and reader.missing_files(b_sid) == b_files[:1]
                assert reader.settings('system').get('purge_sources') is None
    finally:
        if p is not None:
            p.close()


def test_deleting_a_source_without_purge_stays_undoable(project, client, tmp_path):
    root = pictures(tmp_path / 'imgs', {'.': [0, 1]})
    assert ended(import_folder(project, root)) == DONE
    sid = source(project, 'local')
    client.run('source.delete', {'source_id': sid, 'purge': False})
    with project.data.reader() as r:
        assert not r.file_sources() and not r.content_hashes() and not r.files()
    with project.conns.data() as conn:
        assert conn.execute('SELECT deleted FROM file_sources WHERE id = ?', (sid,)).fetchone() == (1,)
        assert conn.execute('SELECT count(*) FROM contents WHERE deleted = 1').fetchone()[0] == 2
    with project.conns.project() as conn:
        assert 'purge_sources' not in ProjectReader(conn).settings('system')
    client.ok('POST', '/undo')
    with project.data.reader() as r:
        assert sid in r.file_sources() and len(r.content_hashes()) == 2 and len(r.files()) == 2
