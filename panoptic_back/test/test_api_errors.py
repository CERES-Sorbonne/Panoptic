"""What the HTTP API answers to a request it cannot serve: a 4xx with a message, never a 500."""
import random
import sqlite3
from collections import defaultdict
from urllib.parse import quote

import pytest
from fastapi.testclient import TestClient

from panoptic import main
from panoptic.config import PanopticConfig, set_config
from panoptic.core.actions.panel import JobCancelled
from panoptic.core.actions.results import ActionError
from panoptic.core.panoptic.panoptic import Panoptic
from panoptic.routes import deps
from panoptic_datadb.codec import ValueTypeError
from panoptic_datadb.errors import ConflictError, WriteError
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
    r = app.post(f'{app.root}/commit/upsert',
                 json={'properties': [{'id': -1, 'name': dtype, 'type': dtype, 'mode': mode}]})
    return r.json()['properties'][0]['id']


def instance_values(app, pid) -> dict:
    values = app.post(f'{app.root}/instances/values', json={'ids': app.instances, 'prop_ids': [pid]}).json()
    return {int(i): v[str(pid)] for i, v in values.items() if str(pid) in v}


# --- one mapping for every route -----------------------------------------------------------------

@pytest.mark.parametrize('error, status', [
    (ConflictError('x'), 409), (WriteError('x'), 400), (ValueTypeError('number', 'a', 'x'), 400),
    (JobCancelled('x'), 409), (ActionError('x'), 400),
    (sqlite3.OperationalError('database is locked'), 503),
    (sqlite3.OperationalError('no such table: t'), 500), (KeyError('x'), 500)])
def test_a_refusal_has_its_status_on_any_route(app, monkeypatch, error, status):
    def refuse(self):
        raise error
    monkeypatch.setattr(type(app.project), 'get_tags', refuse)
    r = app.get(f'{app.root}/tags')
    assert r.status_code == status and set(r.json()) >= {'name', 'message'}
    assert ('Retry-After' in r.headers) == (status == 503)


