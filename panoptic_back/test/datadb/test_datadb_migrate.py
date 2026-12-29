"""The migration of the v2 fixtures to the current layout.

Each fixture's v2 data.db goes through `migrate.migrate_file` (history included); the adapter's
API reads of the migrated file must equal what v2 served (`expected.json`), and undo / redo
after the migration must behave like v2 (`full/undo_redo.json`, frozen with the old layer).

Intended differences, each checked as such, never skipped silently:

- file-mode user properties are instance-mode (API mode 'id'); their values are on the
  instances, as v2 served them.
- a date value that is not `…sssZ` is read back normalized.
- a v2 "alive" null cell is no value; so is an unknown width, height or format.
- a property holding a value its dtype cannot hold becomes `text`, with every value as
  text (`full`: date_sha1, checkbox_sha1, mistyped).
- A property's reference to a deleted group is dropped (`full`, property 35).
- one file source per root; the split sources get new ids.
- history: `tags` / `values` counts of a history entry count the new log rows (the v2
  cascade rows of a delete, the mono cells, the structure differ); ids, authors, sources and
  stacks are equal. Timestamps are stored in ms (v2 kept µs).
- undo honours `group_id`: the authorless stack undoes the plugin group 28-29 in one step
  where v2 took two.
- `converted`: its fixture's image hashes are not sha1s ("A", "B"): its files are dropped and
  its instances have no image (reported), so the file-sourced system values and the image
  values are not there.
- v2 counted a deleted tag in /tag_counts: not copied.
- Reserved system ids: v2 property and tag list ids move (system properties to their
  fixed ids, the others to v2 id + 1000; `report.property_ids`). `expected.json` and
  `undo_redo.json` keep v2 ids: `M` translates them once. The system rows come with the file,
  under the baseline (commit 0): no undo removes them (v2's undo of its `system` commit 1 did),
  and a file whose v2 data had none (`converted`) has them too.
- A tag's `parents` leave out a deleted tag (v2 kept it).
"""
import json
import shutil
from datetime import datetime
from pathlib import Path

import msgspec
import pytest

from panoptic_datadb import codec
from panoptic.core.databases.datadb.api import Adapter, ApiWriter
from panoptic.core.databases.datadb.levels import instance_rows
from panoptic.core.databases.datadb.migrate import migrate_file
from panoptic.core.databases.datadb.migrate_build import text_form
from panoptic.core.databases.datadb.replay import replay, result_rows
from panoptic.core.databases.datadb.state import project_state
from panoptic_datadb.schema import LAYOUT_VERSION, open_data_db
from panoptic_datadb.table_ids import SYSTEM_PROPERTY_ROWS


FIXTURES_DIR = Path(__file__).resolve().parents[1] / 'data' / 'datadb' / 'v2'
NAMES = ['full', 'compacted', 'import', 'empty', 'converted']
FIXED_SYSTEM_IDS = {p.id for p in SYSTEM_PROPERTY_ROWS}
STORED_SYSTEM = (None, 'width', 'height', 'format')   # system values that are stored values
FILE_SYSTEM = ('name', 'path', 'created_at', 'folder')


def expected(name):
    return json.loads((FIXTURES_DIR / name / 'expected.json').read_text())


def moved(exp: dict, ids: dict) -> dict:
    """`expected.json` with its v2 property and tag list ids replaced by the migrated ones
    (a tag list has its property's id; v2 id + 1000 when no property has it)."""
    pid = lambda v: ids.get(v, v + 1000) if isinstance(v, int) else v
    exp = dict(exp)
    state = dict(exp['init_state'])
    system = set()
    props = []
    for p in state['properties']:
        if p['system_key']:
            system.add(ids[p['id']])
        props.append({**p, 'id': ids[p['id']], 'tag_list_id': pid(p['tag_list_id'])})
    state['properties'] = props
    alive = {t['id'] for t in state['tags']}
    state['tags'] = [{**t, 'list_id': pid(t['list_id']), 'parents': [x for x in t['parents'] if x in alive]}
                     for t in state['tags']]
    exp['init_state'] = state
    exp['instance_values'] = {i: {str(ids[int(k)]): v for k, v in row.items()}
                              for i, row in exp['instance_values'].items()}
    # GET /property rows: [id, dtype, mode, name, access, tag_list_id, system_key, group, commit, …];
    # the system rows are the file's, under the baseline
    exp['property'] = [[ids[r[0]], *r[1:5], pid(r[5]), r[6], r[7], 0 if ids[r[0]] in system else r[8], *r[9:]]
                       for r in exp['property']]
    exp['tags'] = [[t[0], pid(t[1]), [x for x in t[2] if x in alive], *t[3:]] for t in exp['tags']]
    exp['system_ids'] = system
    return exp


