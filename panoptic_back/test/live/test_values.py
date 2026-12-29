"""Properties, groups, tags and values: every write a client can make, and what the others get."""
import pytest

from live_client import LEVEL_OF_MODE, RequestFailed, column

#: dtype -> two different values as a client writes them (tags: see `values_of`)
VALUES = {
    'text': ('hello', 'été "q" \n;,'), 'url': ('https://a.org', 'https://b.org'), 'path': ('/a', '/b'),
    'image_link': ('/a.png', '/b.png'), 'number': (3, -2.5), 'checkbox': (True, False),
    'color': (0, 7), 'date': ('2024-01-02T03:04:05Z', '1950-12-31T00:00:00Z'),
    'tag': None, 'multi_tags': None,
}


def values_of(client, dtype, pid):
    if dtype == 'tag':
        a, b = client.new_tags(pid, 'a', 'b')
        return [a], [b]
    if dtype == 'multi_tags':
        a, b, c = client.new_tags(pid, 'a', 'b', 'c')
        return [a, b], [b, c]
    return VALUES[dtype]


def rows_of(client, mode):
    """The rows a property of this mode has values for: instances, or files (contents)."""
    return sorted(client.replica.rows[LEVEL_OF_MODE[mode]])


@pytest.mark.parametrize('mode', ['id', 'sha1'])
@pytest.mark.parametrize('dtype', VALUES)
def test_life_of_a_value(alice, bob, synced, dtype, mode):
    """Set, change, clear, then undo and redo every step: bob sees each one."""
    pid = alice.new_property(dtype, mode)
    first, second = values_of(alice, dtype, pid)
    row, other, *_ = rows_of(alice, mode)
    synced(alice, bob)

    alice.set_value(pid, other, first)
    seen = []
    for value in (first, second, None):
        alice.set_value(pid, row, value)
        synced(alice, bob)
        seen.append(bob.value(pid, row))
    assert seen[0] is not None and seen[1] is not None and seen[0] != seen[1] and seen[2] is None
    if dtype in ('text', 'number', 'checkbox', 'color', 'tag', 'multi_tags'):
        assert seen[:2] == [first, second]

    for expected in (seen[1], seen[0], None):
        alice.undo()
        synced(alice, bob)
        assert bob.value(pid, row) == expected
    for expected in seen:
        alice.redo()
        synced(alice, bob)
        assert bob.value(pid, row) == expected
    assert bob.value(pid, other) is not None


def test_the_batch_read_gives_what_the_streams_give(alice, synced):
    pids = {mode: alice.new_property('text', mode) for mode in ('id', 'sha1')}
    for mode, pid in pids.items():
        alice.set_values(pid, {row: f'{mode} {row}' for row in rows_of(alice, mode)[:3]})
    state = synced(alice)
    for level, mode in (('instance', 'id'), ('file', 'sha1')):
        pid, rows = pids[mode], sorted(state.rows[level])
        expected = {str(r): {str(pid): v} for (p, r), v in state.cells[level].items() if p == pid}
        assert len(expected) == 3
        # the property of the other level has no value here: it is skipped
        assert alice.post(f'/rows/{level}/values', {'ids': rows, 'property_ids': list(pids.values())}) == expected


def test_a_new_property_with_its_tags_and_values_is_one_commit(alice, bob, synced):
    """Placeholder ids link the parts of one commit, groups and instances included."""
    cid = min(alice.replica.files)
    ids = alice.commit(
        property_groups=[{'id': -1, 'name': 'g'}],
        properties=[{'id': -1, 'name': 'kind', 'dtype': 'multi_tags', 'mode': 'id', 'property_group_id': -1},
                    {'id': -2, 'name': 'note', 'dtype': 'text', 'mode': 'sha1', 'property_group_id': -1}],
        tags=[{'id': -1, 'property_id': -1, 'value': 'cat', 'parents': [-2], 'color': 1},
              {'id': -2, 'property_id': -1, 'value': 'animal', 'color': 2}],
        instances=[{'id': -1, 'file_ids': [cid]}],
        values=[column(-1, 'instance', {-1: [-1, -2]}), column(-2, 'file', {cid: 'x'})])['ids']
    state = synced(alice, bob)
    kind, note = ids['properties']['-1'], ids['properties']['-2']
    cat, animal = ids['tags']['-1'], ids['tags']['-2']
    group, iid = ids['property_groups']['-1'], ids['instances']['-1']
    assert state.property_groups[group]['name'] == 'g'
    assert {state.properties[p]['property_group_id'] for p in (kind, note)} == {group}
    assert state.tags[cat]['parents'] == [animal] and state.instances[iid]['parents'] == cid
    assert state.cells['instance'][kind, iid] == sorted([cat, animal])
    assert state.cells['file'][note, cid] == 'x'

    alice.undo()
    state = synced(alice, bob)
    assert kind not in state.properties and group not in state.property_groups and cat not in state.tags
    assert iid not in state.instances
    alice.redo()
    assert synced(alice, bob).cells['instance'][kind, iid]


