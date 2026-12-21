"""API adapter, read side: the API shapes, the delta rules, commits and history, no undone
value or dead tag served, file mode refused."""
import json
import re
from datetime import datetime

import msgspec
import orjson
import pytest

from layout3_harness import SHA, make_api, set_values
from panoptic.core.databases.data.models import Sha1Value, UpsertCommit
from panoptic.core.databases.layout3 import codec
from panoptic.core.databases.layout3.adapter import CommitCounts, FileModeError, commit_timestamp, local_datetime
from panoptic.core.databases.layout3.errors import WriteError
from panoptic.core.databases.layout3.schema import write_transaction

TS_RE = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}')


@pytest.fixture
def api(tmp_path):
    x = make_api(tmp_path / 'data.db')
    yield x
    x.conn.close()


def js(v):
    """A value as the route encodes it (orjson: no spaces)."""
    return json.dumps(v, separators=(',', ':'))


def wire(obj):
    """What the route sends: msgspec JSON, decoded back."""
    return json.loads(msgspec.json.encode(obj))


# ---------------------------------------------------------------------------------------------
# schema shapes

def test_properties_keep_v2_modes_and_tag_list_ids(api):
    props = {p.id: p for p in api.a.get_properties()}
    assert props[api.S['name']].mode == 'file' and props[api.S['folder']].mode == 'sha1'
    assert props[api.S['width']].mode == 'sha1' and props[api.S['id']].mode == 'id'
    assert all(props[pid].tag_list_id is None for pid in api.S.values())
    assert all(props[pid].tag_list_id == pid for pid in api.P.values())   # v2: own id
    assert props[api.P['date']].mode == 'sha1' and props[api.P['num']].mode == 'id'
    row = wire(props[api.P['num']])               # GET /property: positional array
    assert len(row) == 10 and row[0] == api.P['num'] and row[-1] == 1 and isinstance(row[8], int)


def test_tags_list_id_is_the_owning_property(api):
    tags = {t.id: t for t in api.a.get_tags()}
    assert tags[api.T['a']].list_id == api.P['tags'] and tags[api.T['m1']].list_id == api.P['mono']
    assert tags[api.T['b']].parents == [api.T['a']]
    assert len(wire(tags[api.T['a']])) == 7
    assert [t.id for t in api.a.get_tags(list_id=api.P['mono'])] == [api.T['m1'], api.T['m2']]


def test_init_state_in_one_snapshot(api):
    api.conn.execute("UPDATE file_sources SET metadata = ? WHERE id = 1",
                     (json.dumps({'k': 1, 'sync_status': {'status': 'success'}}),))
    state = wire(api.a.init_state())
    assert set(state) == {'file_sources', 'folders', 'properties', 'property_groups', 'tags', 'sequence'}
    assert state['sequence'] == api.a.reader.sequence()
    assert state['file_sources'] == [{'id': 1, 'dtype': 'local', 'name': 'loc', 'root_url': '/data/photos',
                                      'metadata': {'k': 1}, 'sync_status': {'status': 'success'}}]
    assert state['folders'] == [
        {'id': 1, 'source_id': 1, 'path': '/data/photos', 'name': 'photos', 'parent': None},
        {'id': 2, 'source_id': 1, 'path': '/data/photos/sub', 'name': 'sub', 'parent': 1}]
    assert 'commit_id' not in state['properties'][0] and 'operation' not in state['tags'][0]


# ---------------------------------------------------------------------------------------------
# values

def test_value_types_at_the_api(api):
    P, T = api.P, api.T
    set_values(api, iv=[(P['num'], 1, 2.5), (P['cb'], 1, True), (P['cb'], 2, False),
                        (P['tags'], 1, [T['b'], T['a']]), (P['text'], 2, '')],
               sv=[(P['date'], SHA[0], '2024-09-01T00:00:00Z'), (P['mono'], SHA[1], [T['m2']])])
    got = api.a.instance_values([1, 2, 3], list(P.values()))
    assert got[1] == {P['num']: 2.5, P['cb']: True, P['tags']: sorted([T['a'], T['b']]),
                      P['date']: '2024-09-01T00:00:00.000Z'}
    assert got[2] == {P['cb']: False, P['text']: '', P['mono']: [T['m2']]}
    assert 3 not in got


