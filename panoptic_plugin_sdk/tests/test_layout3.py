"""The SDK on data.db layout 3 (layout3_plan.md step 7b): v2 refusal, write units (09 §5.3,
01 §7 rule 10), ids from data.db (D14), snapshots, the runtime's units through MockBackend,
the vendored core, and cross-implementation checks with the backend."""
import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

from conftest import IMAGES, SHA, arun, ref_available, run_ref
from panoptic_plugin import (
    ActionContext, DataCommit, Plugin, ProjectData, ProjectVersionError, Property, Sha1Value, Tag,
    action,
)
from panoptic_plugin.db.layout3.codec import ValueTypeError
from panoptic_plugin.testing import MockBackend, run_plugin_in_thread

SDK = Path(__file__).resolve().parents[1]


@pytest.fixture
def data(project):
    d = ProjectData('MyPlugin', project)
    yield d
    d.close()


def raw(project, sql, params=()):
    conn = sqlite3.connect(str(project / 'data.db'))
    try:
        return conn.execute(sql, params).fetchall()
    finally:
        conn.close()


def plugin_commits(project):
    return raw(project, "SELECT id, active, redoable, author FROM commits WHERE source = 'MyPlugin' ORDER BY id")


# ---------------------------------------------------------------------------------------------
# versions, vendored core

def test_v2_project_is_refused(tmp_path):
    path = tmp_path / 'old'
    path.mkdir()
    conn = sqlite3.connect(str(path / 'data.db'))
    conn.execute("CREATE TABLE _version (key TEXT PRIMARY KEY NOT NULL, value INTEGER NOT NULL)")
    conn.commit()
    conn.close()
    for db in ('media', 'project'):
        sqlite3.connect(str(path / f'{db}.db')).close()
    with pytest.raises(ProjectVersionError, match='Open the project in Panoptic first'):
        ProjectData('MyPlugin', path)


def test_vendored_layout3_matches_the_backend():
    res = subprocess.run([sys.executable, str(SDK / 'tools' / 'sync_layout3.py'), '--check'],
                         capture_output=True, text=True)
    assert res.returncode == 0, res.stdout + res.stderr


def test_new_project_is_layout3_with_system_properties(project):
    assert raw(project, "PRAGMA user_version") == [(6,)]   # layout 6
    d = ProjectData('MyPlugin', project)
    try:
        keys = {p.system_key for p in d.get_properties() if p.system_key}
        assert {'id', 'sha1', 'width', 'path'} <= keys
        files = d.get_files()
        assert files[0].width == 10 and files[0].format == 'jpeg'
        assert len(d.get_file_sources()) == 2      # one per root (D21)
    finally:
        d.close()


# ---------------------------------------------------------------------------------------------
# write units (09 §5.3, rule 10)

def test_unit_is_one_commit_and_answers_from_its_buffer(data, project):
    with data.write_unit(author='alice') as unit:
        prop = data.get_or_create_property('score', 'number', 'sha1')
        assert data.get_or_create_property('score', 'number', 'sha1').id == prop.id   # from the buffer
        res = data.set_values(prop.id, {SHA['a1']: 2})
        assert res.pending and res.commit is None
        tags = data.add_property('labels', 'multi_tags', 'id')
        cat = data.add_tag(tags.id, 'cat')
        assert cat.id > 0 and cat.list_id == tags.id
        first = data.get_instances()[0].id
        data.set_values(tags.id, {first: [cat.id]})
        # the tables do not show the unit's writes yet: one inactive commit, log only
        assert data.property(prop.id) is not None and data.get_properties(id=prop.id) == []
        assert plugin_commits(project) == [(unit.commit_id, 0, 0, 'alice')]
        assert raw(project, "SELECT COUNT(*) FROM file_values WHERE property_id = ?", (prop.id,)) == [(0,)]
    cid = unit.commit_id
    assert plugin_commits(project) == [(cid, 1, 1, 'alice')]
    assert raw(project, "SELECT COUNT(DISTINCT commit_id) FROM entity_log WHERE commit_id = ?", (cid,)) == [(1,)]
    assert data.values(prop.id)[first] == 2 and data.values(tags.id) == {first: [cat.id]}
    assert unit.result_commit.id == cid and unit.result_commit.source == 'MyPlugin'


def test_flush_takes_no_sequence_and_apply_takes_one(data, project):
    prop = data.add_property('score', 'number', 'sha1')
    with data.write_unit():
        data.set_values(prop.id, {SHA['a1']: 1})
        before = raw(project, "SELECT id FROM sequence")[0][0]
    after = raw(project, "SELECT id FROM sequence")[0][0]
    assert after == before + 1      # the flush wrote no sequence, the apply one


