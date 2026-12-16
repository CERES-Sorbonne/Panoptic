"""Layout 5 reader and adapter (sql-changes.md step 3): instance image lists and their re-read,
subimage rows / columns / deltas, weighted columns and deltas, set members by the tag index, and
what the front's adapter hides against the plugin path."""
import pytest

from layout3_harness import SHA, Db, commit, make_api
from test_layout3_structure import SUB, add_sub
from panoptic.core.databases.layout3.adapter import Adapter
from panoptic.core.databases.layout3.adapter_writes import ApiWriter, HiddenPropertyError
from panoptic.core.databases.layout3.reader import Reader, ReaderError
from panoptic.core.databases.layout3.table_ids import (
    FILE_TAG_VALUES, INSTANCES, PROPERTIES, SUBIMAGES, SUBIMAGE_TAG_VALUES, SUBIMAGE_VALUES, TAGS,
    TAG_LISTS,
)
from panoptic.core.databases.layout3.writer import Delete, Create, Update, Value


@pytest.fixture
def db(tmp_path):
    d = Db(tmp_path / 'data.db')
    yield d
    d.close()


def weighted(db, mode='file'):
    c = db.commit(Create(PROPERTIES, -1, {'dtype': 'weighted_multi_tags', 'mode': mode, 'name': 'w',
                                       'tag_list_id': db.LIST_I if mode == 'file' else db.LIST_A}))
    return c.new_ids[(PROPERTIES, -1)]


def set_ids(r):
    return {k: (p['id'], p['tag_list_id']) for k, p in r.set_properties().items()}


# ---------------------------------------------------------------------------------------------
# instance lists

def test_instance_lists_and_their_re_read_after_a_change(db):
    r = Reader(db.conn)
    db.commit(Update(INSTANCES, 2, {'files': [[5, None], [2, None], [7, None]]}))
    assert r.instance_files([2]).lists() == {2: [(5, None), (2, None), (7, None)]}
    s = r.sequence()
    db.commit(Update(INSTANCES, 2, {'files': [[7, None], [5, None]]}))     # reorder and remove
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
    api.w.writer.commit('t', None, [Update(INSTANCES, 1, {'files': [[3, 3], [1, 1]]})])
    inst = {i.id: i for i in api.a.get_instances()}
    assert (inst[1].sha1, inst[1].file_id) == (SHA[2], 3)
    assert [i.id for i in api.a.get_instances(file_id=1)] == []           # file 1 is not position 0
    assert sorted(i.id for i in api.a.get_instances(file_id=3)) == [1, 3]
    api.w.writer.commit('t', None, [Update(INSTANCES, 1, {'files': []})])
    inst = {i.id: i for i in api.a.get_instances()}
    assert (inst[1].sha1, inst[1].file_id) == (None, None)                # as before: no image
    api.conn.close()


# ---------------------------------------------------------------------------------------------
# subimages

def test_subimage_rows_columns_and_deltas(db):
    r = Reader(db.conn)
    _c, s1 = add_sub(db, image=1)
    _c, s2 = add_sub(db, image=1, coords=(10, 10, 20, 20))
    _c, s3 = add_sub(db, image=3)
    assert [x['id'] for x in r.subimages(file_ids=[1])] == [s1, s2]
    assert r.subimages(ids=[s3])[0] | {'sequence': 0} == {
        'id': s3, 'file_id': 3, 'x0': 0, 'y0': 0, 'x1': 100, 'y1': 200, 'sequence': 0}
    assert r.image_subimages() == {1: [s1, s2], 3: [s3]}
    s = r.sequence()
    db.commit(Value(db.DATE, s1, '2024-01-01T00:00:00.000Z', level=SUB), Value(db.DATE, 1, '2020-01-01T00:00:00.000Z'),
              Value(db.IMG_TAGS, s2, [db.I1, db.I2], level=SUB))
    img = r.load_column(db.DATE)
    sub = r.load_column(db.DATE, level=SUB)
    assert (img.level, img.ids, sub.level, sub.ids) == ('file', [1], 'subimage', [s1])
    assert r.load_column(db.IMG_TAGS, level=SUB).values == [[db.I1, db.I2]]
    assert r.load_column(db.IMG_TAGS).ids == []                            # separate cells
    with pytest.raises(ReaderError):
        r.load_column(db.NUM, level=SUB)                                   # instance property
    ch = r.changes_since(s)
    assert [v[:2] for v in ch.values[SUBIMAGE_VALUES]] == [(db.DATE, s1)]
    assert ch.tag_cells == {(SUBIMAGE_TAG_VALUES, db.IMG_TAGS, s2): [db.I1, db.I2]}
    assert ch.subimages == []
    s = r.sequence()
    _c, s4 = add_sub(db, image=2)
    db.commit(Delete(SUBIMAGES, s3))
    ch = r.changes_since(s)
    assert [x['id'] for x in ch.subimages] == [s4]
    assert [t[:3] for t in ch.tombstones] == [(SUBIMAGES, 3, s3)]


