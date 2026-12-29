"""The data routes by level (`/state`, `/rows/{level}`, `/delta`, `/commit`, the counts), on the 10
images of test/data/images with one instance per path and subimages made through the plugin API."""
from pathlib import Path

import pytest

from instance_helpers import add_instance_per_path
from panoptic.core.project.project import Project
from route_client import ProjectClient, column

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
    return ProjectClient(project)


def _files(project) -> dict:
    """sha1 -> file id."""
    return project.content_ids([i.sha1 for i in project.get_instances()])


def _subimages(project, n=2) -> tuple[int, list[int]]:
    fid = sorted(_files(project).values())[0]
    iface = project.make_plugin_interface('test')
    return fid, iface.create_subimages([(fid, 0, 0, 0.5, 0.5), (fid, 0.25, 0.5, 1, 1)][:n])


def _system(project, key) -> int:
    return next(p.id for p in project.get_properties() if p.system_key == key)


def _first_instance(project) -> int:
    return min(i.id for i in project.get_instances())


def test_state(project, client):
    state = client.ok('GET', '/state')
    assert set(state) == {'sequence', 'file_sources', 'folders', 'property_groups', 'properties', 'tags'}
    assert state['sequence'] == project.get_sequence()
    assert {p['id'] for p in state['properties']} == {p.id for p in project.get_properties()}


def test_rows_per_level(project, client):
    fid, subs = _subimages(project)
    inst = client.rows('instance')
    assert inst['total'] == 10 and inst['level'] == 'instance'
    by_hash = _files(project)
    for parent, h in zip(inst['parents'], inst['hashes']):
        assert by_hash[h] == parent                      # the file, not a path id
    assert dict(zip(inst['ids'], inst['path_ids'])) == {i.id: i.file_id for i in project.get_instances()}
    files = client.rows('file')
    # the stream holds what a row store keeps; the rest comes per file (`POST /rows/file`)
    assert set(files) == {'ids', 'hashes', 'total', 'level'} and files['total'] == 10
    assert dict(zip(files['hashes'], files['ids'])) == by_hash
    sub = client.rows('subimage')
    assert sub['ids'] == subs and sub['parents'] == [fid, fid]
    assert sub['hashes'][0] == dict(zip(files['ids'], files['hashes']))[fid]
    assert (sub['x0'], sub['y0'], sub['x1'], sub['y1']) == ([0, 0.25], [0, 0.5], [0.5, 1], [0.5, 1])
    client.refused(422, 'GET', '/rows/nope')


def test_empty_level(client):
    assert client.lines('/rows/subimage') == [{
        'ids': [], 'parents': [], 'hashes': [], 'parent_ids': [], 'labels': [], 'x0': [], 'y0': [],
        'x1': [], 'y1': [], 'polygons': [], 'total': 0, 'level': 'subimage'}]


def test_rows_by_ids(project, client):
    fid, subs = _subimages(project)
    rows = client.ok('POST', '/rows/file', json={'ids': [fid, 99999]})
    assert rows['ids'] == [fid] and rows['kinds'] == [1] and rows['sizes'][0] > 0
    assert Path(rows['paths'][0][0]).exists() and len(rows['path_ids'][0]) == len(rows['paths'][0])
    sub = client.ok('POST', '/rows/subimage', json={'ids': [subs[1]]})
    assert sub['parents'] == [fid] and sub['x0'] == [0.25]
    client.refused(422, 'POST', '/rows/nope', json={'ids': [1]})


def test_columns_apply_per_level(project, client):
    fid, subs = _subimages(project)
    fp, ip = client.new_property('fnote', 'sha1'), client.new_property('inote')
    iid = _first_instance(project)
    client.commit(values=[column('instance', ip, {iid: 'i'}), column('file', fp, {fid: 'f'}),
                          column('subimage', fp, {subs[1]: 's'})])
    assert client.column('instance', ip) == {iid: 'i'}
    assert client.column('file', fp) == {fid: 'f'}
    assert client.column('subimage', fp) == {subs[1]: 's'}    # its own values, not the file's
    for level, pid in (('instance', fp), ('file', ip), ('subimage', ip)):
        client.refused(400, 'GET', f'/rows/{level}/column/{pid}')
    client.refused(404, 'GET', '/rows/file/column/99999')
    # system columns: path on instances and files, sha1 on files, none on subimages
    path, sha1 = _system(project, 'path'), _system(project, 'sha1')
    assert len(client.column('instance', path)) == 10 == len(client.column('file', sha1))
    assert client.column('file', path)[fid].endswith('.png')
    client.refused(400, 'GET', f'/rows/subimage/column/{sha1}')


def test_values_by_ids(project, client):
    fid, subs = _subimages(project)
    fp, ip = client.new_property('fnote', 'sha1'), client.new_property('inote')
    client.commit(values=[column('subimage', fp, {subs[1]: 's'}), column('file', fp, {fid: 'f'})])
    body = {'ids': subs, 'property_ids': [fp, ip]}            # ip skipped, subs[0] has no value
    assert client.ok('POST', '/rows/subimage/values', json=body) == {str(subs[1]): {str(fp): 's'}}
    body = {'ids': [fid], 'property_ids': [fp]}
    assert client.ok('POST', '/rows/file/values', json=body) == {str(fid): {str(fp): 'f'}}
    client.refused(422, 'POST', '/rows/nope/values', json=body)


