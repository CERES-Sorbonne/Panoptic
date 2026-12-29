"""Instances, files, folders and sources: created, scanned again, deleted, erased."""
import shutil

import pytest

from live_client import RequestFailed
from server_harness import SAMPLE_IMAGES as SAMPLES


def folder_named(state, name):
    return next(f['id'] for f in state.folders.values() if f['name'] == name)


def the_source(state):
    return next(s['id'] for s in state.file_sources.values() if s['root_url'])


def resync(client):
    client.follow_job('import.resync', source_id=the_source(client.replica))


def test_the_import_reached_every_client(alice, bob, synced):
    state = synced(alice, bob)
    assert {f['name'] for f in state.folders.values()} >= {'images', 'a', 'b'}
    assert sorted(len(f['paths']) for f in state.files.values()) == [1, 1, 1, 2]
    assert len(state.instances) == 4


def test_folder_counts_hold_what_is_below(alice, synced):
    state = synced(alice)

    def counts(level):
        return {state.folders[int(i)]['name']: n for i, n in alice.count('folders', level=level).items()
                if int(i) in state.folders}
    # a file counts in each folder it has a copy in, an instance in the one of the file it shows
    assert counts('file') == {'images': 4, 'a': 4, 'b': 2}
    assert counts('instance') == {'images': 4, 'a': 3, 'b': 1}
    alice.remove(folders=[folder_named(state, 'b')])
    assert counts('file')['images'] == 3


def test_import_while_clients_watch(alice, bob, synced, images, tmp_path):
    """New folders, files and sources arrive through the events, like any other write."""
    more = tmp_path / 'more'
    (more / 'sub').mkdir(parents=True)
    shutil.copy(SAMPLES / '7-10/number_7.png', more / 'sub' / 'seven.png')
    alice.follow_job('import.folder', path=str(more))
    state = synced(alice, bob)
    assert folder_named(state, 'sub') in bob.replica.folders
    assert len(state.files) == 5 and len(state.file_sources) == 2


def test_create_and_delete_instances(alice, bob, synced):
    pid = alice.new_property('text', 'id')
    cid = min(alice.replica.files)
    new, = alice.new_instances(cid)
    alice.set_value(pid, new, 'mine')
    before = synced(alice, bob)
    assert before.instances[new]['parents'] == cid

    alice.remove(instances=[new])
    state = synced(alice, bob)
    assert new not in state.instances and cid in state.files   # its file stays
    alice.undo()
    assert not synced(alice, bob).diff(before)
    alice.undo()   # the value
    alice.undo()   # the instance
    assert new not in synced(alice, bob).instances


def test_delete_all_instances(alice, bob, synced):
    before = synced(alice, bob)
    alice.remove(instances='all')
    assert synced(alice, bob).instances == {}
    alice.undo()
    assert not synced(alice, bob).diff(before)


@pytest.mark.parametrize('what', ['folder', 'file_source'])
def test_delete_files_and_bring_them_back(alice, bob, synced, what):
    pid = alice.new_property('text', 'sha1')
    alice.set_values(pid, {cid: f'v{cid}' for cid in alice.replica.files})
    before = synced(alice, bob)
    if what == 'folder':
        alice.remove(folders=[folder_named(before, 'a')])
    else:
        alice.remove(file_sources=[the_source(before)])
    state = synced(alice, bob)
    left = 1 if what == 'folder' else 0
    assert len(state.files) == left and len(state.instances) == left
    assert {f['name'] for f in bob.replica.folders.values()} == ({'images'} if left else set())
    alice.undo()
    assert not synced(alice, bob).diff(before)
    alice.redo()
    assert len(synced(alice, bob).files) == left


def test_resync_finds_new_missing_and_returned_files(alice, bob, synced, images):
    """A scan adds what is new and never deletes: a missing file keeps its row."""
    shutil.copy(SAMPLES / '7-10/number_8.png', images / 'a' / 'eight.png')
    (images / 'a' / 'two.png').rename(images.parent / 'away.png')
    resync(alice)
    state = synced(alice, bob)
    names = {p.rsplit('/', 1)[1] for f in state.files.values() for p in f['paths']}
    assert names == {'one.png', 'two.png', 'three.png', 'four.png', 'copy.png', 'eight.png'}
    (images.parent / 'away.png').rename(images / 'a' / 'two.png')
    resync(alice)
    after = synced(alice, bob)
    assert set(after.files) == set(state.files)


def test_scan_one_folder_again(alice, bob, synced, images):
    shutil.copy(SAMPLES / '7-10/number_9.png', images / 'a' / 'nine.png')
    alice.follow_job('import.folder', path=str(images / 'a'))   # inside a source it knows
    state = synced(alice, bob)
    assert any(p.endswith('nine.png') for f in state.files.values() for p in f['paths'])