# ---------------------------------------------------------------------------------------------
# weighted columns

def test_weighted_load_and_delta(db):
    r = Reader(db.conn)
    w = weighted(db)
    db.commit(Value(w, 1, [(db.I1, 0.25), (db.I2, 1.0)]), Value(w, 3, [(db.I2, 0.5)]))
    col = r.load_column(w)
    assert (col.ids, col.values) == ([1, 3], [[(db.I1, 0.25), (db.I2, 1.0)], [(db.I2, 0.5)]])
    db.conn.execute("UPDATE file_tag_values SET weight = 3.0 WHERE property_id = ? AND file_id = 3", (w,))
    col = r.load_column(w, count_skipped=True)
    assert (col.ids, col.skipped) == ([1], 1)                             # a bad weight is no value
    assert r.load_column(db.IMG_TAGS).values == []                         # multi_tags unchanged
    s = r.sequence()
    db.commit(Value(w, 1, [(db.I1, 0.75)]))                               # op 2 on I1, op 3 on I2
    ch = r.changes_since(s)
    assert [x[:4] for x in ch.tag_rows[FILE_TAG_VALUES]] == [(w, 1, db.I1, 0.75)]
    assert ch.tag_cells == {(FILE_TAG_VALUES, w, 1): [(db.I1, 0.75)]}
    db.commit(Value(db.IMG_TAGS, 2, [db.I1]))
    assert r.changes_since(s + 1).tag_rows[FILE_TAG_VALUES][0][3] is None  # multi_tags: no weight


# ---------------------------------------------------------------------------------------------
# sets

def test_set_members_by_the_tag_index(db):
    r = Reader(db.conn)
    sets = set_ids(r)
    (ip, il), (mp, ml), (sp, sl) = sets['instance_sets'], sets['file_sets'], sets['subimage_sets']
    c = db.commit(Create(TAGS, -1, {'list_id': ml, 'value': 'run'}), Create(TAGS, -2, {'list_id': sl, 'value': 'faces'}),
                  Create(TAGS, -3, {'list_id': il, 'value': 'train'}), Create(TAGS, -4, {'list_id': ml, 'value': 'other'}))
    run, faces, train, other = (c.new_ids[(TAGS, -i)] for i in (1, 2, 3, 4))
    _c, sub = add_sub(db)
    db.commit(Value(mp, 4, [run]), Value(mp, 2, [run, other]), Value(sp, sub, [faces], level=SUB),
              Value(ip, 5, [train]))
    assert r.set_members('file_sets', run) == [2, 4]
    assert r.set_members('file_sets', other) == [2]
    assert r.set_members('subimage_sets', faces) == [sub]
    assert r.set_members('instance_sets', train) == [5]
    with pytest.raises(ReaderError):
        r.set_members('tags', run)
    # one covering range of the tag_id index (01 §3 notes, sets)
    for table, col in (('file_tag_values', 'file_id'), ('instance_tag_values', 'instance_id'),
                       ('subimage_tag_values', 'subimage_id')):
        plan = ' '.join(row[3] for row in db.conn.execute(
            f"EXPLAIN QUERY PLAN SELECT {col} FROM {table} WHERE tag_id = ? AND property_id = ?", (run, mp)))
        assert f'USING COVERING INDEX {table}_tag (tag_id=? AND property_id=?)' in plan, plan


# ---------------------------------------------------------------------------------------------
# the front's adapter hides; the plugin path does not

def _hidden_setup(api):
    """A weighted image property, a set with a member, a subimage with values."""
    writer = api.w.writer
    r = Reader(api.conn)
    sets = set_ids(r)
    c = commit(writer, 'plugin', None, [
        Create(TAG_LISTS, -1, {'name': 'det'}),
        Create(PROPERTIES, -1, {'dtype': 'weighted_multi_tags', 'mode': 'file', 'name': 'det',
                             'tag_list_id': -1}),
        Create(TAGS, -1, {'list_id': -1, 'value': 'cat'}),
        Create(TAGS, -2, {'list_id': sets['file_sets'][1], 'value': 'run'}),
        Create(SUBIMAGES, -1, {'file_id': 1, 'x0': 0, 'y0': 0, 'x1': 10, 'y1': 10}),
    ])
    det, cat, run, sub = (c.new_ids[(PROPERTIES, -1)], c.new_ids[(TAGS, -1)], c.new_ids[(TAGS, -2)],
                          c.new_ids[(SUBIMAGES, -1)])
    writer.commit('plugin', None, [Value(det, 1, [(cat, 0.9)]), Value(sets['file_sets'][0], 1, [run]),
                                   Value(api.P['date'], sub, '2024-01-01T00:00:00.000Z', level=SUB),
                                   Value(det, sub, [(cat, 0.5)], level=SUB)])
    hidden_props = {det, *(p for p, _l in sets.values())}
    return det, cat, run, sub, hidden_props