def test_image_values_reach_every_instance_of_the_image(api):
    api.conn.execute("INSERT INTO instances (id, key, sequence) VALUES (9, 'c', 1)")
    api.conn.execute("INSERT INTO instance_files VALUES (9, 0, 1, 1)")
    set_values(api, sv=[(api.P['date'], SHA[0], '2024-01-01')])
    ids, values = api.a.get_full_column(api.P['date'], 'sha1', None)
    assert ids == [1, 9] and values == ['2024-01-01T00:00:00.000Z'] * 2
    assert api.a.get_values_for_instances([9], api.P['date'], 'sha1', None) == {9: '2024-01-01T00:00:00.000Z'}
    lines = [wire(x) for x in api.a.column_lines(api.P['date'])]
    assert lines[0]['instance_values'] == [{'property_id': api.P['date'], 'ids': [1, 9],
                                            'values': ['"2024-01-01T00:00:00.000Z"'] * 2}]
    assert lines[0]['state']['max_instance_value'] == 2


def test_system_values(api):
    S = api.S
    api.conn.execute("UPDATE files SET created_at = 1714744807250 WHERE id = 1")
    api.conn.execute("INSERT INTO instances (id, key, sequence) VALUES (9, 'c', 1)")
    api.conn.execute("INSERT INTO instance_files VALUES (9, 0, 2, NULL)")
    api.w.apply_upsert_commit('import', UpsertCommit(sha1_values={S['width']: [
        Sha1Value(property_id=S['width'], sha1=SHA[0], value=640)]}))
    ids = [1, 2, 9]
    v = {key: api.a.get_values_for_instances(ids, S[key], 'id', key) for key in S}
    assert v['id'] == {1: 1, 2: 2, 9: 9}
    assert v['sha1'] == {1: SHA[0], 2: SHA[1], 9: SHA[1]}
    assert v['file_id'] == {1: 1, 2: 2, 9: None}
    assert v['folder'] == {1: 1, 2: 2} and v['name'] == {1: 'f1.jpg', 2: 'f2.jpg'}
    assert v['path'] == {1: '/data/photos/f1.jpg', 2: '/data/photos/sub/f2.jpg'}
    assert v['created_at'] == {1: local_datetime(1714744807250), 2: None}    # 0 is unknown
    assert v['width'] == {1: 640}
    created = [wire(x) for x in api.a.column_lines(S['created_at'])][0]['instance_values'][0]
    assert created['ids'] == [1, 2, 3, 4]                # file-sourced: instances with a file
    assert re.fullmatch(r'"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.250000"', created['values'][0])
    files = {f.id: f for f in api.a.get_files()}
    assert (files[1].width, files[1].height, files[1].sha1) == (640, None, SHA[0])
    assert api.a.get_full_column(S['folder'], 'sha1', 'folder') == ([1, 2, 3, 4, 9], [1, 2, 1, 2, None])


def test_v2_read_bugs_are_not_copied(api):
    """/instances/column served undone values and dangling tag ids."""
    P = api.P
    set_values(api, iv=[(P['num'], 1, 5)])
    api.w.undo('alice')
    assert list(api.a.column_lines(P['num'])) == []
    c = api.w.upsert({'tags': [{'id': -1, 'property_id': P['tags'], 'value': 'late'}]}, author='bob')
    late = c['tags'][0]['id']
    set_values(api, iv=[(P['tags'], 1, [late])], author='carol')
    tag_commit = max(x.id for x in api.a.get_commits() if x.author == 'bob')
    api.w.set_commit_active(tag_commit, False)        # the tag's creation undone
    assert list(api.a.column_lines(P['tags'])) == []
    assert api.a.instance_values([1], [P['tags']]) == {}


