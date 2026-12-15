"""The SDK on files (opti/sql-changes.md §6 step 4): file listing, file values by file id and
their undo, file ids in the action context, the new-files hook. A scan makes no instance, so
the project here has files and no instance."""
import pytest

from conftest import IMAGES, SHA, arun
from panoptic_plugin import ActionContext, Plugin, ProjectData, action
from panoptic_plugin.db.layout3.writer import Writer
from panoptic_plugin.testing import MockBackend, add_images, create_project, run_plugin_in_thread


@pytest.fixture
def files_project(tmp_path):
    path = create_project(tmp_path / 'proj')
    add_images(path, IMAGES, instances=False)
    return path


@pytest.fixture
def data(files_project):
    d = ProjectData('MyPlugin', files_project)
    yield d
    d.close()


def test_list_files(data):
    assert data.get_instances() == []
    files = data.list_files()
    # 'dup' has two paths and one file
    assert sorted(f['sha1'] for f in files) == sorted(SHA.values())
    dup = next(f for f in files if f['sha1'] == SHA['dup'])
    assert dup['paths'] == ['/data/a/dup.jpg', '/data/b/dup.jpg'] and len(dup['path_ids']) == 2
    assert all(f['kind'] == 1 for f in files)
    assert data.list_files(ids=[dup['file_id']]) == [dup]
    b = next(f.id for f in data.get_folders() if f.path == '/data/b')
    assert sorted(f['sha1'] for f in data.list_files(folder_id=b)) == sorted([SHA['b1'], SHA['dup']])
    assert data.file_ids_of([SHA['a1']]) == {SHA['a1']: next(f['file_id'] for f in files if f['sha1'] == SHA['a1'])}
    assert data.file_sha1s([dup['file_id']]) == {dup['file_id']: SHA['dup']}
    assert data.files_of(ActionContext()) == [f['file_id'] for f in files]
    assert data.files_of(ActionContext(file_ids=[dup['file_id']])) == [dup['file_id']]


def test_file_values_write_and_undo(data):
    files = {f['sha1']: f['file_id'] for f in data.list_files()}
    a, b = files[SHA['a1']], files[SHA['b1']]
    with data.write_unit(author='bob'):
        prop = data.add_property('note', 'text', 'sha1')
        data.set_file_values(prop.id, {a: 'x'})
        data.set_file_values(prop.id, {b: 'y'})
    assert data.file_values(prop.id) == {a: 'x', b: 'y'}
    assert data.file_values(prop.id, [b]) == {b: 'y'}
    with pytest.raises(KeyError):
        data.set_file_values(prop.id, {99999: 'z'})
    inst = data.add_property('inst', 'text', 'id')
    with pytest.raises(ValueError):
        data.set_file_values(inst.id, {a: 'z'})
    with data.pool.data_writer() as conn:
        Writer(conn).undo('bob')                                     # the unit, as one
    assert data.property(prop.id) is None


def test_subimages_give_file_id(data):
    fid = data.list_files()[0]['file_id']
    (sub,) = data.create_subimages([(fid, 0, 0, 0.5, 0.5)])
    (row,) = data.subimages(file_ids=[fid])
    assert row['id'] == sub and row['file_id'] == fid and row['image_id'] == fid
    assert data.subimages(image_ids=[fid]) == [row]


class FilePlugin(Plugin):
    seen: list = []
    new: list = []

    @action
    def mark(self, context: ActionContext):
        """Write a file value on the files the action was called on."""
        FilePlugin.seen.append(context)
        prop = self.project.get_or_create_property('mark', 'text', 'sha1')
        self.project.set_file_values(prop.id, {f: 'hit' for f in self.project.files_of(context)})
        return {'value': prop.id}

    def on_new_files(self, file_ids):
        FilePlugin.new.append(file_ids)


def test_action_context_and_new_files_hook(files_project):
    FilePlugin.seen, FilePlugin.new = [], []
    d = ProjectData('MyPlugin', files_project)
    files = d.list_files()
    d.close()
    ids = [f['file_id'] for f in files]

    async def scenario():
        backend = MockBackend(files_project, plugin_name='MyPlugin')
        await backend.start()
        thread, _ = run_plugin_in_thread(FilePlugin('MyPlugin'), backend.env())
        try:
            await backend.wait_ready()
            res = await backend.execute('MyPlugin.mark', {'file_ids': ids[:2], 'sha1s': ['x']})
            await backend.send_event('event.new_files', {'file_ids': ids[2:]})
            await backend.wait_for(lambda: FilePlugin.new)
            return res['value']
        finally:
            await backend.shutdown()
            await backend.stop()

    prop = arun(scenario())
    ctx = FilePlugin.seen[-1]
    assert ctx.file_ids == ids[:2] and ctx.sha1s == ['x']
    assert FilePlugin.new == [ids[2:]]
    d = ProjectData('MyPlugin', files_project)
    try:
        assert d.file_values(prop) == {i: 'hit' for i in ids[:2]}
    finally:
        d.close()