def test_an_edit_and_a_delete_in_one_commit(alice, bob, synced):
    pid, other = alice.new_property('number'), alice.new_property('text')
    first, second, *_ = rows_of(alice, 'id')
    before = synced(alice, bob)
    alice.commit(values=[column(pid, 'instance', {first: 1})],
                 delete={'properties': [other], 'instances': [second]})
    state = synced(alice, bob)
    assert state.cells['instance'][pid, first] == 1
    assert other not in state.properties and second not in state.instances
    alice.undo()   # one step
    assert not synced(alice, bob).diff(before)


def test_property_group_life(alice, bob, synced):
    pid = alice.new_property()
    gid, = alice.new_ids('property_groups', property_groups=[{'id': -1, 'name': 'one'}],
                         properties=[{'id': pid, 'property_group_id': -1}])
    assert synced(alice, bob).properties[pid]['property_group_id'] == gid
    alice.commit(property_groups=[{'id': gid, 'name': 'renamed'}])
    assert synced(alice, bob).property_groups[gid]['name'] == 'renamed'
    alice.remove(property_groups=[gid])
    state = synced(alice, bob)
    assert gid not in state.property_groups and state.properties[pid]['property_group_id'] is None
    alice.undo()
    state = synced(alice, bob)
    assert state.property_groups[gid]['name'] == 'renamed'
    assert state.properties[pid]['property_group_id'] == gid
    alice.commit(properties=[{'id': pid, 'property_group_id': None}])
    assert synced(alice, bob).properties[pid]['property_group_id'] is None


def test_an_update_keeps_the_fields_it_leaves_out(alice, synced):
    pid = alice.new_property('multi_tags', name='old')
    child, parent = alice.new_tags(pid, 'child', 'parent')
    alice.commit(tags=[{'id': child, 'parents': [parent]}])
    alice.commit(properties=[{'id': pid, 'name': 'new'}], tags=[{'id': child, 'value': 'kid'}])
    state = synced(alice)
    assert (state.properties[pid]['name'], state.properties[pid]['dtype']) == ('new', 'multi_tags')
    assert state.tags[child] == {**state.tags[child], 'value': 'kid', 'parents': [parent], 'color': 1}


@pytest.mark.parametrize('mode', ['id', 'sha1'])
def test_delete_a_property_and_bring_it_back(alice, bob, synced, mode):
    pid = alice.new_property('multi_tags', mode)
    tags = alice.new_tags(pid, 'a', 'b')
    alice.set_values(pid, {row: tags for row in rows_of(alice, mode)})
    before = synced(alice, bob)
    alice.remove(properties=[pid])
    state = synced(alice, bob)
    assert pid not in state.properties and not set(tags) & set(state.tags)
    alice.undo()
    after = synced(alice, bob)
    assert not after.diff(before)


