"""CSV import: cell formats, `POST /uploads` and the jobs that read an upload, their refusals."""
import csv
import shutil
from pathlib import Path

import pytest

from panoptic.core.importer.importer import _PARSERS
from panoptic.core.importer.tag_cells import join_tags, single_tag, split_tags
from panoptic.core.project.project import Project
from route_client import ProjectClient

IMAGE = next((Path(__file__).parent / 'data' / 'images').rglob('number_1.png'))


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / 'proj')
    p.start()
    root = tmp_path / 'imgs'
    root.mkdir()
    shutil.copy(IMAGE, root / 'a.png')
    p.import_folder(str(root)).wait()
    yield p
    p.close()


@pytest.fixture
def client(project):
    return ProjectClient(project)


def upload(client, text) -> dict:
    return client.ok('POST', '/uploads', files={'file': ('x.csv', text.encode(), 'text/csv')})


def load(client, text, **inputs):
    """Upload, check and import a CSV whose rows are all found."""
    up = upload(client, text)
    assert not up['errors']
    inputs = {'upload_id': up['upload_id'], **inputs}
    assert client.run('import.check', {**inputs, 'relative': True})['value']['missing_rows'] == []
    start(client, 'import.csv', inputs)


def start(client, action, inputs, status=200) -> dict:
    r = client.post('/jobs', json={'action': action, 'wait_ms': 30_000, 'context': {'ui_inputs': inputs}})
    assert r.status_code == status, r.text
    return r.json().get('job')


def value(project, name):
    prop = next(p for p in project.get_properties() if p.name == name)
    if prop.dtype in ('tag', 'multi_tags'):
        tags = {t.id: t.value for t in project.get_tags()}
        return sorted(tags[v.tag_id] for v in project.get_sha1_tag_values(property_id=prop.id))
    return [v.value for v in project.get_sha1_values(property_id=prop.id)]


@pytest.mark.parametrize('cell, expected', [
    ('12', 12), ('-3', -3), (' 7 ', 7), ('1.5', 1.5), ('1e5', 1e5), ('1.5E-3', 0.0015),
    ('12,5', 12.5), ('-0,25', -0.25), ('0,125', 0.125), ('1234,567', 1234.567), ('1,2e3', 1200.0),
    ('', None), ('  ', None),
])
def test_numbers(cell, expected):
    assert _PARSERS['number'](cell) == expected


@pytest.mark.parametrize('cell', ['1,234', '1.234,5', '1,234,567', 'nan', 'inf', 'abc', '1e', ','])
def test_numbers_refused(cell):
    with pytest.raises(ValueError):
        _PARSERS['number'](cell)


@pytest.mark.parametrize('names', [
    ['red'], ['red', 'blue'], ['Paris, France', 'Lyon'], ['5" disc', 'x'], ['"quoted"', 'a,"b",c'],
    [' spaced ', 'b'], [',', '"'],
])
def test_tag_names_round_trip(names):
    assert split_tags(join_tags(names)) == names
    if len(names) == 1:
        assert join_tags(names) == names[0]   # plain names are written as they are


def test_tag_cells_written_by_hand():
    assert split_tags('red, blue ,,') == ['red', 'blue']
    assert split_tags('5" disc, 7" disc') == ['5" disc', '7" disc']
    assert split_tags('"a" b, c') == ['"a" b', 'c']
    assert single_tag('Paris, France') == 'Paris, France'
    assert single_tag('"Paris, France"') == 'Paris, France'
    assert single_tag(' ') is None


def test_import_of_the_cell_formats(project, client):
    text = ('path;n[number];one[tag];many[multi_tags]\n'
            'a.png;12,5;Paris, France;"""Paris, France"",Lyon"\n')
    load(client, text)
    assert value(project, 'n') == [12.5]
    assert value(project, 'one') == ['Paris, France']
    assert value(project, 'many') == ['Lyon', 'Paris, France']


