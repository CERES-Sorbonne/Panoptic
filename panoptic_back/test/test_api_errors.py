"""What the HTTP API answers to a request it cannot serve: a 4xx with a message, never a 500."""
import random
import sqlite3
from collections import defaultdict
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from panoptic import main
from panoptic.config import ForbiddenPath, PanopticConfig, set_config
from panoptic.core.actions.panel import JobCancelled
from panoptic.core.actions.results import ActionError
from panoptic.core.panoptic.panoptic import Panoptic
from panoptic.routes import deps
from panoptic_datadb.codec import ValueTypeError
from panoptic_datadb.errors import ConflictError, NotFoundError, ReadOnlyError, WriteError
from test_datadb_app import _instances


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setattr('subprocess.Popen', lambda *a, **kw: None)   # an export opens its folder
    before = deps._panoptic, deps._server
    panoptic = Panoptic(str(tmp_path / 'panoptic.db'))
    panoptic.start()
    config = PanopticConfig()
    set_config(config)
    client = TestClient(main.create_app(panoptic, config), base_url='http://localhost:8000',
                        raise_server_exceptions=False)
    key = panoptic.create_project('p', tmp_path / 'proj')
    project = panoptic.load_project(key.id)
    client.project, client.root = project, f'/projects/{key.id}'
    client.instances = _instances(project, tmp_path)
    yield client
    panoptic.close()
    deps.set_dependencies(*before)


def new_property(app, dtype='text', mode='id') -> int:
    r = app.post(f'{app.root}/commit', json={'properties': [{'id': -1, 'name': dtype, 'dtype': dtype, 'mode': mode}]})
    return r.json()['ids']['properties']['-1']


# --- one mapping for every route -----------------------------------------------------------------

@pytest.mark.parametrize('error, status', [
    (ConflictError('x'), 409), (WriteError('x'), 400), (NotFoundError('tag', [1]), 404),
    (ReadOnlyError('x'), 403), (ForbiddenPath('x'), 403), (ValueTypeError('number', 'a', 'x'), 400),
    (JobCancelled('x'), 409), (ActionError('x'), 400),
    (sqlite3.OperationalError('database is locked'), 503),
    (sqlite3.OperationalError('no such table: t'), 500), (KeyError('x'), 500)])
def test_a_refusal_has_its_status_on_any_route(app, monkeypatch, error, status):
    def refuse(self):
        raise error
    monkeypatch.setattr(type(app.project), '_data_reader', refuse)
    r = app.get(f'{app.root}/state')
    assert r.status_code == status and set(r.json()) >= {'name', 'message'}
    assert ('Retry-After' in r.headers) == (status == 503)


@pytest.mark.parametrize('method, path, kw, status', [
    ('GET', '/delta', {}, 422),
    ('GET', '/delta', {'params': {'since': 2**64}}, 422),
    ('GET', '/delta', {'params': {'since': 0, 'property_id': '1,x'}}, 422),
    ('GET', '/delta', {'params': {'since': 0, 'level': 'nope'}}, 422),
    ('GET', f'/maps/{2**63}', {}, 422),
    ('GET', '/maps/999', {}, 404),
    ('DELETE', '/maps/999', {}, 404),
    ('GET', '/image/raw/²', {}, 422),
    ('GET', f'/image/raw/{2**80}', {}, 422),
    ('GET', '/image/raw/999999', {}, 404),
    ('POST', '/rows/instance/values', {'json': {'ids': [1], 'property_ids': [2**63]}}, 422),
    ('PUT', '/tabs/t', {'json': {'state': None}}, 422),
    ('DELETE', '/tabs/none', {}, 404),
    ('POST', '/set_commit_active', {'json': {'id': 999999, 'active': False}}, 404),
    ('POST', '/undo', {}, 400),
    ('POST', '/redo', {}, 400),
    ('POST', '/commit', {'json': {'properties': [{'id': 999999, 'name': 'x'}]}}, 404),
    ('POST', '/commit', {'json': {'properties': [{'id': -1, 'dtype': 'nope'}]}}, 400),
    ('POST', '/commit', {'json': {'properties': [{'id': 1, 'type': 'text'}]}}, 422),
    ('POST', '/commit', {'json': {'empty_tags': [1]}}, 422),
    ('POST', '/commit', {'json': {'values': [{'property_id': 1, 'level': 'x', 'ids': [], 'values': []}]}}, 422),
    ('POST', '/commit', {'json': {'delete': {'instances': 'some'}}}, 422),
    ('POST', '/image_types', {'json': {'name': 'x', 'format': 'nope'}}, 422),
    ('POST', '/image_types', {'json': {'name': 'x', 'format': 'png', 'width': 0}}, 422),
    ('POST', '/image_types', {'json': {'id': 999, 'name': 'x', 'format': 'png'}}, 404),
    ('DELETE', '/image_types/999', {}, 404),
    ('DELETE', '/vector_types/999', {}, 404),
    ('POST', '/default_vectors', {'json': {'id': 999}}, 404),
    ('GET', '/jobs/none', {}, 404),
    ('GET', '/jobs/none/result', {}, 404),
    ('POST', '/jobs/none/stop', {}, 404),
    ('DELETE', '/jobs/none', {}, 404),
    ('POST', '/jobs', {'json': {'action': 'none'}}, 404),
])
def test_bad_project_requests(app, method, path, kw, status):
    r = app.request(method, app.root + path, **kw)
    assert r.status_code == status, r.text
    assert r.json()['message']


