"""Reader and adapter: instance content lists and their re-read, subcontent rows / columns /
deltas, weighted columns and deltas, tag members by the tag index, and
what the front's adapter hides against the plugin path."""
import pytest

from datadb_harness import SHA, Db, commit, make_api
from test_datadb_structure import SUB, add_sub
from panoptic.core.databases.datadb.api import Adapter, ApiWriter
from panoptic.core.databases.datadb.levels import LEVELS, level_column
from panoptic.core.databases.datadb.models import DataCommit, Sha1Value, Tag
from panoptic.core.databases.datadb.state import delta, project_state
from panoptic_datadb.errors import NotFoundError
from panoptic_datadb.reader import Reader, ReaderError
from panoptic_datadb.table_ids import (
    CONTENT_TAG_VALUES, CONTENT_VALUES, CONTENTS, INSTANCES, PROPERTIES, TAGS,
    TAG_LISTS,
)
from panoptic_datadb.writer import Delete, Create, Update, Value


@pytest.fixture
def db(tmp_path):
    d = Db(tmp_path / 'data.db')
    yield d
    d.close()


def weighted(db, mode='file'):
    c = db.commit(Create(PROPERTIES, -1, {'dtype': 'weighted_multi_tags', 'mode': mode, 'name': 'w',
                                       'tag_list_id': db.LIST_I if mode == 'file' else db.LIST_A}))
    return c.new_ids[(PROPERTIES, -1)]


# ---------------------------------------------------------------------------------------------
# instance lists

def test_instance_lists_and_their_re_read_after_a_change(db):
    r = Reader(db.conn)
    db.commit(Update(INSTANCES, 2, {'contents': [[5, None], [2, None], [7, None]]}))
    assert r.instance_files([2]).lists() == {2: [(5, None), (2, None), (7, None)]}
    s = r.sequence()
    db.commit(Update(INSTANCES, 2, {'contents': [[7, None], [5, None]]}))     # reorder and remove
    ch = r.changes_since(s)
    assert [i['id'] for i in ch.instances] == [2]
    assert ch.instance_lists == {2: [(7, None), (5, None)]}                # the whole list, in order
    # a deleted instance drops its list; its undo brings it back whole
    s = r.sequence()
    db.delete(INSTANCES, 2)
    assert r.changes_since(s).instance_lists == {2: None}
    s = r.sequence()
    db.undo()
    assert r.changes_since(s).instance_lists == {2: [(7, None), (5, None)]}


def test_the_api_image_of_an_instance_is_position_0(tmp_path):
    api = make_api(tmp_path / 'data.db')
    api.w.writer.commit('t', None, [Update(INSTANCES, 1, {'contents': [[3, 3], [1, 1]]})])
    inst = {i.id: i for i in api.a.get_instances()}
    assert (inst[1].sha1, inst[1].file_id) == (SHA[2], 3)
    assert [i.id for i in api.a.get_instances(file_id=1)] == []           # file 1 is not position 0
    assert sorted(i.id for i in api.a.get_instances(file_id=3)) == [1, 3]
    api.w.writer.commit('t', None, [Update(INSTANCES, 1, {'contents': []})])
    inst = {i.id: i for i in api.a.get_instances()}
    assert (inst[1].sha1, inst[1].file_id) == (None, None)                # as before: no image
    api.conn.close()


# ---------------------------------------------------------------------------------------------
# subcontents

