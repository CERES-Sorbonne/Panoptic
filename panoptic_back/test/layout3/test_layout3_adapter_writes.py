"""Layout 3 API adapter, write side: today's payloads and commit structs written through the
step 3 writer, read back through the adapter (layout3_plan.md step 5)."""
import pytest

from layout3_harness import SHA, make_api, set_values
from panoptic.core.databases.data.models import (
    Commit, DataCommit, DeleteCommit, File, FileValue, InstanceValue, Property, Sha1Value, Tag,
    UpsertCommit,
)
from panoptic.core.databases.layout3.adapter import FileModeError
from panoptic.core.databases.layout3.adapter_writes import StructuralWriteError
from panoptic.core.databases.layout3.writer import WriteError


@pytest.fixture
def api(tmp_path):
    x = make_api(tmp_path / 'data.db')
    yield x
    x.conn.close()


def cell(api, pid, iid):
    return api.a.instance_values([iid], [pid]).get(iid, {}).get(pid)


def unchanged(api, fn, error):
    """`fn` is refused with `error` and writes nothing."""
    before = api.a.reader.sequence()
    with pytest.raises(error):
        fn()
    assert api.a.reader.sequence() == before


# ---------------------------------------------------------------------------------------------
# /commit/upsert

def test_new_property_tags_and_values_in_one_request(api):
    resp = api.w.upsert({
        'properties': [{'id': -1, 'name': 'kw', 'type': 'multi_tags', 'mode': 'sha1'}],
        'tags': [{'id': -7, 'property_id': -1, 'value': 'animal', 'color': 3},
                 {'id': -8, 'property_id': -1, 'value': 'cat', 'parents': [-7]}],
        'image_values': [{'property_id': -1, 'sha1': SHA[1], 'value': [-8, -7]}],
    }, author='alice')
    (p,) = resp['properties']
    animal, cat = resp['tags']
    assert p['id'] > 0 and (p['dtype'], p['mode'], p['name']) == ('multi_tags', 'sha1', 'kw')
    assert animal == {'id': animal['id'], 'list_id': p['id'], 'value': 'animal', 'parents': [], 'color': 3}
    assert cat['parents'] == [animal['id']] and cat['color'] == -1
    assert cell(api, p['id'], 2) == sorted([animal['id'], cat['id']])
    assert resp['property_groups'] == []
    # the property got its own tag list, served under the property's id
    assert api.a.get_properties(id=p['id'])[0].tag_list_id == p['id']


def test_a_tag_cell_keeps_the_highest_tag(api):
    P, T = api.P, api.T
    set_values(api, sv=[(P['mono'], SHA[0], [T['m2'], T['m1']])])
    assert cell(api, P['mono'], 1) == [max(T['m1'], T['m2'])]
    resp = api.w.upsert({
        'tags': [{'id': -2, 'property_id': P['mono'], 'value': 'n1'},
                 {'id': -1, 'property_id': P['mono'], 'value': 'n2'}],
        'image_values': [{'property_id': P['mono'], 'sha1': SHA[1], 'value': [T['m2'], -2, -1]}],
    }, author='alice')
    n1, n2 = (t['id'] for t in resp['tags'])
    assert n2 > n1 and cell(api, P['mono'], 2) == [n2]     # new tags rank above, last created highest
    set_values(api, sv=[(P['mono'], SHA[1], T['m1'])])     # a bare id is accepted
    assert cell(api, P['mono'], 2) == [T['m1']]


def test_images_are_named_by_sha1(api):
    set_values(api, sv=[(api.P['date'], SHA[3].upper(), '2024-02-02')])
    assert cell(api, api.P['date'], 4) == '2024-02-02T00:00:00.000Z'
    unchanged(api, lambda: set_values(api, sv=[(api.P['date'], 'f' * 40, '2024-01-01')]), WriteError)
    unchanged(api, lambda: set_values(api, sv=[(api.P['date'], 'zz', '2024-01-01')]), ValueError)


def test_empty_values_are_kept_and_null_deletes(api):
    P = api.P
    set_values(api, iv=[(P['text'], 1, ''), (P['cb'], 1, False), (P['num'], 1, 0), (P['tags'], 1, [])])
    assert api.a.instance_values([1], list(P.values())) == {1: {P['text']: '', P['cb']: False, P['num']: 0}}
    set_values(api, iv=[(P['text'], 1, None), (P['cb'], 1, None), (P['num'], 1, None)])
    assert api.a.instance_values([1], list(P.values())) == {}


