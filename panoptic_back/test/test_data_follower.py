"""DataFollower: one DataChange per data.db change, whoever wrote it."""
import os
import shutil
from pathlib import Path

import pytest

from panoptic.core.databases.datadb.api import Adapter
from panoptic.core.databases.datadb.models import DataCommit, InstanceValue
from panoptic_datadb import codec
from panoptic_datadb.schema import open_data_db
from panoptic_datadb.table_ids import CONTENTS
from panoptic_datadb.writer import Create, Writer
from panoptic.core.project.project import Project
from test_datadb_app import _instances, _prop_commit


def _start(folder) -> Project:
    p = Project(Path(folder))
    p.start()
    return p


@pytest.fixture
def project(tmp_path):
    p = _start(tmp_path / 'proj')
    yield p
    p.close()


@pytest.fixture
def events(project):
    got = []
    project.follower.subscribe(got.append)
    return got


def _sequence(project) -> int:
    with project._data_reader() as r:
        return r.reader.sequence()


def _value_prop(project) -> int:
    project.apply_upsert_commit('ui', _prop_commit(project))
    return max(x.id for x in project.get_properties())


def test_in_process_write_is_one_event(project, events):
    project.apply_upsert_commit('ui', _prop_commit(project))
    assert len(events) == 1
    assert events[0].sequence == _sequence(project)
    assert not events[0].reset and not events[0].rewritten


def test_no_event_when_nothing_changed(project, events):
    project.follower.check()
    assert events == []
    project.apply_upsert_commit('ui', _prop_commit(project))
    project.follower.check()
    project.follower.check()
    assert len(events) == 1


def test_write_from_another_connection_is_seen(project, events):
    conn = open_data_db(project.data_db_path, create=False)
    try:
        h = codec.hash_from_hex('abc' + '0' * 37)
        w = Writer(conn)
        cid = w.register_contents([h])[h]
        w.commit('script', None, [Create(CONTENTS, cid, {'hash': h})])
    finally:
        conn.close()
    assert events == []
    project.follower.check()
    assert len(events) == 1
    assert events[0].sequence == _sequence(project)
    assert not events[0].reset


def test_unsubscribe(project, events):
    other = []
    unsubscribe = project.follower.subscribe(other.append)
    unsubscribe()
    project.apply_upsert_commit('ui', _prop_commit(project))
    assert other == [] and len(events) == 1


def test_failing_subscriber_does_not_reach_the_writer(project, events):
    project.follower.subscribe(lambda change: 1 / 0)
    project.apply_upsert_commit('ui', _prop_commit(project))
    assert len(events) == 1


def test_dead_cell_erase_is_silent(project, events, tmp_path):
    ids = _instances(project, tmp_path)
    pid = _value_prop(project)
    project.apply_commit('ui', DataCommit(instance_values=[
        InstanceValue(property_id=pid, instance_id=ids[0], value='a')]))
    project.apply_commit('ui', DataCommit(instance_values=[
        InstanceValue(property_id=pid, instance_id=ids[0], value=None)]))
    seq = _sequence(project)
    project.delta_floor.caught_up('c', seq)
    events.clear()
    assert project.erase_seen_dead_cells() == 1
    assert events == []   # every client has seen the cell go; a late one is told by /delta
    with project._data_reader() as r:
        assert r.reader.stale(seq - 1) and not r.reader.stale(seq)


def test_erase_of_deleted_rows_is_rewritten(project, events, tmp_path):
    ids = _instances(project, tmp_path)
    project.delete_instances(ids)
    events.clear()
    assert project.erase_deleted() >= 1
    assert len(events) == 1 and events[0].rewritten


def test_visible_erase_sends_the_clients_to_delta(project, events):
    commit = project.apply_upsert_commit('ui', _prop_commit(project))
    seq = _sequence(project)
    events.clear()
    assert project.erase_commit(commit.id)   # the property it created is gone for good
    assert len(events) == 1 and events[0].sequence > seq
    with project._data_reader() as r:
        assert r.reader.stale(seq)   # /delta answers reset


def test_compaction_is_rewritten(project, events, tmp_path):
    _instances(project, tmp_path)
    _value_prop(project)
    events.clear()
    with project._data_reader() as r:
        last = r.reader.conn.execute("SELECT MAX(id) FROM commits").fetchone()[0]
    assert project.compact(last) is not None
    assert len(events) == 1 and events[0].rewritten


def test_compaction_clears_commit_counts(project, tmp_path):
    _instances(project, tmp_path)
    cleared = []
    project.data.commit_counts.clear = lambda: cleared.append(1)
    with project._data_reader() as r:
        last = r.reader.conn.execute("SELECT MAX(id) FROM commits").fetchone()[0]
    project.compact(last)
    assert cleared


def test_replaced_file_is_a_reset(project, events, tmp_path):
    other = _start(tmp_path / 'other')
    other.close()
    conn = open_data_db(project.data_db_path, create=False)
    try:   # an empty WAL: the new file gets none of this one's frames
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    tmp = project.data_db_path.with_name('data.db.new')
    shutil.copy(other.data_db_path, tmp)
    os.replace(tmp, project.data_db_path)   # a new inode at the same path
    project.follower.check()
    assert len(events) == 1 and events[0].reset
    project.follower.check()
    assert len(events) == 1


# --- vectors.db -------------------------------------------------------------------------------

def test_vectors_counter_moves_on_a_plugin_write_and_the_follower_emits(project):
    """A VectorWriter of the plugin SDK, on its own connection, moves the `changes` counter in
    its transaction; the project's signature sees it and the vectors follower emits."""
    import sys
    sdk = Path(__file__).resolve().parents[2] / 'panoptic_plugin_sdk'
    if str(sdk) not in sys.path:
        sys.path.insert(0, str(sdk))
    from panoptic_plugin import models as m
    from panoptic_plugin.db.connection import ConnectionPool

    got = []
    project.vectors_follower.subscribe(got.append)
    before = project.get_vector_signature(1)
    pool = ConnectionPool({'vectors': project.conns.vector_db_path})
    try:
        from panoptic_plugin.db.writer import VectorWriter
        VectorWriter(lambda: pool.write('vectors')).add_vector_type(
            m.VectorType(id=-1, source='plugin', params={}))
    finally:
        pool.close()
    assert project.get_vector_signature(1) == before + 1
    project.vectors_follower.check()
    assert [e.count for e in got] == [before + 1]
    project.vectors_follower.check()
    assert len(got) == 1


# --- streamed rows ------------------------------------------------------------------------------

def test_a_stream_reads_one_snapshot_under_a_concurrent_write(project):
    """A write landing while a column is read is in none of its lines."""
    from panoptic.core.databases.datadb import levels
    from panoptic.core.databases.datadb.models import Instance, UpsertCommit

    def add(n):
        ids = list(project.allocate_instances(n))
        project.apply_upsert_commit('ui', UpsertCommit(
            instances={i: Instance(id=i, file_id=None, sha1=f'{i:040x}') for i in ids}))
    add(6)
    with project.conns.data_readonly() as conn:
        lines = levels.rows_base_lines(Adapter(conn), 'instance', batch_size=2)
        first = next(lines)
        add(3)                                    # a write from another connection
        rest = [i for line in lines for i in line['ids']]
    assert first['total'] == 6 == len(first['ids']) + len(rest)
