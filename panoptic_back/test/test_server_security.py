"""Who may talk to the server: hosts, origins, sockets, and what error answers and /images reveal."""
import uuid

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from panoptic import main
from panoptic.config import DataPath, PanopticConfig, set_config
from panoptic.core.panoptic.panoptic import Panoptic
from panoptic.core.server.security import is_loopback
from panoptic.routes import deps

LOCAL = 'http://localhost:8000'
EVIL = 'http://evil.example'
SOCKET = '/socket.io/?EIO=4&transport=websocket'


@pytest.fixture
def make_client(tmp_path, monkeypatch):
    monkeypatch.delenv('PANOPTIC_ENV', raising=False)
    before = deps._panoptic, deps._server
    panoptic = Panoptic(str(tmp_path / 'panoptic.db'))
    panoptic.start()

    def make(base_url=LOCAL, **config):
        config = PanopticConfig(**config)
        set_config(config)
        return TestClient(main.create_app(panoptic, config), base_url=base_url, raise_server_exceptions=False)

    yield make
    panoptic.close()
    deps.set_dependencies(*before)


def create_user(client, **headers):
    return client.post('/users', json={'name': uuid.uuid4().hex}, headers=headers).status_code


@pytest.mark.parametrize('host, local', [
    ('127.0.0.1', True), ('127.0.1.1', True), ('localhost', True), ('::1', True), ('tauri.localhost', True),
    ('0.0.0.0', False), ('::', False), ('192.168.1.5', False), ('localhost.evil.example', False), ('', False)])
def test_is_loopback(host, local):
    assert is_loopback(host) is local


def test_same_origin_and_programs_without_origin(make_client):
    client = make_client()
    assert create_user(client) == 200
    assert create_user(client, Origin=LOCAL) == 200
    assert create_user(make_client('http://127.0.0.1:8000'), Origin='http://127.0.0.1:8000') == 200
    # an ssh tunnel or a mapped port
    assert create_user(make_client('http://localhost:9000'), Origin='http://localhost:9000') == 200


@pytest.mark.parametrize('origin', [EVIL, 'null', 'http://localhost:3000', 'http://localhost:8000.evil.example', 'http://['])
def test_foreign_origin_is_refused(make_client, origin):
    client = make_client()
    assert create_user(client, Origin=origin) == 403
    assert len(client.get('/users').json()) == 1
    r = client.get('/projects', headers={'Origin': origin})
    assert r.status_code == 403
    assert 'access-control-allow-origin' not in r.headers


@pytest.mark.parametrize('origin', [
    'http://localhost:5173', 'http://127.0.0.1:5173', 'tauri://localhost', 'http://tauri.localhost'])
def test_app_origins(make_client, origin):
    client = make_client()
    r = client.options('/plugins', headers={'Origin': origin, 'Access-Control-Request-Method': 'POST'})
    assert r.status_code == 200
    assert r.headers['access-control-allow-origin'] == origin
    assert create_user(client, Origin=origin) == 200
    # errors stay readable by the front
    for path, status in (('/projects/nope/init_state', 404), ('/legacy/report/nope', 404)):
        r = client.get(path, headers={'Origin': origin})
        assert (r.status_code, r.headers['access-control-allow-origin']) == (status, origin)


def test_configured_origin(make_client):
    client = make_client(allowed_origins=['https://lab.example'])
    assert create_user(client, Origin='https://lab.example') == 200
    # its proxy may keep the public name in Host
    assert make_client('http://lab.example', allowed_origins=['https://lab.example']).get('/projects').status_code == 200


def test_foreign_host_is_refused_on_a_local_server(make_client):
    client = make_client('http://evil.example:8000')
    assert client.get('/projects').status_code == 403
    assert create_user(client, Origin='http://evil.example:8000') == 403


def test_network_server_accepts_its_own_addresses(make_client):
    for url in ('http://192.168.1.5:8000', 'http://labserver:8000', LOCAL):
        client = make_client(url, host='0.0.0.0')
        assert client.get('/projects').status_code == 200
        assert create_user(client, Origin=url) == 200
        assert create_user(client, Origin=EVIL) == 403
    # a proxy that rewrites Host and passes the public one
    client = make_client('http://backend:8000', host='0.0.0.0')
    assert create_user(client, Origin='https://pan.example') == 403
    assert create_user(client, **{'Origin': 'https://pan.example', 'X-Forwarded-Host': 'pan.example'}) == 200


