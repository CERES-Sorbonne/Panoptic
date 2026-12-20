"""File-level API: routes by storage file id, the file-level
export and the `file_id` import key, on a real project (the 10 images of test/data/images).

A file without an instance is made by deleting an instance: the file stays.
"""
import json
from pathlib import Path

import pytest

from instance_helpers import add_instance_per_path
from fastapi import FastAPI
from fastapi.testclient import TestClient

from panoptic.core.project.project import Project
from panoptic.routes import project_routes

DATA = Path(__file__).parent / 'data'
IMAGES = DATA / 'images'


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / 'proj')
    p.start()
    p.import_folder(str(IMAGES)).wait()
    add_instance_per_path(p)   # a scan creates no instance
    yield p
    p.close()


@pytest.fixture
def client(project):
    app = FastAPI()
    app.include_router(project_routes.project_router)
    app.dependency_overrides[project_routes._dep] = lambda: project
    return TestClient(app)


def _lines(resp) -> list[dict]:
    assert resp.status_code == 200, resp.text
    return [json.loads(x) for x in resp.text.splitlines() if x.strip()]


def _base(client) -> dict:
    out = {}
    for line in _lines(client.get('/projects/p/files/base')):
        for k, v in line.items():
            if k == 'total':
                out['total'] = v
            else:
                out.setdefault(k, []).extend(v)
    return out


def _file_prop(project, client, name='note', dtype='text') -> int:
    r = client.post('/projects/p/commit/upsert', json={'properties': [
        {'id': -1, 'name': name, 'type': dtype, 'mode': 'sha1'}]})
    assert r.status_code == 200, r.text
    return r.json()['properties'][0]['id']


def _instance_prop(client, name='inst') -> int:
    r = client.post('/projects/p/commit/upsert', json={'properties': [
        {'id': -1, 'name': name, 'type': 'text', 'mode': 'id'}]})
    return r.json()['properties'][0]['id']


def _orphan(project) -> tuple[int, str]:
    """Delete one instance; return (its file id, its sha1)."""
    inst = sorted(project.get_instances(), key=lambda i: i.id)[0]
    project.delete_instances([inst.id])
    with project._data_reader() as r:
        return r.reader.content_ids([inst.sha1])[inst.sha1], inst.sha1


def _write(client, values) -> dict:
    r = client.post('/projects/p/commit/file_values', json={'values': values})
    assert r.status_code == 200, r.text
    return r.json()


def _column(client, pid) -> dict:
    out = {}
    for line in _lines(client.get(f'/projects/p/files/column/{pid}')):
        col = line['file_columns'][0]
        assert col['property_id'] == pid
        out.update(zip(col['ids'], (json.loads(v) for v in col['values'])))
    return out


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

def test_file_list_includes_file_without_instance(project, client):
    fid, sha1 = _orphan(project)
    base = _base(client)
    assert base['total'] == 10 == len(base['ids'])
    k = base['ids'].index(fid)
    assert base['hashes'][k] == sha1
    assert base['kinds'][k] == 1
    assert base['sizes'][k] > 0
    assert len(base['path_ids'][k]) == 1
    assert base['paths'][k][0].endswith('.png') and Path(base['paths'][k][0]).exists()
    assert len(project.get_instances()) == 9


def test_file_column_and_instance_property_refused(project, client):
    fid, _sha1 = _orphan(project)
    pid = _file_prop(project, client)
    assert _column(client, pid) == {}
    _write(client, [{'property_id': pid, 'file_id': fid, 'value': 'hello'}])
    assert _column(client, pid) == {fid: 'hello'}
    # sha1 system column, keyed by file id, for every file
    sha1_pid = next(p.id for p in project.get_properties() if p.system_key == 'sha1')
    assert len(_column(client, sha1_pid)) == 10
    path_pid = next(p.id for p in project.get_properties() if p.system_key == 'path')
    assert _column(client, path_pid)[fid].endswith('.png')
    ipid = _instance_prop(client)
    assert client.get(f'/projects/p/files/column/{ipid}').status_code == 400
    assert client.get('/projects/p/files/column/99999').status_code == 404
    r = client.post('/projects/p/files/values', json={'ids': [fid], 'prop_ids': [pid, ipid]})
    assert r.json() == {str(fid): {str(pid): 'hello'}}