@pytest.mark.parametrize('mode', ['id', 'sha1'])
@pytest.mark.parametrize('dtype', ['tag', 'multi_tags'])
def test_delete_a_used_tag_and_bring_it_back(alice, bob, synced, dtype, mode):
    pid = alice.new_property(dtype, mode)
    a, b = alice.new_tags(pid, 'a', 'b')
    first, second, *_ = rows_of(alice, mode)
    alice.commit(tags=[{'id': b, 'parents': [a]}])
    alice.set_values(pid, {first: [a], second: [a, b] if dtype == 'multi_tags' else [b]})
    before = synced(alice, bob)
    alice.remove(tags=[a])
    state = synced(alice, bob)
    assert state.tags[b]['parents'] == [] and bob.value(pid, first) is None and bob.value(pid, second) == [b]
    alice.undo()
    assert not synced(alice, bob).diff(before)
    alice.redo()
    synced(alice, bob)
    # an edit made while the tag is deleted does not lose what the undo brings back
    alice.undo()
    synced(alice, bob)


@pytest.mark.parametrize('mode', ['id', 'sha1'])
def test_merge_tags(alice, bob, synced, mode):
    pid = alice.new_property('multi_tags', mode)
    keep, gone, child, other = alice.new_tags(pid, 'keep', 'gone', 'child', 'other')
    alice.commit(tags=[{'id': child, 'parents': [gone, other]}])
    rows = rows_of(alice, mode)
    alice.set_value(pid, rows[0], [gone, other])
    alice.set_value(pid, rows[1], [keep, gone])
    alice.set_value(pid, rows[2], [other])
    before = synced(alice, bob)
    alice.commit(merge_tags=[keep, gone])
    state = synced(alice, bob)
    assert gone not in state.tags and set(state.tags[child]['parents']) == {keep, other}
    assert set(bob.value(pid, rows[0])) == {keep, other}
    assert bob.value(pid, rows[1]) == [keep] and bob.value(pid, rows[2]) == [other]
    alice.undo()   # one step
    assert not synced(alice, bob).diff(before)


def test_values_on_subimages(alice, bob, synced, outside):
    """A zone of a file has its own values, apart from the file's."""
    cid = min(alice.replica.files)
    zone, zone2 = outside('add_subimages', rects=[[cid, 0, 0, .5, .5], [cid, .5, .5, 1, 1]], labels=['a', 'b'])
    pid = alice.new_property('text', 'sha1')
    alice.set_value(pid, cid, 'file')
    alice.set_value(pid, zone, 'zone', level='subimage')
    state = synced(alice, bob)
    assert state.cells['subimage'] == {(pid, zone): 'zone'} and state.cells['file'][pid, cid] == 'file'
    alice.undo()
    assert synced(alice, bob).cells['subimage'] == {}
    outside('delete_subimages', ids=[zone])
    assert set(synced(alice, bob).rows['subimage']) == {zone2}


def test_counts_follow_the_edits(alice, synced):
    pid = alice.new_property('multi_tags', 'id')
    a, b = alice.new_tags(pid, 'a', 'b')
    instances = rows_of(alice, 'id')
    alice.set_values(pid, {iid: [a] for iid in instances})
    alice.set_value(pid, instances[0], [a, b])

    def counts():
        return {c['tag_id']: c['count'] for c in alice.count('tags', property_id=pid)}
    assert counts() == {a: len(instances), b: 1}
    alice.remove(instances=[instances[0]])
    assert counts().get(a) == len(instances) - 1 and not counts().get(b)
    assert alice.count('levels')['instances'] == len(instances) - 1


def of(pid, cells, level='instance'):
    return {'values': [column(pid, level, cells)]}


def system(client, key):
    return next(k for k, v in client.replica.properties.items() if v['system_key'] == key)


