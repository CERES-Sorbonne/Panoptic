"""Ordered API contract scenario. Tests build on each other: run the whole file.

Each test drives the frontend-facing routes in the order the UI uses them and compares the
normalized responses (and socket events) with golden/*.json. See conftest.py for how to run.
"""
from __future__ import annotations

import csv
import io
import json
import os
from pathlib import Path
from urllib.parse import quote

import pytest

from contract_harness import SocketRecorder, sorted_list

pytestmark = pytest.mark.contract

JOB_FIELDS = {'id', 'action', 'key', 'name', 'owner', 'user_id', 'origin', 'status', 'stoppable', 'listed',
              'step', 'detail', 'done', 'failed', 'total', 'workers', 'vector_type_id', 'eta_seconds',
              'steps', 'created_at', 'started_at', 'ended_at', 'elapsed', 'error', 'notifs', 'result_kind'}
#: job fields compared with the golden (others depend on the machine / timing)
JOB_STABLE = ('id', 'action', 'key', 'name', 'owner', 'user_id', 'origin', 'status', 'stoppable', 'listed',
              'done', 'failed', 'total', 'vector_type_id', 'error', 'notifs', 'result_kind')
#: socket events whose count / payload depends on timing: checked by dedicated asserts only
NOISY_EVENTS = {'jobs', 'project_progress'}
#: and the `changed` events of these stores
NOISY_STORES = {'data', 'media'}
LEVELS = ('instance', 'file', 'subimage')

#: the steps of a project open and close, in order (project_progress)
OPEN_STEPS = ['check', 'project_db', 'migrate', 'upkeep', 'media', 'setup', 'watchers']
CLOSE_STEPS = ['watchers', 'tasks', 'plugins', 'files']


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

def ctype(r) -> str:
    return r.headers.get('content-type', '').split(';')[0].strip()


def body(r):
    if ctype(r) == 'application/json':
        return r.json()
    return r.text


def snap(c, r, transform=None) -> dict:
    """Normalized {status, content_type, body} of a response."""
    data = body(r)
    if transform is not None and r.status_code < 400:
        data = transform(data)
    return {'status': r.status_code, 'content_type': ctype(r), 'body': c.norm(data)}


def check(c, name: str, r, transform=None, *, status: int = 200) -> dict:
    s = snap(c, r, transform)
    assert r.status_code == status, f'{name}: HTTP {r.status_code} {r.text[:2000]}'
    c.golden.check(name, s)
    return s


def check_error(c, name: str, r, status: int, *, golden_message: bool = True):
    """Error responses: {name, message} (HTTPException) or {name, message, traceback} (500)."""
    assert r.status_code == status, f'{name}: expected {status}, got {r.status_code} {r.text[:500]}'
    data = r.json()
    if golden_message:
        c.golden.check(name, {'status': r.status_code, 'content_type': ctype(r), 'body': c.norm(data)})
    else:
        assert set(data) >= {'name', 'message'}, data


def shape(v):
    """Type skeleton of a value: for implementation-specific payloads (versions, disks)."""
    if isinstance(v, dict):
        return {k: shape(x) for k, x in v.items()}
    if isinstance(v, list):
        return [shape(v[0])] if v else []
    return type(v).__name__


def events(c, mark: int, include_noisy: bool = False) -> list:
    out = []
    for _, name, payload in c.sock.since(mark):
        noisy = name in NOISY_EVENTS or name == 'changed' and payload['store'] in NOISY_STORES
        if noisy and not include_noisy:
            continue
        out.append([name, c.norm(payload)])
    return out


def assert_progress(c, mark: int, kind: str, keys: list[str]) -> dict:
    """The project_progress snapshots of one open or close since `mark`: each lists the same
    steps; the last is done, every step done or skipped."""
    snaps = [e[2] for e in c.sock.since(mark, 'project_progress') if e[2]['kind'] == kind]
    assert snaps, f'no {kind} progress'
    assert all(s['project_id'] == c.api.project_id for s in snaps)
    assert all(s['status'] == 'running' for s in snaps[:-1])
    last = snaps[-1]
    assert last['status'] == 'done' and last['error'] is None
    assert [st['key'] for st in last['steps']] == keys
    assert all(st['status'] in ('done', 'skipped') for st in last['steps'])
    return last


def start_job(c, action: str, inputs: dict | None = None, **more):
    return c.api.ppost('/jobs', json={'action': action, 'context': {'ui_inputs': inputs or {}}, **more})


def stable_job(job: dict) -> dict:
    assert set(job) == JOB_FIELDS, sorted(set(job) ^ JOB_FIELDS)
    return {k: job[k] for k in JOB_STABLE}


def run_job(c, name: str, action: str, inputs: dict | None = None, transform=None) -> dict:
    """An action whose result comes in the answer, compared with the golden."""
    r = start_job(c, action, inputs, wait_ms=30_000)

    def tr(d):
        return {'job': stable_job(d['job']), 'result': transform(d['result']) if transform else d['result']}
    check(c, name, r, tr)
    assert r.json()['job']['status'] == 'done', r.json()['job']
    return r.json()['result']