def test_socket_origins(make_client):
    client = make_client()
    for origin in (LOCAL, 'http://localhost:5173', 'tauri://localhost'):
        with client.websocket_connect(SOCKET, headers={'Origin': origin, 'Host': 'localhost:8000', 'Upgrade': 'websocket'}) as ws:
            assert ws.receive_text().startswith('0{')   # engine.io open packet
    for headers in ({'Origin': EVIL, 'Host': 'localhost:8000'}, {'Origin': EVIL, 'Host': 'evil.example'}):
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect(SOCKET, headers={**headers, 'Upgrade': 'websocket'}):
                pass
    polling = '/socket.io/?EIO=4&transport=polling'
    assert client.get(polling, headers={'Origin': EVIL}).status_code == 403
    r = client.get(polling, headers={'Origin': 'http://localhost:5173'})
    assert r.headers.get_list('access-control-allow-origin') == ['http://localhost:5173']


@pytest.fixture
def broken_users(monkeypatch):
    def fail(self):
        raise RuntimeError('boom')
    monkeypatch.setattr(Panoptic, 'get_users', fail)


def test_500_has_no_traceback(make_client, broken_users, caplog):
    r = make_client().get('/users', headers={'Origin': 'http://localhost:5173'})
    assert r.status_code == 500
    assert r.json() == {'name': 'RuntimeError', 'message': 'boom'}
    assert r.headers['access-control-allow-origin'] == 'http://localhost:5173'
    assert 'GET /users failed: RuntimeError: boom' in caplog.text
    r = make_client().get('/users')
    assert 'access-control-allow-origin' not in r.headers


def test_500_has_its_traceback_in_dev(make_client, broken_users, monkeypatch):
    monkeypatch.setenv('PANOPTIC_ENV', 'DEV')
    r = make_client().get('/users')
    assert 'boom' in ''.join(r.json()['traceback'])


def test_images_serves_only_images(make_client, tmp_path):
    root = tmp_path / 'data'
    root.mkdir()
    for path in (root / 'a.JPG', root / 'notes.txt', root / 'id_rsa', tmp_path / 'out.png'):
        path.write_bytes(b'data')
    client = make_client()
    status = lambda p: client.get(f'/images/{p}').status_code
    assert client.get(f'/images/{root / "a.JPG"}').content == b'data'
    assert status(root / 'notes.txt') == 400
    assert status(root / 'id_rsa') == 400
    assert status(root / 'missing.png') == 404
    assert status(tmp_path / 'out.png') == 200

    client = make_client(data_paths=[DataPath(str(root.resolve()), 'data')])
    assert status(root / 'a.JPG') == 200
    assert status(tmp_path / 'out.png') == 403


@pytest.mark.parametrize('host, url', [
    ('127.0.0.1', 'http://localhost:8123/'), ('0.0.0.0', 'http://localhost:8123/'),
    ('192.168.1.5', 'http://192.168.1.5:8123/'), ('fd00::5', 'http://[fd00::5]:8123/')])
def test_front_url(monkeypatch, host, url):
    monkeypatch.delenv('PANOPTIC_ENV', raising=False)
    assert main.front_url(PanopticConfig(host=host, port=8123)) == url


@pytest.mark.parametrize('host, warned', [('127.0.0.1', False), ('0.0.0.0', True)])
def test_start_binds_the_host_and_warns_when_it_is_open(tmp_path, monkeypatch, caplog, host, warned):
    monkeypatch.setenv('PANOPTIC_REMOTE', '1')
    before = deps._panoptic, deps._server
    calls = []
    monkeypatch.setattr(main.uvicorn, 'run', lambda app, **kw: calls.append(kw))
    set_config(PanopticConfig(db=str(tmp_path / 'panoptic.db'), host=host, port=8123))
    main.start()
    deps.get_panoptic().close()
    deps.set_dependencies(*before)
    assert calls == [{'host': host, 'port': 8123}]
    assert ('no login' in caplog.text) is warned