def test_subcontent_rows_columns_and_deltas(db):
    r = Reader(db.conn)
    _c, s1 = add_sub(db, parent=1, label='face')
    _c, s2 = add_sub(db, parent=1, coords=(10, 10, 20, 20), polygon=[10, 10, 20, 10, 15, 20])
    _c, s3 = add_sub(db, parent=3)
    _c, s5 = add_sub(db, parent=s1, coords=(1, 1, 2, 2))          # nested: root 1
    assert [x['id'] for x in r.subcontents(parent_ids=[1])] == [s1, s2]
    assert [x['id'] for x in r.subcontents(root_ids=[1])] == [s1, s2, s5]
    assert r.subcontents(ids=[s3])[0] | {'sequence': 0} == {
        'id': s3, 'parent_id': 3, 'root_id': 3, 'label': None, 'x0': 0, 'y0': 0, 'x1': 100, 'y1': 200,
        'polygon': None, 'sequence': 0}
    assert r.subcontents(ids=[s2])[0]['polygon'] == [10, 10, 20, 10, 15, 20]
    assert r.subcontents(ids=[s1])[0]['label'] == 'face'
    assert r.subcontents(ids=[s5])[0]['root_id'] == 1
    assert r.content_subcontents() == {1: [s1, s2], 3: [s3], s1: [s5]}
    s = r.sequence()
    db.commit(Value(db.DATE, s1, '2024-01-01T00:00:00.000Z', level=SUB), Value(db.DATE, 1, '2020-01-01T00:00:00.000Z'),
              Value(db.IMG_TAGS, s2, [db.I1, db.I2], level=SUB))
    img = r.load_column(db.DATE)
    sub = r.load_column(db.DATE, level=SUB)
    assert (img.level, img.ids, sub.level, sub.ids) == ('file', [1], 'subcontent', [s1])
    assert r.load_column(db.IMG_TAGS, level=SUB).values == [[db.I1, db.I2]]
    assert r.load_column(db.IMG_TAGS).ids == []                            # separate cells
    with pytest.raises(ReaderError):
        r.load_column(db.NUM, level=SUB)                                   # instance property
    ch = r.changes_since(s)
    assert sorted(v[:2] for v in ch.values[CONTENT_VALUES]) == [(db.DATE, 1), (db.DATE, s1)]
    assert ch.tag_cells == {(CONTENT_TAG_VALUES, db.IMG_TAGS, s2): [db.I1, db.I2]}
    assert ch.subcontents == []
    s = r.sequence()
    _c, s4 = add_sub(db, parent=2)
    db.commit(Delete(CONTENTS, s3))
    ch = r.changes_since(s)
    assert [x['id'] for x in ch.subcontents] == [s4]
    assert [t[:3] for t in ch.dead_rows] == [(CONTENTS, s3, 0)]
    # a parent's delete takes its whole subtree
    s = r.sequence()
    db.commit(Delete(CONTENTS, s1))
    assert sorted(t[1] for t in r.changes_since(s).dead_rows) == sorted([s1, s5])
    assert r.content_subcontents() == {1: [s2], 2: [s4]}


# ---------------------------------------------------------------------------------------------
# weighted columns

def test_weighted_load_and_delta(db):
    r = Reader(db.conn)
    w = weighted(db)
    db.commit(Value(w, 1, [(db.I1, 0.25), (db.I2, 1.0)]), Value(w, 3, [(db.I2, 0.5)]))
    col = r.load_column(w)
    assert (col.ids, col.values) == ([1, 3], [[(db.I1, 0.25), (db.I2, 1.0)], [(db.I2, 0.5)]])
    db.conn.execute("UPDATE content_tag_values SET weight = 3.0 WHERE property_id = ? AND content_id = 3", (w,))
    col = r.load_column(w, count_skipped=True)
    assert (col.ids, col.skipped) == ([1], 1)                             # a bad weight is no value
    assert r.load_column(db.IMG_TAGS).values == []                         # multi_tags unchanged
    s = r.sequence()
    db.commit(Value(w, 1, [(db.I1, 0.75)]))                               # op 2 on I1, op 3 on I2
    ch = r.changes_since(s)
    assert [x[:4] for x in ch.tag_rows[CONTENT_TAG_VALUES]] == [(w, 1, db.I1, 0.75)]
    assert ch.tag_cells == {(CONTENT_TAG_VALUES, w, 1): [(db.I1, 0.75)]}
    db.commit(Value(db.IMG_TAGS, 2, [db.I1]))
    assert r.changes_since(s + 1).tag_rows[CONTENT_TAG_VALUES][0][3] is None  # multi_tags: no weight


# ---------------------------------------------------------------------------------------------
# tag members

def test_tag_members_are_one_covering_range(db):
    # one covering range of the tag_id index (layout §3 notes, members of a tag)
    # (partial on live rows since layout 8: the view's `deleted = 0` lets the query use it)
    for table, col in (('content_tag_values', 'content_id'), ('instance_tag_values', 'instance_id')):
        plan = ' '.join(row[3] for row in db.conn.execute(
            f"EXPLAIN QUERY PLAN SELECT {col} FROM {table} WHERE tag_id = ? AND property_id = ? AND deleted = 0",
            (db.I1, db.IMG_TAGS)))
        assert f'{table} USING COVERING INDEX {table}_tag (tag_id=? AND property_id=?)' in plan, plan