def test_multi_tags_given_a_bare_id(api):
    set_values(api, iv=[(api.P['tags'], 3, api.T['b'])])
    assert cell(api, api.P['tags'], 3) == [api.T['b']]


def test_property_updates(api):
    P = api.P
    api.w.upsert({'properties': [{'id': P['text'], 'name': 'renamed', 'mode': 'id'}]}, author='a')
    assert api.a.get_properties(id=P['text'])[0].name == 'renamed'
    unchanged(api, lambda: api.w.upsert({'properties': [{'id': P['text'], 'type': 'number'}]}), WriteError)
    unchanged(api, lambda: api.w.upsert({'properties': [{'id': P['text'], 'mode': 'sha1'}]}), WriteError)
    # tag <-> multi_tags is allowed; the cells keep their tags (one, the highest, as a tag)
    set_values(api, iv=[(P['tags'], 1, [api.T['a'], api.T['b']])])
    api.w.upsert({'properties': [{'id': P['tags'], 'type': 'tag'}]}, author='a')
    p = api.a.get_properties(id=P['tags'])[0]
    assert (p.dtype, p.tag_list_id) == ('tag', P['tags'])
    assert cell(api, P['tags'], 1) == [max(api.T['a'], api.T['b'])]


def test_refusals(api):
    P, S = api.P, api.S
    unchanged(api, lambda: api.w.upsert({'properties': [{'id': -1, 'name': 'f', 'type': 'text', 'mode': 'file'}]}),
              FileModeError)
    unchanged(api, lambda: api.w.upsert({'file_values': [{'property_id': P['text'], 'file_id': 1, 'value': 'x'}]}),
              FileModeError)
    unchanged(api, lambda: set_values(api, iv=[(S['name'], 1, 'x.jpg')]), WriteError)      # computed
    unchanged(api, lambda: set_values(api, sv=[(P['num'], SHA[0], 1)]), WriteError)        # wrong mode
    unchanged(api, lambda: set_values(api, iv=[(P['num'], 1, 'abc')]), ValueError)         # wrong type
    unchanged(api, lambda: set_values(api, iv=[(999, 1, 1)]), WriteError)                  # no such property
    unchanged(api, lambda: api.w.upsert({'instances': [{'id': 9}]}), StructuralWriteError)
    # a refused request writes none of its other changes either
    unchanged(api, lambda: set_values(api, iv=[(P['num'], 1, 1), (P['num'], 2, 'abc')]), ValueError)
    assert cell(api, P['num'], 1) is None


def test_stored_image_system_values(api):
    S = api.S
    api.w.upsert({'image_values': [{'property_id': S['width'], 'sha1': SHA[0], 'value': 640}]}, author='scan')
    assert api.a.get_values_for_instances([1], S['width'], 'sha1', 'width') == {1: 640}


# ---------------------------------------------------------------------------------------------
# /allocate, /commit/delete, undo

def test_allocate_then_write_with_the_reserved_ids(api):
    (g,) = api.w.allocate('property_groups', 1)
    t1, t2 = api.w.allocate('tags', 2)
    assert t2 == t1 + 1 and t1 > max(api.T.values())
    resp = api.w.upsert({'property_groups': [{'id': g, 'name': 'G'}],
                         'tags': [{'id': t2, 'property_id': api.P['tags'], 'value': 'pos'}],
                         'properties': [{'id': api.P['num'], 'property_group_id': g}]}, author='a')
    assert resp['property_groups'] == [{'id': g, 'name': 'G'}] and resp['tags'][0]['id'] == t2
    assert api.a.get_properties(id=api.P['num'])[0].property_group_id == g
    with pytest.raises(WriteError):
        api.w.allocate('commits', 1)          # structural tables are allocatable since step 4


def test_property_delete_takes_its_tag_list_and_undo_restores_it(api):
    P, T = api.P, api.T
    set_values(api, iv=[(P['tags'], 1, [T['a']])])
    lists_before = set(api.a.reader.tag_lists())
    assert api.w.delete({'empty_properties': [P['tags']]}, author='alice') == {'ok': True, 'reload': False}
    assert P['tags'] not in {p.id for p in api.a.get_properties()}
    assert api.a.get_tags(list_id=P['tags']) == [] and api.a.instance_values([1], [P['tags']]) == {}
    assert len(api.a.reader.tag_lists()) == len(lists_before) - 1
    undone = api.w.undo('alice')
    assert isinstance(undone, Commit) and undone.author == 'alice' and undone.active == 0
    assert set(api.a.reader.tag_lists()) == lists_before
    assert {t.id for t in api.a.get_tags(list_id=P['tags'])} == {T['a'], T['b']}
    assert cell(api, P['tags'], 1) == [T['a']]
    redone = api.w.redo('alice')
    assert redone.id == undone.id and redone.active == 1
    assert api.w.undo('nobody') is None