def follow_job(c, name: str, action: str, inputs: dict | None = None, timeout: float = 180) -> dict:
    """A queued action, followed by the events until it is over, and the atlas after the import
    of a source; then their lines are taken off the list."""
    atlas = action in ('import.folder', 'import.resync')
    m = c.sock.mark()
    r = start_job(c, action, inputs)
    assert r.status_code == 200, r.text[:2000]
    job_id = r.json()['job']['id']

    def over(payload):
        jobs = {j['id']: j for j in payload['jobs']}
        return (job_id in jobs and all(j['status'] in ('done', 'failed', 'cancelled') for j in jobs.values())
                and (not atlas or 'GenerateAtlasTask' in {j['key'] for j in jobs.values()}))
    payload = c.sock.wait_for('jobs', over, since=m, timeout=timeout)
    assert payload['project_id'] == c.api.project_id
    job = next(j for j in payload['jobs'] if j['id'] == job_id)
    c.golden.check(name, c.norm(stable_job(job)))
    url = f"/jobs/{quote(job_id, safe='')}"
    assert c.api.pget(url).json()['status'] == job['status']
    assert c.api.pdelete('/jobs').status_code == 200
    assert c.api.pget('/jobs').json() == []
    return job


#: the columns of rows and cells holding an id that depends on the import, and its map
def id_maps(c, level: str) -> dict:
    row = c.norm.inst if level == 'instance' else c.norm.content
    return {'ids': row, 'deleted': row, 'parents': c.norm.content, 'path_ids': c.norm.file,
            'image_ids': c.norm.content, 'parent_ids': c.norm.content}


def norm_rows(c, level: str, line: dict) -> dict:
    """The rows of a line of a level: `{id: {column: value}}`, ids mapped."""
    maps = id_maps(c, level)

    def cell(key, value):
        if isinstance(value, list) and key in maps:
            return [maps[key](v) for v in value]
        return maps[key](value) if key in maps else value
    keys = [k for k, v in line.items() if isinstance(v, list) and k not in ('ids', 'deleted', 'values')]
    return {maps['ids'](i): {k: cell(k, line[k][n]) for k in keys} for n, i in enumerate(line['ids'])}


def norm_values(c, level: str, column: dict, value_mapper=None) -> dict:
    """A column of cells: `{property_id, cells: {id: value}}`, tag lists sorted."""
    def value(v):
        if value_mapper:
            return value_mapper(v)
        return sorted(v) if isinstance(v, list) else v
    ids = id_maps(c, level)['ids']
    return {'property_id': column['property_id'],
            'cells': {ids(i): value(v) for i, v in zip(column['ids'], column['values'])}}


def norm_structure(c, d: dict) -> dict:
    """`/state`, and the structure of `/delta`."""
    out = {**d, 'sequence': seq_rel(c, d['sequence'])}
    for part in ('file_sources', 'folders', 'property_groups', 'properties', 'tags'):
        out[part] = sorted_list(d[part], key=lambda x: x['id'])
    return out


def check_lines(c, name: str, path: str, transform) -> list:
    r, lines, raw = c.api.stream_ndjson(path)
    assert r.status_code == 200, raw[:500]
    assert ctype(r) == 'application/x-ndjson'
    assert raw.endswith(b'\n'), 'every NDJSON line is terminated by \\n'
    assert len(lines) == 1, 'a small project fits in one line'
    c.golden.check(name, {'status': r.status_code, 'content_type': ctype(r), 'line': c.norm(transform(lines[0]))})
    return lines


def check_column(c, name: str, level: str, pid: int, value_mapper=None):
    check_lines(c, name, f'/rows/{level}/column/{pid}',
                lambda line: {'total': line['total'], **norm_values(c, level, line, value_mapper)})


def check_state(c, name: str) -> dict:
    r = c.api.pget('/state')
    check(c, name, r, lambda d: norm_structure(c, d))
    return r.json()


def sequence(c) -> int:
    return c.api.pget('/state').json()['sequence']


def commit(c, name: str, **payload) -> dict:
    """`POST /commit`, compared with the golden. Returns the ids of the new rows by part."""
    r = c.api.ppost('/commit', json=payload)
    check(c, name, r, lambda d: {**d, 'sequence': seq_rel(c, d['sequence'])})
    return r.json()['ids']


def column(pid: int, level: str, cells: dict) -> dict:
    return {'property_id': pid, 'level': level, 'ids': list(cells), 'values': list(cells.values())}


def by_tag(d: dict) -> dict:
    return {**d, 'values': sorted_list(d['values'], key=lambda x: x['tag_id'])}


def upload(c, name: str, content: str):
    return c.api.ppost('/uploads', files={'file': (name, content.encode(), 'text/csv')})


def seq_rel(c, seq: int) -> str:
    """Sequences are compared relative to the sequence right after the import."""
    base = c.data.get('seq_base')
    if base is None or not isinstance(seq, int):
        return seq
    return f'<seq:+{seq - base}>'


def path_of(c, rel: str) -> str:
    return str(c.images / rel)


def inst_of(c, rel: str) -> int:
    return c.data['inst_by_path'][rel]


def file_of(c, rel: str) -> int:
    return c.data['file_by_path'][rel]


def sha1_of(c, rel: str) -> str:
    return c.fixture['files'][rel]


def content_of(c, rel: str) -> int:
    """The content id (`contents.id`) of an image of the fixture."""
    return c.data['content_by_sha1'][sha1_of(c, rel)]


def prop_by_key(c, key: str) -> int:
    return c.data['system_props'][key]


def wait_data(c, mark: int, timeout: float = 15) -> dict:
    payload = c.sock.wait_for('changed', lambda e: e['store'] == 'data', since=mark, timeout=timeout)
    assert payload['project_id'] == c.api.project_id
    assert isinstance(payload['sequence'], int)
    return payload


def wait_changed(c, store: str, mark: int) -> dict:
    return c.sock.wait_for('changed', lambda e: e['store'] == store, since=mark)