def test_value_rows_in_v2_structs(api):
    P, T = api.P, api.T
    set_values(api, iv=[(P['num'], 1, 1), (P['tags'], 2, [T['a']])], sv=[(P['mono'], SHA[2], [T['m1']])])
    assert [(v.property_id, v.instance_id, v.value, v.operation) for v in api.a.get_instance_values()] == \
        [(P['num'], 1, 1, 1)]                          # tag cells are tag rows, as in v2
    assert [(v.instance_id, v.tag_id) for v in api.a.get_instance_tag_values(property_id=P['tags'])] == [(2, T['a'])]
    assert [(v.sha1, v.tag_id) for v in api.a.get_sha1_tag_values(operation=1)] == [(SHA[2], T['m1'])]
    assert api.a.get_sha1_tag_values(operation=-1) == []
    assert api.a.get_sha1_values() == [] and api.a.get_file_values() == []
    assert api.a.count_instance_values() == 1 and api.a.count_file_values() == 0


def test_filters_push_down(api):
    assert [i.id for i in api.a.get_instances(file_id=[2, 3])] == [2, 3]
    assert [i.sha1 for i in api.a.get_instances(id=1)] == [SHA[0]]
    assert [f.id for f in api.a.get_files(folder_id=[2])] == [2, 4]
    assert [p.id for p in api.a.get_properties(id=[api.P['num'], 999])] == [api.P['num']]
    assert [f.id for f in api.a.get_folders(source_id=1, parent=None)] == [1]


def test_file_mode_is_refused(api):
    with pytest.raises(FileModeError):
        api.a.get_values_for_instances([1], api.P['text'], 'file', None)
    with pytest.raises(FileModeError):
        api.a.get_full_column(api.P['text'], 'file', None)
    # the system file-sourced properties are not file-mode properties
    assert api.a.get_values_for_instances([1], api.S['name'], 'file', 'name') == {1: 'f1.jpg'}


# ---------------------------------------------------------------------------------------------
# delta

def delta(api, since, **kw):
    return wire(api.a.delta_result(since, **kw))


def test_delta_scalar_delete_is_an_empty_entry_whatever_the_filters(api):
    P = api.P
    set_values(api, iv=[(P['num'], 1, 1), (P['text'], 1, 'x')], sv=[(P['date'], SHA[0], '2024-01-01')])
    s = api.a.reader.sequence()
    set_values(api, iv=[(P['num'], 1, None)], sv=[(P['date'], SHA[0], None)])
    d = delta(api, s, full_prop_ids=[P['text']])
    assert d['chunk']['empty_instance_values'] == [{'property_id': P['num'], 'instance_id': 1}]
    assert d['chunk']['empty_image_values'] == [{'property_id': P['date'], 'sha1': SHA[0]}]
    assert 'instance_values' not in d and d['state']['max_sequence'] == s + 1


def test_delta_deleted_then_set_again_is_an_upsert(api):
    P = api.P
    set_values(api, iv=[(P['num'], 1, 1)])
    s = api.a.reader.sequence()
    set_values(api, iv=[(P['num'], 1, None)])
    set_values(api, iv=[(P['num'], 1, 3)])
    d = delta(api, s)
    assert d.get('chunk') is None
    assert d['instance_values'] == [{'property_id': P['num'], 'ids': [1], 'values': ['3']}]


def test_delta_tag_cells_are_sent_whole_and_unfiltered(api):
    P, T = api.P, api.T
    set_values(api, iv=[(P['tags'], 1, [T['a'], T['b']]), (P['tags'], 2, [T['a']])],
               sv=[(P['mono'], SHA[0], [T['m1']])])
    s = api.a.reader.sequence()
    set_values(api, iv=[(P['tags'], 1, [T['b']]), (P['tags'], 2, [])], sv=[(P['mono'], SHA[0], None)])
    d = delta(api, s, full_prop_ids=[P['num']])
    cols = {c['property_id']: dict(zip(c['ids'], c['values'])) for c in d['instance_values']}
    assert cols == {P['tags']: {1: js([T['b']]), 2: 'null'}}
    assert d['image_values'] == [{'property_id': P['mono'], 'sha1s': [SHA[0]], 'values': ['null']}]
    assert d.get('chunk') is None                 # emptied tag cells are upserts of null