def test_tag_and_group_deletes(api):
    P, T = api.P, api.T
    set_values(api, iv=[(P['tags'], 1, [T['a'], T['b']])])
    api.w.delete({'empty_tags': [T['a']]}, author='a')
    assert cell(api, P['tags'], 1) == [T['b']]
    assert api.a.get_tags(id=T['b'])[0].parents == []        # a dead parent is hidden (§4 A)
    (g,) = api.w.allocate('property_groups', 1)
    api.w.upsert({'property_groups': [{'id': g, 'name': 'G'}]}, author='a')
    api.w.delete({'empty_property_groups': [g], 'empty_instance_values': [[P['tags'], 1]]}, author='a')
    assert api.a.get_property_groups() == []
    assert cell(api, P['tags'], 1) == [T['b']]               # empty_*_values are ignored, as today
    assert api.w.delete({}, author='a') == {'ok': True, 'reload': False}


# ---------------------------------------------------------------------------------------------
# commit structs (plugins, importer, tag merge)

def test_data_commit_with_operations(api):
    P, T = api.P, api.T
    (pid,) = api.w.allocate('properties', 1)
    (tid,) = api.w.allocate('tags', 1)
    c = api.w.apply_commit('plugin', DataCommit(
        properties=[Property(id=pid, dtype='tag', mode='id', name='plug', access='write', operation=1)],
        tags=[Tag(id=tid, list_id=pid, value='t', color=2, parents=[], operation=1),
              Tag(id=T['b'], operation=-1)],
        instance_values=[InstanceValue(property_id=pid, instance_id=2, value=[tid]),
                         InstanceValue(property_id=P['num'], instance_id=2, value=7)],
        sha1_values=[Sha1Value(property_id=P['date'], sha1=SHA[1], value='2020-05-05')],
    ), author='plugin-x')
    assert isinstance(c, Commit) and (c.source, c.author, c.group_id) == ('plugin', 'plugin-x', c.id)
    assert api.a.instance_values([2], [pid, P['num'], P['date']]) == {
        2: {pid: [tid], P['num']: 7, P['date']: '2020-05-05T00:00:00.000Z'}}
    assert T['b'] not in {t.id for t in api.a.get_tags()}
    # an update rewrites the given fields; a second commit grouped with the first
    c2 = api.w.apply_commit('plugin', DataCommit(
        properties=[Property(id=pid, name='plug2', access='write', operation=0)]), group_id=c.id)
    assert api.a.get_properties(id=pid)[0].name == 'plug2' and c2.group_id == c.id
    assert api.w.apply_commit('plugin', DataCommit()) is None
    with pytest.raises(FileModeError):
        api.w.apply_commit('plugin', DataCommit(file_values=[FileValue(property_id=P['text'], file_id=1, value='x')]))


def test_upsert_and_delete_commits(api):
    P = api.P
    c = api.w.apply_upsert_commit('import', UpsertCommit(
        instance_values={P['text']: [InstanceValue(property_id=P['text'], instance_id=i, value=f'v{i}')
                                     for i in (1, 2)]}), author='importer')
    assert c.source == 'import' and cell(api, P['text'], 2) == 'v2'
    d = api.w.apply_delete_commit('ui', DeleteCommit(properties={P['text']}), author='bob')
    assert d.author == 'bob' and P['text'] not in {p.id for p in api.a.get_properties()}
    # structural parts are written since step 4 (test_layout3_adapter_structure.py)
    api.w.apply_upsert_commit('import', UpsertCommit(files={1: File(id=1, name='x', folder_id=1, sha1=SHA[0])}))
    assert api.a.get_files(id=1)[0].name == 'x'


def test_system_property_keeps_its_layout3_mode(api):
    """A system property re-sent by `_ensure_system_properties` with its v2 mode changes nothing."""
    before = api.a.reader.sequence()
    sp = api.a.get_properties(id=api.S['name'])[0]
    assert sp.mode == 'file'
    api.w.apply_upsert_commit('system', UpsertCommit(properties={sp.id: sp}))
    assert api.a.reader.sequence() == before          # nothing changed: no commit
    assert api.a.reader.property(sp.id)['mode'] == 'instance'