def delta(c, name: str, since: int, **params):
    def tr(d):
        out = norm_structure(c, d)
        out['levels'] = {level: {'rows': norm_rows(c, level, x),
                                 'deleted': sorted(id_maps(c, level)['ids'](i) for i in x['deleted']),
                                 'values': [norm_values(c, level, v) for v in x['values']]}
                         for level, x in d['levels'].items()}
        return out
    return check(c, name, c.api.pget('/delta', params={'since': since, 'level': LEVELS, **params}), tr)


# ---------------------------------------------------------------------------
# 00 — server-level routes, before any project
# ---------------------------------------------------------------------------

def test_00_server_routes(ctx):
    c = ctx
    r = c.api.get('/version')
    assert r.status_code == 200
    c.golden.check('00_version_shape', shape(r.json()))
    r = c.api.get('/packages')
    assert r.status_code == 200
    c.golden.check('00_packages_shape', sorted(r.json()))
    check(c, '00_users', c.api.get('/users'))
    check(c, '00_projects_empty', c.api.get('/projects'))
    check(c, '00_plugins_empty', c.api.get('/plugins'))
    check(c, '00_legacy_projects', c.api.get('/legacy/projects'))
    r = c.api.get('/filesystem/info')
    assert r.status_code == 200
    c.golden.check('00_filesystem_info_shape', sorted(r.json()))

    def ls(d):
        d['images'] = sorted(d['images'])
        d['directories'] = sorted_list(d['directories'], key=lambda x: x['path'])
        d['files'] = sorted_list(d['files'], key=lambda x: x['path'])
        return d
    check(c, '00_filesystem_ls_images', c.api.get('/filesystem/ls' + str(c.images)), ls)
    check(c, '00_filesystem_ls_a', c.api.get('/filesystem/ls' + str(c.images / 'a')), ls)
    check(c, '00_filesystem_count', c.api.get('/filesystem/count' + str(c.images)))

    # raw file serving outside any project
    rel = 'a/img_a00.png'
    r = c.api.get('/images' + path_of(c, rel))
    assert r.status_code == 200 and ctype(r) == 'image/png'
    assert r.content == (c.images / rel).read_bytes()
    r = c.api.get('/images' + path_of(c, 'a/img_a01.jpg'))
    assert r.status_code == 200 and ctype(r) == 'image/jpeg'

    # error shapes
    check_error(c, '00_err_project_not_loaded', c.api.get('/projects/nope/state'), 404)
    # a client opens its socket first; a script has no connection id
    check_error(c, '00_err_unknown_connection', c.api.post('/load', json={'id': 'nope'}), 401)
    load = c.url + '/load'
    check_error(c, '00_err_load_unknown', c.api.http.post(load, json={'id': 'nope'}), 404)
    check_error(c, '00_err_validation', c.api.http.post(load, json={}), 422, golden_message=False)
    assert c.api.http.post(load, json={}).json()['name'] == 'ValidationError'
    r = c.api.get('/this/route/does/not/exist')
    assert r.status_code == 404
    c.golden.check('00_err_unknown_route', {'status': r.status_code, 'content_type': ctype(r),
                                            'body': body(r)})

    # CORS: the origins of the app only, no credentials
    r = c.api.http.options('/projects', headers={'Origin': 'http://localhost:5173',
                                                 'Access-Control-Request-Method': 'POST'})
    assert r.status_code == 200
    assert r.headers.get('access-control-allow-origin') == 'http://localhost:5173'
    r = c.api.get('/projects', headers={'Origin': 'http://example.org'})
    assert r.status_code == 403
    assert 'access-control-allow-origin' not in r.headers


# ---------------------------------------------------------------------------
# 01 — socket connection handshake
# ---------------------------------------------------------------------------

def test_01_socket_connect(ctx):
    c = ctx
    c.sock.connect()
    c.sock.wait_for('connection_state')
    c.sock.quiet()
    c.golden.check('01_socket_connect_events', events(c, 0))

    # without auth.connection_id the server assigns one (40 hex chars) and sends it back
    other = SocketRecorder(c.url, None)
    other.connect()
    try:
        state = other.wait_for('connection_state')
        assert isinstance(state['connection_id'], str) and len(state['connection_id']) >= 8
        assert state['connection_id'] != 'contract-connection-1'
        assert state['user'] == {'id': 'default', 'name': 'default'}
        assert state['connected_project'] is None
    finally:
        other.disconnect()


# ---------------------------------------------------------------------------
# 02 — users and per-user data
# ---------------------------------------------------------------------------

def test_02_users(ctx):
    c = ctx
    m = c.sock.mark()
    r = c.api.post('/users', json={'name': 'alice'})
    assert r.status_code == 200
    alice = r.json()
    c.norm.register(alice['id'], '<USER:alice>')
    c.data['alice'] = alice['id']
    check(c, '02_create_user', r)
    check_error(c, '02_err_user_exists', c.api.post('/users', json={'name': 'alice'}), 400)
    check(c, '02_users', c.api.get('/users'), lambda d: sorted_list(d, key=lambda u: u['name']))

    r = c.api.post('/connect_user', json={'user_id': alice['id']})
    check(c, '02_connect_user', r)
    c.sock.wait_for('connection_state', lambda s: s['user']['id'] == alice['id'], since=m)
    check_error(c, '02_err_connect_unknown', c.api.post('/connect_user', json={'user_id': 'ghost'}), 404)

    # per-user key/value store follows the connection's user
    check(c, '02_set_user_data', c.api.post('/user_data', json={'key': 'explorer/history', 'data': ['/a', {'x': 1}]}))
    check(c, '02_get_user_data', c.api.get('/user_data/explorer/history'))
    r = c.api.post('/disconnect_user')
    check(c, '02_disconnect_user', r)
    c.sock.wait_for('connection_state', lambda s: s['user']['id'] == 'default', since=m)
    check(c, '02_get_user_data_default_user', c.api.get('/user_data/explorer/history'))
    check(c, '02_get_user_data_missing', c.api.get('/user_data/nothing_here'))

    r = c.api.post('/users', json={'name': 'bob'})
    bob = r.json()['id']
    c.norm.register(bob, '<USER:bob>')
    check(c, '02_delete_user', c.api.delete(f'/users/{bob}'))
    check_error(c, '02_err_delete_default_user', c.api.delete('/users/default'), 400)
    c.sock.quiet()
    c.golden.check('02_events', events(c, m))