def test_bad_app_requests(app, tmp_path):
    file = tmp_path / 'file.txt'
    file.write_text('')
    for path in (tmp_path / 'none', file):
        assert app.get(f'/filesystem/ls{path}').status_code == 404
    assert app.get('/filesystem/ls/a%00b').status_code == 400
    assert app.post('/delete_project', json={'id': 'none'}).status_code == 404
    assert app.post('/plugin/update', json={'plugin_id': 'none'}).status_code == 404


def test_a_plugin_that_does_not_install_is_a_400(app, monkeypatch):
    from panoptic.core.plugin import plugin_installer
    monkeypatch.undo()   # the installer runs a program
    monkeypatch.setattr(plugin_installer.PluginInstaller, '_pip_install_cmd', classmethod(
        lambda cls: [plugin_installer.sys.executable, '-c', 'print("no matching version"); raise SystemExit(1)']))
    r = app.post('/plugins', json={'name': 'x', 'source': 'nope', 'source_type': 'pip'})
    assert r.status_code == 400 and 'no matching version' in r.json()['message']
    assert app.get('/plugins').json() == []


def test_folders_listing(app, tmp_path):
    folder = tmp_path / 'a [1]'
    folder.mkdir()
    for name in ('x.JPG', 'y.webp', 'z.txt'):
        (folder / name).write_bytes(b'')
    listing = app.get(f'/filesystem/ls{quote(str(folder))}').json()
    assert sorted(p.rsplit('/', 1)[1] for p in listing['images']) == ['x.JPG', 'y.webp']


@pytest.mark.parametrize('action, inputs, status', [
    ('import.folder', {'path': ''}, 400),
    ('import.folder', {'path': '/no/such/folder'}, 400),
    ('import.folder', {'path': 'a\0b'}, 400),
    ('import.folder', {}, 400),
    ('import.folder', {'path': '/', 'deep': True}, 400),
    ('import.resync', {'source_id': 999}, 404),
    ('import.csv', {'upload_id': 'none'}, 404),
    ('iiif.test', {'url': 'http://127.0.0.1:9/', 'rate_limit_ms': 10**9}, 400),
    ('thumbnails.generate', {'type_ids': [999]}, 404),
    ('count.tags', {'level': 'nope'}, 400),
    ('dendro.tree', {'vector_type_id': 'x', 'content_ids': []}, 400),
])
def test_an_action_refuses_its_inputs_at_once(app, action, inputs, status):
    before = len(app.get(f'{app.root}/jobs').json())
    r = app.post(f'{app.root}/jobs', json={'action': action, 'wait_ms': 5000, 'context': {'ui_inputs': inputs}})
    assert r.status_code == status, r.text
    assert len(app.get(f'{app.root}/jobs').json()) == before


def test_an_action_that_fails_while_it_runs_is_a_failed_job(app):
    r = app.post(f'{app.root}/jobs', json={'action': 'import.check', 'wait_ms': 5000,
                                           'context': {'ui_inputs': {'upload_id': 'none'}}})
    assert r.status_code == 200 and r.json()['result'] is None
    job = r.json()['job']
    assert (job['status'], job['error']['name']) == ('failed', 'NotFoundError')


# --- stored data ---------------------------------------------------------------------------------

def test_null_forgets_a_stored_key(app):
    for data in ({'a': 1}, None, None):
        assert app.post('/user_data', json={'key': 'k', 'data': data}).status_code == 200
        assert app.get('/user_data/k').json() == data
    url = f'{app.root}/ui_data'
    assert app.post(url, json={'a': 1, 'b': {'c': 2}}).status_code == 200
    assert app.post(url, json={'b': None, 'none': None}).status_code == 200
    assert app.get(url).json() == {'a': 1}


# --- random requests -----------------------------------------------------------------------------

#: routes that install programs, stop what the test uses or read the whole disk
SKIPPED = {'/plugins', '/plugin/update', '/delete_project', '/close', '/filesystem/count/{path}',
           '/filesystem/info', '/legacy/migrate', '/legacy/projects', '/legacy/dismiss',
           '/convert_project', '/import_project', '/create_project', '/load'}
