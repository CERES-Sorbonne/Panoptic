"""API adapter, read side: the API shapes, the delta rules, commits and history, no undone
value or dead tag served, file mode refused."""
import json
import re
from datetime import datetime

import msgspec
import pytest

from datadb_harness import SHA, make_api, set_values
from panoptic.core.databases.datadb import levels, state
from panoptic.core.databases.datadb.models import Sha1Value, UpsertCommit
from panoptic_datadb import codec
from panoptic_datadb.adapter import FileModeError, commit_timestamp, local_datetime
from panoptic.core.project.project_data import CommitCounts
from panoptic_datadb.errors import WriteError
from panoptic_datadb.schema import write_transaction

TS_RE = re.compile(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.\d{6}')


@pytest.fixture
def api(tmp_path):
    x = make_api(tmp_path / 'data.db')
    yield x
    x.conn.close()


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


def test_project_state(api):
    api.conn.execute("UPDATE file_sources SET metadata = ? WHERE id = 1",
                     (json.dumps({'k': 1, 'sync_status': {'status': 'success'}}),))
    got = wire(state.project_state(api.a))
    assert set(got) == {'file_sources', 'folders', 'properties', 'property_groups', 'tags', 'sequence'}
    assert got['sequence'] == api.a.reader.sequence()
    assert got['file_sources'] == [{'id': 1, 'dtype': 'local', 'name': 'loc', 'root_url': '/data/photos',
                                      'metadata': {'k': 1}, 'sync_status': {'status': 'success'}}]
    assert got['folders'] == [
        {'id': 1, 'source_id': 1, 'path': '/data/photos', 'name': 'photos', 'parent': None},
        {'id': 2, 'source_id': 1, 'path': '/data/photos/sub', 'name': 'sub', 'parent': 1}]
    assert 'commit_id' not in got['properties'][0] and 'operation' not in got['tags'][0]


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
    assert list(levels.rows_column_lines(api.a, 'file', api.P['date'])) == [
        {'property_id': api.P['date'], 'ids': [1], 'values': ['2024-01-01T00:00:00.000Z'], 'total': 1}]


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
    assert v['file_id'] == {1: 1, 2: 2, 9: 2}   # no path of its own: the first of its cover
    assert v['folder'] == {1: 1, 2: 2, 9: 2} and v['name'] == {1: 'f1.jpg', 2: 'f2.jpg', 9: 'f2.jpg'}
    assert v['path'] == {1: '/data/photos/f1.jpg', 2: '/data/photos/sub/f2.jpg', 9: '/data/photos/sub/f2.jpg'}
    assert v['created_at'] == {1: local_datetime(1714744807250), 2: None, 9: None}    # 0 is unknown
    assert v['width'] == {1: 640}
    created = wire(next(levels.rows_column_lines(api.a, 'instance', S['created_at'])))
    assert created['ids'][:4] == [1, 2, 3, 4]            # file-sourced: instances with a file
    assert re.fullmatch(r'\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\.250000', created['values'][0])
    files = {f.id: f for f in api.a.get_files()}
    assert (files[1].width, files[1].height, files[1].sha1) == (640, None, SHA[0])
    assert api.a.get_full_column(S['folder'], 'sha1', 'folder') == ([1, 2, 3, 4, 9], [1, 2, 1, 2, 2])


def test_no_undone_value_and_no_dangling_tag_is_served(api):
    P = api.P
    column = lambda pid: levels.level_column(api.a, 'instance', pid)
    set_values(api, iv=[(P['num'], 1, 5)])
    api.w.undo('alice')
    assert column(P['num']) == ([], [])
    c = api.w.commit({'tags': [{'id': -1, 'property_id': P['tags'], 'value': 'late'}]}, author='bob')
    set_values(api, iv=[(P['tags'], 1, [c['ids']['tags'][-1]])], author='carol')
    api.w.set_commit_active(c['commit_id'], False)        # the tag's creation undone
    assert column(P['tags']) == ([], [])
    assert api.a.instance_values([1], [P['tags']]) == {}


def test_value_rows_in_v2_structs(api):
    P, T = api.P, api.T
    set_values(api, iv=[(P['num'], 1, 1), (P['tags'], 2, [T['a']])], sv=[(P['mono'], SHA[2], [T['m1']])])
    assert [(v.property_id, v.instance_id, v.value, v.operation) for v in api.a.get_instance_values()] == \
        [(P['num'], 1, 1, 1)]                          # tag cells are tag rows, as in v2
    assert [(v.instance_id, v.tag_id) for v in api.a.get_instance_tag_values(property_id=P['tags'])] == [(2, T['a'])]
    assert [(v.sha1, v.tag_id) for v in api.a.get_sha1_tag_values(operation=1)] == [(SHA[2], T['m1'])]
    assert api.a.get_sha1_tag_values(operation=-1) == []
    assert api.a.get_sha1_values() == []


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
    return wire(state.delta(api.a, since, levels.LEVELS, **kw))


def cells(d, level='instance'):
    """{property: {row: value}} of a delta's level."""
    return {c['property_id']: dict(zip(c['ids'], c['values'])) for c in d['levels'][level]['values']}


STRUCTURE = ('file_sources', 'folders', 'property_groups', 'properties', 'tags')


def structure(d):
    """The parts of the structure a delta sends or deletes, by their ids."""
    return ({p: sorted(o['id'] for o in d[p]) for p in STRUCTURE if d[p]},
            {p: ids for p, ids in d['deleted'].items() if ids})


def new_group(api, name='G'):
    return api.w.commit({'property_groups': [{'id': -1, 'name': name}]},
                        author='alice')['ids']['property_groups'][-1]


def test_delta_cleared_cells_are_null(api):
    P = api.P
    set_values(api, iv=[(P['num'], 1, 1), (P['text'], 1, 'x')], sv=[(P['date'], SHA[0], '2024-01-01')])
    s = api.a.reader.sequence()
    set_values(api, iv=[(P['num'], 1, None)], sv=[(P['date'], SHA[0], None)])
    d = delta(api, s)
    assert cells(d) == {P['num']: {1: None}} and cells(d, 'file') == {P['date']: {1: None}}
    assert structure(d) == ({}, {}) and d['sequence'] == s + 1


def test_delta_deleted_then_set_again_is_the_value(api):
    P = api.P
    set_values(api, iv=[(P['num'], 1, 1)])
    s = api.a.reader.sequence()
    set_values(api, iv=[(P['num'], 1, None)])
    set_values(api, iv=[(P['num'], 1, 3)])
    assert cells(delta(api, s)) == {P['num']: {1: 3}}


def test_delta_tag_cells_are_sent_whole(api):
    P, T = api.P, api.T
    set_values(api, iv=[(P['tags'], 1, [T['a'], T['b']]), (P['tags'], 2, [T['a']])],
               sv=[(P['mono'], SHA[0], [T['m1']])])
    s = api.a.reader.sequence()
    set_values(api, iv=[(P['tags'], 1, [T['b']]), (P['tags'], 2, [])], sv=[(P['mono'], SHA[0], None)])
    d = delta(api, s)
    assert cells(d) == {P['tags']: {1: [T['b']], 2: None}}
    assert cells(d, 'file') == {P['mono']: {1: None}}


def test_delta_of_some_properties(api):
    P = api.P
    s = api.a.reader.sequence()
    set_values(api, iv=[(P['num'], 1, 1), (P['num'], 2, 2), (P['text'], 1, 'x')])
    assert cells(delta(api, s, prop_ids=[P['num']])) == {P['num']: {1: 1, 2: 2}}
    assert cells(delta(api, s, prop_ids=[])) == {}


def test_delta_property_delete_and_undo(api):
    P, T = api.P, api.T
    set_values(api, iv=[(P['tags'], 1, [T['a']]), (P['num'], 1, 1)])
    s = api.a.reader.sequence()
    api.w.commit({'delete': {'properties': [P['tags']]}}, author='alice')
    d = delta(api, s)
    assert structure(d) == ({}, {'properties': [P['tags']], 'tags': sorted([T['a'], T['b']])})
    assert cells(d) == {}                         # the dead property's values are not sent
    s = api.a.reader.sequence()
    api.w.undo('alice')
    d = delta(api, s)
    assert structure(d) == ({'properties': [P['tags']], 'tags': sorted([T['a'], T['b']])}, {})
    assert cells(d) == {P['tags']: {1: [T['a']]}}


def test_delta_tag_delete_and_undo(api):
    P, T = api.P, api.T
    set_values(api, iv=[(P['tags'], 1, [T['a'], T['b']]), (P['tags'], 2, [T['a']])],
               sv=[(P['mono'], SHA[0], [T['m1']])])
    s = api.a.reader.sequence()
    api.w.commit({'delete': {'tags': [T['a'], T['m1']]}}, author='alice')
    d = delta(api, s)
    # its cells are sent again without it; b too, its parent is hidden now
    assert structure(d) == ({'tags': [T['b']]}, {'tags': sorted([T['a'], T['m1']])})
    assert d['tags'][0]['parents'] == []
    assert cells(d) == {P['tags']: {1: [T['b']], 2: None}} and cells(d, 'file') == {P['mono']: {1: None}}
    s = api.a.reader.sequence()
    api.w.undo('alice')
    d = delta(api, s)
    assert structure(d) == ({'tags': sorted([T['a'], T['b'], T['m1']])}, {})
    assert cells(d) == {P['tags']: {1: sorted([T['a'], T['b']]), 2: [T['a']]}}
    assert cells(d, 'file') == {P['mono']: {1: [T['m1']]}}


def test_delta_group_delete_and_schema_updates(api):
    g = new_group(api)
    s = api.a.reader.sequence()
    api.w.commit({'properties': [{'id': api.P['num'], 'name': 'renamed'}]}, author='alice')
    api.w.commit({'delete': {'property_groups': [g]}}, author='alice')
    d = delta(api, s)
    assert structure(d) == ({'properties': [api.P['num']]}, {'property_groups': [g]})
    assert d['properties'][0]['name'] == 'renamed'


def test_a_deleted_group_is_hidden_from_its_properties_and_back_on_undo(api):
    """A reference to a deleted schema row reads as absent; the row keeps it, so the undo of
    the delete brings the link back, in reads and in the delta (layout §3 notes, references)."""
    g = new_group(api)
    api.w.commit({'properties': [{'id': api.P['num'], 'property_group_id': g}]}, author='alice')
    group_of = lambda: {p.id: p.property_group_id for p in api.a.get_properties()}[api.P['num']]
    assert group_of() == g
    s = api.a.reader.sequence()
    api.w.commit({'delete': {'property_groups': [g]}}, author='alice')
    assert group_of() is None and api.a.reader.property(api.P['num'])['property_group_id'] is None
    assert [(p['id'], p['property_group_id']) for p in delta(api, s)['properties']] == [(api.P['num'], None)]
    # an update that does not name the group keeps the hidden one
    api.w.commit({'properties': [{'id': api.P['num'], 'name': 'renamed'}]}, author='bob')
    # ... but no write points a property at a dead group
    with pytest.raises(WriteError):
        api.w.commit({'properties': [{'id': api.P['text'], 'property_group_id': g}]}, author='bob')
    s = api.a.reader.sequence()
    api.w.undo('alice')
    assert group_of() == g
    assert [(p['id'], p['property_group_id']) for p in delta(api, s)['properties']] == [(api.P['num'], g)]


def test_a_deleted_parent_tag_is_hidden_from_its_children_and_back_on_undo(api):
    T = api.T
    parents_of_b = lambda: {t.id: t.parents for t in api.a.get_tags()}[T['b']]
    assert parents_of_b() == [T['a']]
    api.w.commit({'delete': {'tags': [T['a']]}}, author='alice')
    assert parents_of_b() == []
    # an update of the child that names no parent keeps the hidden one
    api.w.commit({'tags': [{'id': T['b'], 'value': 'b2', 'parents': []}]}, author='bob')
    # ... but no write gives a tag a dead parent
    with pytest.raises(WriteError):
        api.w.commit({'tags': [{'id': -1, 'property_id': api.P['tags'], 'value': 'c',
                                'parents': [T['a']]}]}, author='bob')
    s = api.a.reader.sequence()
    api.w.undo('alice')
    assert parents_of_b() == [T['a']]
    assert {t['id']: t['parents'] for t in delta(api, s)['tags']} == {T['a']: [], T['b']: [T['a']]}


def test_delta_sequence_moves_past_a_window_with_nothing_to_send(api):
    s = api.a.reader.sequence()
    with write_transaction(api.conn):             # takes a sequence, stamps no row
        pass
    d = delta(api, s)
    assert d['sequence'] == s + 1 and structure(d) == ({}, {}) and cells(d) == {}


def test_delta_rows(api):
    s = api.a.reader.sequence()
    api.w.commit({'instances': [{'id': -1, 'file_ids': [2, 1]}], 'delete': {'instances': [3]}}, author='alice')
    got = delta(api, s)['levels']
    rows = got['instance']
    new, = rows['ids']
    assert (rows['parents'], rows['hashes'], rows['path_ids'], rows['file_counts'], rows['image_ids']) == \
        ([2], [SHA[1]], [2], [2], [[2, 1]])
    assert rows['deleted'] == [3] and got['file']['ids'] == got['file']['deleted'] == []
    s = api.a.reader.sequence()
    api.w.undo('alice')
    rows = delta(api, s)['levels']['instance']
    assert (rows['ids'], rows['deleted']) == ([3], [new])


def test_delta_from_the_future_is_a_reset(api):
    """A client ahead of the project: the file went back (a restored backup)."""
    assert state.delta(api.a, api.a.reader.sequence() + 5) == {'reset': True}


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
    assert api.a.count_instances_per_folder() == {1: 5, 2: 3}


def test_row_lines_come_in_batches(api):
    lines = list(levels.rows_base_lines(api.a, 'instance', batch_size=3))
    assert [line['ids'] for line in lines] == [[1, 2, 3], [4]]
    assert (lines[0]['total'], lines[0]['level'], lines[0]['hashes']) == (4, 'instance', SHA[:3])
    assert 'total' not in lines[1]
    set_values(api, iv=[(api.P['text'], i, f'é "{i}"') for i in (1, 2, 3)])
    lines = list(levels.rows_column_lines(api.a, 'instance', api.P['text'], batch_size=2))
    assert [(line['ids'], line['values']) for line in lines] == [([1, 2], ['é "1"', 'é "2"']), ([3], ['é "3"'])]
    empty, = levels.rows_column_lines(api.a, 'instance', api.P['num'])
    assert (empty['ids'], empty['total']) == ([], 0)


def test_all_rows_fast_paths_match_the_filtered_reads(api):
    """`GET /rows/{level}` reads every row by plain scans: same rows as asking for each id."""
    api.conn.execute("INSERT INTO instances (id, key, sequence) VALUES (9, 'c', 1)")
    api.conn.execute("INSERT INTO instance_files VALUES (9, 0, 2, 4)")
    api.conn.execute("INSERT INTO instance_files VALUES (9, 1, 1, 1)")   # a multi-image instance
    api.conn.execute("UPDATE instances SET deleted = 1 WHERE id = 3")    # a dead one, list kept
    alive = [r[0] for r in api.conn.execute("SELECT id FROM instances WHERE deleted = 0")]
    every = levels.instance_rows(api.a)
    assert every == levels.instance_rows(api.a, alive)
    assert 3 not in every['ids'] and every['file_counts'][every['ids'].index(9)] == 2
    roots = [r[0] for r in api.conn.execute(
        "SELECT id FROM contents WHERE hash IS NOT NULL AND deleted = 0")]
    assert levels.file_rows(api.a) == levels.file_rows(api.a, roots)
