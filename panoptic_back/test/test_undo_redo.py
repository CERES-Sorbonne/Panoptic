"""Undo and redo over HTTP, by user.

The stack semantics themselves (LIFO per author, a new edit ends an undone branch, no-op
writes make no commit, groups) are tested on the data.db writer in `test/datadb/`.
"""
import pytest

from route_client import ProjectClient, column


@pytest.fixture
def project(tmp_path):
    from panoptic.core.project.project import Project
    p = Project(tmp_path / 'proj')
    p.start()
    _one_instance(p)
    yield p
    p.close()


def _one_instance(project):
    """Instance 1 under one imported file: data.db writes values of alive instances only.
    Written by the system (no author), so it is on nobody's undo stack."""
    from panoptic.core.databases.datadb.models import File, Folder, Instance, UpsertCommit
    sid = project.ensure_local_file_source()
    folder, file, inst = (project.allocate_folders(1), project.allocate_files(1),
                          project.allocate_instances(1))
    assert inst == 1
    commit = UpsertCommit()
    commit.folders[folder] = Folder(id=folder, source_id=sid, path='/imgs', name='imgs', parent=None)
    commit.files[file] = File(id=file, name='a.png', folder_id=folder, sha1='a' * 40)
    commit.instances[inst] = Instance(id=inst, file_id=file, sha1='a' * 40)
    project.apply_upsert_commit('import', commit)


@pytest.fixture
def alice(project):
    return ProjectClient(project, user='alice')


@pytest.fixture
def bob(project):
    return ProjectClient(project, user='bob')


def _stacks(client, scope='own') -> tuple[int, int]:
    history = client.ok('GET', '/history', params={'scope': scope})
    return len(history['undo']), len(history['redo'])


def test_undo_redo_and_history(alice, bob):
    pid = alice.new_property('note')
    alice.write('instance', pid, {1: 'a'})
    alice.write('instance', pid, {1: 'b'})
    assert _stacks(alice) == (3, 0)                   # property + 2 values
    undone = alice.ok('POST', '/undo')
    assert (undone['author'], undone['active']) == ('alice', 0)
    assert _stacks(alice) == (2, 1) and alice.column('instance', pid) == {1: 'a'}
    assert alice.ok('POST', '/redo')['id'] == undone['id']
    assert _stacks(alice) == (3, 0) and alice.column('instance', pid) == {1: 'b'}
    # another user has nothing of their own, on either stack
    assert _stacks(bob) == (0, 0)
    bob.refused(400, 'POST', '/undo')
    bob.refused(400, 'POST', '/redo')


def test_a_new_edit_clears_the_redo_stack(alice):
    pid = alice.new_property('note')
    alice.write('instance', pid, {1: 'a'})
    alice.ok('POST', '/undo')
    assert _stacks(alice) == (1, 1)
    alice.write('instance', pid, {1: 'c'})
    assert _stacks(alice) == (2, 0)
    alice.refused(400, 'POST', '/redo')


def test_scope_all_shows_other_authors(alice, bob):
    pid = alice.new_property('note')
    alice.write('instance', pid, {1: 'a'})
    bob.write('instance', pid, {1: 'b'})
    assert _stacks(alice) == (2, 0)                   # the property + their value
    # everyone's list adds bob's value and the authorless commits the project writes at
    # creation (the system properties) and at import, which belong to no user's stack
    everyone = alice.ok('GET', '/history', params={'scope': 'all'})
    assert [(e['source'], e['own']) for e in everyone['undo']] == [
        ('system', False), ('import', False), ('ui', True), ('ui', True), ('ui', False)]


def test_repeated_identical_write_is_its_own_history_step(alice):
    pid = alice.new_property('note')
    alice.write('instance', pid, {1: 'same'})
    before, _ = _stacks(alice)
    alice.write('instance', pid, {1: 'same'})
    # intent, not diff: the second write asserts the value, so it outlives an undo of the first
    assert _stacks(alice) == (before + 1, 0)


def test_any_commit_is_switched_by_its_id(alice, bob):
    pid = alice.new_property('note')
    done = alice.write('instance', pid, {1: 'a'})
    bob.ok('POST', '/set_commit_active', json={'id': done['commit_id'], 'active': False})
    assert alice.column('instance', pid) == {}
    assert {c['id']: c['active'] for c in alice.ok('GET', '/commits')}[done['commit_id']] == 0
    bob.ok('POST', '/set_commit_active', json={'id': done['commit_id'], 'active': True})
    assert alice.column('instance', pid) == {1: 'a'}


def test_undo_waits_for_the_change_being_written(project, alice):
    """The last change of a user is a job still writing: its undo is refused, not given to the one
    before it."""
    from panoptic.core.project.write_group import write_group
    pid = alice.new_property('note')
    with write_group(author='alice'):
        project.commit({'values': [column('instance', pid, {1: 'a'})]}, author='alice')
        alice.refused(409, 'POST', '/undo')
        project.commit({'values': [column('instance', pid, {1: 'b'})]}, author='alice')
    alice.ok('POST', '/undo')                         # both, one step
    assert alice.column('instance', pid) == {}