@pytest.mark.parametrize('method, path, kw, status', [
    ('GET', '/allocate/tags', {'params': {'n': -1}}, 400),
    ('GET', '/allocate/tags', {'params': {'n': 10**7}}, 400),
    ('GET', '/delta', {'params': {'since': 0, 'full_prop_ids': '1,x'}}, 422),
    ('GET', '/delta', {'params': {'since': 0, 'instance_ids': str(2**64)}}, 422),
    ('GET', f'/map/{2**63}', {}, 422),
    ('GET', '/image/raw/²', {}, 404),
    ('GET', f'/image/raw/{2**80}', {}, 404),
    ('POST', '/instances/values', {'json': {'ids': [1], 'prop_ids': [2**63]}}, 422),
    ('POST', '/folders', {'json': {'path': ''}}, 400),
    ('POST', '/folders', {'json': {'path': '/no/such/folder'}}, 400),
    ('POST', '/folders', {'json': {'path': 'a\0b'}}, 400),
    ('POST', '/tabs', {'json': {'id': 't', 'state': None}}, 422),
    ('PUT', '/tabs/t', {'json': {'state': None}}, 422),
    ('POST', '/commit/upsert', {'json': {'properties': [{'id': 999999, 'name': 'x'}]}}, 404),
    ('POST', '/commit/upsert', {'json': {'properties': [{'id': -1, 'type': 'nope'}]}}, 400),
    ('POST', '/commit/upsert', {'json': {'file_values': [{'property_id': 1, 'file_id': 1, 'value': 'x'}]}}, 400),
    ('POST', '/commit/delete', {'json': {'empty_image_values': [{'property_id': 999999, 'content_id': 99}]}}, 400),
    ('POST', '/image_types', {'json': {'name': 'x', 'format': 'nope'}}, 422),
    ('POST', '/image_types', {'json': {'name': 'x', 'format': 'png', 'width': 0}}, 422),
    ('POST', '/image_types', {'json': {'id': 999, 'name': 'x', 'format': 'png'}}, 404),
    ('POST', '/default_vectors', {'json': {'id': 999}}, 404),
    ('POST', '/import/tags', {'data': {'property_id': 2**63}, 'files': {'file': b'x'}}, 422),
    ('POST', '/iiif/test', {'json': {'url': 'http://127.0.0.1:9/', 'rate_limit_ms': 10**9}}, 422),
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
    assert app.post('/plugin/update', json={'plugin_id': 'none'}).status_code == 400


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


# --- null data, partial updates, cleared cells ---------------------------------------------------

def test_null_forgets_a_stored_key(app):
    for url, get in ((f'{app.root}/ui_data', f'{app.root}/ui_data/k'), ('/user_data', '/user_data/k')):
        for data in ({'a': 1}, None, None):
            assert app.post(url, json={'key': 'k', 'data': data}).status_code == 200
            assert app.get(get).json() == data
    assert app.post(f'{app.root}/ui_data_bulk', json={'a': 1, 'b': None}).status_code == 200
    assert app.get(f'{app.root}/ui_data').json() == {'a': 1}


def test_a_partial_tag_update_keeps_the_rest(app):
    pid = new_property(app, 'multi_tags')
    tags = app.post(f'{app.root}/commit/upsert', json={'tags': [
        {'id': -1, 'property_id': pid, 'value': 'parent', 'color': 1},
        {'id': -2, 'property_id': pid, 'value': 'child', 'color': 2, 'parents': [-1]}]}).json()['tags']
    parent, child = (t['id'] for t in tags)
    assert app.post(f'{app.root}/commit/upsert', json={'tags': [{'id': child, 'color': 5}]}).status_code == 200
    stored, = (t for t in app.project.get_tags() if t.id == child)
    assert (stored.value, stored.color, list(stored.parents), stored.list_id) == ('child', 5, [parent], pid)
    app.post(f'{app.root}/commit/upsert', json={'tags': [{'id': child, 'parents': [], 'value': 'c'}]})
    stored, = (t for t in app.project.get_tags() if t.id == child)
    assert (stored.value, stored.color, list(stored.parents or [])) == ('c', 5, [])


def test_commit_delete_clears_cells_in_one_undo(app):
    text, image, gone = new_property(app), new_property(app, mode='sha1'), new_property(app, 'number')
    first, second = app.instances[:2]
    content, = app.project.content_ids([next(i.sha1 for i in app.project.get_instances() if i.id == first)]).values()
    assert app.post(f'{app.root}/commit/upsert', json={
        'instance_values': [{'property_id': text, 'instance_id': i, 'value': 'a'} for i in (first, second)],
        'image_values': [{'property_id': image, 'content_id': content, 'value': 'b'}]}).status_code == 200
    r = app.post(f'{app.root}/commit/delete', json={
        'empty_instance_values': [{'property_id': text, 'instance_id': first}],
        'empty_image_values': [{'property_id': image, 'content_id': content}], 'empty_properties': [gone]})
    assert r.json() == {'ok': True, 'reload': False}
    assert instance_values(app, text) == {second: 'a'} and app.project.get_sha1_values(property_id=image) == []
    assert gone not in {p.id for p in app.project.get_properties()}
    assert app.post(f'{app.root}/undo').status_code == 200
    assert instance_values(app, text) == {first: 'a', second: 'a'}
    assert len(app.project.get_sha1_values(property_id=image)) == 1
    assert gone in {p.id for p in app.project.get_properties()}


def test_merge_tags(app):
    pid = new_property(app, 'multi_tags')
    a, b, c = (t['id'] for t in app.post(f'{app.root}/commit/upsert', json={'tags': [
        {'id': -1, 'property_id': pid, 'value': 'a'}, {'id': -2, 'property_id': pid, 'value': 'b'},
        {'id': -3, 'property_id': pid, 'value': 'c', 'parents': [-2]}]}).json()['tags'])
    first, second = app.instances[:2]
    app.post(f'{app.root}/commit/upsert', json={'instance_values': [
        {'property_id': pid, 'instance_id': first, 'value': [a, b]},
        {'property_id': pid, 'instance_id': second, 'value': [b, c]}]})
    # the same tag twice is one tag
    assert app.post(f'{app.root}/tags/merge', json={'tag_ids': [a, a]}).status_code == 400
    r = app.post(f'{app.root}/tags/merge', json={'tag_ids': [a, b, b]})
    assert r.status_code == 200 and r.json()['empty_tags'] == [b]
    assert {i: sorted(v) for i, v in instance_values(app, pid).items()} == {first: [a], second: sorted([a, c])}
    tags = {t.id: list(t.parents or []) for t in app.project.get_tags()}
    assert tags == {a: [], c: [a]}
    app.post(f'{app.root}/undo')
    assert {i: sorted(v) for i, v in instance_values(app, pid).items()} == {first: sorted([a, b]), second: sorted([b, c])}


# --- random requests -----------------------------------------------------------------------------

#: routes that install programs, stop what the test uses or read the whole disk
SKIPPED = {'/plugins', '/plugin/update', '/delete_project', '/close', '/filesystem/count/{path}',
           '/filesystem/info', '/legacy/migrate', '/legacy/projects', '/legacy/dismiss',
           '/convert_project', '/import_project', '/create_project', '/load',
           '/projects/{project_id}/import/iiif', '/projects/{project_id}/iiif/test'}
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