def test_file_write_tags_and_undo(project, client):
    fid, sha1 = _orphan(project)
    pid = _file_prop(project, client, 'kw', 'multi_tags')
    r = client.post('/projects/p/commit/upsert', json={'tags': [
        {'id': -1, 'property_id': pid, 'value': 'a'}]})
    tag = r.json()['tags'][0]['id']
    assert _write(client, [{'property_id': pid, 'file_id': fid, 'value': [tag]}])['written'] == 1
    assert _column(client, pid) == {fid: [tag]}
    assert {v.sha1 for v in project.get_sha1_tag_values(property_id=pid)} == {sha1}
    assert client.post('/projects/p/undo').status_code == 200
    assert _column(client, pid) == {}
    # clear with null
    tpid = _file_prop(project, client)
    _write(client, [{'property_id': tpid, 'file_id': fid, 'value': 'x'}])
    _write(client, [{'property_id': tpid, 'file_id': fid, 'value': None}])
    assert _column(client, tpid) == {}
    # refused: unknown file, instance property, read-only system property
    bad = client.post('/projects/p/commit/file_values',
                      json={'values': [{'property_id': tpid, 'file_id': 99999, 'value': 'x'}]})
    assert bad.status_code == 400
    ipid = _instance_prop(client)
    bad = client.post('/projects/p/commit/file_values',
                      json={'values': [{'property_id': ipid, 'file_id': fid, 'value': 'x'}]})
    assert bad.status_code == 400
    width = next(p.id for p in project.get_properties() if p.system_key == 'width')
    bad = client.post('/projects/p/commit/file_values',
                      json={'values': [{'property_id': width, 'file_id': fid, 'value': 3}]})
    assert bad.status_code == 403


def test_delta_files(project, client):
    pid = _file_prop(project, client)
    fid, _sha1 = _orphan(project)
    since = project.get_next_sequence() - 1
    _write(client, [{'property_id': pid, 'file_id': fid, 'value': 'v1'}])
    plain = client.get('/projects/p/delta', params={'since': since}).json()
    assert 'file_delta' not in plain
    d = client.get('/projects/p/delta', params={'since': since, 'files': 'true'}).json()
    assert {k: v for k, v in d.items() if k != 'file_delta'} == plain
    fd = d['file_delta']
    assert fd['values'] == [{'property_id': pid, 'ids': [fid], 'values': ['"v1"']}]
    since = d['state']['max_sequence']
    _write(client, [{'property_id': pid, 'file_id': fid, 'value': None}])
    fd = client.get('/projects/p/delta', params={'since': since, 'files': 'true'}).json()['file_delta']
    assert fd['empty_values'] == [{'property_id': pid, 'file_id': fid}]
    # a new folder: its files come as rows
    since = client.get('/projects/p/delta', params={'since': 0}).json()['state']['max_sequence']
    folder = sorted(project.get_folders(), key=lambda f: f.id)[0]
    project.delete_folders([folder.id])
    fd = client.get('/projects/p/delta', params={'since': since, 'files': 'true'}).json()['file_delta']
    assert fd.get('empty_paths') or fd.get('empty_files')


def test_delta_behind_the_delta_floor_resets(project, client):
    """A client behind the erased dead cells cannot catch up by delta: `{"reset": true}`, and
    it reloads. A client at the floor gets its delta."""
    pid = _file_prop(project, client)
    fid, _sha1 = _orphan(project)
    old = project.get_next_sequence() - 1
    _write(client, [{'property_id': pid, 'file_id': fid, 'value': 'v1'}])
    _write(client, [{'property_id': pid, 'file_id': fid, 'value': None}])   # a dead cell
    now = project.get_next_sequence() - 1
    assert client.get('/projects/p/delta', params={'since': now}).json().get('reset') is None
    project.erase_seen_dead_cells()   # the only client is at `now`: its dead cells go
    with project._data_reader() as r:
        assert r.conn.execute("SELECT COUNT(*) FROM content_values WHERE deleted = 1").fetchone()[0] == 0
    assert client.get('/projects/p/delta', params={'since': old}).json() == {'reset': True}
    assert 'reset' not in client.get('/projects/p/delta', params={'since': now}).json()


def test_counts(project, client):
    _orphan(project)
    assert client.get('/projects/p/counts').json() == {
        'instances': 9, 'files': 10, 'paths': 10, 'files_with_instance': 9, 'subimages': 0}


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

def _csv(path) -> list[list[str]]:
    return [line.split(';') for line in (Path(path) / 'data.csv').read_text().splitlines()]


def test_export_file_level_and_file_id_column(project, client, tmp_path):
    fid, sha1 = _orphan(project)
    pid = _file_prop(project, client)
    ipid = _instance_prop(client)
    _write(client, [{'property_id': pid, 'file_id': fid, 'value': 'orphan'}])
    rows = _csv(project.exporter.export_data(str(tmp_path), 'f', properties=[pid, ipid], level='file'))
    assert rows[0] == ['file_id', 'note[text]']
    assert len(rows) == 11
    assert [str(fid), 'orphan'] in rows
    rows = _csv(project.exporter.export_data(str(tmp_path), 'i', properties=[pid], file_id_column=True))
    assert rows[0] == ['id', 'file_id', 'note[text]']
    assert len(rows) == 10   # 9 instances
    with project._data_reader() as r:
        by_hash = r.reader.content_ids([i.sha1 for i in project.get_instances()])
    expected = {str(i.id): str(by_hash[i.sha1]) for i in project.get_instances()}
    assert {r[0]: r[1] for r in rows[1:]} == expected


