"""Plugin API on files (opti/sql-changes.md §6 step 4): file listing, file values by file id,
file ids in the action context, the new-files hook. A scan makes files and no instance.
"""
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from instance_helpers import add_instance_per_path
from panoptic.core.project.project import Project
from panoptic.models.action_models import ActionContext, ActionResult
from panoptic.routes import project_routes

IMAGES = Path(__file__).parent / 'data' / 'images'


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / 'proj')
    p.start()
    yield p
    p.close()


@pytest.fixture
def iface(project):
    return project.make_plugin_interface('plugin')


def _import(project):
    project.import_folder(str(IMAGES)).wait()


def test_list_files_without_instances(project, iface):
    _import(project)
    assert project.get_instances() == []
    files = iface.list_files()
    assert files and [f['file_id'] for f in files] == sorted(f['file_id'] for f in files)
    for f in files:
        assert len(f['sha1']) == 40 and f['kind'] == 1
        assert f['paths'] and all(p.startswith(str(IMAGES)) for p in f['paths'])
        assert len(f['path_ids']) == len(f['paths'])
    first = files[0]
    assert iface.list_files(ids=[first['file_id']]) == [first]
    assert iface.list_files(ids=[]) == []
    assert iface.file_sha1s([first['file_id']]) == {first['file_id']: first['sha1']}
    assert iface.file_ids_of([first['sha1'], 'f' * 40]) == {first['sha1']: first['file_id']}
    # by folder: the import's root folder holds every file; an unknown folder none
    root = next(f for f in project.get_folders() if f.path == str(IMAGES))
    assert iface.list_files(folder_id=root.id) == files
    assert iface.list_files(folder_id=99999) == []
    # sha1s_of an empty selection: every file, not only the files with an instance
    assert iface.sha1s_of(ActionContext()) == [f['sha1'] for f in files]
    assert iface.files_of(ActionContext()) == [f['file_id'] for f in files]


def test_file_values_write_and_undo(project, iface):
    _import(project)
    files = iface.list_files()
    a, b = files[0]['file_id'], files[1]['file_id']
    note = iface.ensure_property('note', 'Note', 'text', mode='sha1')
    kind = iface.ensure_property('kind', 'Kind', 'multi_tags', mode='sha1')
    before = len(project.get_commits())
    iface.set_file_values_many({note.id: {a: 'x', b: 'y'}, kind.id: {a: ['cat', 'dog']}})
    assert len(project.get_commits()) == before + 1                    # one commit
    assert iface.file_values(note.id) == {a: 'x', b: 'y'}
    assert iface.file_values(note.id, [b]) == {b: 'y'}
    tags = {t.value: t.id for t in iface.get_tags(list_id=kind.tag_list_id)}
    assert sorted(iface.file_values(kind.id)[a]) == sorted([tags['cat'], tags['dog']])
    iface.set_file_values(note.id, {a: None})                          # clear
    assert iface.file_values(note.id) == {b: 'y'}
    project.undo()
    assert iface.file_values(note.id) == {a: 'x', b: 'y'}
    project.undo()
    assert iface.file_values(note.id) == {}
    assert iface.file_values(kind.id) == {}
    with pytest.raises(KeyError):
        iface.set_file_values(note.id, {999999: 'z'})
    inst = iface.ensure_property('inst', 'Inst', 'text', mode='id')
    with pytest.raises(ValueError):
        iface.set_file_values(inst.id, {a: 'z'})


def test_action_context_file_ids(project, iface):
    _import(project)
    add_instance_per_path(project)
    files = iface.list_files()
    seen = []

    def act(context: ActionContext) -> ActionResult:
        seen.append(context)
        note = iface.ensure_property('n', 'N', 'text', mode='sha1')
        iface.set_file_values(note.id, {f: 'hit' for f in iface.files_of(context)})
        return ActionResult()
    iface.register_action(act)
    name = next(n for n in project.action.actions if n.endswith('act'))

    app = FastAPI()
    app.include_router(project_routes.project_router)
    app.dependency_overrides[project_routes._dep] = lambda: project
    client = TestClient(app)

    insts = sorted(project.get_instances(), key=lambda i: i.id)
    by_sha1 = {f['sha1']: f['file_id'] for f in files}
    r = client.post('/projects/p/action_execute', json={
        'function': name, 'context': {'instance_ids': [insts[2].id, insts[0].id]}})
    assert r.status_code == 200, r.text
    ctx = seen[-1]
    assert ctx.file_ids == [by_sha1[insts[2].sha1], by_sha1[insts[0].sha1]]
    assert ctx.sha1s == [insts[2].sha1, insts[0].sha1]
    assert iface.files_of(ctx) == ctx.file_ids

    # file ids sent by the front win; sha1s follow them
    r = client.post('/projects/p/action_execute', json={
        'function': name, 'context': {'file_ids': [files[3]['file_id']]}})
    assert r.status_code == 200, r.text
    assert seen[-1].file_ids == [files[3]['file_id']]
    assert seen[-1].sha1s == [files[3]['sha1']]
    note = iface.ensure_property('n', 'N', 'text', mode='sha1')
    assert set(iface.file_values(note.id)) == set(ctx.file_ids) | {files[3]['file_id']}
    # the action call is one undoable unit
    project.undo()
    assert set(iface.file_values(note.id)) == set(ctx.file_ids)

    # no selection: nothing filled, files_of gives every file
    client.post('/projects/p/action_execute', json={'function': name, 'context': {}})
    assert seen[-1].file_ids is None and seen[-1].sha1s is None


def test_new_files_hook(project, iface):
    got, order = [], []
    iface.on_import_complete(lambda root: order.append('import'))
    iface.on_new_files(lambda ids: (got.append(ids), order.append('new')))
    _import(project)
    assert order == ['import', 'new']
    assert got == [[f['file_id'] for f in iface.list_files()]]
    # a rescan makes no new file: no call
    _import(project)
    assert len(got) == 1 and order[-1] == 'import'
    # unloading the plugin drops its callback
    project.unload_plugin('plugin')
    assert project._on_new_files_callbacks == []


def test_subimages_give_file_id(project, iface):
    _import(project)
    fid = iface.list_files()[0]['file_id']
    (sub,) = iface.create_subimages([(fid, 0, 0, 0.5, 0.5)])
    (row,) = iface.subimages(file_ids=[fid])
    assert row['id'] == sub and row['file_id'] == fid and row['image_id'] == fid
    assert iface.subimages(image_ids=[fid]) == [row]                  # older keyword
    assert iface.sets('file') == iface.sets('image')
