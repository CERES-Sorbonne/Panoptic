"""Read-only properties: a system property (`system_key`) and one its owner declared access='read'
are refused by `POST /commit` (403), whatever part of them it names; their owner writes them."""
import pytest

from panoptic.core.databases.datadb.models import Property, UpsertCommit
from panoptic.core.databases.datadb.system_properties import is_readonly
from panoptic.core.databases.entity_schema import OP_CREATE
from panoptic.core.project.project import Project
from route_client import ProjectClient, column


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / 'proj')
    p.start()
    yield p
    p.close()


@pytest.fixture
def client(project):
    return ProjectClient(project)


def _props(project) -> dict[str, Property]:
    return {p.name: p for p in project.get_properties()}


def _system_prop(project) -> Property:
    return next(p for p in project.get_properties() if p.system_key == 'width')


def _make_prop(project, name='mine', access='write') -> Property:
    pid = project.allocate_properties(1)
    if not isinstance(pid, int):
        pid = list(pid)[0]
    commit = UpsertCommit()
    commit.properties[pid] = Property(
        id=pid, dtype='text', mode='sha1', name=name, access=access,
        tag_list_id=pid, commit_id=0, operation=OP_CREATE,
    )
    project.apply_upsert_commit('plugin', commit)
    return next(p for p in project.get_properties() if p.id == pid)


# ---------------------------------------------------------------------------
# is_readonly
# ---------------------------------------------------------------------------

def test_is_readonly_flags():
    assert is_readonly(Property(id=1, system_key='width', access='read'))
    assert is_readonly(Property(id=1, system_key='width', access='write'))  # system wins
    assert is_readonly(Property(id=1, access='read'))
    assert not is_readonly(Property(id=1, access='write'))
    assert not is_readonly(Property(id=1))


# ---------------------------------------------------------------------------
# System properties
# ---------------------------------------------------------------------------

def test_system_properties_are_readonly(project):
    sys_props = [p for p in project.get_properties() if p.system_key]
    assert sys_props
    assert all(is_readonly(p) for p in sys_props)


def test_a_system_property_is_refused_by_every_part_of_a_commit(project, client):
    sp = _system_prop(project)
    sequence = project.get_sequence()
    for payload in ({'properties': [{'id': sp.id, 'name': 'hacked'}]},
                    {'properties': [{'id': -1, 'name': 'new', 'dtype': 'text', 'mode': 'id'},
                                    {'id': sp.id, 'name': 'hacked'}]},
                    {'tags': [{'id': -1, 'property_id': sp.id, 'value': 'nope'}]},
                    {'values': [column('file', sp.id, {1: 42})]},
                    {'delete': {'properties': [sp.id]}}):
        client.commit(403, **payload)
    assert project.get_sequence() == sequence and 'new' not in _props(project)
    assert _system_prop(project) == sp


# ---------------------------------------------------------------------------
# Plugin-declared read-only properties
# ---------------------------------------------------------------------------

def test_a_plugins_readonly_property_is_refused(project, client):
    prop = _make_prop(project, name='cluster', access='read')
    client.commit(403, properties=[{'id': prop.id, 'name': 'x'}])
    client.commit(403, values=[column('file', prop.id, {1: 'x'})])
    client.commit(403, values=[column('file', prop.id, {1: None})])   # nor cleared cell by cell


def test_a_plugins_readonly_property_can_be_deleted(project, client):
    """...but unlike a system property, the whole property can be deleted."""
    prop = _make_prop(project, name='cluster', access='read')
    client.commit(delete={'properties': [prop.id]})
    assert 'cluster' not in _props(project)


def test_plugin_can_still_write_its_readonly_property(project):
    """The rule is one of `/commit`, the write of a user: the owner keeps write access."""
    prop = _make_prop(project, name='cluster', access='read')
    commit = UpsertCommit()
    commit.properties[prop.id] = Property(
        id=prop.id, dtype='text', mode='sha1', name='cluster2', access='read',
        tag_list_id=prop.id, commit_id=0, operation=OP_CREATE,
    )
    project.apply_upsert_commit('plugin', commit)
    assert next(p for p in project.get_properties() if p.id == prop.id).name == 'cluster2'


def test_plugin_interface_add_property_readonly(project, client, tmp_path):
    from panoptic.core.plugin.plugin_interface import PluginProjectInterface

    iface = PluginProjectInterface(
        'test_plugin', tmp_path, project.data_db_path, project.media_db_path,
        project.project_db_path, project.task_manager, project.actions,
        lambda *_: None, lambda *_: None,
    )
    ro = iface.add_property('score', 'number', readonly=True)
    rw = iface.add_property('note', 'text')

    assert ro.access == 'read' and is_readonly(ro)
    assert rw.access == 'write' and not is_readonly(rw)
    stored = {p.id: p for p in project.get_properties()}
    assert stored[ro.id].name == 'score'
    assert stored[rw.id].name == 'note'

    client.commit(403, properties=[{'id': ro.id, 'name': 'x'}])


# ---------------------------------------------------------------------------
# Normal properties keep working
# ---------------------------------------------------------------------------

def test_partial_update_preserves_untouched_fields(project, client):
    prop = _make_prop(project, name='mine')
    client.commit(properties=[{'id': prop.id, 'name': 'renamed'}])
    after = next(p for p in project.get_properties() if p.id == prop.id)
    assert (after.name, after.dtype, after.mode, after.tag_list_id, after.access, after.system_key) == \
        ('renamed', prop.dtype, prop.mode, prop.tag_list_id, 'write', None)


# ---------------------------------------------------------------------------
# the tags of a read-only property
# ---------------------------------------------------------------------------

def test_tags_of_a_readonly_property_are_refused(project, client):
    from panoptic.core.databases.datadb.models import Tag
    pid = list(project.allocate_properties(2))[0]
    commit = UpsertCommit()
    commit.properties[pid] = Property(id=pid, dtype='multi_tags', mode='id', name='own', access='read',
                                      tag_list_id=pid, commit_id=0, operation=OP_CREATE)
    a, b = list(project.allocate_tags(2))
    for tid, name in ((a, 'a'), (b, 'b')):
        commit.tags[tid] = Tag(id=tid, list_id=pid, parents=[], value=name, color=1, commit_id=0,
                               operation=OP_CREATE)
    project.apply_upsert_commit('plugin', commit)
    sequence = project.get_sequence()
    client.commit(403, tags=[{'id': a, 'value': 'renamed'}])
    client.commit(403, delete={'tags': [a]})
    client.commit(403, merge_tags=[a, b])
    assert project.get_sequence() == sequence
    # deleting the property itself takes its tags, and stays allowed
    client.commit(delete={'properties': [pid], 'tags': [a, b]})
    assert pid not in {p.id for p in project.get_properties()}
