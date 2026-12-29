"""API adapter, write side: `ApiWriter.commit` (the payload of `POST /commit`, its rules) and the
commit structs of the plugins, read back through the adapter."""
import pytest

from datadb_harness import SHA, make_api, set_values
from panoptic.core.databases.datadb.models import (
    Commit, DataCommit, DeleteCommit, File, FileValue, InstanceValue, Property, Sha1Value, Tag,
    UpsertCommit,
)
from panoptic_datadb.adapter import FileModeError
from panoptic_datadb.errors import NotFoundError, ReadOnlyError, WriteError


@pytest.fixture
def api(tmp_path):
    x = make_api(tmp_path / 'data.db')
    yield x
    x.conn.close()


def cell(api, pid, iid):
    return api.a.instance_values([iid], [pid]).get(iid, {}).get(pid)


def refused(api, payload, error=WriteError, match=None):
    """The commit is refused with `error` and writes nothing."""
    before = (api.a.reader.sequence(), len(api.a.get_commits()))
    with pytest.raises(error, match=match) as e:
        api.w.commit(payload, author='alice')
    if error is WriteError:   # a WriteError proper: the others have their own answer
        assert not isinstance(e.value, (NotFoundError, ReadOnlyError))
    assert (api.a.reader.sequence(), len(api.a.get_commits())) == before


def column(pid, cells, level='instance'):
    return {'property_id': pid, 'level': level, 'ids': list(cells), 'values': list(cells.values())}


# ---------------------------------------------------------------------------------------------
# commit: rows and values

def test_everything_new_in_one_commit(api):
    """New rows are named by negative ids all over the payload; the answer maps them."""
    r = api.w.commit({
        'property_groups': [{'id': -1, 'name': 'G'}],
        'properties': [{'id': -1, 'name': 'kw', 'dtype': 'multi_tags', 'mode': 'id', 'property_group_id': -1}],
        'tags': [{'id': -8, 'property_id': -1, 'value': 'cat', 'parents': [-7]},
                 {'id': -7, 'property_id': -1, 'value': 'animal', 'color': 3}],
        'instances': [{'id': -1, 'file_ids': [3, 1, 3]}],
        'values': [column(-1, {-1: [-8, -7], 2: [-8]}), column(api.P['num'], {-1: 4})],
    }, author='alice')
    ids = r['ids']
    pid, gid, iid = ids['properties'][-1], ids['property_groups'][-1], ids['instances'][-1]
    animal, cat = ids['tags'][-7], ids['tags'][-8]
    assert r['sequence'] == api.a.reader.sequence()
    commit = api.a.get_commit_by_id(r['commit_id'])
    assert (commit.source, commit.author) == ('ui', 'alice')
    prop = api.a.get_properties(id=pid)[0]
    assert (prop.name, prop.dtype, prop.mode, prop.property_group_id) == ('kw', 'multi_tags', 'id', gid)
    tags = {t.id: t for t in api.a.get_tags(list_id=pid)}
    assert (tags[cat].parents, tags[cat].color, tags[animal].color) == ([animal], -1, 3)
    # the cover is the first file, each file once
    assert [f for f, _p in api.a.reader.instances(ids=[iid])[0]['contents']] == [3, 1]
    assert cell(api, pid, iid) == sorted([animal, cat]) and cell(api, pid, 2) == [cat]
    assert cell(api, api.P['num'], iid) == 4
    api.w.undo('alice')
    assert api.a.get_instances(id=iid) == [] and api.a.get_properties(id=pid) == []


def test_a_refused_commit_gives_its_ids_back(api):
    new = {'properties': [{'id': -1, 'name': 'n', 'dtype': 'text', 'mode': 'id'}]}
    before = api.conn.execute("SELECT * FROM sqlite_sequence ORDER BY 1").fetchall()
    refused(api, {**new, 'values': [column(-1, {1: 'x', 999: 'y'})]}, NotFoundError)
    assert api.conn.execute("SELECT * FROM sqlite_sequence ORDER BY 1").fetchall() == before


def test_an_empty_commit_writes_nothing(api):
    before = api.a.reader.sequence()
    r = api.w.commit({'tags': [], 'delete': {'tags': []}}, author='alice')
    assert r['commit_id'] is None and r['sequence'] == before == api.a.reader.sequence()