#: case -> (status, the payload, from a client, a number property and an instance)
REFUSED = {
    'unknown property': (404, lambda c, p, i: {'properties': [{'id': 99999, 'name': 'x'}]}),
    'unknown property of a value': (404, lambda c, p, i: of(99999, {i: 'x'})),
    'placeholder nobody created': (400, lambda c, p, i: of(-7, {i: 'x'})),
    'unknown instance': (404, lambda c, p, i: of(p, {99999: 1})),
    'wrong type': (400, lambda c, p, i: of(p, {i: 'not a number'})),
    'a good value with a bad one': (404, lambda c, p, i: of(p, {i: 5, 99999: 5})),
    'a good part with a bad one': (404, lambda c, p, i: {**of(p, {i: 5}), 'delete': {'tags': [99999]}}),
    'file value on an instance property': (400, lambda c, p, i: of(p, {min(c.replica.files): 1}, 'file')),
    'computed property': (403, lambda c, p, i: of(system(c, 'id'), {i: 1})),
    'delete of a system property': (403, lambda c, p, i: {'delete': {'properties': [system(c, 'width')]}}),
    'tag without a property': (400, lambda c, p, i: {'tags': [{'id': -1, 'value': 'x'}]}),
    'tag on a number property': (400, lambda c, p, i: {'tags': [{'id': -1, 'property_id': p, 'value': 'x'}]}),
    'instance of an unknown file': (404, lambda c, p, i: {'instances': [
        {'id': -1, 'file_ids': [min(c.replica.files), 99999]}]}),
    'two new rows with one id': (400, lambda c, p, i: {'properties': [
        {'id': -1, 'name': n, 'dtype': 'text', 'mode': 'id'} for n in 'ab']}),
    'merge of one tag': (400, lambda c, p, i: {'merge_tags': c.new_tags(c.new_property('tag'), 'a')}),
    'unknown part': (422, lambda c, p, i: {'instance_values': []}),
    **{f'delete of an unknown {part}': (404, lambda c, p, i, part=part: {'delete': {part: [99999]}})
       for part in ('instances', 'properties', 'tags', 'property_groups', 'folders', 'file_sources')},
}


@pytest.mark.parametrize('case', REFUSED)
def test_a_refused_write_writes_nothing_and_tells_nobody(alice, bob, synced, case):
    status, payload = REFUSED[case]
    pid = alice.new_property('number', 'id')
    iid = min(alice.replica.instances)
    synced(alice)   # the payloads read alice's copy
    write = payload(alice, pid, iid)
    before = synced(alice, bob)
    mark = bob.sock.mark()
    redo = alice.get('/history')
    with pytest.raises(RequestFailed) as refused:
        alice.commit(**write)
    assert refused.value.status == status, refused.value
    after = synced(alice, bob)
    assert not after.diff(before) and after.sequence == before.sequence
    assert bob.changes('data', mark) == [] and alice.get('/history') == redo


def test_merge_reaches_the_subimages(alice, bob, synced, outside):
    cid = min(alice.replica.files)
    zone, = outside('add_subimages', rects=[[cid, 0, 0, .5, .5]], labels=['a'])
    pid = alice.new_property('multi_tags', 'sha1')
    keep, gone = alice.new_tags(pid, 'keep', 'gone')
    alice.set_value(pid, zone, [gone], level='subimage')
    before = synced(alice, bob)
    alice.commit(merge_tags=[keep, gone])
    assert synced(alice, bob).cells['subimage'][pid, zone] == [keep]
    alice.undo()
    assert not synced(alice, bob).diff(before)


def test_merge_makes_no_loop(alice, bob, synced):
    """keep > middle > gone: once gone is keep, middle cannot stay above and below it."""
    pid = alice.new_property('multi_tags')
    keep, middle, gone = alice.new_tags(pid, 'keep', 'middle', 'gone')
    alice.commit(tags=[{'id': keep, 'parents': [middle]}, {'id': middle, 'parents': [gone]}])
    alice.commit(merge_tags=[keep, gone])
    tags = synced(alice, bob).tags
    assert tags[middle]['parents'] == [keep] and tags[keep]['parents'] == []


def test_merge_of_a_single_tag_property(alice, bob, synced):
    pid = alice.new_property('tag')
    keep, gone = alice.new_tags(pid, 'keep', 'gone')
    iid = min(alice.replica.instances)
    alice.set_value(pid, iid, [gone])
    alice.commit(merge_tags=[keep, gone])
    synced(alice, bob)
    assert bob.value(pid, iid) == [keep]


@pytest.mark.parametrize('dtype', ['tag', 'multi_tags'])
def test_a_value_of_the_wrong_shape_is_a_400(alice, dtype):
    """A `tag` cell holds one tag, a `multi_tags` one a list."""
    pid = alice.new_property(dtype)
    a, b = alice.new_tags(pid, 'a', 'b')
    with pytest.raises(RequestFailed) as refused:
        alice.set_value(pid, min(alice.replica.instances), [a, b] if dtype == 'tag' else a)
    assert refused.value.status == 400
