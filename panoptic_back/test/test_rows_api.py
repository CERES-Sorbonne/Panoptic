"""Rows by level: `/rows/{level}/base`, `/rows/{level}/column`,
`/commit/rows/{level}/values`, `/delta?levels=` and `/counts`, on the 10 images of
test/data/images with one instance per path and subimages made through the plugin API."""
import json
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from instance_helpers import add_instance_per_path
from panoptic.core.project.project import Project
from panoptic.routes import project_routes

IMAGES = Path(__file__).parent / 'data' / 'images'


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / 'proj')
    p.start()
    p.import_folder(str(IMAGES)).wait()
    add_instance_per_path(p)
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


def _base(client, level) -> dict:
    out = {}
    for line in _lines(client.get(f'/projects/p/rows/{level}/base')):
        for k, v in line.items():
            if k in ('total', 'level'):
                out[k] = v
            else:
                out.setdefault(k, []).extend(v)
    return out


def _column(client, level, pid) -> dict:
    out = {}
    for line in _lines(client.get(f'/projects/p/rows/{level}/column/{pid}')):
        out.update({i: json.loads(v) for i, v in zip(line['ids'], line['values'])})
    return out


def _prop(client, name, mode, dtype='text') -> int:
    r = client.post('/projects/p/commit/upsert', json={'properties': [
        {'id': -1, 'name': name, 'type': dtype, 'mode': mode}]})
    assert r.status_code == 200, r.text
    return r.json()['properties'][0]['id']


def _write(client, level, values, status=200):
    r = client.post(f'/projects/p/commit/rows/{level}/values', json={'values': values})
    assert r.status_code == status, r.text
    return r.json()


def _files(project) -> dict:
    """sha1 -> storage file id."""
    with project._data_reader() as r:
        return r.reader.content_ids([i.sha1 for i in project.get_instances()])


def _subimages(project, n=2) -> tuple[int, list[int]]:
    fid = sorted(_files(project).values())[0]
    iface = project.make_plugin_interface('test')
    return fid, iface.create_subimages([(fid, 0, 0, 0.5, 0.5), (fid, 0.25, 0.5, 1, 1)][:n])


def file_reads_rows(project) -> dict:
    from panoptic.core.databases.layout3 import file_reads
    with project._data_reader() as reader:
        return file_reads.file_rows(reader)


def test_base_per_level(project, client):
    fid, subs = _subimages(project)
    inst = _base(client, 'instance')
    assert inst['total'] == 10 and inst['level'] == 'instance'
    by_hash = _files(project)
    assert 'paths' not in inst                           # the front never reads an instance's path
    for iid, parent, h in zip(inst['ids'], inst['parents'], inst['hashes']):
        assert by_hash[h] == parent                      # storage file id, not a path id
    old = {line_ids: f for line in _lines(client.get('/projects/p/instances/base'))
           for line_ids, f in zip(line['ids'], line['file_ids'])}
    assert dict(zip(inst['ids'], inst['path_ids'])) == old   # path ids as /instances/base
    files = _base(client, 'file')
    assert files['total'] == 10 and 'parents' not in files
    # the stream holds what the row store keeps; the rest comes per file (`/rows/file/rows`)
    assert set(files) == {'ids', 'hashes', 'total', 'level'}
    every = file_reads_rows(project)
    assert files['ids'] == every['ids'] and files['hashes'] == every['hashes']
    sub = _base(client, 'subimage')
    assert sub['ids'] == subs and sub['parents'] == [fid, fid]
    assert sub['hashes'][0] == dict(zip(files['ids'], files['hashes']))[fid]
    assert (sub['x0'], sub['y0'], sub['x1'], sub['y1']) == ([0, 0.25], [0, 0.5], [0.5, 1], [0.5, 1])
    assert client.get('/projects/p/rows/nope/base').status_code == 404