@pytest.fixture(scope='module')
def migrated(tmp_path_factory):
    """name → (path of the migrated data.db, report), migrated once per module."""
    out = {}
    for name in NAMES:
        dst = tmp_path_factory.mktemp(name) / 'data.db'
        report = migrate_file(FIXTURES_DIR / name / 'data.db', dst,
                              project_db=FIXTURES_DIR / name / 'project.db', stat_files=False)
        out[name] = (dst, report)
    return out


class M:
    """A migrated fixture opened on a scratch copy."""

    def __init__(self, name, migrated, tmp_path):
        src, self.report = migrated[name]
        path = tmp_path / 'data.db'
        shutil.copy(src, path)
        self.name = name
        self.conn = open_data_db(path)
        self.adapter = Adapter(self.conn)
        self.ids = self.report.property_ids          # v2 id -> migrated id
        self.exp = moved(expected(name), self.ids)
        self.props = {p['id']: p for p in self.exp['init_state']['properties']}
        ch = self.report.changes                       # the report names v2 ids
        self.text_props = {self.ids[x['property']] for x in ch.get('properties_made_text', [])}
        self.file_props = {self.ids[x] for x in ch.get('file_mode_properties_made_instance', [])}
        self.dead_group_refs = {self.ids[x] for x in ch.get('dead_group_references_dropped', [])}
        self.split = {x['root_folder']: x['new_source'] for x in ch.get('sources_split', [])}
        self.no_files = name == 'converted'

    def dtype(self, pid):
        return 'text' if pid in self.text_props else self.props[pid]['dtype']


@pytest.fixture(params=NAMES)
def m(request, migrated, tmp_path):
    x = M(request.param, migrated, tmp_path)
    yield x
    x.conn.close()


def wire(obj):
    return json.loads(msgspec.json.encode(obj))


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


def expected_cell(m: M, pid, v):
    """What data.db serves for a v2 cell, by the intended differences; `KeyError` → none."""
    p = m.props[pid]
    if v is None and p['system_key'] in STORED_SYSTEM:
        raise KeyError('D16')
    if m.no_files and (p['system_key'] in (*FILE_SYSTEM, 'sha1', 'width', 'height', 'format')
                       or (p['mode'] == 'sha1' and not p['system_key'])):
        raise KeyError('converted: no file, no image, so no image value')
    if pid in m.text_props:
        return text_form(v)
    return v


def expected_cells(m: M, values: dict) -> dict:
    out = {}
    for iid, cells in values.items():
        for pid, v in cells.items():
            try:
                out[(int(iid), int(pid))] = expected_cell(m, int(pid), v)
            except KeyError:
                pass
    return out


def our_cells(m: M) -> dict:
    iids = [int(i) for i in m.exp['instance_values']]
    got = wire(m.adapter.instance_values(iids, list(m.props)))
    out = {}
    for i, cells in got.items():
        for p, v in cells.items():
            if m.no_files and m.props[int(p)]['system_key'] in FILE_SYSTEM and v is None:
                continue    # converted: no file, so no file-sourced value
            out[(int(i), int(p))] = v
    return out


def assert_cells(m: M, ours: dict, want: dict, where=''):
    assert set(ours) == set(want), (where, sorted(set(ours) ^ set(want)))
    for (iid, pid), v in want.items():
        p = m.props[pid]
        assert same_cell(m.dtype(pid), p['system_key'], ours[(iid, pid)], v), (where, iid, pid, ours[(iid, pid)], v)


