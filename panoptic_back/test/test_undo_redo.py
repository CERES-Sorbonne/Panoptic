"""Undo / redo through the routes the frontend calls.

The stack semantics themselves (LIFO per author, a new edit ends an undone branch, no-op
writes make no commit, groups) are tested on the layout 3 writer in `test/layout3/`.
"""
import json

import pytest

@pytest.fixture
def project(tmp_path):
    from panoptic.core.project.project import Project
    p = Project(tmp_path / 'proj')
    p.start()
    _one_instance(p)
    yield p
    p.close()


def _one_instance(project):
    """Instance 1 under one imported file: layout 3 writes values of alive instances only.
    Written by the system (no author), so it is on nobody's undo stack."""
    from panoptic.core.databases.data.models import File, Folder, Instance, UpsertCommit
    sid = project.ensure_local_file_source()
    folder, file, inst = (project.allocate_folders(1), project.allocate_files(1),
                          project.allocate_instances(1))
    assert inst == 1
    commit = UpsertCommit()
    commit.folders[folder] = Folder(id=folder, source_id=sid, path='/imgs', name='imgs', parent=None)
    commit.files[file] = File(id=file, name='a.png', folder_id=folder, sha1='a' * 40)
    commit.instances[inst] = Instance(id=inst, file_id=file, sha1='a' * 40)
    project.apply_upsert_commit('import', commit)


def _body(response):
    """The routes answer with a serialized Response; read the payload back out of it."""
    return json.loads(response.body)


def _set_value(project, value, user_id='u1', prop=None):
    from panoptic.routes.project_routes import UpsertRequest, upsert_commit_route
    req = UpsertRequest(instance_values=[
        {'property_id': prop, 'instance_id': 1, 'value': value}])
    return upsert_commit_route(req, project, user_id=user_id)


def _new_prop(project):
    from panoptic.routes.project_routes import UpsertRequest, upsert_commit_route
    res = upsert_commit_route(
        UpsertRequest(properties=[{'id': -1, 'name': 'note', 'type': 'text', 'mode': 'id'}]),
        project, user_id='u1')
    return res['properties'][0]['id']


def test_routes_undo_redo_and_history(project):
    from fastapi import HTTPException
    from panoptic.routes.project_routes import get_history, redo_route, undo_route

    pid = _new_prop(project)
    _set_value(project, 'a', prop=pid)
    _set_value(project, 'b', prop=pid)

    history = _body(get_history(project, user_id='u1'))
    assert len(history['undo']) == 3 and history['redo'] == []      # property + 2 values
    assert all(e['own'] for e in history['undo'])

    undo_route(project, user_id='u1')
    history = _body(get_history(project, user_id='u1'))
    assert len(history['undo']) == 2 and len(history['redo']) == 1

    redo_route(project, user_id='u1')
    assert len(_body(get_history(project, user_id='u1'))['redo']) == 0

    # Another user has nothing of their own, on either stack.
    other = _body(get_history(project, user_id='u2'))
    assert other == {'undo': [], 'redo': []}
    with pytest.raises(HTTPException) as e:
        undo_route(project, user_id='u2')
    assert e.value.status_code == 400
    with pytest.raises(HTTPException) as e:
        redo_route(project, user_id='u2')
    assert e.value.status_code == 400


def test_routes_new_edit_clears_the_redo_stack(project):
    from fastapi import HTTPException
    from panoptic.routes.project_routes import get_history, redo_route, undo_route

    pid = _new_prop(project)
    _set_value(project, 'a', prop=pid)
    undo_route(project, user_id='u1')
    assert len(_body(get_history(project, user_id='u1'))['redo']) == 1

    _set_value(project, 'c', prop=pid)
    assert _body(get_history(project, user_id='u1'))['redo'] == []
    with pytest.raises(HTTPException):
        redo_route(project, user_id='u1')


def test_routes_scope_all_shows_other_authors(project):
    from panoptic.routes.project_routes import get_history

    pid = _new_prop(project)
    _set_value(project, 'a', user_id='u1', prop=pid)
    _set_value(project, 'b', user_id='u2', prop=pid)

    mine = _body(get_history(project, user_id='u1', scope='own'))
    everyone = _body(get_history(project, user_id='u1', scope='all'))
    assert len(mine['undo']) == 2                     # the property + u1's value
    # Everyone's list adds u2's value and the authorless commits the project writes at
    # creation (the system properties) and at import, which belong to no user's stack.
    assert [(e['source'], e['own']) for e in everyone['undo']] == [
        ('system', False), ('import', False), ('ui', True), ('ui', True), ('ui', False)]


def test_routes_repeated_identical_write_is_its_own_history_step(project):
    from panoptic.routes.project_routes import get_history

    pid = _new_prop(project)
    _set_value(project, 'same', prop=pid)
    before = len(_body(get_history(project, user_id='u1'))['undo'])
    _set_value(project, 'same', prop=pid)
    # intent, not diff: the second write asserts the value, so it outlives an undo of the first
    assert len(_body(get_history(project, user_id='u1'))['undo']) == before + 1