def test_delta_point_filter(api):
    P = api.P
    s = api.a.reader.sequence()
    set_values(api, iv=[(P['num'], 1, 1), (P['num'], 2, 2), (P['text'], 1, 'x')])
    d = delta(api, s, point_prop_ids=[P['num']], instance_ids=[2])
    assert d['instance_values'] == [{'property_id': P['num'], 'ids': [2], 'values': ['2']}]


def test_delta_property_delete_and_undo(api):
    P, T = api.P, api.T
    set_values(api, iv=[(P['tags'], 1, [T['a']]), (P['num'], 1, 1)])
    s = api.a.reader.sequence()
    api.w.delete({'empty_properties': [P['tags']]}, author='alice')
    d = delta(api, s)
    assert d['chunk'] == {'empty_properties': [P['tags']], 'empty_tags': sorted([T['a'], T['b']])}
    assert 'instance_values' not in d             # the dead property's values are not sent
    s = api.a.reader.sequence()
    api.w.undo('alice')
    d = delta(api, s)
    assert [p['id'] for p in d['chunk']['properties']] == [P['tags']]
    assert sorted(t['id'] for t in d['chunk']['tags']) == sorted([T['a'], T['b']])
    assert d['instance_values'] == [{'property_id': P['tags'], 'ids': [1], 'values': [js([T['a']])]}]


def test_delta_tag_delete_and_undo(api):
    P, T = api.P, api.T
    set_values(api, iv=[(P['tags'], 1, [T['a'], T['b']])])
    s = api.a.reader.sequence()
    api.w.delete({'empty_tags': [T['a']]}, author='alice')
    d = delta(api, s)
    assert d['chunk'] == {'empty_tags': [T['a']]}   # the front scrubs the tag from its cells
    s = api.a.reader.sequence()
    api.w.undo('alice')
    d = delta(api, s)
    # a back, and b: its parent link was hidden while a was dead
    assert [t['id'] for t in d['chunk']['tags']] == [T['a'], T['b']]
    assert d['instance_values'] == [{'property_id': P['tags'], 'ids': [1],
                                     'values': [js(sorted([T['a'], T['b']]))]}]


def test_delta_group_delete_and_schema_upserts(api):
    g = api.w.allocate('property_groups', 1)[0]
    api.w.upsert({'property_groups': [{'id': g, 'name': 'G'}]}, author='alice')
    s = api.a.reader.sequence()
    api.w.upsert({'properties': [{'id': api.P['num'], 'name': 'renamed'}]}, author='alice')
    api.w.delete({'empty_property_groups': [g]}, author='alice')
    d = delta(api, s)
    assert d['chunk']['empty_property_groups'] == [g]
    assert [(p['id'], p['name']) for p in d['chunk']['properties']] == [(api.P['num'], 'renamed')]


def test_a_deleted_group_is_hidden_from_its_properties_and_back_on_undo(api):
    """A reference to a deleted schema row reads as absent; the row keeps it, so the undo of
    the delete brings the link back, in reads and in the delta (layout §3 notes, references)."""
    g = api.w.allocate('property_groups', 1)[0]
    api.w.upsert({'property_groups': [{'id': g, 'name': 'G'}],
                  'properties': [{'id': api.P['num'], 'property_group_id': g}]}, author='alice')
    group_of = lambda: {p.id: p.property_group_id for p in api.a.get_properties()}[api.P['num']]
    assert group_of() == g
    api.w.delete({'empty_property_groups': [g]}, author='alice')
    assert group_of() is None and api.a.reader.property(api.P['num'])['property_group_id'] is None
    # an update from a caller that saw no group keeps the hidden one
    api.w.upsert({'properties': [{'id': api.P['num'], 'name': 'renamed'}]}, author='bob')
    # ... but no write points a property at a dead group
    with pytest.raises(WriteError):
        api.w.upsert({'properties': [{'id': api.P['text'], 'property_group_id': g}]}, author='bob')
    s = api.a.reader.sequence()
    api.w.undo('alice')
    assert group_of() == g
    d = delta(api, s)
    assert [(p['id'], p['property_group_id']) for p in d['chunk']['properties']] == [(api.P['num'], g)]