# ---------------------------------------------------------------------------------------------
# (a) the built-in checks

def test_checks_passed(m):
    v = m.report.verification
    assert v['state']['differences'] == 0
    assert v['replay']['rows'] == sum(len(r) for r in result_rows(m.conn).values())
    assert replay(m.conn) == result_rows(m.conn)
    assert m.conn.execute("PRAGMA user_version").fetchone()[0] == LAYOUT_VERSION


def test_report_lists_the_full_fixture_changes(migrated):
    ch = migrated['full'][1].changes
    assert ch['file_mode_properties_made_instance'] == [31, 32, 33, 34]
    assert [x['property'] for x in ch['properties_made_text']] == [13, 14, 35]
    assert ch['dead_group_references_dropped'] == [35]
    assert ch['sources_split'] == [{'root_folder': 4, 'from_source': 1, 'new_source': 3}]
    assert ch['null_cells_now_no_value'] == 2
    assert ch['mono_tag_cells'] > 0


# ---------------------------------------------------------------------------------------------
# (b) API reads against expected.json

def test_instance_values(m):
    assert_cells(m, our_cells(m), expected_cells(m, m.exp['instance_values']))


def test_project_state(m):
    exp = m.exp['init_state']
    state = wire(project_state(m.adapter))
    assert state['tags'] == exp['tags']
    assert state['property_groups'] == exp['property_groups']
    want = []
    for p in exp['properties']:
        p = dict(p)
        if p['id'] in m.file_props:
            p['mode'] = 'id'
        if p['id'] in m.dead_group_refs:
            p['property_group_id'] = None         # deleted group
        if p['id'] in m.text_props:
            p['dtype'] = 'text'
        want.append(p)
    ours = [p for p in state['properties'] if p['id'] in m.props]   # `converted`: v2 had no system rows
    assert {p['id'] for p in state['properties']} - set(m.props) <= FIXED_SYSTEM_IDS
    assert ours == want
    by_id = {f['id']: f for f in exp['folders']}

    def root(fid):
        while by_id[fid]['parent'] is not None:
            fid = by_id[fid]['parent']
        return fid
    roots = {f['id']: m.split.get(f['id'], f['source_id']) for f in exp['folders'] if f['parent'] is None}
    assert state['folders'] == [{**f, 'source_id': roots[root(f['id'])]} for f in exp['folders']]
    keep = ('id', 'dtype', 'name', 'metadata', 'sync_status')
    split = set(m.split.values())
    assert [{k: s[k] for k in keep} for s in state['file_sources'] if s['id'] not in split] == \
        [{k: s[k] for k in keep} for s in exp['file_sources']]
    root_paths = {f['source_id']: f['path'] for f in state['folders'] if f['parent'] is None}
    assert all(s['root_url'] == root_paths.get(s['id'], s['root_url']) for s in state['file_sources'])


def _folded(m: M, row: list, at: int) -> list:
    """A row whose last commit was folded by a v2 compaction (the commit is gone): v2 kept that
    commit's id, data.db names the baseline, commit 0."""
    if row[at] not in {c['id'] for c in m.exp['commits']}:
        row[at] = 0
    return row


def test_property_and_tag_rows(m):
    """GET /property and GET /tags: every column, the last commit included."""
    rows = wire(m.adapter.get_properties())
    want = []
    for r in m.exp['property']:
        r = _folded(m, list(r), 8)
        if r[0] in m.file_props:
            r[2] = 'id'
        if r[0] in m.dead_group_refs:
            r[7] = None
        if r[0] in m.text_props:
            r[1] = 'text'
        want.append(r)
    assert [r for r in rows if r[0] in m.props] == want
    assert {r[0] for r in rows} - set(m.props) <= FIXED_SYSTEM_IDS
    assert wire(m.adapter.get_tags()) == [_folded(m, list(t), 5) for t in m.exp['tags']]