def test_failed_unit_writes_nothing(data, project):
    prop = data.add_property('score', 'number', 'sha1')
    n = len(plugin_commits(project))
    with pytest.raises(RuntimeError):
        with data.write_unit():
            data.set_values(prop.id, {SHA['a1']: 1})
            raise RuntimeError('boom')
    assert len(plugin_commits(project)) == n and data.values(prop.id) == {}
    # a value its property refuses (rule 9): refused at the flush, nothing written
    with pytest.raises(ValueTypeError):
        data.set_values(prop.id, {SHA['a1']: 'not a number'})
    assert len(plugin_commits(project)) == n and raw(project, "SELECT COUNT(*) FROM entity_log "
                                                     "WHERE commit_id NOT IN (SELECT id FROM commits)") == [(0,)]


def test_unit_is_undone_as_one(data, project):
    with data.write_unit(author='bob'):
        prop = data.add_property('score', 'number', 'sha1')
        data.set_values(prop.id, {SHA['a1']: 1, SHA['b1']: 2})
    from panoptic_plugin.db.layout3.writer import Writer
    with data.pool.data_writer() as conn:
        Writer(conn).undo('bob')
    assert data.property(prop.id) is None


def test_ids_come_from_data_db(data, project):
    registry = sqlite3.connect(str(project / 'project.db'))
    before = registry.execute("SELECT value FROM id_registry WHERE key = 'properties'").fetchone()
    res = data.commit(DataCommit(
        properties=[new_prop := Property(id=-1, dtype='tag', mode='sha1', name='k')],
        tags=[Tag(id=-1, list_id=-1, value='x')],
        sha1_values=[Sha1Value(property_id=-1, sha1=SHA['a1'], value=[-1])]))
    pid, tid = res.real_id('properties', -1), res.real_id('tags', -1)
    assert registry.execute("SELECT value FROM id_registry WHERE key = 'properties'").fetchone() == before
    registry.close()
    seqs = dict(raw(project, "SELECT name, seq FROM sqlite_sequence"))
    assert seqs['properties'] >= pid and seqs['tags'] >= tid
    assert data.values(pid) and new_prop.id == -1    # the caller's commit is not changed


def test_snapshot_holds_one_state(data, project):
    prop = data.add_property('score', 'number', 'sha1')
    with data.snapshot() as seq:
        assert data.values(prop.id) == {}
        other = ProjectData('Other', project)
        try:
            other.set_values(prop.id, {SHA['a1']: 5})
        finally:
            other.close()
        assert data.values(prop.id) == {} and data.sequence() == seq + 1
    assert set(data.values(prop.id).values()) == {5}


# ---------------------------------------------------------------------------------------------
# runtime: action calls, tasks and hooks are units

class UnitPlugin(Plugin):
    @action(hooks=['execute'])
    def label(self, context: ActionContext):
        """Two writes, one commit."""
        prop = self.project.get_or_create_property('label', 'text', 'id')
        self.project.set_values(prop.id, {i: 'x' for i in context.instance_ids})
        self.project.set_values(prop.id, {context.instance_ids[0]: 'y'})
        return {'value': prop.id}

    @action
    def labels_in_task(self, context: ActionContext):
        """A task whose run is one unit."""
        def run(task):
            prop = self.project.get_or_create_property('task_label', 'text', 'id')
            for v in ('a', 'b'):
                self.project.set_values(prop.id, {i: v for i in context.instance_ids})
        return {'task_id': self.tasks.run(run, name='labels').id}

    @action
    def fails(self, context: ActionContext):
        """Writes, then fails: nothing is written."""
        prop = self.project.get_or_create_property('never', 'text', 'id')
        self.project.set_values(prop.id, {context.instance_ids[0]: 'z'})
        raise ValueError('failed on purpose')


def test_runtime_units_through_the_backend(project):
    async def scenario():
        backend = MockBackend(project, plugin_name='MyPlugin')
        await backend.start()
        thread, _ = run_plugin_in_thread(UnitPlugin('MyPlugin'), backend.env())
        try:
            await backend.wait_ready()
            ids = [i.id for i in backend._data.get_instances()]
            res = await backend.execute('MyPlugin.label', {'instance_ids': ids, 'user_id': 'alice'})
            prop = res['value']
            res = await backend.execute('MyPlugin.labels_in_task', {'instance_ids': ids})
            await backend.wait_for(lambda: backend.tasks[res['task_id']]['state'] == 'done')
            with pytest.raises(Exception):
                await backend.execute('MyPlugin.fails', {'instance_ids': ids})
            return prop, ids, list(backend.commits)
        finally:
            await backend.shutdown()
            await backend.stop()

    prop, ids, log = arun(scenario())
    opened = [e['open'] for e in log if 'open' in e]
    applied = [e['applied'] for e in log if 'applied' in e]
    dropped = [e['dropped'] for e in log if 'dropped' in e]
    assert len(opened) == 3 and applied == opened[:2] and dropped == [opened[2]]
    assert [e['author'] for e in log if 'open' in e] == ['alice', None, None]
    d = ProjectData('MyPlugin', project)
    try:
        vals = d.values(prop)
        assert vals[ids[0]] == 'y' and all(vals[i] == 'x' for i in ids[1:])
        assert d.find_property('never') is None
        assert set(d.values(d.find_property('task_label').id).values()) == {'b'}
    finally:
        d.close()
    assert [c[0] for c in plugin_commits(project)] == applied