# ---------------------------------------------------------------------------
# 03 — project creation
# ---------------------------------------------------------------------------

def test_03_create_project(ctx):
    c = ctx
    m = c.sock.mark()
    c.project_path = c.tmp / 'projects' / 'contract'
    c.project_path.parent.mkdir(parents=True, exist_ok=True)
    r = c.api.post('/create_project', json={'name': 'contract', 'path': str(c.project_path)})
    assert r.status_code == 200, r.text
    c.api.project_id = r.json()['id']
    c.norm.register(c.api.project_id, '<PROJECT_ID>')
    check(c, '03_create_project', r)
    state = c.sock.wait_for('connection_state', lambda s: s['connected_project'] is not None, since=m)
    assert state['connected_project'] == c.api.project_id
    c.sock.quiet()
    c.golden.check('03_events', events(c, m))
    check_error(c, '03_err_create_twice', c.api.post('/create_project', json={'name': 'x', 'path': str(c.project_path)}), 400)
    check(c, '03_projects', c.api.get('/projects'))
    for name in ('project.db', 'data.db', 'media.db'):
        assert (c.project_path / name).exists(), name


def test_04_empty_project_reads(ctx):
    c = ctx
    state = check_state(c, '04_state_empty')
    c.data['system_props'] = {p['system_key']: p['id'] for p in state['properties'] if p['system_key']}
    for level in LEVELS:
        check_lines(c, f'04_rows_{level}_empty', f'/rows/{level}', lambda line: line)
    check(c, '04_image_types', c.api.pget('/image_types'))
    check(c, '04_vector_types', c.api.pget('/vector_types'))
    check(c, '04_maps', c.api.pget('/maps'))
    check(c, '04_panel', c.api.pget('/panel'), lambda d: sorted_list(d, key=lambda a: a['id']))
    check(c, '04_jobs_empty', c.api.pget('/jobs'))
    check(c, '04_plugins_info', c.api.pget('/plugins_info'))
    check(c, '04_tabs_empty', c.api.pget('/tabs'))
    check(c, '04_ui_data_empty', c.api.pget('/ui_data'))
    check(c, '04_history_empty', c.api.pget('/history'))
    check(c, '04_commits_empty', c.api.pget('/commits'))
    check(c, '04_atlas_missing', c.api.pget('/atlas/1'))
    for what in ('levels', 'tags', 'folders', 'images', 'vectors'):
        run_job(c, f'04_count_{what}_empty', f'count.{what}')


# ---------------------------------------------------------------------------
# 05 — folder import (job + socket events)
# ---------------------------------------------------------------------------

def test_05_import_folder(ctx):
    c = ctx
    m = c.sock.mark()
    follow_job(c, '05_import_folder', 'import.folder', {'path': str(c.images)})
    upd = wait_data(c, m)
    wait_changed(c, 'media', m)   # the atlas
    c.sock.quiet()
    c.golden.check('05_import_events', sorted({e[0] for e in events(c, m, include_noisy=True)}))
    assert all(e[2]['project_id'] == c.api.project_id for e in c.sock.since(m, 'jobs'))

    # a scan creates files and paths, no instance
    run_job(c, '05_counts_after_scan', 'count.levels')

    # ids depend on worker completion order: build their maps from the files
    _, lines, _ = c.api.stream_ndjson('/rows/file')
    files = c.api.ppost('/rows/file', json={'ids': lines[0]['ids']}).json()
    file_by_path, content_by_sha1 = {}, dict(zip(files['hashes'], files['ids']))
    for path_ids, paths in zip(files['path_ids'], files['paths']):
        for pid, p in zip(path_ids, paths):
            rel = Path(os.path.relpath(p, c.images)).as_posix()
            file_by_path[rel] = pid
            c.norm.file_map[pid] = f'<file:{rel}>'
    for h, cid in content_by_sha1.items():
        c.norm.content_map[cid] = f'<content:{c.fixture["sha1_to_paths"][h][0]}>'
    assert sorted(file_by_path) == sorted(c.fixture['files'])

    # instances are created explicitly: one per path, through a CSV import with key `id`
    rels = sorted(file_by_path)
    inst_by_path = {rel: i + 1 for i, rel in enumerate(rels)}
    content = 'id;path\n' + ''.join(f'{inst_by_path[rel]};{path_of(c, rel)}\n' for rel in rels)
    upload_id = upload(c, 'instances.csv', content).json()['upload_id']
    r = start_job(c, 'import.check', {'upload_id': upload_id}, wait_ms=30_000)
    assert r.status_code == 200 and r.json()['job']['status'] == 'done', r.text[-1500:]
    follow_job(c, '05_import_csv', 'import.csv', {'upload_id': upload_id})
    for rel, iid in inst_by_path.items():
        c.norm.inst_map[iid] = f'<inst:{rel}>'
    c.data['inst_by_path'] = inst_by_path
    c.data['file_by_path'] = file_by_path
    c.data['content_by_sha1'] = content_by_sha1
    state = c.api.pget('/state').json()
    c.data['folder_by_path'] = {Path(os.path.relpath(f['path'], c.images)).as_posix(): f['id']
                                for f in state['folders']}
    assert upd['sequence'] <= state['sequence']
    c.data['seq_base'] = state['sequence']