# ---------------------------------------------------------------------------
# Import
# ---------------------------------------------------------------------------

def test_import_key_file_id(project, client, tmp_path):
    fid, sha1 = _orphan(project)
    pid = _file_prop(project, client)
    _write(client, [{'property_id': pid, 'file_id': fid, 'value': 'old'}])
    others = [i for i in _base(client)['ids'] if i != fid][:2]
    csv = tmp_path / 'f.csv'
    csv.write_text(f'file_id;note[text];score[number]\n{fid};new;1\n{others[0]};;2\n'
                   f'{others[1]};x;\n99999;y;3\nabc;z;4\n')
    head = project.importer.parse_headers(str(csv))
    assert head['key'] == 'file_id' and not head['errors']
    v = project.importer.verify_mapping()
    assert [m[2] for m in v['missing_rows']] == ['file_not_found', 'invalid_id']
    assert v['preview']['created'] == 0 and v['preview']['updated'] == 3
    project.importer.import_data_and_commit()
    assert _column(client, pid) == {fid: 'new', others[1]: 'x'}
    score = next(p.id for p in project.get_properties() if p.name == 'score')
    assert next(p for p in project.get_properties() if p.id == score).mode == 'sha1'
    assert _column(client, score) == {fid: 1, others[0]: 2}
    # instance property refused with this key
    ipid = _instance_prop(client)
    csv.write_text(f'file_id;inst[text]\n{fid};a\n')
    head = project.importer.parse_headers(str(csv))
    assert 'file_id' in head['errors'][1]
    assert len(project.get_instances()) == 9


def test_import_key_id_creates_instance_from_file_id(project, client, tmp_path):
    fid, sha1 = _orphan(project)
    ipid = _instance_prop(client)
    csv = tmp_path / 'c.csv'
    csv.write_text(f'id;file_id;inst[text]\n500;{fid};made\n501;99999;no\n502;;none\n')
    head = project.importer.parse_headers(str(csv))
    assert not head['errors'] and set(head['col_to_property']) == {'2'}
    v = project.importer.verify_mapping()
    assert {m[0]: m[2] for m in v['missing_rows']} == {1: 'file_not_found', 2: 'no_path'}
    assert v['preview']['created'] == 1
    project.importer.import_data_and_commit()
    inst = next(i for i in project.get_instances() if i.id == 500)
    assert inst.sha1 == sha1 and inst.file_id is not None
    assert project.get_instance_values(property_id=ipid)[0].value == 'made'
    assert client.get('/projects/p/counts').json()['files_with_instance'] == 10


# ---------------------------------------------------------------------------
# Create instances from files
# ---------------------------------------------------------------------------

def test_create_instances_from_files(tmp_path):
    p = Project(tmp_path / 'scan')
    p.start()
    try:
        p.import_folder(str(IMAGES)).wait()
        app = FastAPI()
        app.include_router(project_routes.project_router)
        app.dependency_overrides[project_routes._dep] = lambda: p
        c = TestClient(app)
        assert p.get_instances() == []
        base = _base(c)
        fids = base['ids'][:3]
        since = c.get('/projects/p/delta', params={'since': 0}).json()['state']['max_sequence']
        r = c.post('/projects/p/instances/create', json={'file_ids': fids + [fids[0]]})
        assert r.status_code == 200, r.text
        ids = r.json()['ids']
        assert len(ids) == 3 and len(set(ids)) == 3
        insts = {i.id: i for i in p.get_instances()}
        assert set(insts) == set(ids)
        for iid, fid, k in zip(ids, fids, range(3)):
            assert insts[iid].sha1 == base['hashes'][k]
            assert insts[iid].file_id == base['path_ids'][k][0]   # path id (old API meaning)
        assert c.get('/projects/p/counts').json()['files_with_instance'] == 3
        # the new instances reach the front through the delta
        d = c.get('/projects/p/delta', params={'since': since}).json()
        assert {i['id'] for i in d['chunk']['instances']} == set(ids)
        # one undoable commit
        assert c.post('/projects/p/undo').status_code == 200
        assert p.get_instances() == []
        # refusals / no-op
        assert c.post('/projects/p/instances/create', json={'file_ids': [99999]}).status_code == 400
        assert c.post('/projects/p/instances/create', json={'file_ids': []}).json() == {'ids': []}
    finally:
        p.close()