def _same_commit(ours, theirs):
    ours, theirs = dict(ours), dict(theirs)
    a, b = ours.pop('timestamp'), theirs.pop('timestamp')
    assert abs(_ms(a) - _ms(b)) <= 1, (a, b)            # ms in data.db, µs in v2
    assert ours == theirs


def test_commits(m):
    ours = wire(m.adapter.commits(limit=100000))
    assert [c['id'] for c in ours] == [c['id'] for c in m.exp['commits']]
    for a, b in zip(ours, m.exp['commits']):
        _same_commit(a, b)


def test_history_and_stacks(m):
    for label, theirs in m.exp['history'].items():
        scope, user = label.split(':')
        user = None if user == 'None' else user
        ours = wire(m.adapter.history(user, scope=scope))
        for stack in ('undo', 'redo'):
            assert [e['id'] for e in ours[stack]] == [e['id'] for e in theirs[stack]], (label, stack)
            for a, b in zip(ours[stack], theirs[stack]):
                a = {k: v for k, v in a.items() if k not in ('tags', 'values')}   # history counts differ (see the module doc)
                b = {k: v for k, v in b.items() if k not in ('tags', 'values')}
                _same_commit(a, b)


def test_instances_base_folder_and_tag_counts(m):
    if not m.no_files:
        rows = instance_rows(m.adapter)
        v2 = m.exp['instances_base']                    # one line by its own names, none when empty
        assert [{'ids': rows['ids'], 'sha1s': rows['hashes'], 'file_ids': rows['path_ids'],
                 'total': len(rows['ids'])}][:len(v2)] == v2
        assert v2 or not rows['ids']
    counts = {str(k): v for k, v in m.adapter.count_instances_per_folder().items()}
    if m.no_files:
        assert not any(counts.values())          # converted: no file in any folder
    else:
        assert counts == m.exp['folder_counts']
    alive = {t['id'] for t in m.exp['init_state']['tags']}
    key = lambda c: c['tag_id']
    ours = sorted(wire(m.adapter.get_tag_counts()), key=key)
    theirs = sorted((c for c in m.exp['tag_counts'] if c['tag_id'] in alive), key=key)
    if m.no_files:   # no image: image-mode tag counts are 0
        theirs = [{**c, 'sha1_count': 0} for c in theirs]
        ours = [{**c, 'sha1_count': 0} for c in ours]
    # a tag counted nowhere has no row in data.db (converted: tag 102 was only on a non-sha1 hash)
    theirs = [c for c in theirs if c['instance_count'] or c['sha1_count']]
    file_tags = {t['id'] for t in m.exp['init_state']['tags'] if t['list_id'] in m.file_props}
    # file-mode tags count as instance tags in data.db; v2 counted none of them
    assert [c for c in ours if c['tag_id'] not in file_tags] == [c for c in theirs if c['tag_id'] not in file_tags]