def test_06_reads_after_import(ctx):
    c = ctx
    check_state(c, '06_state')
    run_job(c, '06_count_folders', 'count.folders')

    line, = check_lines(c, '06_rows_instance', '/rows/instance', lambda line: {
        'total': line['total'], 'level': line['level'], 'rows': norm_rows(c, 'instance', line)})
    assert line['total'] == 30 and sorted(line['ids']) == line['ids'], 'rows are ordered by id'
    line, = check_lines(c, '06_rows_file', '/rows/file', lambda line: {
        'total': line['total'], 'level': line['level'], 'rows': norm_rows(c, 'file', line)})
    for level in LEVELS:
        check(c, f'06_some_rows_{level}', c.api.ppost(f'/rows/{level}', json={'ids': [*line['ids'][:3], 99999]}),
              lambda d, level=level: sorted(len(v) for v in d.values()))
    ids = [content_of(c, 'a/img_a00.png'), content_of(c, 'b/deep/img_d01.png')]
    check(c, '06_some_files', c.api.ppost('/rows/file', json={'ids': ids}), lambda d: norm_rows(c, 'file', d))

    mappers = {'id': c.norm.inst, 'file_id': c.norm.file}
    for key, pid in sorted(c.data['system_props'].items()):
        level = 'instance' if key in mappers else 'file'
        check_column(c, f'06_column_{key}', level, pid, mappers.get(key))
    check_error(c, '06_err_column_unknown', c.api.pget('/rows/instance/column/99999'), 404)
    check_error(c, '06_err_column_level', c.api.pget(f"/rows/subimage/column/{prop_by_key(c, 'width')}"), 400)

    props = [prop_by_key(c, k) for k in ('name', 'width', 'sha1', 'folder', 'path')]
    check(c, '06_values', c.api.ppost('/rows/file/values', json={'ids': ids, 'property_ids': props}),
          lambda d: {c.norm.content(int(k)): v for k, v in d.items()})
    check(c, '06_values_empty', c.api.ppost('/rows/file/values', json={'ids': [], 'property_ids': props}))


# ---------------------------------------------------------------------------
# 07 — images
# ---------------------------------------------------------------------------

def test_07_images(ctx):
    c = ctx
    png, jpg = 'a/img_a02.png', 'a/img_a03.jpg'
    for rel in (png, jpg):
        cid = content_of(c, rel)
        for params in ({'size': 128}, {}):
            r = c.api.pget(f'/image/by_size/{cid}', params=params)
            assert r.status_code == 200, (params, r.text[:300])
            assert ctype(r).startswith('image/'), (params, ctype(r))
            assert len(r.content) > 100
        r = c.api.pget(f'/image/raw/{cid}')
        assert r.status_code == 200
        assert ctype(r) == ('image/png' if rel.endswith('.png') else 'image/jpeg')
        assert r.content == (c.images / rel).read_bytes()
    # a thumbnail that covers the requested size is served as a jpeg thumbnail
    r = c.api.pget(f'/image/by_size/{content_of(c, png)}', params={'size': 32})
    assert ctype(r) == 'image/jpeg'
    # bigger than every stored thumbnail: the local original is served
    r = c.api.pget(f'/image/by_size/{content_of(c, png)}', params={'size': 4096})
    assert ctype(r) == 'image/png' and r.content == (c.images / png).read_bytes()
    missing = 999999
    check_error(c, '07_err_image_raw_missing', c.api.pget(f'/image/raw/{missing}'), 404)
    check_error(c, '07_err_image_by_size_missing', c.api.pget(f'/image/by_size/{missing}'), 404)

    r = c.api.pget('/atlas/0')

    def atlas_tr(d):
        mapping = d.pop('mapping')
        assert sorted(int(k) for k in mapping) == sorted(content_of(c, paths[0])
                                                         for paths in c.fixture['sha1_to_paths'].values())
        cells = sorted(tuple(v) for v in mapping.values())
        assert len(set(cells)) == len(cells), 'one atlas cell per content'
        d['mapping_cells'] = sorted([list(v) for v in mapping.values()])
        # newest sheet mtime in ms: changes every build, so only its type is compared
        assert isinstance(d['version'], int) and d['version'] > 0
        d['version'] = '<mtime_ms>'
        return d
    check(c, '07_atlas', r, atlas_tr)
    r = c.api.pget('/atlas_sheet/0/0')
    assert r.status_code == 200 and ctype(r) == 'image/png' and r.content[:8] == b'\x89PNG\r\n\x1a\n'
    check_error(c, '07_err_atlas_sheet_missing', c.api.pget('/atlas_sheet/0/99'), 404)
    run_job(c, '07_count_images', 'count.images')


# ---------------------------------------------------------------------------
# 08 — commits: properties, tags, values, delta, undo / redo / history
# ---------------------------------------------------------------------------

