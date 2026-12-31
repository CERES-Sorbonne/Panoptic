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

from panoptic.core.actions.job import CANCELLED, DONE, FAILED, job_status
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