def test_write_undo_and_refusals(project, client):
    fid, subs = _subimages(project)
    fp, tp = client.new_property('fnote', 'sha1'), client.new_property('tags', 'sha1', 'multi_tags')
    a, b = client.new_tags(tp, 'a', 'b')
    n = len(project.get_commits())
    client.commit(values=[column('subimage', fp, {subs[0]: 'x'}),
                          column('subimage', tp, {subs[0]: [a, b], subs[1]: [b]})])
    assert len(project.get_commits()) == n + 1                     # one commit
    assert client.column('subimage', tp) == {subs[0]: [a, b], subs[1]: [b]}
    client.ok('POST', '/undo')
    assert client.column('subimage', fp) == {} == client.column('subimage', tp)
    client.ok('POST', '/redo')
    assert client.column('subimage', fp) == {subs[0]: 'x'}
    client.write('subimage', fp, {subs[0]: None})
    assert client.column('subimage', fp) == {}
    # instance and file levels undo too
    iid, ip = _first_instance(project), client.new_property('inote')
    client.write('instance', ip, {iid: 'v'})
    client.write('file', fp, {fid: 'w'})
    client.ok('POST', '/undo')
    assert client.column('file', fp) == {} and client.column('instance', ip) == {iid: 'v'}
    # refusals
    client.write('subimage', ip, {subs[0]: 'x'}, 400)
    client.write('instance', fp, {iid: 'x'}, 400)
    client.write('subimage', fp, {99999: 'x'}, 404)
    client.write('file', 99999, {fid: 'x'}, 404)
    client.write('file', _system(project, 'width'), {fid: 3}, 403)
    client.write('instance', _system(project, 'path'), {iid: 'x'}, 403)


def test_delta_levels(project, client):
    fid, subs = _subimages(project, 1)
    fp, ip = client.new_property('fnote', 'sha1'), client.new_property('inote')
    iid = _first_instance(project)
    since = client.sequence()
    client.commit(values=[column('subimage', fp, {subs[0]: 's'}), column('instance', ip, {iid: 'i'}),
                          column('file', fp, {fid: 'f'})])
    new = project.make_plugin_interface('test').create_subimages([(fid, 0.1, 0.1, 0.2, 0.2)])
    assert client.delta(since)['levels'] == {}
    d = client.delta(since, 'instance', 'file', 'subimage')
    levels = d['levels']
    assert levels['instance']['values'] == [{'property_id': ip, 'ids': [iid], 'values': ['i']}]
    assert levels['file']['values'] == [{'property_id': fp, 'ids': [fid], 'values': ['f']}]
    assert levels['subimage']['values'] == [{'property_id': fp, 'ids': [subs[0]], 'values': ['s']}]
    assert levels['subimage']['ids'] == new and levels['subimage']['parents'] == [fid]
    # only the values of some properties
    some = client.ok('GET', '/delta', params={'since': since, 'level': ['instance', 'file'], 'property_id': fp})
    assert some['levels']['instance']['values'] == [] and some['levels']['file'] == levels['file']
    # clears and removed rows
    since = d['sequence']
    client.write('subimage', fp, {subs[0]: None})
    project.make_plugin_interface('test').delete_subimages(new)
    client.commit(delete={'instances': [iid]})
    levels = client.delta(since, 'subimage', 'instance')['levels']
    assert set(levels) == {'subimage', 'instance'}
    assert levels['subimage']['values'] == [{'property_id': fp, 'ids': [subs[0]], 'values': [None]}]
    assert levels['subimage']['deleted'] == new and levels['instance']['deleted'] == [iid]
    client.refused(422, 'GET', '/delta', params={'since': since, 'level': 'x'})


def test_counts_per_level(project, client):
    fid, subs = _subimages(project)
    assert client.count('levels') == {
        'instances': 10, 'files': 10, 'paths': 10, 'files_with_instance': 10, 'subimages': 2}
    for level, n in (('instance', 10), ('file', 10), ('subimage', 2)):
        assert max(client.count('folders', level=level).values()) == n
    tp = client.new_property('tags', 'sha1', 'multi_tags')
    a, b = client.new_tags(tp, 'a', 'b')
    client.commit(values=[column('file', tp, {fid: [a]}), column('subimage', tp, {subs[0]: [a, b], subs[1]: [b]})])
    assert client.count('tags', level='file') == [{'tag_id': a, 'count': 1}]
    assert client.count('tags', level='subimage', property_id=tp) == [
        {'tag_id': a, 'count': 1}, {'tag_id': b, 'count': 2}]
    assert client.count('tags') == []                 # the instance level: its own properties
    client.refused(400, 'POST', '/jobs', json={'action': 'count.folders', 'context': {'ui_inputs': {'level': 'x'}}})


def test_action_context_subimages(project):
    from panoptic.routes.job_routes import ContextIn, _context
    fid, subs = _subimages(project)
    ctx = _context(project, ContextIn(subimage_ids=subs))
    assert ctx.file_ids == [fid] and len(ctx.sha1s) == 1


def test_instances_of_several_images(project, client):
    """An instance names files; the first is its cover, `image_ids` has them all."""
    rows = client.rows('instance')
    assert rows['file_counts'] == [1] * 10 and rows['image_ids'] == [None] * 10
    since = client.sequence()
    a, b = client.rows('file')['ids'][:2]
    r = client.commit(instances=[{'id': -1, 'file_ids': [b, a, b]}, {'id': -2, 'file_ids': [a]}])
    several, one = r['ids']['instances']['-1'], r['ids']['instances']['-2']
    rows = client.delta(since, 'instance')['levels']['instance']
    assert rows['ids'] == sorted([several, one])
    k = rows['ids'].index(several)
    assert (rows['parents'][k], rows['file_counts'][k], rows['image_ids'][k]) == (b, 2, [b, a])
    rows = client.rows('instance')
    assert dict(zip(rows['ids'], rows['file_counts']))[several] == 2
    client.ok('POST', '/undo')
    assert client.rows('instance')['total'] == 10
    client.commit(404, instances=[{'id': -1, 'file_ids': [99999]}])