def test_a_deleted_parent_tag_is_hidden_from_its_children_and_back_on_undo(api):
    T = api.T
    parents_of_b = lambda: {t.id: t.parents for t in api.a.get_tags()}[T['b']]
    assert parents_of_b() == [T['a']]
    api.w.delete({'empty_tags': [T['a']]}, author='alice')
    assert parents_of_b() == []
    # an update of the child that names no parent keeps the hidden one
    api.w.upsert({'tags': [{'id': T['b'], 'value': 'b2', 'parents': []}]}, author='bob')
    # ... but no write gives a tag a dead parent
    with pytest.raises(WriteError):
        api.w.upsert({'tags': [{'id': -1, 'property_id': api.P['tags'], 'value': 'c',
                                'parents': [T['a']]}]}, author='bob')
    s = api.a.reader.sequence()
    api.w.undo('alice')
    assert parents_of_b() == [T['a']]
    d = delta(api, s)
    assert {t['id']: t['parents'] for t in d['chunk']['tags']} == {T['a']: [], T['b']: [T['a']]}


def test_delta_sequence_moves_past_a_window_with_nothing_to_send(api):
    s = api.a.reader.sequence()
    with write_transaction(api.conn):             # takes a sequence, stamps no row
        pass
    d = delta(api, s)
    assert d['state']['max_sequence'] == s + 1 and d.get('chunk') is None


def test_delta_instances(api):
    api.w.apply_upsert_commit('import', UpsertCommit(sha1_values={api.S['width']: [
        Sha1Value(property_id=api.S['width'], sha1=SHA[1], value=800)]}))
    s = api.a.reader.sequence()
    with write_transaction(api.conn) as (cur, seq):
        cur.execute("INSERT INTO instances (id, key, sequence) VALUES (9, '9', ?)", (seq,))
        cur.execute("INSERT INTO instance_files VALUES (9, 0, 2, 2)")
    d = delta(api, s)
    assert d['chunk']['instances'] == [{
        'id': 9, 'sha1': SHA[1], 'name': 'f2.jpg', 'ahash': '', 'width': 800, 'height': 0,
        'url': 'f2.jpg', 'folder_id': 2, 'file_id': 2, 'extension': 'jpg', 'properties': {}}]


def test_get_delta_raw_dict_has_v2_delete_rows(api):
    set_values(api, iv=[(api.P['num'], 1, 1)])
    s = api.a.reader.sequence()
    set_values(api, iv=[(api.P['num'], 1, None)])
    raw = api.a.get_delta(s)
    assert set(raw) == {'instances', 'empty_instances', 'files', 'folders', 'properties', 'property_groups', 'tags',
                        'instance_values', 'image_values', 'file_values', 'sequence'}
    assert [(v.property_id, v.instance_id, v.operation) for v in raw['instance_values']] == \
        [(api.P['num'], 1, -1)]


# ---------------------------------------------------------------------------------------------
# commits, history