def test_structure_and_ids(migrated):
    path, _report = migrated['full']
    conn = open_data_db(path)
    try:
        keys = conn.execute("SELECT id, key FROM instances").fetchall()
        assert all(key == str(i) for i, key in keys)
        hashes = [bytes(h) for (h,) in conn.execute("SELECT hash FROM contents")]
        assert all(len(h) == 21 and h[0] == 1 for h in hashes)
        roots = conn.execute("SELECT source_id, name FROM folders WHERE parent IS NULL").fetchall()
        assert len(roots) == len({s for s, _ in roots}) and all(n == '' for _s, n in roots)
        # structure is baseline history (commit 0)
        assert conn.execute("SELECT COUNT(*) FROM entity_log WHERE table_id IN (10, 11, 12, 13) "
                            "AND commit_id != 0").fetchone()[0] == 0
        # every AUTOINCREMENT table has its counter at or above every id in data.db and project.db
        seq = dict(conn.execute("SELECT name, seq FROM sqlite_sequence"))
        assert seq['properties'] >= 1039 and seq['tags'] >= 34 and seq['instances'] >= 10
        assert seq['tag_lists'] >= 1039 and seq['commits'] == 34
        # no user row on a reserved id
        assert conn.execute("SELECT COUNT(*) FROM properties WHERE id <= 1000 AND system_key IS NULL").fetchone()[0] == 0
        assert conn.execute("SELECT COUNT(*) FROM tag_lists WHERE id <= 1000").fetchone()[0] == 0
        # one tag list per tag property, id = property id
        tag_props = {r[0] for r in conn.execute(
            "SELECT id FROM properties WHERE dtype IN ('tag', 'multi_tags') AND system_key IS NULL")}
        assert tag_props <= {r[0] for r in conn.execute("SELECT id FROM tag_lists")}
        assert all(pid == lid for pid, lid in conn.execute(
            "SELECT id, tag_list_id FROM properties WHERE tag_list_id IS NOT NULL"))
        # commits: ids kept, row 0, undoable, groups only for real groups
        rows = conn.execute("SELECT id, group_id, undoable FROM commits ORDER BY id").fetchall()
        assert rows[0][0] == 0 and [r[0] for r in rows[1:]] == list(range(1, 35))
        assert {r[1] for r in rows[1:]} == {None, 28} and all(r[2] == 1 for r in rows[1:])
        assert conn.execute("SELECT horizon FROM baseline").fetchone()[0] == 0
    finally:
        conn.close()
    conn = open_data_db(migrated['compacted'][0])
    try:
        assert conn.execute("SELECT horizon FROM baseline").fetchone()[0] == 11
    finally:
        conn.close()


# ---------------------------------------------------------------------------------------------
# (c) undo and redo after the migration behave like v2

def _moved_cell(m: M, key: str) -> str:
    iid, pid = key.split(':')
    return f'{iid}:{m.ids[int(pid)]}'


def _apply(cells: dict, step: dict) -> dict:
    cells = dict(cells)
    for k in step['cleared']:
        cells.pop(k, None)
    cells.update(step['set'])
    return cells


@pytest.mark.parametrize('author', ['alice', 'bob', None])
def test_undo_redo_like_v2(author, migrated, tmp_path):
    m = M('full', migrated, tmp_path)
    try:
        steps = json.loads((FIXTURES_DIR / 'full' / 'undo_redo.json').read_text())[str(author)]
        api = ApiWriter(m.conn)
        groups = {cid: g for cid, g in m.conn.execute("SELECT id, group_id FROM commits") if g is not None}
        cells = {f'{i}:{p}': v for i, row in m.exp['instance_values'].items()
                 for p, v in row.items() if v is not None}
        # a system cell is never cleared: the system rows are baseline rows, not undone
        system = m.exp['system_ids']
        steps = [{**st, 'cleared': [k for k in map(lambda k: _moved_cell(m, k), st['cleared'])
                                    if int(k.split(':')[1]) not in system],
                  'set': {_moved_cell(m, k): v for k, v in st['set'].items()}} for st in steps]
        i = 0
        while i < len(steps):
            step = steps[i]
            flipped = (api.undo if step['op'] == 'undo' else api.redo)(author)
            assert flipped is not None, step
            cells = _apply(cells, step)
            # v2 flipped a group's commits one by one, data.db flips the group at once
            members = {c for c, g in groups.items() if g == groups.get(step['commit'])} \
                if step['commit'] in groups else {step['commit']}
            assert flipped.id in members, (step, flipped.id)
            i += 1
            while i < len(steps) and steps[i]['op'] == step['op'] and steps[i]['commit'] in members - {step['commit']}:
                cells = _apply(cells, steps[i])
                i += 1
            want = {}
            for key, v in cells.items():
                iid, pid = map(int, key.split(':'))
                try:
                    want[(iid, pid)] = expected_cell(m, pid, v)
                except KeyError:
                    pass
            # the frozen steps leave out null cells (file-sourced values with no file data)
            ours = {k: v for k, v in our_cells(m).items() if v is not None}
            assert_cells(m, ours, want, where=(author, step['op'], step['commit']))
            assert replay(m.conn) == result_rows(m.conn)
        assert (api.redo(author) is None) and steps[-1]['op'] == 'redo' or not steps
    finally:
        m.conn.close()