def test_empty_subimage_level(client):
    lines = _lines(client.get('/projects/p/rows/subimage/base'))
    assert lines == [{'ids': [], 'parents': [], 'hashes': [], 'parent_ids': [], 'labels': [],
                      'x0': [], 'y0': [], 'x1': [], 'y1': [], 'polygons': [], 'total': 0, 'level': 'subimage'}]


def test_columns_apply_per_level(project, client):
    fid, subs = _subimages(project)
    fp = _prop(client, 'fnote', 'sha1')
    ip = _prop(client, 'inote', 'id')
    iid = sorted(i.id for i in project.get_instances())[0]
    _write(client, 'instance', [{'property_id': ip, 'id': iid, 'value': 'i'}])
    _write(client, 'file', [{'property_id': fp, 'id': fid, 'value': 'f'}])
    _write(client, 'subimage', [{'property_id': fp, 'id': subs[1], 'value': 's'}])
    assert _column(client, 'instance', ip) == {iid: 'i'}
    assert _column(client, 'file', fp) == {fid: 'f'}
    assert _column(client, 'subimage', fp) == {subs[1]: 's'}    # own values, not the file's
    # does not apply
    assert client.get(f'/projects/p/rows/instance/column/{fp}').status_code == 400
    assert client.get(f'/projects/p/rows/file/column/{ip}').status_code == 400
    assert client.get(f'/projects/p/rows/subimage/column/{ip}').status_code == 400
    assert client.get('/projects/p/rows/file/column/99999').status_code == 404
    # system columns: path on instances, sha1 on files, none on subimages
    sys = {p.name: p.id for p in project.get_properties() if p.id <= 1000}
    assert len(_column(client, 'instance', sys['path'])) == 10
    assert len(_column(client, 'file', sys['sha1'])) == 10
    assert client.get(f'/projects/p/rows/subimage/column/{sys["sha1"]}').status_code == 400
    # the old routes still answer
    assert client.get(f'/projects/p/files/column/{fp}').status_code == 200
    assert client.get(f'/projects/p/instances/column/{ip}').status_code == 200


def test_write_undo_and_refusals(project, client):
    fid, subs = _subimages(project)
    fp = _prop(client, 'fnote', 'sha1')
    tp = _prop(client, 'tags', 'sha1', 'multi_tags')
    r = client.post('/projects/p/commit/upsert', json={'tags': [
        {'id': -1, 'property_id': tp, 'value': 'a'}, {'id': -2, 'property_id': tp, 'value': 'b'}]})
    a, b = [t['id'] for t in r.json()['tags']]
    n = len(project.get_commits())
    _write(client, 'subimage', [{'property_id': fp, 'id': subs[0], 'value': 'x'},
                                {'property_id': tp, 'id': subs[0], 'value': [a, b]},
                                {'property_id': tp, 'id': subs[1], 'value': [b]}])
    assert len(project.get_commits()) == n + 1                     # one commit
    assert _column(client, 'subimage', tp) == {subs[0]: [a, b], subs[1]: [b]}
    assert client.post('/projects/p/undo').status_code == 200
    assert _column(client, 'subimage', fp) == {} and _column(client, 'subimage', tp) == {}
    assert client.post('/projects/p/redo').status_code == 200
    assert _column(client, 'subimage', fp) == {subs[0]: 'x'}
    _write(client, 'subimage', [{'property_id': fp, 'id': subs[0], 'value': None}])
    assert _column(client, 'subimage', fp) == {}
    # instance and file levels undo too
    iid = sorted(i.id for i in project.get_instances())[0]
    ip = _prop(client, 'inote', 'id')
    _write(client, 'instance', [{'property_id': ip, 'id': iid, 'value': 'v'}])
    _write(client, 'file', [{'property_id': fp, 'id': fid, 'value': 'w'}])
    client.post('/projects/p/undo')
    assert _column(client, 'file', fp) == {}
    assert _column(client, 'instance', ip) == {iid: 'v'}
    # refusals
    _write(client, 'subimage', [{'property_id': ip, 'id': subs[0], 'value': 'x'}], 400)
    _write(client, 'instance', [{'property_id': fp, 'id': iid, 'value': 'x'}], 400)
    _write(client, 'subimage', [{'property_id': fp, 'id': 99999, 'value': 'x'}], 400)
    _write(client, 'file', [{'property_id': 99999, 'id': fid, 'value': 'x'}], 404)
    sys = {p.name: p.id for p in project.get_properties() if p.id <= 1000}
    r = client.post(f'/projects/p/commit/rows/instance/values',
                    json={'values': [{'property_id': sys['path'], 'id': iid, 'value': 'x'}]})
    assert r.status_code in (400, 403)


