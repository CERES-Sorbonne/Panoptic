"""CSV import: cell formats, one session per user, the errors of the routes."""
import csv
import shutil
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from panoptic.core.importer.importer import _PARSERS
from panoptic.core.importer.tag_cells import join_tags, single_tag, split_tags
from panoptic.core.project.project import Project
from panoptic.routes import project_routes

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
    app = FastAPI()
    app.include_router(project_routes.project_router)
    app.dependency_overrides[project_routes._dep] = lambda: project
    return TestClient(app)


def upload(client, text, user=None, route='upload', **data):
    return client.post(f'/projects/p/import/{route}', params={'user_id': user} if user else {},
                       files={'file': ('x.csv', text.encode(), 'text/csv')}, data=data)


def step(client, name, user=None, **body):
    return client.post(f'/projects/p/import/{name}', params={'user_id': user} if user else {}, json=body)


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
    assert not upload(client, text).json()['errors']
    assert step(client, 'parse', relative=True).json()['missing_rows'] == []
    assert step(client, 'confirm').status_code == 200
    for task in project.actions.jobs():
        task.wait()
    assert value(project, 'n') == [12.5]
    assert value(project, 'one') == ['Paris, France']
    assert value(project, 'many') == ['Lyon', 'Paris, France']


def test_each_user_has_an_import_session(project, client):
    upload(client, 'path;mine[text]\na.png;A\n', user='ann')
    upload(client, 'path;yours[text]\na.png;B\n', user='bob')
    for user in ('ann', 'bob'):
        assert step(client, 'parse', user=user, relative=True).json()['missing_rows'] == []
        assert step(client, 'confirm', user=user).status_code == 200
    for task in project.actions.jobs():
        task.wait()
    assert value(project, 'mine') == ['A'] and value(project, 'yours') == ['B']
    assert not list((project.folder / 'imports').rglob('*.csv'))


def test_import_steps_out_of_order_are_400(client):
    assert step(client, 'parse').status_code == 400
    assert step(client, 'confirm').status_code == 400
    upload(client, 'path;t[text]\na.png;A\n', user='ann')
    assert step(client, 'parse').status_code == 400              # another user's upload
    assert step(client, 'confirm', user='ann').status_code == 400   # not checked yet
    upload(client, 'no key;t[text]\na.png;A\n', user='ann')
    assert step(client, 'parse', user='ann').status_code == 400
    upload(client, 'path;t[text]\na.png;A\n', user='ann')
    assert step(client, 'parse', user='ann', relative=True).status_code == 200
    assert step(client, 'confirm', user='ann').status_code == 200
    assert step(client, 'confirm', user='ann').status_code == 400   # already taken


def test_import_tags(project, client):
    upload(client, 'path;place[multi_tags]\na.png;x\n')
    step(client, 'parse', relative=True)
    step(client, 'confirm')
    for task in project.actions.jobs():
        task.wait()
    pid = next(p for p in project.get_properties() if p.name == 'place').id
    text = 'Paris, France;3;\nLyon;;"""Paris, France"""\nNice;;\n'
    assert upload(client, text, route='tags', property_id=pid).status_code == 200
    tags = {t.value: t for t in project.get_tags() if t.list_id == pid}
    assert tags['Lyon'].parents == [tags['Paris, France'].id] and tags['Paris, France'].color == 3
    assert all(0 <= t.color <= 11 for t in tags.values())
    assert upload(client, text, route='tags', property_id=99999).status_code == 400


def test_exported_tags_with_commas_come_back(project, client):
    """The exported cell quotes the names with a comma, and its import gives the same tags."""
    names = ['Lyon', 'Paris, France', 'the "old" one']
    cell = '"' + join_tags(names).replace('"', '""') + '"'

    def load(prop):
        assert upload(client, f'path;{prop}[multi_tags]\na.png;{cell}\n').status_code == 200
        assert step(client, 'parse', relative=True).json()['missing_rows'] == []
        assert step(client, 'confirm').status_code == 200
        for task in project.actions.jobs():
            task.wait()

    load('place')
    prop = next(p for p in project.get_properties() if p.name == 'place')
    folder = project.exporter.export_data(str(project.folder), 'tags', properties=[prop.id], level='file')
    with open(Path(folder) / 'data.csv', encoding='utf-8', newline='') as f:
        rows = list(csv.reader(f, delimiter=';'))
    assert split_tags(rows[1][-1]) == split_tags(join_tags(names)) == names

    cell = '"' + rows[1][-1].replace('"', '""') + '"'
    load('again')
    assert value(project, 'again') == value(project, 'place') == sorted(names)