def test_08_commits(ctx):
    c = ctx
    seq0 = sequence(c)
    m = c.sock.mark()
    ids = commit(c, '08_new_properties_tags', properties=[
        {'id': -1, 'name': 'Note', 'dtype': 'text', 'mode': 'id'},
        {'id': -2, 'name': 'Score', 'dtype': 'number', 'mode': 'sha1'},
        {'id': -3, 'name': 'Keywords', 'dtype': 'multi_tags', 'mode': 'sha1'},
        {'id': -4, 'name': 'Status', 'dtype': 'tag', 'mode': 'id'},
    ], tags=[
        {'id': -1, 'property_id': -3, 'value': 'animal', 'color': 1, 'parents': []},
        {'id': -2, 'property_id': -3, 'value': 'cat', 'color': 2, 'parents': [-1]},
        {'id': -3, 'property_id': -3, 'value': 'dog', 'color': 3, 'parents': [-1]},
        {'id': -4, 'property_id': -4, 'value': 'todo', 'color': 4},
        {'id': -5, 'property_id': -4, 'value': 'done', 'color': 5},
    ])
    note, score, keywords, status = (ids['properties'][str(-n)] for n in range(1, 5))
    animal, cat, dog, todo, done = (ids['tags'][str(-n)] for n in range(1, 6))
    c.data['props'] = {'Note': note, 'Score': score, 'Keywords': keywords}
    assert wait_data(c, m)['sequence'] > seq0

    m = c.sock.mark()
    a00, a01, d00 = 'a/img_a00.png', 'a/img_a01.jpg', 'b/deep/img_d00.png'
    commit(c, '08_values', values=[
        column(note, 'instance', {inst_of(c, a00): 'first note', inst_of(c, a01): 'second "quoted" note'}),
        column(status, 'instance', {inst_of(c, a00): [todo], inst_of(c, d00): [done]}),
        column(score, 'file', {content_of(c, a00): 4.5, content_of(c, a01): 2}),
        column(keywords, 'file', {content_of(c, a00): [cat, animal], content_of(c, d00): [dog]}),
    ])
    wait_data(c, m)

    delta(c, '08_delta_since_before_commits', seq0)
    delta(c, '08_delta_some_properties', seq0, property_id=[note, score])
    delta(c, '08_delta_structure_only', seq0, level=[])
    seq1 = sequence(c)
    delta(c, '08_delta_nothing_new', seq1)
    check(c, '08_delta_ahead', c.api.pget('/delta', params={'since': seq1 + 1000}))

    run_job(c, '08_count_tags', 'count.tags', transform=by_tag)
    run_job(c, '08_count_tags_of_files', 'count.tags', {'property_id': keywords, 'level': 'file'}, by_tag)
    for name, level, pid in (('note', 'instance', note), ('score', 'file', score),
                             ('keywords', 'file', keywords), ('status', 'instance', status)):
        check_column(c, f'08_column_{name}', level, pid)

    # history / undo / redo, per author: the user of the session
    check(c, '08_history', c.api.pget('/history'))
    check(c, '08_history_all', c.api.pget('/history', params={'scope': 'all'}))
    check(c, '08_commits', c.api.pget('/commits', params={'limit': 5}))
    m = c.sock.mark()
    check(c, '08_undo', c.api.ppost('/undo'))
    wait_data(c, m)
    delta(c, '08_delta_after_undo', seq1)
    check(c, '08_history_after_undo', c.api.pget('/history'))
    seq2 = sequence(c)
    m = c.sock.mark()
    check(c, '08_redo', c.api.ppost('/redo'))
    wait_data(c, m)
    delta(c, '08_delta_after_redo', seq2)
    check(c, '08_history_after_redo', c.api.pget('/history'))
    check_error(c, '08_err_redo_empty', c.api.ppost('/redo'), 400)
    # another author has nothing to undo
    c.api.post('/connect_user', json={'user_id': c.data['alice']})
    check_error(c, '08_err_undo_other_user', c.api.ppost('/undo'), 400)
    c.api.post('/disconnect_user')

    # per-commit toggle (Data settings)
    last = c.api.pget('/commits', params={'limit': 1}).json()[0]['id']
    check(c, '08_set_commit_inactive', c.api.ppost('/set_commit_active', json={'id': last, 'active': False}))
    check(c, '08_commits_after_toggle', c.api.pget('/commits', params={'limit': 2}))
    check(c, '08_set_commit_active', c.api.ppost('/set_commit_active', json={'id': last, 'active': True}))

    # refusals: nothing is written
    seq3 = sequence(c)
    name_pid, width = prop_by_key(c, 'name'), prop_by_key(c, 'width')
    for name, code, payload in (
            ('readonly_value', 403, {'values': [column(name_pid, 'file', {content_of(c, a00): 'x'})]}),
            ('delete_system_property', 403, {'delete': {'properties': [width]}}),
            ('unknown_property', 404, {'properties': [{'id': 99999, 'name': 'x'}]}),
            ('unknown_row', 404, {'values': [column(note, 'instance', {99999: 'x'})]}),
            ('wrong_level', 400, {'values': [column(note, 'file', {content_of(c, a00): 'x'})]}),
            ('wrong_type', 400, {'values': [column(score, 'file', {content_of(c, a00): 'x'})]}),
            ('merge_one_tag', 400, {'merge_tags': [todo]})):
        check_error(c, f'08_err_{name}', c.api.ppost('/commit', json=payload), code)
    check_error(c, '08_err_unknown_part', c.api.ppost('/commit', json={'nope': []}), 422, golden_message=False)
    assert sequence(c) == seq3
    commit(c, '08_empty_commit')

    commit(c, '08_property_group', property_groups=[{'id': -1, 'name': 'My group'}],
           properties=[{'id': note, 'property_group_id': -1}])
    commit(c, '08_rename_property', properties=[{'id': score, 'name': 'Rating'}])
    commit(c, '08_new_instance', instances=[{'id': -1, 'file_ids': [content_of(c, a00), content_of(c, a01)]}])
    check(c, '08_undo_new_instance', c.api.ppost('/undo'))
    check_state(c, '08_state_after_commits')

    m = c.sock.mark()
    commit(c, '08_clear_value', values=[column(note, 'instance', {inst_of(c, a01): None})])
    commit(c, '08_delete_tag', delete={'tags': [dog]})
    wait_data(c, m)
    delta(c, '08_delta_after_deletes', seq1)

    commit(c, '08_merge_tags', merge_tags=[todo, done])
    run_job(c, '08_count_tags_after_merge', 'count.tags', transform=by_tag)
    check_column(c, '08_column_status_after_merge', 'instance', status)
    check(c, '08_history_final', c.api.pget('/history'))


