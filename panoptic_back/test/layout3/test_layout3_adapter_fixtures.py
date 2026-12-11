"""The adapter against the step 1 fixtures: a layout 3 data.db holding the same state as each
v2 fixture (built by `l3_fixture_builder`, no migration) must serve what v2 served, in today's
shapes (`expected.json`), apart from the listed, intended differences (layout3_plan.md step 5).

Intended differences, checked as such:
- D16: a v2 "alive" null cell is no value; so is an unknown width, height or format (stored
  image values in layout 3, computed from the file in v2);
- values layout 3 refuses (mistyped, invalid) are not there (`Built.skipped`);
- file-mode user properties are instance-mode (D7); their tags count as instance tags;
- a property's reference to a deleted group is dropped (v2 kept it);
- D21: one file source per root, `root_url` set; created_at is stored in ms (D18);
- v2 counted a deleted tag in /tag_counts: not copied;
- commit history is not carried over (no migration): only its shapes are compared.

`converted` is left out: its fixture has image hashes that are not sha1s ("A", "B").
"""
import json
from datetime import datetime

import msgspec
import pytest

from l3_fixture_builder import build
from panoptic.core.databases.layout3 import codec
from panoptic.core.databases.layout3.adapter import Adapter
from panoptic.core.databases.layout3.adapter_writes import ApiWriter

pytestmark = pytest.mark.skip(reason='migration to layout 5 deferred (step 7)')

FIXTURES = ['full', 'compacted', 'import', 'empty']


@pytest.fixture(params=FIXTURES)
def built(request, tmp_path):
    b = build(request.param, tmp_path / 'data.db')
    b.adapter = Adapter(b.conn)
    yield b
    b.conn.close()


def wire(obj):
    return json.loads(msgspec.json.encode(obj))


def assert_shape(ours, theirs, where='$'):
    """Same JSON shape: same keys for objects, same length for positional arrays (msgspec
    array_like structs), same kind of scalar. Lists of objects compare their first items."""
    if isinstance(theirs, dict):
        assert isinstance(ours, dict) and set(ours) == set(theirs), where
        for k in theirs:
            assert_shape(ours[k], theirs[k], f'{where}.{k}')
    elif isinstance(theirs, list):
        assert isinstance(ours, list), where
        if theirs and ours:
            assert_shape(ours[0], theirs[0], f'{where}[0]')
    elif theirs is None or ours is None:
        pass
    elif isinstance(theirs, bool):
        assert isinstance(ours, bool), where
    elif isinstance(theirs, (int, float)):
        assert isinstance(ours, (int, float)) and not isinstance(ours, bool), where
    else:
        assert type(ours) is type(theirs), where


def _ms(text):
    return datetime.fromisoformat(text).timestamp() * 1000


def same_cell(dtype, system_key, ours, theirs) -> bool:
    if system_key == 'created_at' and ours is not None and theirs is not None:
        return abs(_ms(ours) - _ms(theirs)) <= 0.5          # stored in ms
    if dtype == 'date' and isinstance(theirs, str):
        theirs = codec.format_date(codec.parse_date(theirs))
    if dtype == 'multi_tags' and isinstance(theirs, list) and isinstance(ours, list):
        return sorted(ours) == sorted(theirs)
    return ours == theirs


def expected_cells(b):
    """v2's /instances/values, minus the intended differences: {(iid, pid): value}. A
    system value computed from the files is None when unknown, in both; width, height and
    format are stored image values in layout 3 (none when unknown, D16)."""
    props = props_of(b)
    out = {}
    for iid, cells in b.expected['instance_values'].items():
        for pid, v in cells.items():
            key = (int(iid), int(pid))
            stored = props[int(pid)]['system_key'] in (None, 'width', 'height', 'format')
            if (v is None and stored) or key in b.skipped:   # D16 for stored values, refused
                continue
            out[key] = v
    return out


def props_of(b):
    return {p['id']: p for p in b.expected['init_state']['properties']}


# ---------------------------------------------------------------------------------------------

def test_instance_values(built):
    exp = expected_cells(built)
    props = props_of(built)
    iids = [int(i) for i in built.expected['instance_values']]
    got = wire(built.adapter.instance_values(iids, list(props)))
    ours = {(int(i), int(p)): v for i, cells in got.items() for p, v in cells.items()}
    assert set(ours) == set(exp)
    for (iid, pid), v in exp.items():
        p = props[pid]
        assert same_cell(p['dtype'], p['system_key'], ours[(iid, pid)], v), (iid, pid)


def test_columns(built):
    """/instances/column: every property, against /instances/values (v2's column route
    served undone values and dangling tags; layout 3 serves the resolved state)."""
    exp = expected_cells(built)
    props = props_of(built)
    for pid, p in props.items():
        lines = [wire(x) for x in built.adapter.column_lines(pid)]
        theirs = built.expected['columns'][str(pid)]
        if lines and theirs:
            # v2 sent a number cell as a JSON number, layout 3 as JSON text like every other
            # cell (the front parses strings): compare the shapes without the values
            strip = lambda line: {**line, 'instance_values': [{**c, 'values': []} for c in line['instance_values']]}
            assert_shape(strip(lines[0]), strip(theirs[0]))
        cells = {}
        for line in lines:
            (col,) = line['instance_values']
            assert col['property_id'] == pid and all(isinstance(v, str) for v in col['values'])
            cells.update(zip(col['ids'], (json.loads(v) for v in col['values'])))
        if lines:
            assert lines[-1]['state']['max_instance_value'] == len(cells)
        want = {iid: v for (iid, q), v in exp.items() if q == pid}
        if p['system_key'] in ('name', 'path', 'created_at'):
            want = {iid: want.get(iid) for iid in cells}   # file-sourced: None when unknown
        assert set(cells) == set(want), pid
        for iid, v in want.items():
            assert same_cell(p['dtype'], p['system_key'], cells[iid], v), (pid, iid)