def test_commit_shapes_and_timestamps(api):
    set_values(api, iv=[(api.P['num'], 1, 1)])
    commits = api.a.commits()
    assert [c['id'] for c in commits] == sorted((c['id'] for c in commits), reverse=True)
    assert 0 not in [c['id'] for c in commits]
    top = commits[0]
    assert set(top) == {'id', 'group_id', 'source', 'timestamp', 'active', 'author'}
    assert top['group_id'] == top['id'] and top['author'] == 'alice' and top['active'] == 1
    assert TS_RE.fullmatch(top['timestamp'])
    ms = api.conn.execute("SELECT timestamp FROM commits WHERE id = ?", (top['id'],)).fetchone()[0]
    assert top['timestamp'] == commit_timestamp(ms)
    assert local_datetime(ms) == datetime.fromtimestamp(ms // 1000).replace(microsecond=ms % 1000 * 1000)
    assert commit_timestamp(1_700_000_000_000).endswith('.000000')   # always 6 decimals
    assert [c.id for c in api.a.get_commits(limit=2, offset=1)] == [c['id'] for c in commits[1:3]]
    assert api.a.get_commits(group_id=top['id'])[0].id == top['id']


def test_history_counts_and_scopes(api):
    P, T = api.P, api.T
    set_values(api, iv=[(P['num'], 1, 1), (P['tags'], 1, [T['a'], T['b']])], sv=[(P['mono'], SHA[0], [T['m1']])])
    set_values(api, iv=[(P['num'], 2, 2)], author='bob')
    api.w.undo('bob')
    h = api.a.history('alice')
    entry = h['undo'][-1]
    assert set(entry) == {'id', 'timestamp', 'author', 'source', 'own', 'tags', 'values'}
    assert (entry['tags'], entry['values'], entry['own']) == (3, 1, True)   # mono tags count as tags
    assert h['redo'] == []
    everyone = api.a.history('alice', scope='all')
    assert [e['author'] for e in everyone['redo']] == ['bob'] and everyone['redo'][0]['own'] is False
    assert {e['author'] for e in everyone['undo']} == {None, 'setup', 'alice'}
    api.conn.execute("UPDATE commits SET undoable = 0 WHERE id = ?", (entry['id'],))
    assert entry['id'] not in [e['id'] for e in api.a.history('alice')['undo']]


def test_history_counts_are_kept_per_commit_until_cleared(api):
    P, T = api.P, api.T
    set_values(api, iv=[(P['num'], 1, 1), (P['tags'], 1, [T['a'], T['b']])])
    cid = api.a.history('alice')['undo'][-1]['id']
    counts, loads = CommitCounts(), []

    def load(ids):
        loads.append(list(ids))
        return api.a.commit_counts(ids)

    assert api.a.get_commit_stats([cid], counts) == api.a.get_commit_stats([cid])
    assert counts.get([cid], load) and loads == []          # counted once, then kept
    api.conn.execute("DELETE FROM entity_log WHERE commit_id = ? AND table_id IN (4, 5)", (cid,))
    counts.clear()                                           # what an erase or compaction does
    assert api.a.get_commit_stats([cid], counts)[cid] == {'tags': 0, 'values': 1}

    stale = CommitCounts()                                   # a count read before a clear is not kept
    stale.get([cid], lambda ids: (stale.clear(), api.a.commit_counts(ids))[1])
    assert stale.get([cid], load) and loads == [[cid]]


# ---------------------------------------------------------------------------------------------
# images, paths, counts

def test_image_refs_and_local_paths(tmp_path):
    api = make_api(tmp_path / 'data.db')
    with write_transaction(api.conn) as (cur, seq):
        cur.execute("INSERT INTO file_sources (id, dtype, name, root_url, sequence) "
                    "VALUES (2, 'iiif', 'Manifest', 'https://ex.org/m.json', ?)", (seq,))
        cur.execute("INSERT INTO folders (id, source_id, parent, name, status, sequence) VALUES (3, 2, NULL, '', 0, ?)", (seq,))
        cur.execute("INSERT INTO contents (id, kind, hash, size, sequence) VALUES (5, 1, ?, 0, ?)", (codec.hash_from_hex(SHA[4]), seq))
        cur.execute("INSERT INTO files (id, folder_id, content_id, name, size, mtime, created_at, status, sequence) "
                    "VALUES (5, 3, 5, 'https://ex.org/img/full/max/0/default.jpg', 0, 0, 0, 0, ?)", (seq,))
    cid = api.a.reader.content_ids(SHA[:5])
    assert api.a.resolve_image_ref(cid[SHA[1]]) == {'kind': 'local', 'path': '/data/photos/sub/f2.jpg'}
    assert api.a.resolve_image_ref(cid[SHA[4]]) == {'kind': 'iiif', 'url': 'https://ex.org/img/full/max/0/default.jpg',
                                                    'source_id': 2}
    assert api.a.resolve_image_ref(999) is None
    assert api.a.get_file_path(cid[SHA[4]]) is None
    assert api.a.get_local_paths() == {cid[SHA[0]]: '/data/photos/f1.jpg', cid[SHA[1]]: '/data/photos/sub/f2.jpg',
                                       cid[SHA[2]]: '/data/photos/f3.jpg', cid[SHA[3]]: '/data/photos/sub/f4.jpg'}
    assert [f.name for f in api.a.get_folders() if f.id == 3] == ['Manifest']
    assert api.a.count_image_files() == 5  # file 5 (IIIF) has no instance and still counts
    api.conn.close()


def test_tag_and_folder_counts(api):
    P, T = api.P, api.T
    api.conn.execute("INSERT INTO instances (id, key, sequence) VALUES (9, 'c', 1)")
    api.conn.execute("INSERT INTO instance_files VALUES (9, 0, 2, 4)")
    set_values(api, iv=[(P['tags'], 1, [T['a'], T['b']]), (P['tags'], 2, [T['a']])],
               sv=[(P['mono'], SHA[0], [T['m1']]), (P['mono'], SHA[1], [T['m1']])])
    counts = {c['tag_id']: c for c in api.a.get_tag_counts()}
    assert counts[T['a']] == {'tag_id': T['a'], 'instance_count': 2, 'sha1_count': 0}
    assert counts[T['m1']] == {'tag_id': T['m1'], 'instance_count': 0, 'sha1_count': 2}
    assert [c['tag_id'] for c in api.a.get_tag_counts(property_id=P['mono'])] == [T['m1']]
    assert api.a.count_instances_per_tag() == {T['a']: 2, T['b']: 1}
    assert api.a.count_instances_per_folder() == {1: 5, 2: 3}


def test_route_payloads_encode_like_today(api):
    """`_dumps`-style values and the NDJSON lines of /instances/base."""
    set_values(api, iv=[(api.P['text'], 1, 'é "q"')])
    lines = list(api.a.instances_base_lines(batch_size=3))
    assert lines[0] == {'ids': [1, 2, 3], 'sha1s': SHA[:3], 'file_ids': [1, 2, 3], 'total': 4}
    assert lines[1] == {'ids': [4], 'sha1s': [SHA[3]], 'file_ids': [4]}
    col = wire(next(api.a.column_lines(api.P['text'])))
    assert json.loads(col['instance_values'][0]['values'][0]) == 'é "q"'
    body = orjson.dumps(api.a.instance_values([1], [api.P['text']]), option=orjson.OPT_NON_STR_KEYS)
    assert json.loads(body) == {'1': {str(api.P['text']): 'é "q"'}}


def test_all_rows_fast_paths_match_the_filtered_reads(api):
    """`/rows/{level}/base` reads every row by plain scans: same rows as asking for each id."""
    from panoptic.core.databases.layout3 import file_reads
    api.conn.execute("INSERT INTO instances (id, key, sequence) VALUES (9, 'c', 1)")
    api.conn.execute("INSERT INTO instance_files VALUES (9, 0, 2, 4)")
    api.conn.execute("INSERT INTO instance_files VALUES (9, 1, 1, 1)")   # a multi-image instance
    api.conn.execute("UPDATE instances SET deleted = 1 WHERE id = 3")    # a dead one, list kept
    alive = [r[0] for r in api.conn.execute("SELECT id FROM instances WHERE deleted = 0")]
    every = file_reads.instance_rows(api.a)
    assert every == file_reads.instance_rows(api.a, alive)
    assert 3 not in every['ids'] and every['file_counts'][every['ids'].index(9)] == 2
    roots = [r[0] for r in api.conn.execute(
        "SELECT id FROM contents WHERE hash IS NOT NULL AND deleted = 0")]
    assert file_reads.file_rows(api.a) == file_reads.file_rows(api.a, roots)