# ---------------------------------------------------------------------------------------------
# the front's adapter hides; the plugin path does not

def _hidden_setup(api):
    """A weighted image property with two tags, a subcontent with values."""
    writer = api.w.writer
    sub = writer.reserve_ids('contents', 1)[0]
    c = commit(writer, 'plugin', None, [
        Create(TAG_LISTS, -1, {'name': 'det'}),
        Create(PROPERTIES, -1, {'dtype': 'weighted_multi_tags', 'mode': 'file', 'name': 'det',
                             'tag_list_id': -1}),
        Create(TAGS, -1, {'list_id': -1, 'value': 'cat'}),
        Create(TAGS, -2, {'list_id': -1, 'value': 'run'}),
        Create(CONTENTS, sub, {'parent_id': 1, 'x0': 0, 'y0': 0, 'x1': 10, 'y1': 10}),
    ])
    det, cat, run = c.new_ids[(PROPERTIES, -1)], c.new_ids[(TAGS, -1)], c.new_ids[(TAGS, -2)]
    writer.commit('plugin', None, [Value(det, 1, [(cat, 0.9)]),
                                   Value(api.P['date'], sub, '2024-01-01T00:00:00.000Z', level=SUB),
                                   Value(det, sub, [(cat, 0.5)], level=SUB)])
    return det, cat, run, sub, {det}


def test_front_adapter_hides_weighted_and_subcontents(tmp_path):
    api = make_api(tmp_path / 'data.db')
    s = api.a.reader.sequence()
    det, cat, run, sub, hidden = _hidden_setup(api)
    front, plugin = api.a, Adapter(api.conn, show_hidden=True)
    assert not front.show_hidden
    state = project_state(front)
    assert not {p['id'] for p in state['properties']} & hidden
    assert not {t['id'] for t in state['tags']} & {cat, run}
    assert not {p.id for p in front.get_properties()} & hidden
    assert hidden <= {p.id for p in plugin.get_properties()}
    assert {cat, run} <= {t.id for t in plugin.get_tags()}
    assert front.get_sha1_values(property_id=det) == []
    assert front.get_sha1_tag_values() == []
    assert [v.value for v in plugin.get_sha1_values(property_id=det)] == [[[cat, 0.9]]]
    with pytest.raises(KeyError):
        level_column(front, 'file', det)
    assert front.instance_values([1], [det]) == {}
    d = delta(front, s, LEVELS)
    assert not {p['id'] for p in d['properties']} & hidden
    assert not {t['id'] for t in d['tags']} & {cat, run}
    cells = {level: {c['property_id'] for c in d['levels'][level]['values']} for level in LEVELS}
    assert cells == {'instance': set(), 'file': set(), 'subimage': {api.P['date']}}
    shown = delta(plugin, s, LEVELS)['levels']
    assert det in {c['property_id'] for c in shown['file']['values']}
    assert front.history(scope='all')['undo'][-1]['values'] == 1          # the plugin commit: the subcontent date only
    api.conn.close()


def test_front_writes_cannot_target_hidden_properties(tmp_path):
    api = make_api(tmp_path / 'data.db')
    det, cat, run, _sub, _hidden = _hidden_setup(api)
    for payload in (
            {'values': [{'property_id': det, 'level': 'file', 'ids': [2], 'values': [[cat]]}]},
            {'properties': [{'id': det, 'name': 'x'}]},
            {'tags': [{'id': run, 'value': 'renamed'}]},
            {'tags': [{'id': -1, 'property_id': det, 'value': 'new tag'}]},
            {'merge_tags': [cat, run]},
            {'delete': {'properties': [det]}},
            {'delete': {'tags': [cat]}}):
        with pytest.raises(NotFoundError):           # hidden: as if it did not exist
            api.w.commit(payload, author='front')
    # the plugin path writes them
    ApiWriter(api.conn, show_hidden=True).apply_commit('plugin', DataCommit(
        sha1_values=[Sha1Value(property_id=det, sha1=SHA[1], value=[[cat, 0.5]])],
        tags=[Tag(id=run, value='renamed', operation=0)]))
    assert Reader(api.conn).load_column(det).values[-1] == [(cat, 0.5)]
    api.conn.close()