# ---------------------------------------------------------------------------
# 09 — tabs and ui_data
# ---------------------------------------------------------------------------

def test_09_tabs_ui_data(ctx):
    c = ctx
    state = {'name': 'Tab 1', 'display': 'grid', 'filter': {'groupId': 0, 'filters': []}, 'nested': [1, 2.5, None]}
    check(c, '09_create_tab', c.api.pput('/tabs/tab-1', json={'state': state, 'selection': [3, 1]}))
    check(c, '09_create_tab_2', c.api.pput('/tabs/tab-2', json={'state': {'name': 'Tab 2'}}))
    check(c, '09_tabs', c.api.pget('/tabs'), lambda d: sorted_list(d, key=lambda t: t['id']))
    check(c, '09_update_tab', c.api.pput('/tabs/tab-1', json={'state': {**state, 'name': 'Renamed'}}))
    check(c, '09_tabs_after_update', c.api.pget('/tabs'), lambda d: sorted_list(d, key=lambda t: t['id']))
    check(c, '09_delete_tab', c.api.pdelete('/tabs/tab-2'))
    check_error(c, '09_err_delete_tab_unknown', c.api.pdelete('/tabs/tab-2'), 404)
    check(c, '09_tabs_after_delete', c.api.pget('/tabs'))
    # tabs are per user
    c.api.post('/connect_user', json={'user_id': c.data['alice']})
    check(c, '09_tabs_other_user', c.api.pget('/tabs'))
    c.api.post('/disconnect_user')

    check(c, '09_set_ui_data', c.api.ppost('/ui_data', json={
        'state': {'sidebar': True, 'w': 320}, 'zoom': 3, 'a/b': [1, 2], 'gone': 1}))
    check(c, '09_set_ui_data_again', c.api.ppost('/ui_data', json={'zoom': 4, 'gone': None}))
    check(c, '09_ui_data', c.api.pget('/ui_data'))


# ---------------------------------------------------------------------------
# 10 — atlas regeneration, image types
# ---------------------------------------------------------------------------

def test_10_atlas_image_types(ctx):
    c = ctx
    m = c.sock.mark()
    follow_job(c, '10_atlas_generate', 'atlas.generate')
    wait_changed(c, 'media', m)

    preview = {'name': 'preview', 'format': 'webp', 'width': 64, 'height': 64, 'auto_gen': False}
    r = c.api.ppost('/image_types', json=preview)
    check(c, '10_new_image_type', r)
    tid = r.json()['id']
    check(c, '10_image_types', c.api.pget('/image_types'))
    check_error(c, '10_err_resize_image_type', c.api.ppost('/image_types', json={**preview, 'id': tid, 'width': 32}), 400)
    follow_job(c, '10_generate_thumbnails', 'thumbnails.generate', {'type_ids': [tid]})
    run_job(c, '10_count_images', 'count.images')
    check(c, '10_delete_image_type', c.api.pdelete(f'/image_types/{tid}'))
    check_error(c, '10_err_delete_image_type_unknown', c.api.pdelete(f'/image_types/{tid}'), 404)
    check(c, '10_image_types_after_delete', c.api.pget('/image_types'))


# ---------------------------------------------------------------------------
# 11 — CSV export / import
# ---------------------------------------------------------------------------

def exported(done: dict) -> list[list[str]]:
    text = (Path(done['path']) / 'data.csv').read_text(encoding='utf-8')
    return list(csv.reader(io.StringIO(text), delimiter=';'))


def test_11_csv_export_import(ctx):
    c = ctx
    props = c.data['props']
    header, *rows = exported(run_job(c, '11_export', 'export.data', {
        'name': 'contract_export', 'key': 'path',
        'properties': [props['Note'], props['Score'], props['Keywords']]}))
    tag_col = header.index('Keywords[multi_tags]')
    for row in rows:
        row[tag_col] = ','.join(sorted(row[tag_col].split(','))) if row[tag_col] else ''
    c.golden.check('11_export_csv', c.norm({'header': header, 'rows': sorted(rows)}))
    header, *rows = exported(run_job(c, '11_export_ids', 'export.data', {
        'name': 'contract_export_ids', 'instance_ids': [inst_of(c, 'a/img_a00.png')], 'properties': [props['Note']]}))
    c.golden.check('11_export_csv_ids', {'header': header, 'rows': [[c.norm.inst(int(x[0]))] + x[1:] for x in rows]})

    content = 'path;Imported[text];Points[number];Notes again[text]\n'
    content += f'{path_of(c, "a/img_a04.png")};hello;12;n1\n'
    content += f'{path_of(c, "b/img_b01.png")};world;3.5;\n'
    content += '/does/not/exist.png;lost;1;\n'
    r = upload(c, 'contract.csv', content)
    c.norm.register(r.json()['upload_id'], '<UPLOAD>')
    check(c, '11_upload', r)
    options = {'upload_id': r.json()['upload_id'], 'exclude': [3]}
    run_job(c, '11_import_check', 'import.check', {**options, 'relative': True})
    follow_job(c, '11_import_csv', 'import.csv', options)
    imported = next(p for p in c.api.pget('/state').json()['properties'] if p['name'] == 'Imported')
    check_column(c, '11_column_imported', 'instance' if imported['mode'] == 'id' else 'file', imported['id'])
    check_error(c, '11_err_import_unknown_upload', start_job(c, 'import.csv', {'upload_id': 'nope'}), 404)

    # no header row: name;color;parents
    r = upload(c, 'tags.csv', 'bird;6;animal\nsparrow;7;bird\nfish;3;\n')
    run_job(c, '11_import_tags', 'import.tags', {'upload_id': r.json()['upload_id'], 'property_id': props['Keywords']},
            lambda d: {**d, 'value': {**d['value'], 'sequence': seq_rel(c, d['value']['sequence'])}})