def test_values_of_the_two_levels(api):
    P, T = api.P, api.T
    api.w.commit({'values': [column(P['tags'], {3: [T['b']]}), column(P['mono'], {1: T['m2']}, 'file'),
                             column(P['date'], {4: '2024-02-02'}, 'file')]}, author='alice')
    assert cell(api, P['tags'], 3) == [T['b']] and cell(api, P['mono'], 1) == [T['m2']]
    assert cell(api, P['date'], 4) == '2024-02-02T00:00:00.000Z'


def test_empty_values_are_kept_and_null_deletes(api):
    P = api.P
    set_values(api, iv=[(P['text'], 1, ''), (P['cb'], 1, False), (P['num'], 1, 0), (P['tags'], 1, [])])
    assert api.a.instance_values([1], list(P.values())) == {1: {P['text']: '', P['cb']: False, P['num']: 0}}
    set_values(api, iv=[(P['text'], 1, None), (P['cb'], 1, None), (P['num'], 1, None)])
    assert api.a.instance_values([1], list(P.values())) == {}


def test_value_refusals(api):
    P, S, T = api.P, api.S, api.T
    one = lambda pid, row, value, level='instance': {'values': [column(pid, {row: value}, level)]}
    refused(api, one(S['name'], 1, 'x.jpg'), ReadOnlyError)                 # computed
    refused(api, one(S['width'], 1, 640, 'file'), ReadOnlyError)            # the scan's
    refused(api, one(P['num'], 1, 1, 'file'))                               # not its level
    refused(api, one(P['date'], 1, '2024-01-01'))
    refused(api, one(P['num'], 1, 'abc'), ValueError)                       # not its type
    refused(api, one(P['mono'], 1, [T['m1'], T['m2']], 'file'), ValueError)   # one tag per cell
    refused(api, one(P['tags'], 1, T['a']), ValueError)                     # a list of tags
    refused(api, one(P['tags'], 1, [T['m1']]), ValueError)                              # a tag of another property
    refused(api, one(P['tags'], 1, [-1]))                                   # no such new tag
    refused(api, one(999, 1, 1), NotFoundError)
    refused(api, one(P['num'], 999, 1), NotFoundError)
    refused(api, one(P['date'], 999, '2024-01-01', 'file'), NotFoundError)
    refused(api, one(P['num'], -1, 1))                                      # no such new instance
    refused(api, {'values': [{'property_id': P['num'], 'level': 'instance', 'ids': [1, 2], 'values': [1]}]})
    refused(api, {'values': [column(P['num'], {1: 1, 2: 'abc'})]}, ValueError)
    assert cell(api, P['num'], 1) is None                                   # nor its good cells
    refused(api, {'image_values': [1]}, match='unknown parts')


def test_property_and_group_updates(api):
    P = api.P
    gid = api.w.commit({'property_groups': [{'id': -1, 'name': 'G'}]})['ids']['property_groups'][-1]
    api.w.commit({'properties': [{'id': P['text'], 'name': 'renamed', 'dtype': 'text', 'mode': 'id',
                                  'property_group_id': gid}],
                  'property_groups': [{'id': gid, 'name': 'H'}]}, author='a')
    prop = api.a.get_properties(id=P['text'])[0]
    assert (prop.name, prop.property_group_id) == ('renamed', gid)
    assert api.a.get_property_groups(id=gid)[0].name == 'H'
    api.w.commit({'properties': [{'id': P['text'], 'name': 'again'}]}, author='a')
    assert api.a.get_properties(id=P['text'])[0].property_group_id == gid      # left out: kept
    api.w.commit({'properties': [{'id': P['text'], 'property_group_id': None}]}, author='a')
    prop = api.a.get_properties(id=P['text'])[0]
    assert (prop.name, prop.property_group_id) == ('again', None)              # null: out of its group
    for change in ({'dtype': 'number'}, {'mode': 'sha1'}):
        refused(api, {'properties': [{'id': P['text'], **change}]}, match='set once')
    refused(api, {'properties': [{'id': 999, 'name': 'x'}]}, NotFoundError)
    refused(api, {'properties': [{'id': api.S['name'], 'name': 'x'}]}, ReadOnlyError)
    refused(api, {'properties': [{'id': P['text'], 'property_group_id': 999}]}, NotFoundError)
    refused(api, {'property_groups': [{'id': 999, 'name': 'x'}]}, NotFoundError)