INTS = (0, -1, 1, 2, 999999, 2**31, 2**63 - 1, 2**63, 2**70, -2**63)
STRINGS = ('', 'nope', '1', '../../x', 'a\0b', 'é' * 300, 'instance', 'file', 'subimage', 'own', '%')
VALUES = (None, 0, -1, 1.5, 'x', '', True, [], [1], [None], [999999], {}, {'a': 1}, 2**70, '2024-13-45', 1e300)


class Requests:
    """Random requests for the routes of an OpenAPI document, from their schemas."""

    def __init__(self, spec: dict, rng: random.Random, ids: list[int], folder: str):
        self.schemas, self.rng, self.ids, self.folder = spec['components']['schemas'], rng, ids, folder

    def value(self, schema: dict, name: str = ''):
        rng = self.rng
        if '$ref' in schema:
            return self.value(self.schemas[schema['$ref'].split('/')[-1]], name)
        for many in ('anyOf', 'allOf'):
            if many in schema:
                return self.value(rng.choice(schema[many]), name)
        if 'enum' in schema:
            return rng.choice(schema['enum'])
        kind = schema.get('type')
        if kind == 'integer':
            return rng.choice(self.ids if rng.random() < .6 else INTS)
        if kind == 'string':
            return rng.choice((self.folder, *STRINGS)) if 'path' in name else rng.choice(STRINGS)
        if kind == 'boolean':
            return rng.random() < .5
        if kind == 'array':
            return [self.value(schema.get('items', {}), name) for _ in range(rng.choice((0, 1, 1, 2, 3)))]
        if kind == 'object' and 'properties' in schema:
            required = schema.get('required', ())
            return {k: self.value(v, k) for k, v in schema['properties'].items()
                    if k in required or rng.random() < .6}
        if kind == 'object':
            return rng.choice(({}, {'a': 1}, {'1': None}, {'1': {'id': -1, 'name': 'x', 'dtype': 'text', 'mode': 'id'}}))
        return None if kind == 'null' else rng.choice(VALUES)

    def request(self, path: str, operation: dict, project_id: str) -> tuple[str, dict]:
        params, kw = {}, {}
        for p in operation.get('parameters', []):
            name = p['name']
            value = project_id if name == 'project_id' else self.value(p['schema'], name)
            if p['in'] == 'path':
                path = path.replace('{%s}' % name, quote(str(value), safe=''))
            elif value is not None and (p.get('required') or self.rng.random() < .6):
                params[name] = value
        body = operation.get('requestBody', {}).get('content', {})
        if 'application/json' in body:
            kw['json'] = self.value(body['application/json']['schema'])
        elif 'multipart/form-data' in body:
            kw['files'] = {'file': ('x.csv', self.rng.choice((b'', b'id;a\n1;2\n', b'\xff\xfe\0', b'path;x\nq;1')))}
            kw['data'] = {'property_id': self.rng.choice(self.ids)}
        return path, {'params': params, **kw}


@pytest.mark.parametrize('seed', range(3))
def test_no_request_is_a_server_error(app, seed, tmp_path):
    """Three requests to every route, in random order, with values of the right type or not."""
    spec = app.get('/openapi.json').json()
    pids = [new_property(app, dtype, mode) for dtype in ('text', 'number', 'date', 'tag', 'multi_tags')
            for mode in ('id', 'sha1')]
    make = Requests(spec, random.Random(seed), [1, 2, 3, *pids], str(tmp_path / 'images'))
    routes = [(method, path, operation) for path, methods in spec['paths'].items() if path not in SKIPPED
              for method, operation in methods.items()] * 3
    make.rng.shuffle(routes)
    failed = defaultdict(list)
    for method, path, operation in routes:
        url, kw = make.request(path, operation, app.project.config.id)
        r = app.request(method.upper(), url, **kw)
        if r.status_code >= 500:
            failed[method, path].append((r.text[:300], str(kw)[:300]))
    assert not failed


def test_every_integer_of_a_request_is_bounded(app):
    """A plain `int` would let a number through that SQLite cannot hold: `deps.Int`."""
    spec, plain = app.get('/openapi.json').json(), []

    def walk(node, where):
        if isinstance(node, dict):
            if node.get('type') == 'integer' and 'maximum' not in node:
                plain.append(where)
            for k, v in node.items():
                walk(v, f'{where}.{k}')
        elif isinstance(node, list):
            for v in node:
                walk(v, where)
    walk({name: s for name, s in spec['components']['schemas'].items() if name != 'ValidationError'}, 'schemas')
    walk({p: [o.get('parameters') for o in m.values()] for p, m in spec['paths'].items()}, 'paths')
    assert plain == []