def test_delta_levels(project, client):
    fid, subs = _subimages(project, 1)
    fp = _prop(client, 'fnote', 'sha1')
    ip = _prop(client, 'inote', 'id')
    iid = sorted(i.id for i in project.get_instances())[0]
    since = project.get_next_sequence() - 1
    _write(client, 'subimage', [{'property_id': fp, 'id': subs[0], 'value': 's'}])
    _write(client, 'instance', [{'property_id': ip, 'id': iid, 'value': 'i'}])
    _write(client, 'file', [{'property_id': fp, 'id': fid, 'value': 'f'}])
    new = project.make_plugin_interface('test').create_subimages([(fid, 0.1, 0.1, 0.2, 0.2)])
    plain = client.get('/projects/p/delta', params={'since': since})
    assert 'level_deltas' not in plain.json()
    d = client.get('/projects/p/delta', params={'since': since, 'levels': 'instance,file,subimage'})
    d = d.json()
    assert {k: v for k, v in d.items() if k != 'level_deltas'} == plain.json()
    ld = d['level_deltas']
    assert ld['instance']['values'] == [{'property_id': ip, 'ids': [iid], 'values': ['"i"']}]
    assert ld['file']['values'] == [{'property_id': fp, 'ids': [fid], 'values': ['"f"']}]
    assert ld['subimage']['values'] == [{'property_id': fp, 'ids': [subs[0]], 'values': ['"s"']}]
    assert ld['subimage']['ids'] == new and ld['subimage']['parents'] == [fid]
    # clears and removed rows
    since = d['state']['max_sequence']
    _write(client, 'subimage', [{'property_id': fp, 'id': subs[0], 'value': None}])
    project.make_plugin_interface('test').delete_subimages(new)
    project.delete_instances([iid])
    ld = client.get('/projects/p/delta', params={'since': since, 'levels': 'subimage,instance'}).json()['level_deltas']
    assert set(ld) == {'subimage', 'instance'}
    assert ld['subimage']['empty_values'] == [{'property_id': fp, 'id': subs[0]}]
    assert ld['subimage']['removed'] == new
    assert ld['instance']['removed'] == [iid]
    assert client.get('/projects/p/delta', params={'since': since, 'levels': 'x'}).status_code == 400


def test_counts_subimages(project, client):
    _subimages(project)
    c = client.get('/projects/p/counts').json()
    assert c['subimages'] == 2 and c['files'] == 10


# ---- views on the source ---------------------------------------------------------------------

def test_row_values_by_ids(project, client):
    fid, subs = _subimages(project)
    fp = _prop(client, 'fnote', 'sha1')
    ip = _prop(client, 'inote', 'id')
    _write(client, 'subimage', [{'property_id': fp, 'id': subs[1], 'value': 's'}])
    _write(client, 'file', [{'property_id': fp, 'id': fid, 'value': 'f'}])
    r = client.post('/projects/p/rows/subimage/values', json={'ids': subs, 'prop_ids': [fp, ip]})
    assert r.status_code == 200, r.text
    assert r.json() == {str(subs[1]): {str(fp): 's'}}       # ip skipped, subs[0] has no value
    r = client.post('/projects/p/rows/file/values', json={'ids': [fid], 'prop_ids': [fp]})
    assert r.json() == {str(fid): {str(fp): 'f'}}
    assert client.post('/projects/p/rows/nope/values', json={'ids': [1], 'prop_ids': [fp]}).status_code == 404