def test_a_deleted_file_stays_deleted_until_erased(alice, bob, synced):
    alice.remove(folders=[folder_named(alice.replica, 'a')])
    resync(alice)
    assert len(synced(alice, bob).files) == 1
    alice.run('data.eraseDeleted')
    synced(alice, bob)
    resync(alice)
    assert len(synced(alice, bob).files) == 4   # its place is free again


def test_erase_deleted_reaches_a_client_that_was_away(alice, bob, new_client, project, synced):
    """A client that missed the delete cannot follow by delta once it is erased: it is told to
    load again, whatever it asks."""
    pid = alice.new_property()
    iid = min(alice.replica.instances)
    alice.set_value(pid, iid, 'x')
    synced(alice, bob)
    old = bob.replica.sequence
    alice.remove(instances=[iid])
    synced(alice)   # bob does not follow yet
    alice.run('data.eraseDeleted')
    assert alice.get('/delta', since=old) == {'reset': True}
    synced(alice, bob)
    assert bob.reloads == 1 and iid not in bob.replica.instances


def test_undo_an_import(alice, bob, synced, tmp_path):
    """An import is one step of its user: undone and redone whole, and never skipped."""
    pid = alice.new_property()
    more = tmp_path / 'more'
    more.mkdir()
    shutil.copy(SAMPLES / '7-10/number_7.png', more / 'seven.png')
    before = synced(alice, bob)
    alice.follow_job('import.folder', path=str(more))
    after = synced(alice, bob)
    assert len(after.files) == 5
    alice.undo()
    state = synced(alice, bob)
    assert not state.diff(before) and pid in state.properties
    alice.redo()
    assert not synced(alice, bob).diff(after)


def test_the_files_of_an_undone_import_are_left_out_and_said(alice, bob, synced, tmp_path):
    """They are deleted files (layout, Files): a scan leaves them out and says so, an erase lets
    them be imported again."""
    more = tmp_path / 'more'
    more.mkdir()
    shutil.copy(SAMPLES / '7-10/number_7.png', more / 'seven.png')
    before = synced(alice, bob)
    assert not alice.follow_job('import.folder', path=str(more))['detail']
    alice.undo()
    assert '1 files left out' in alice.follow_job('import.folder', path=str(more))['detail']
    assert synced(alice, bob).files == before.files
    alice.run('data.eraseDeleted')
    alice.follow_job('import.folder', path=str(more))
    assert len(synced(alice, bob).files) == 5


def test_another_folder_after_an_undone_first_import(new_client, users, images, tmp_path):
    """The first import of a project took the wrong folder."""
    client = new_client(users('carol'))
    pid = client.post('/create_project', {'name': 'first', 'path': str(tmp_path / 'first')}, project=False)['id']
    client.open(pid)
    client.follow_job('import.folder', path=str(images / 'a'))
    client.undo()
    client.follow_job('import.folder', path=str(images / 'a' / 'b'))
    client.reload()
    assert client.replica.files == {}   # its pictures are those of the undone import
    client.run('data.eraseDeleted')
    client.follow_job('import.folder', path=str(images / 'a' / 'b'))
    client.reload()
    assert sorted(p.rsplit('/', 1)[1] for f in client.replica.files.values() for p in f['paths']) == [
        'copy.png', 'four.png']

    client.undo()
    more = tmp_path / 'more'
    more.mkdir()
    shutil.copy(SAMPLES / '7-10/number_7.png', more / 'seven.png')
    client.follow_job('import.folder', path=str(more))   # other pictures: nothing in the way
    client.reload()
    assert [f['paths'] for f in client.replica.files.values()] == [[str(more / 'seven.png')]]


def test_an_instance_shows_the_files_that_are_left(alice, bob, synced):
    """The picture of `one.png` is also `a/b/copy.png`: when the first goes, its instance shows
    the other."""
    state = synced(alice, bob)
    cid = next(i for i, f in state.files.items() if len(f['paths']) == 2)
    iid = next(i for i, r in state.instances.items() if r['parents'] == cid)
    in_a = next(p for p, path in zip(state.files[cid]['path_ids'], state.files[cid]['paths']) if '/a/' in path)
    alice.remove(folders=[folder_named(state, 'a')])
    state = synced(alice, bob)
    assert [p.rsplit('/', 1)[1] for p in state.files[cid]['paths']] == ['one.png']
    assert state.instances[iid]['path_ids'] == state.files[cid]['path_ids'][0] != in_a


def test_a_folder_that_cannot_be_imported_is_refused(alice, images):
    for path in (str(images / 'nowhere'), str(images / 'one.png'), ''):
        with pytest.raises(RequestFailed) as refused:
            alice.start('import.folder', {'path': path})
        assert refused.value.status == 400
    with pytest.raises(RequestFailed) as refused:
        alice.start('import.resync', {'source_id': 99999})
    assert refused.value.status == 404