def test_init_state(built):
    exp = built.expected['init_state']
    state = wire(built.adapter.init_state())
    assert_shape(state, exp)
    assert state['tags'] == exp['tags'] and state['property_groups'] == exp['property_groups']
    want = []
    for p in exp['properties']:
        p = dict(p)
        if p['id'] in built.file_props:
            p['mode'] = 'id'
        if p['id'] in built.dangling_groups:
            p['property_group_id'] = None
        want.append(p)
    assert state['properties'] == want
    source_of_root = {**{f['id']: f['source_id'] for f in exp['folders'] if f['parent'] is None},
                      **built.split_sources}
    by_id = {f['id']: f for f in exp['folders']}

    def root(fid):
        while by_id[fid]['parent'] is not None:
            fid = by_id[fid]['parent']
        return fid
    assert state['folders'] == [{**f, 'source_id': source_of_root[root(f['id'])]} for f in exp['folders']]
    keep = ('id', 'dtype', 'name', 'metadata', 'sync_status')
    assert [{k: s[k] for k in keep} for s in state['file_sources'] if s['id'] not in built.split_sources.values()] \
        == [{k: s[k] for k in keep} for s in exp['file_sources']]
    roots = {f['source_id']: f['path'] for f in state['folders'] if f['parent'] is None}
    assert all(s['root_url'] == roots.get(s['id'], s['root_url']) for s in state['file_sources'])


def test_positional_property_and_tag_rows(built):
    """GET /property and GET /tags send array_like structs: same positions; commit ids differ."""
    rows = wire(built.adapter.get_properties())
    assert len(rows) == len(built.expected['property'])
    for ours, theirs in zip(rows, built.expected['property']):
        theirs = list(theirs)
        if theirs[0] in built.file_props:
            theirs[2] = 'id'
        if theirs[0] in built.dangling_groups:
            theirs[7] = None
        assert ours[:8] + ours[9:] == theirs[:8] + theirs[9:]
    tags = wire(built.adapter.get_tags())
    assert [t[:5] + t[6:] for t in tags] == [t[:5] + t[6:] for t in built.expected['tags']]


def test_instances_base_and_folder_counts(built):
    assert wire(list(built.adapter.instances_base_lines())) == built.expected['instances_base']
    assert {str(k): v for k, v in built.adapter.count_instances_per_folder().items()} == \
        built.expected['folder_counts']


def test_tag_counts(built):
    props = props_of(built)
    alive = {t['id'] for t in built.expected['init_state']['tags']}
    file_tags = {t['id'] for t in built.expected['init_state']['tags'] if t['list_id'] in built.file_props}
    ours = [c for c in wire(built.adapter.get_tag_counts()) if c['tag_id'] not in file_tags]
    theirs = [c for c in built.expected['tag_counts'] if c['tag_id'] in alive]
    key = lambda c: c['tag_id']
    assert sorted(ours, key=key) == sorted(theirs, key=key)
    assert all(props[t['list_id']]['dtype'] in ('tag', 'multi_tags') for t in built.expected['init_state']['tags'])


def test_commits_and_history_shapes(built):
    a = built.adapter
    assert_shape(wire(a.commits()), built.expected['commits'])
    entries = [e for h in built.expected['history'].values() for e in h['undo'] + h['redo']]
    for scope in ('own', 'all'):
        h = wire(a.history(None, scope=scope))
        assert set(h) == {'undo', 'redo'}
        if entries and h['undo']:
            assert_shape(h['undo'][0], entries[0])
            assert len(h['undo'][0]['timestamp']) == len(entries[0]['timestamp'])


def test_delta_shape_after_deletes(built):
    """/delta from the build's sequence, after deleting what the v2 delta also deleted."""
    a, w = built.adapter, ApiWriter(built.conn)
    theirs = built.expected['delta_since_0']
    since = a.reader.sequence()
    state = wire(a.init_state())
    tags = [t['id'] for t in state['tags']][:2]
    groups = [g['id'] for g in state['property_groups']][:1]
    user = [p['id'] for p in state['properties'] if not p['system_key']][-1:]
    cells = list(expected_cells(built))
    props = props_of(built)
    iv = [(i, p) for i, p in cells if not props[p]['system_key'] and props[p]['dtype'] not in ('tag', 'multi_tags')
          and props[p]['mode'] != 'sha1' and p not in user][:1]
    if iv:
        w.upsert({'instance_values': [{'property_id': p, 'instance_id': i, 'value': None} for i, p in iv]})
    w.delete({'empty_tags': tags, 'empty_property_groups': groups, 'empty_properties': user})
    ours = wire(a.delta_result(since))
    assert set(ours) <= set(theirs) | {'chunk'}          # file_values: never sent by layout 3
    for k in ours:
        if k in theirs and k != 'chunk':
            assert_shape(ours[k], theirs[k], k)
    chunk, their_chunk = ours.get('chunk') or {}, theirs.get('chunk') or {}
    for k in chunk:
        if k in their_chunk:
            assert_shape(chunk[k], their_chunk[k], f'chunk.{k}')
    if user:
        assert chunk['empty_properties'] == user
    if iv:
        assert chunk['empty_instance_values'] == [{'property_id': p, 'instance_id': i} for i, p in iv]
    assert ours['state']['max_sequence'] == a.reader.sequence()