def test_new_rows_need_their_fields(api):
    prop = {'id': -1, 'name': 'n', 'dtype': 'text', 'mode': 'id'}
    for field in ('name', 'dtype', 'mode'):
        refused(api, {'properties': [{k: v for k, v in prop.items() if k != field}]}, match=field)
    refused(api, {'properties': [{**prop, 'dtype': 'weighted_multi_tags'}]}, match='dtype')
    refused(api, {'properties': [{**prop, 'mode': 'file'}]}, match='mode')
    refused(api, {'properties': [prop, prop]}, match='same id')
    refused(api, {'property_groups': [{'id': -1}]}, match='name')
    refused(api, {'tags': [{'id': -1, 'value': 'x'}]}, match='property_id')
    refused(api, {'tags': [{'id': -1, 'property_id': api.P['tags']}]}, match='value')
    refused(api, {'tags': [{'id': -1, 'property_id': api.P['num'], 'value': 'x'}]}, match='no tags')


def test_tag_updates(api):
    P, T = api.P, api.T
    api.w.commit({'tags': [{'id': T['b'], 'value': 'b2'}]}, author='a')
    tag = api.a.get_tags(id=T['b'])[0]
    assert (tag.value, tag.color, tag.parents) == ('b2', 1, [T['a']])           # the rest is kept
    api.w.commit({'tags': [{'id': T['b'], 'parents': [], 'color': 5}]}, author='a')
    tag = api.a.get_tags(id=T['b'])[0]
    assert (tag.value, tag.color, tag.parents) == ('b2', 5, [])
    refused(api, {'tags': [{'id': T['b'], 'property_id': P['mono']}]}, match='set once')
    refused(api, {'tags': [{'id': T['b'], 'parents': [T['m1']]}]}, match='another property')
    refused(api, {'tags': [{'id': T['b'], 'parents': [999]}]}, NotFoundError)
    refused(api, {'tags': [{'id': 999, 'value': 'x'}]}, NotFoundError)
    refused(api, {'tags': [{'id': T['a'], 'parents': [T['a']]}]})                # its own parent


def test_instances_are_created_from_files(api):
    refused(api, {'instances': [{'id': 1, 'file_ids': [2]}]}, match='does not change')
    refused(api, {'instances': [{'id': -1, 'file_ids': []}]}, match='at least one')
    refused(api, {'instances': [{'id': -1, 'file_ids': [999]}]}, NotFoundError)


# ---------------------------------------------------------------------------------------------
# commit: deletes

def test_property_delete_takes_its_tag_list_and_undo_restores_it(api):
    P, T = api.P, api.T
    set_values(api, iv=[(P['tags'], 1, [T['a']])])
    lists_before = set(api.a.reader.tag_lists())
    api.w.commit({'delete': {'properties': [P['tags']]}}, author='alice')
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
    api.w.commit({'delete': {'tags': [T['a']]}}, author='a')
    assert cell(api, P['tags'], 1) == [T['b']]
    assert api.a.get_tags(id=T['b'])[0].parents == []        # a dead parent is hidden (§4 A)
    g = api.w.commit({'property_groups': [{'id': -1, 'name': 'G'}]}, author='a')['ids']['property_groups'][-1]
    # a cleared cell goes in the same commit
    api.w.commit({'delete': {'property_groups': [g]}, 'values': [column(P['tags'], {1: None})]}, author='a')
    assert api.a.get_property_groups() == [] and cell(api, P['tags'], 1) is None
    api.w.undo('a')
    assert len(api.a.get_property_groups()) == 1 and cell(api, P['tags'], 1) == [T['b']]


def test_delete_of_every_instance(api):
    api.w.commit({'delete': {'instances': 'all'}}, author='a')
    assert api.a.get_instances() == []
    assert api.w.commit({'delete': {'instances': 'all'}}, author='a')['commit_id'] is None
    api.w.undo('a')
    assert len(api.a.get_instances()) == 4


def test_delete_refusals(api):
    for part in ('instances', 'properties', 'tags', 'property_groups', 'folders', 'file_sources'):
        refused(api, {'delete': {part: [999]}}, NotFoundError)
        refused(api, {'delete': {part: [-1]}}, match='rows that exist')
    refused(api, {'delete': {'instances': [1, 999]}}, NotFoundError)       # all of it or nothing
    refused(api, {'delete': {'properties': [api.S['name']]}}, ReadOnlyError)
    refused(api, {'delete': {'commits': [1]}}, match='unknown parts')