def test_front_adapter_hides_sets_weighted_and_subimages(tmp_path):
    api = make_api(tmp_path / 'data.db')
    s = api.a.reader.sequence()
    det, cat, run, sub, hidden = _hidden_setup(api)
    front, plugin = api.a, Adapter(api.conn, show_hidden=True)
    assert not front.show_hidden
    state = front.init_state()
    assert not {p['id'] for p in state['properties']} & hidden
    assert not {t['id'] for t in state['tags']} & {cat, run}
    assert not {p.id for p in front.get_properties()} & hidden
    assert hidden <= {p.id for p in plugin.get_properties()}
    assert {cat, run} <= {t.id for t in plugin.get_tags()}
    assert front.get_sha1_values(property_id=det) == []
    assert front.get_sha1_tag_values() == []
    assert [v.value for v in plugin.get_sha1_values(property_id=det)] == [[[cat, 0.9]]]
    with pytest.raises(KeyError):
        list(front.column_lines(det))
    assert front.instance_values([1], [det]) == {}
    delta = front.get_delta(s)
    assert not {p.id for p in delta['properties']} & hidden
    assert not {t.id for t in delta['tags']} & {cat, run}
    assert {v.property_id for v in delta['image_values']} <= {api.P['date']} and \
        all(v.sha1 for v in delta['image_values'])                        # no subimage cell
    assert {v.property_id for v in plugin.get_delta(s)['image_values']} >= {det}
    assert front.history(scope='all')['undo'][-1]['values'] == 0          # the plugin commit: hidden only
    api.conn.close()


def test_front_writes_cannot_target_hidden_properties(tmp_path):
    api = make_api(tmp_path / 'data.db')
    det, cat, run, _sub, _hidden = _hidden_setup(api)
    image_sets = set_ids(Reader(api.conn))['file_sets'][0]
    for payload in (
            {'image_values': [{'property_id': det, 'sha1': SHA[1], 'value': [[cat, 0.5]]}]},
            {'image_values': [{'property_id': image_sets, 'sha1': SHA[1], 'value': [run]}]},
            {'properties': [{'id': det, 'name': 'x'}]},
            {'properties': [{'id': -1, 'name': 'w', 'type': 'weighted_multi_tags', 'mode': 'sha1'}]},
            {'tags': [{'id': run, 'value': 'renamed'}]},
            {'tags': [{'id': -1, 'property_id': image_sets, 'value': 'new set'}]}):
        with pytest.raises(HiddenPropertyError):
            api.w.upsert(payload, author='front')
    for payload in ({'empty_properties': [det]}, {'empty_tags': [cat]}):
        with pytest.raises(HiddenPropertyError):
            api.w.delete(payload, author='front')
    # the plugin path writes them
    ApiWriter(api.conn, show_hidden=True).upsert(
        {'image_values': [{'property_id': det, 'sha1': SHA[1], 'value': [[cat, 0.5]]}],
         'tags': [{'id': run, 'value': 'renamed'}]}, author='plugin')
    assert Reader(api.conn).load_column(det).values[-1] == [(cat, 0.5)]
    api.conn.close()


def test_a_property_shown_again_brings_its_tags(tmp_path):
    """weighted_multi_tags → multi_tags: the front delta upserts the property, its cells and
    every tag of its list (also the ones not changed in the window), so no reload is needed."""
    api = make_api(tmp_path / 'data.db')
    det, cat, _run, _sub, _hidden = _hidden_setup(api)
    writer = api.w.writer
    s = api.a.reader.sequence()
    writer.commit('plugin', None, [Update(PROPERTIES, det, {'dtype': 'multi_tags'})])
    delta = api.a.get_delta(s)
    assert det in {p.id for p in delta['properties'] if p.operation != -1}
    assert cat in {t.id for t in delta['tags']}
    assert [v.value for v in delta['image_values'] if v.property_id == det] == [[cat]]
    api.conn.close()
