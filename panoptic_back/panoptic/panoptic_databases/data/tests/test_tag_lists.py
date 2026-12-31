"""Tag lists: their tags and their properties belong to them."""
import random

import pytest

from harness import Db, result_rows
from panoptic.panoptic_databases.data import compaction
from panoptic.panoptic_databases.data.codec import ValueTypeError
from panoptic.panoptic_databases.data.errors import WriteError
from panoptic.panoptic_databases.data.table_ids import PROPERTIES, TAG_LISTS, TAGS
from panoptic.panoptic_databases.data.writer import Create, Delete, Update, Value


@pytest.fixture
def db(tmp_path):
    d = Db(tmp_path / 'data.db')
    yield d
    d.check()
    d.close()


def prop(tag_list, dtype='multi_tags', mode='instance', i=-1):
    return Create(PROPERTIES, i, {'dtype': dtype, 'mode': mode, 'name': 'p', 'tag_list_id': tag_list})


def shown(db, table, i):
    return db.conn.execute(f"SELECT 1 FROM {table} WHERE id = ? AND deleted = 0", (i,)).fetchone() is not None


def test_a_list_and_its_tags_live_without_a_property(db):
    c = db.commit(Create(TAG_LISTS, -1, {'name': 'colors'}), Create(TAGS, -1, {'list_id': -1, 'value': 'red'}))
    lst, tag = c.new_ids[(TAG_LISTS, -1)], c.new_ids[(TAGS, -1)]
    assert shown(db, 'tags', tag)
    pid = db.commit(prop(lst)).new_ids[(PROPERTIES, -1)]
    db.set_tags([tag], prop=pid)
    db.delete(PROPERTIES, pid)
    assert shown(db, 'tag_lists', lst) and shown(db, 'tags', tag)


def test_a_tag_property_has_one_list_for_good(db):
    for dtype in ('tag', 'multi_tags', 'weighted_multi_tags'):
        with pytest.raises(WriteError, match='needs a tag list'):
            db.commit(prop(None, dtype))
    with pytest.raises(WriteError, match='has no tag list'):
        db.commit(prop(db.LIST_A, 'number'))
    with pytest.raises(WriteError, match='list_id is required'):
        db.commit(Create(TAGS, -1, {'value': 'x'}))
    for other in (db.LIST_M, None):
        with pytest.raises(WriteError, match='set once'):
            db.commit(Update(PROPERTIES, db.TAGS, {'tag_list_id': other}))


@pytest.mark.parametrize('erase', [False, True])
def test_deleting_a_list_deletes_every_property_that_uses_it(db, erase):
    second = db.commit(prop(db.LIST_A)).new_ids[(PROPERTIES, -1)]
    db.set_tags([db.A1, db.A2])
    db.set_tags([db.A1], prop=second)
    before = result_rows(db.conn)
    done = db.delete(TAG_LISTS, db.LIST_A)
    assert not shown(db, 'properties', db.TAGS) and not shown(db, 'properties', second)
    assert shown(db, 'properties', db.MONO) and shown(db, 'properties', db.NUM)
    db.check()
    if erase:
        assert compaction.erase(db.conn).count == 6   # the list, 3 tags, 2 properties
        assert db.conn.execute("SELECT count(*) FROM properties WHERE id IN (?, ?)", (db.TAGS, second)).fetchone() == (0,)
    else:
        db.flip(done, False)
        assert result_rows(db.conn) == before


def test_a_property_deleted_before_its_list_stays_deleted_when_the_list_is_back(db):
    db.delete(PROPERTIES, db.TAGS)
    done = db.delete(TAG_LISTS, db.LIST_A)
    db.flip(done, False)
    assert shown(db, 'tag_lists', db.LIST_A) and not shown(db, 'properties', db.TAGS)


def test_a_commit_cannot_use_a_list_it_deletes(db):
    for change in (Value(db.TAGS, 1, [db.A1]), Value(db.TAGS, 1, None), prop(db.LIST_A),
                   Update(PROPERTIES, db.TAGS, {'name': 'n'}), Update(TAGS, db.A1, {'value': 'n'}),
                   Create(TAGS, -1, {'list_id': db.LIST_A, 'value': 'n'})):
        with pytest.raises((WriteError, ValueTypeError)):
            db.commit(Delete(TAG_LISTS, db.LIST_A), change)


@pytest.mark.parametrize('seed', range(8))
def test_a_random_history_of_lists(tmp_path, seed):
    """Lists, tags and properties created, deleted, switched, compacted and erased: the tables stay
    those of a replay, and no property or tag is shown without its list."""
    rnd, d = random.Random(seed), Db(tmp_path / 'data.db')
    ids = lambda table, where='': [r[0] for r in d.conn.execute(f"SELECT id FROM {table} WHERE deleted = 0 {where}")]
    user = 'AND id > 100'
    try:
        for _ in range(60):
            kind = rnd.random()
            lists, props = ids('tag_lists'), ids('properties', user + ' AND tag_list_id IS NOT NULL')
            if kind < .12:
                d.commit(Create(TAG_LISTS, -1, {'name': 'l'}), Create(TAGS, -1, {'list_id': -1, 'value': 't'}))
            elif kind < .27 and lists:
                d.commit(prop(rnd.choice(lists), rnd.choice(['tag', 'multi_tags']), rnd.choice(['instance', 'content'])))
            elif kind < .57 and props:
                pid = rnd.choice(props)
                dtype, lst = d.conn.execute("SELECT dtype, tag_list_id FROM properties WHERE id = ?", (pid,)).fetchone()
                tags = ids('tags', f'AND list_id = {lst}')
                if tags:
                    d.commit(Value(pid, rnd.randint(1, 3), rnd.choice(tags) if dtype == 'tag' else
                                   rnd.sample(tags, rnd.randint(0, len(tags)))))
            elif kind < .67 and lists:
                d.delete(TAG_LISTS, rnd.choice(lists))
            elif kind < .72 and props:
                d.delete(PROPERTIES, rnd.choice(props))
            elif kind < .92 and d.commit_ids()[1:]:
                d.flip(rnd.choice(d.commit_ids()[1:]), rnd.random() < .5)
            elif kind < .96 and d.commit_ids():
                compaction.compact(d.conn, rnd.choice(d.commit_ids()))
            elif kind >= .96:
                before = result_rows(d.conn)
                compaction.erase(d.conn)
                assert result_rows(d.conn) == before
            d.check()
            for table, field in (('tags', 'list_id'), ('properties', 'tag_list_id')):
                assert ids(table, f'AND {field} IS NOT NULL AND {field} NOT IN '
                                  '(SELECT id FROM tag_lists WHERE deleted = 0)') == []
    finally:
        d.close()