def test_uploads_do_not_mix(project):
    """Two users, and two tabs of one of them: each import reads the file it names."""
    ann, bob = ProjectClient(project, user='ann'), ProjectClient(project, user='bob')
    sent = [(client, upload(client, f'path;{name}[text]\na.png;{name}\n')['upload_id'])
            for client, name in ((ann, 'one'), (ann, 'two'), (bob, 'three'))]
    assert len({i for _client, i in sent}) == 3
    for client, upload_id in sent:
        client.run('import.check', {'upload_id': upload_id, 'relative': True})
    for client, upload_id in sent:
        start(client, 'import.csv', {'upload_id': upload_id})
    assert [value(project, name) for name in ('one', 'two', 'three')] == [['one'], ['two'], ['three']]
    assert not list((project.folder / 'imports').rglob('*.csv'))
    # each user undoes their own import
    bob.ok('POST', '/undo')
    assert 'three' not in {p.name for p in project.get_properties()} and value(project, 'two') == ['two']


def test_import_steps_out_of_order_are_refused(project):
    ann, bob = ProjectClient(project, user='ann'), ProjectClient(project, user='bob')
    start(ann, 'import.csv', {'upload_id': 'none'}, 404)
    inputs = {'upload_id': upload(ann, 'path;t[text]\na.png;A\n')['upload_id']}
    start(bob, 'import.csv', inputs, 404)              # another user's upload
    assert start(bob, 'import.check', inputs)['error']['name'] == 'NotFoundError'
    start(ann, 'import.csv', inputs, 400)              # not checked yet
    ann.run('import.check', {**inputs, 'relative': True})
    start(ann, 'import.csv', inputs)
    start(ann, 'import.csv', inputs, 404)              # already taken
    up = upload(ann, 'no key;t[text]\na.png;A\n')
    assert up['errors'] and start(ann, 'import.check', {'upload_id': up['upload_id']})['status'] == 'failed'


def test_import_tags(project, client):
    pid = client.new_property('place', 'sha1', 'multi_tags')
    client.new_tags(pid, 'Nice')
    text = 'Paris, France;3;\nLyon;;"""Paris, France"""\nNice;;Lyon\n'
    done = client.run('import.tags', {'upload_id': upload(client, text)['upload_id'], 'property_id': pid})['value']
    tags = {t.value: t for t in project.get_tags() if t.list_id == pid}
    assert sorted(done['ids']['tags'].values()) == sorted(tags[n].id for n in ('Lyon', 'Paris, France'))
    assert tags['Lyon'].parents == [tags['Paris, France'].id] and tags['Paris, France'].color == 3
    assert tags['Nice'].parents == [tags['Lyon'].id]
    assert all(0 <= t.color <= 11 or t.value == 'Nice' for t in tags.values())
    client.ok('POST', '/undo')
    assert [t.value for t in project.get_tags()] == ['Nice']
    job = start(client, 'import.tags', {'upload_id': upload(client, text)['upload_id'], 'property_id': 99999})
    assert (job['status'], job['error']['name']) == ('failed', 'NotFoundError')


def test_exported_tags_with_commas_come_back(project, client):
    """The exported cell quotes the names with a comma, and its import gives the same tags."""
    names = ['Lyon', 'Paris, France', 'the "old" one']
    cell = '"' + join_tags(names).replace('"', '""') + '"'

    load(client, f'path;place[multi_tags]\na.png;{cell}\n')
    prop = next(p for p in project.get_properties() if p.name == 'place')
    folder = project.exporter.export_data(str(project.folder), 'tags', properties=[prop.id], level='file')
    with open(Path(folder) / 'data.csv', encoding='utf-8', newline='') as f:
        rows = list(csv.reader(f, delimiter=';'))
    assert split_tags(rows[1][-1]) == split_tags(join_tags(names)) == names

    cell = '"' + rows[1][-1].replace('"', '""') + '"'
    load(client, f'path;again[multi_tags]\na.png;{cell}\n')
    assert value(project, 'again') == value(project, 'place') == sorted(names)