# ---------------------------------------------------------------------------------------------
# cross-implementation (the backend's own Project and adapter)

@pytest.mark.skipif(not ref_available(), reason='python reference env not available')
def test_backend_project_read_and_written_by_the_sdk(ref_project):
    d = ProjectData('MyPlugin', ref_project)
    try:
        assert [i.sha1 for i in d.get_instances()] == [x[2] for x in IMAGES]
        assert d.file_path(SHA['b1']) == '/data/b/b1.jpg'
        prop = d.add_property('score', 'number', 'sha1')
        d.set_values(prop.id, {SHA['dup']: 4.5})
    finally:
        d.close()
    got = json.loads(run_ref('read', ref_project, prop.id))
    assert sorted(got.values()) == [4.5, 4.5]
    # the backend writes, the SDK reads
    commits = ref_project.parent / 'commits.json'
    commits.write_text(json.dumps([{'source': 'other', 'commit': {
        'sha1_values': [{'property_id': prop.id, 'sha1': SHA['a1'], 'value': 1}]}}]))
    run_ref('apply', ref_project, commits)
    d = ProjectData('MyPlugin', ref_project)
    try:
        assert sorted(d.values(prop.id).values()) == [1, 4.5, 4.5]
    finally:
        d.close()


# ---------------------------------------------------------------------------------------------
# layout 5 plugin API: subimages, weighted tags, sets (09 §5)

def test_subimages_weighted_tags_and_sets_in_one_unit(data, project):
    img1, img2 = [r[0] for r in raw(project, "SELECT id FROM files ORDER BY id LIMIT 2")]
    with data.write_unit(author='bob'):
        det = data.add_property('det', 'weighted_multi_tags', 'sha1')
        cat = data.add_tag(det.id, 'cat').id
        subs = data.create_subimages([(img1, 0.1, 0.2, 0.5, 0.6), (img2, 0, 0, 1, 1)])
        data.set_weighted_tags(det.id, {subs[0]: [(cat, 0.9)], subs[1]: [(cat, 0.4)]}, level='subimage')
        run = data.ensure_set('subimage', 'run 1')
        assert data.ensure_set('subimage', 'run 1') == run            # from the unit's buffer
        data.add_to_set('subimage', run, subs[:1])
        data.add_to_set('subimage', run, subs[1:])                    # merges with the pending cell
        assert data.subimages() == []                                 # reads show the file
    assert len(plugin_commits(project)) == 1
    rows = data.subimages(image_ids=[img1])
    assert [(r['id'], r['x0'], r['y0'], r['x1'], r['y1']) for r in rows] == [(subs[0], 0.1, 0.2, 0.5, 0.6)]
    assert data.cell_values(det.id, level='subimage') == {subs[0]: [(cat, 0.9)], subs[1]: [(cat, 0.4)]}
    assert data.sets('subimage') == {'run 1': run}
    assert data.set_members('subimage', run) == subs
    # outside a unit each call is its own commit
    data.remove_from_set('subimage', run, [subs[0]])
    assert data.set_members('subimage', run) == [subs[1]]
    from panoptic_plugin.db.layout3.writer import Writer
    with data.pool.data_writer() as conn:
        Writer(conn).undo(None)                                       # the remove
    assert data.set_members('subimage', run) == subs
    with data.pool.data_writer() as conn:
        Writer(conn).undo('bob')                                      # the whole unit
    assert data.subimages() == [] and data.sets('subimage') == {}
    with pytest.raises(ValueError):
        data.create_subimages([(img1, 0, 0, 1.5, 1)])


def test_sub_sets_and_row_edits_in_a_unit(data, project):
    img1, img2 = [r[0] for r in raw(project, "SELECT id FROM files ORDER BY id LIMIT 2")]
    with data.write_unit(author='bob'):
        subs = data.create_subimages([(img1, 0, 0, 0.5, 0.5), (img2, 0, 0, 1, 1)])
        top = data.ensure_set('subimage', 'top')
        run = data.ensure_set('subimage', 'run', parent=top)
        data.add_to_set('subimage', run, subs)
        data.remove_from_set('subimage', run, subs[1:])     # the later edit of the row wins
        data.add_to_set('subimage', top, subs[1:])
    assert data.set_members('subimage', top) == subs
    assert data.set_members('subimage', top, direct=True) == subs[1:]
    assert data.set_members('subimage', run) == subs[:1]
    # outside a unit: one tag row per (row, set), present rows skipped
    data.add_to_set('subimage', run, subs)
    assert data.set_members('subimage', run, direct=True) == subs
    with pytest.raises(ValueError, match='another tag list'):
        data.ensure_set('image', 'x', parent=top)