def test_rows_of_a_read_only_property(api):
    """A user deletes a plugin's property with its tags, and changes nothing else of it."""
    pid, = api.w.allocate('properties', 1)
    tid, = api.w.allocate('tags', 1)
    api.w.apply_commit('plugin', DataCommit(
        properties=[Property(id=pid, dtype='multi_tags', mode='id', name='ro', access='read', operation=1)],
        tags=[Tag(id=tid, list_id=pid, value='t', color=1, parents=[], operation=1)]))
    refused(api, {'properties': [{'id': pid, 'name': 'x'}]}, ReadOnlyError)
    refused(api, {'tags': [{'id': -1, 'property_id': pid, 'value': 'x'}]}, ReadOnlyError)
    refused(api, {'tags': [{'id': tid, 'value': 'x'}]}, ReadOnlyError)
    refused(api, {'values': [column(pid, {1: [tid]})]}, ReadOnlyError)
    refused(api, {'delete': {'tags': [tid]}}, ReadOnlyError)
    api.w.commit({'delete': {'properties': [pid], 'tags': [tid]}}, author='a')
    assert api.a.get_properties(id=pid) == []


# ---------------------------------------------------------------------------------------------
# commit: merge

def test_merge_tags(api):
    P, T = api.P, api.T
    ids = api.w.commit({'tags': [{'id': -1, 'property_id': P['tags'], 'value': 'c', 'parents': [T['b']]},
                                 {'id': -2, 'property_id': P['tags'], 'value': 'p'},
                                 {'id': -3, 'property_id': P['tags'], 'value': 'd', 'parents': [-2]}]})['ids']['tags']
    c, p, d = ids[-1], ids[-2], ids[-3]
    set_values(api, iv=[(P['tags'], 1, [T['b'], d]), (P['tags'], 2, [T['b']]), (P['tags'], 3, [p])])
    api.w.commit({'merge_tags': [d, T['b']]}, author='alice')
    tags = {t.id: t.parents for t in api.a.get_tags(list_id=P['tags'])}
    assert tags == {T['a']: [], p: [], d: [p, T['a']], c: [d]}                 # the parents of both
    assert [cell(api, P['tags'], i) for i in (1, 2, 3)] == [[d], [d], [p]]
    api.w.undo('alice')
    assert [cell(api, P['tags'], i) for i in (1, 2, 3)] == [sorted([T['b'], d]), [T['b']], [p]]
    # the parent merged into its child: no loop
    api.w.commit({'merge_tags': [T['b'], T['a']]}, author='alice')
    assert {t.id: t.parents for t in api.a.get_tags(id=T['b'])} == {T['b']: []}


def test_merge_of_one_tag_cells(api):
    P, T = api.P, api.T
    set_values(api, sv=[(P['mono'], SHA[0], T['m1']), (P['mono'], SHA[1], T['m2'])])
    api.w.commit({'merge_tags': [T['m2'], T['m1']]}, author='alice')
    assert cell(api, P['mono'], 1) == cell(api, P['mono'], 2) == [T['m2']]


def test_merge_refusals(api):
    T = api.T
    refused(api, {'merge_tags': [T['a']]}, match='at least 2')
    refused(api, {'merge_tags': [T['a'], T['m1']]}, match='same property')
    refused(api, {'merge_tags': [T['a'], 999]}, NotFoundError)
    refused(api, {'merge_tags': [T['a'], T['b']], 'delete': {'tags': [T['m1']]}}, match='of its own')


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
    # structural parts: test_datadb_adapter_structure.py
    api.w.apply_upsert_commit('import', UpsertCommit(files={1: File(id=1, name='x', folder_id=1, sha1=SHA[0])}))
    assert api.a.get_files(id=1)[0].name == 'x'


def test_system_property_keeps_its_stored_mode(api):
    """A system property re-sent by `_ensure_system_properties` with its v2 mode changes nothing."""
    before = api.a.reader.sequence()
    sp = api.a.get_properties(id=api.S['name'])[0]
    assert sp.mode == 'file'
    api.w.apply_upsert_commit('system', UpsertCommit(properties={sp.id: sp}))
    assert api.a.reader.sequence() == before          # nothing changed: no commit
    assert api.a.reader.property(sp.id)['mode'] == 'instance'