def test_folder_and_tag_counts_per_level(project, client):
    fid, subs = _subimages(project)
    inst = client.get('/projects/p/folders/counts').json()
    assert inst == {str(k): v for k, v in project.count_instances_per_folder().items()}
    files = client.get('/projects/p/folders/counts', params={'level': 'file'}).json()
    sub = client.get('/projects/p/folders/counts', params={'level': 'subimage'}).json()
    assert max(files.values()) == 10 and max(sub.values()) == 2
    assert client.get('/projects/p/folders/counts', params={'level': 'x'}).status_code == 400
    tp = _prop(client, 'tags', 'sha1', 'multi_tags')
    r = client.post('/projects/p/commit/upsert', json={'tags': [
        {'id': -1, 'property_id': tp, 'value': 'a'}, {'id': -2, 'property_id': tp, 'value': 'b'}]})
    a, b = [t['id'] for t in r.json()['tags']]
    _write(client, 'file', [{'property_id': tp, 'id': fid, 'value': [a]}])
    _write(client, 'subimage', [{'property_id': tp, 'id': subs[0], 'value': [a, b]},
                                {'property_id': tp, 'id': subs[1], 'value': [b]}])
    assert client.get('/projects/p/tags/counts', params={'level': 'file'}).json() == [
        {'tag_id': a, 'count': 1}]
    assert client.get('/projects/p/tags/counts', params={'level': 'subimage', 'property_id': tp}).json() == [
        {'tag_id': a, 'count': 1}, {'tag_id': b, 'count': 2}]
    default = client.get('/projects/p/tags/counts').json()        # unchanged shape
    assert {'tag_id': a, 'instance_count': 0, 'sha1_count': 1} in default


def test_action_context_subimages(project):
    from panoptic.models.action_models import ActionContext
    fid, subs = _subimages(project)
    ctx = ActionContext(subimage_ids=subs)
    project_routes._fill_context_files(project, ctx)
    assert ctx.file_ids == [fid] and len(ctx.sha1s) == 1


def test_rows_by_ids(project, client):
    fid, subs = _subimages(project)
    r = client.post('/projects/p/rows/file/rows', json={'ids': [fid, 99999]})
    assert r.status_code == 200, r.text
    rows = r.json()
    assert rows['ids'] == [fid] and len(rows['paths'][0]) >= 1
    sub = client.post('/projects/p/rows/subimage/rows', json={'ids': [subs[1]]}).json()
    assert sub['parents'] == [fid] and sub['x0'] == [0.25]
    assert client.post('/projects/p/rows/nope/rows', json={'ids': [1]}).status_code == 404


def test_instance_rows_file_counts(project, client):
    """`file_counts` on instance rows (the front's `file_count` property), in the base and in
    the instance level delta when an instance gets several images."""
    from panoptic.core.databases.data.models import Instance, UpsertCommit
    base = _base(client, 'instance')
    assert base['file_counts'] == [1] * len(base['ids'])
    assert base['image_hashes'] == [None] * len(base['ids'])
    since = client.get('/projects/p/delta', params={'since': 0}).json()['state']['max_sequence']
    a, b = project.get_instances()[:2]
    ids = project.allocate_instances(1)
    new_id = ids.start if isinstance(ids, range) else ids
    commit = UpsertCommit()
    commit.instances[new_id] = Instance(id=new_id, file_id=a.file_id, sha1=a.sha1)
    commit.instance_images[new_id] = [(a.sha1, a.file_id), (b.sha1, b.file_id)]
    project.apply_upsert_commit('test', commit)
    ld = client.get('/projects/p/delta', params={'since': since, 'levels': 'instance'}).json()['level_deltas']
    assert ld['instance']['ids'] == [new_id]
    assert ld['instance']['file_counts'] == [2]
    assert ld['instance']['image_hashes'] == [[a.sha1, b.sha1]]
    base = _base(client, 'instance')
    assert dict(zip(base['ids'], base['file_counts']))[new_id] == 2