# ---------------------------------------------------------------------------
# 12 — jobs, folders, file sources, maps, plugins
# ---------------------------------------------------------------------------

def test_12_jobs_folders(ctx):
    c = ctx
    for name, call in (('read', c.api.pget('/jobs/Nope%231')), ('result', c.api.pget('/jobs/Nope%231/result')),
                       ('stop', c.api.ppost('/jobs/Nope%231/stop')), ('delete', c.api.pdelete('/jobs/Nope%231'))):
        check_error(c, f'12_err_{name}_unknown_job', call, 404)
    check_error(c, '12_err_action_unknown', start_job(c, 'nope.fn'), 404)
    check_error(c, '12_err_action_input', start_job(c, 'count.levels', {'x': 1}), 400)

    # what is known already is scanned again, and written again only where it changed
    state = c.api.pget('/state').json()
    source = next(f['source_id'] for f in state['folders'] if f['parent'] is None)
    follow_job(c, '12_import_again', 'import.folder', {'path': str(c.images)})
    follow_job(c, '12_resync', 'import.resync', {'source_id': source})
    check_error(c, '12_err_resync_unknown', start_job(c, 'import.resync', {'source_id': 9999}), 404)
    assert c.api.pget('/state').json()['folders'] == state['folders']

    check_error(c, '12_err_map_missing', c.api.pget('/maps/999'), 404)
    check_error(c, '12_err_delete_map_missing', c.api.pdelete('/maps/999'), 404)
    check_error(c, '12_err_plugin_stop_unknown', c.api.ppost('/plugin/stop', json={'name': 'nope'}), 404)

    # deleting a folder takes the contents left with no file, and the instances that showed only them
    commit(c, '12_delete_folder', delete={'folders': [c.data['folder_by_path']['b/deep']]})
    check_state(c, '12_state_after_delete')
    run_job(c, '12_count_folders_after_delete', 'count.folders')
    _, lines, _ = c.api.stream_ndjson('/rows/instance')
    assert lines[0]['total'] == 26


# ---------------------------------------------------------------------------
# 13 — project lifecycle: rename, close, unregister, import, load, delete
# ---------------------------------------------------------------------------

def test_13_project_lifecycle(ctx):
    c = ctx
    pid = c.api.project_id
    m = c.sock.mark()
    check(c, '13_update_project', c.api.post('/update_project', json={'id': pid, 'name': 'renamed'}))
    wait_changed(c, 'projects', m)
    check_error(c, '13_err_update_unknown', c.api.post('/update_project', json={'id': 'nope', 'name': 'x'}), 404)

    m = c.sock.mark()
    check(c, '13_close', c.api.post('/close', json={'id': pid}))
    c.sock.wait_for('connection_state', lambda s: s['connected_project'] is None, since=m)
    c.sock.quiet()
    c.golden.check('13_close_events', events(c, m))
    assert_progress(c, m, 'close', CLOSE_STEPS)
    check_error(c, '13_err_closed_project', c.api.pget('/state'), 404)

    m = c.sock.mark()
    check(c, '13_load', c.api.post('/load', json={'id': pid}))
    c.sock.wait_for('connection_state', lambda s: s['connected_project'] == pid, since=m)
    c.sock.quiet()
    c.golden.check('13_load_events', events(c, m))
    opened = assert_progress(c, m, 'open', OPEN_STEPS)
    assert {st['key']: st['status'] for st in opened['steps']}['migrate'] == 'skipped'
    check_state(c, '13_state_reloaded')

    # reconnecting with the same connection_id keeps the session: same user, same project
    m = c.sock.mark()
    c.sock.disconnect()
    c.sock = SocketRecorder(c.url, 'contract-connection-1')
    c.sock.connect()
    c.sock.wait_for('connection_state')
    c.sock.quiet()
    c.golden.check('13_reconnect_events', events(c, 0))

    m = c.sock.mark()
    check(c, '13_close_again', c.api.post('/close', json={'id': pid}))
    check(c, '13_unregister', c.api.post('/delete_project', json={'id': pid, 'delete_files': False}))
    wait_changed(c, 'projects', m)
    assert (c.project_path / 'project.db').exists()

    m = c.sock.mark()
    r = c.api.post('/import_project', json={'path': str(c.project_path)})
    check(c, '13_import_project', r)
    c.sock.wait_for('connection_state', lambda s: s['connected_project'] == pid, since=m)
    check_error(c, '13_err_import_twice', c.api.post('/import_project', json={'path': str(c.project_path)}), 400)
    check_error(c, '13_err_import_not_project', c.api.post('/import_project', json={'path': str(c.images)}), 400)
    check(c, '13_tabs_survive', c.api.pget('/tabs'))

    m = c.sock.mark()
    check(c, '13_delete_project', c.api.post('/delete_project', json={'id': pid, 'delete_files': True}))
    wait_changed(c, 'projects', m)
    assert not c.project_path.exists()
    check(c, '13_projects_final', c.api.get('/projects'))
