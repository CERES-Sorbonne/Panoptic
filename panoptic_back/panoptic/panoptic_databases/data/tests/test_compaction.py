"""Compaction (`compact`) and erases (`erase`)."""
import json
import random
import shutil

import pytest

from harness import AppWriter, Db, Content, add_contents, assert_ids_kept
from test_structure import H, import_tree, add_sub
from panoptic.panoptic_databases.data import compaction
from panoptic.panoptic_databases.data.codec import ValueTypeError
from panoptic.panoptic_databases.data.errors import ConflictError, WriteError
from panoptic.panoptic_databases.data.reader import Reader
from panoptic.panoptic_databases.data.replay import result_rows
from panoptic.panoptic_databases.data.schema import open_data_db
from panoptic.panoptic_databases.data import codec
from panoptic.panoptic_databases.data.table_ids import (
    FILES, CONTENTS, INSTANCES, PROPERTIES, TAGS, TAG_LISTS, FOLDERS, FILE_SOURCES, PROPERTY_GROUPS, TABLES,
)
from panoptic.panoptic_databases.data.writer import Create, Delete, Restore, Update, Value
from test_structure import _random_structural_write
from test_writer import _random_write


@pytest.fixture
def db(tmp_path):
    d = Db(tmp_path / 'data.db')
    yield d
    d.check()
    d.close()


def one(db, sql, *params):
    return db.conn.execute(sql, params).fetchone()[0]


def history(db):
    """Overwritten, deleted and undone writes."""
    db.set_num(1, instance=1)  # overwritten
    db.set_num(2, instance=1)
    db.set_tags([db.A1, db.A2], instance=2)
    c, tid = db.add_tag('gone')
    db.set_tags([tid], instance=3)
    db.delete(TAGS, tid)  # deleted tag: kept, with its rows
    p = db.commit(Create(PROPERTIES, -1, {'dtype': 'number', 'mode': 'instance', 'name': 'p'}),
                  Value(-1, 4, 7)).new_ids[(PROPERTIES, -1)]
    db.delete(PROPERTIES, p)  # deleted property: kept, with its values
    undone = db.set_num(5, instance=6)
    db.undo()  # undone value: gone
    return p, undone


def test_compaction_folds_into_the_baseline_and_keeps_the_state(db):
    p, undone = history(db)
    later = db.set_num(9, instance=7, author='u2')
    before = result_rows(db.conn)
    h = later.id - 1
    assert compaction.compact(db.conn, h) == h
    assert result_rows(db.conn) == before
    assert compaction.baseline(db.conn) == h
    assert db.commit_ids() == [later.id]
    # at most one row per entity up to H
    assert one(db, "SELECT count(*) FROM (SELECT 1 FROM entity_log WHERE commit_id <= ? "
                   "GROUP BY table_id, k1, k2 HAVING count(*) > 1)", h) == 0
    assert all(db.flip(i, False) == [] for i, in db.conn.execute("SELECT id FROM commits WHERE id <= ?", (h,)).fetchall())
    # a deleted object keeps a marker (op 3, its last state) and what it owns
    assert db.conn.execute("SELECT table_id, commit_id <= ?, op, value FROM entity_log WHERE table_id IN (1, 20) "
                           "AND k1 = ? ORDER BY table_id", (h, p)).fetchall() == [(1, 1, 1, 7), (20, 1, 3, None)]
    assert one(db, "SELECT json_extract(changes, '$.name') FROM entity_log WHERE table_id = 20 AND k1 = ?", p) == 'p'
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 4 AND k2 = 3") == 1
    # an undone write leaves no row
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 1 AND k2 = 6") == 0
    # only the last value is kept
    assert db.conn.execute("SELECT commit_id <= ?, op, value FROM entity_log WHERE table_id = 1 AND k1 = ? "
                           "AND k2 = 1", (h, db.NUM)).fetchall() == [(1, 1, 2)]
    # the history above H still works
    assert [c.id for c in db.undo('u2')] == [later.id]
    assert db.num(7) is None
    db.redo('u2')
    assert compaction.compact(db.conn, h) is None


def test_horizon_is_lowered_below_a_group_crossing_it(db):
    a = db.set_num(1)
    g1 = db.set_num(2, instance=2)
    g2 = db.commit(Value(db.NUM, 3, 3), group_id=g1.id)
    b = db.set_num(4, instance=4)
    assert compaction.effective_horizon(db.conn, g1.id) == a.id  # the group crosses g1
    assert compaction.effective_horizon(db.conn, g2.id) == g2.id
    assert compaction.effective_horizon(db.conn, 10 ** 9) == b.id
    assert compaction.compact(db.conn, g1.id) == a.id
    assert set(db.commit_ids()) == {g1.id, g2.id, b.id}
    assert len(db.undo()) == 1 and len(db.undo()) == 2  # the group is still whole


def _dump(conn) -> list:
    """Every row of every table."""
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
    return [(t, sorted(map(tuple, conn.execute(f"SELECT * FROM {t}")), key=repr)) for t in tables]


def test_an_error_mid_compaction_leaves_the_file_as_it_was(db, monkeypatch):
    """An error after some batches were folded rolls everything back."""
    history(db)
    _c, sub = add_sub(db)
    db.commit(Value(db.DATE, sub, '2024-01-01'), Value(db.IMG_TAGS, sub, [db.I1]))
    import_tree(db, n=6)
    h = db.commit_ids()[-1]
    db.undo()  # never created at H
    db.set_num(3, instance=8, author='u2')
    before = _dump(db.conn)
    calls, fold = [], compaction._fold

    def failing(cur, *a):
        calls.append(1)
        if len(calls) == 4:
            raise RuntimeError('crash')
        return fold(cur, *a)
    monkeypatch.setattr(compaction, '_fold', failing)
    with pytest.raises(RuntimeError, match='crash'):
        compaction.compact(db.conn, h, batch_size=1)
    assert not db.conn.in_transaction
    assert _dump(db.conn) == before
    monkeypatch.setattr(compaction, '_fold', fold)
    assert compaction.compact(db.conn, h) is not None
    db.check()


def test_folding_twice_changes_nothing(db):
    history(db)
    import_tree(db, n=3)
    h = db.commit_ids()[-1]
    compaction.compact(db.conn, h)
    log = "SELECT * FROM entity_log ORDER BY table_id, k1, k2, commit_id"
    before = db.conn.execute(log).fetchall()
    active = {0: 1}
    cur = db.conn.cursor()
    cur.execute("BEGIN IMMEDIATE")
    for table_id in compaction.FOLD_ORDER:
        keys = cur.execute("SELECT DISTINCT k1, k2 FROM entity_log WHERE table_id = ? AND commit_id = 0",
                           (table_id,)).fetchall()
        if keys:
            compaction._fold(cur, table_id, keys, h, active)
    cur.execute("COMMIT")
    assert db.conn.execute(log).fetchall() == before


def test_compaction_keeps_what_a_deleted_owner_holds(db):
    """What a deleted content or property owns is folded like the rest, and stays hidden."""
    h_ = codec.hash_from_hex('%040x' % 0xfeed)
    img = add_contents(db.writer, [h_])[h_]
    _c, sub = add_sub(db, parent=img)
    db.commit(Value(db.DATE, sub, '2024-01-01'), Value(db.IMG_TAGS, sub, [db.I1]))
    _c, ids = import_tree(db, n=2)
    db.remove(contents=[img])  # deleted at H
    db.commit(Delete(PROPERTIES, db.DATE))  # deleted at H
    h = db.commit_ids()[-1]
    db.commit(Delete(PROPERTIES, db.NUM), author='u2')  # deleted above H
    before = result_rows(db.conn)
    compaction.compact(db.conn, h)
    assert result_rows(db.conn) == before
    assert db.conn.execute("SELECT commit_id, op FROM entity_log WHERE table_id = 14 AND k1 = ?",
                           (img,)).fetchall() == [(0, 3)]
    assert db.conn.execute("SELECT commit_id, op FROM entity_log WHERE table_id = 20 AND k1 = ?",
                           (db.DATE,)).fetchall() == [(0, 3)]
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 14 AND k1 = ?", sub) == 1
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id IN (2, 5) AND k2 = ?", sub) == 2
    # undoing the delete of NUM finds its values in the baseline
    db.undo('u2')
    assert db.num(ids['instances'][0]) == 10


# a compacted delete is kept until it is erased

def test_a_folded_delete_is_kept_until_erase_which_reports_its_media(db):
    _c, ids = import_tree(db, n=2, author='u1')
    img = ids['contents'][1]
    hsh = bytes(one(db, "SELECT hash FROM contents WHERE id = ?", img))
    r = db.remove(files=[ids['files'][1]], instances=[ids['instances'][1]], contents=[img], author='u1')
    later = db.set_num(3, instance=1, author='u2')
    assert compaction.compact(db.conn, r.commit.id) == r.commit.id
    # each keeps a marker
    assert db.conn.execute("SELECT commit_id, op FROM entity_log WHERE table_id = 14 AND k1 = ?",
                           (img,)).fetchall() == [(0, 3)]
    for t, k in ((10, ids['instances'][1]), (11, ids['files'][1])):
        assert db.conn.execute("SELECT commit_id, op FROM entity_log WHERE table_id = ? AND k1 = ?",
                               (t, k)).fetchall() == [(0, 3)]
    assert db.undo('u1') == []
    done = compaction.erase(db.conn)
    assert done.count == 3
    db.check()
    assert done.content_ids == (img,)
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 14 AND k1 = ?", img) == 0
    assert db.conn.execute("SELECT 1 FROM contents WHERE id = ?", (img,)).fetchone() is None
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 10 AND k1 = ?", ids['instances'][1]) == 0
    assert [c.id for c in db.undo('u2')] == [later.id]
    # the hash is free: the same picture gets a new id
    c = db.commit(Content(hsh), author='u1')
    assert c.new_ids[(CONTENTS, hsh)] != img and one(db, "SELECT id FROM contents WHERE hash = ?", hsh) != img


def test_a_scan_of_an_image_whose_delete_was_compacted_is_refused(db):
    """A compacted delete still holds its hash."""
    _c, ids = import_tree(db, n=2, author='u1')
    img = ids['contents'][1]
    db.commit(Value(db.DATE, img, '2024-03-03'), author='u1')
    hsh = bytes(one(db, "SELECT hash FROM contents WHERE id = ?", img))
    db.remove(contents=[img], author='u1')
    compaction.compact(db.conn, db.commit_ids()[-1])
    with pytest.raises(WriteError, match='used by|holds|taken|hash'):
        db.writer.commit('import', 'u2', [Create(CONTENTS, db.writer.reserve_ids('contents', 1)[0], {'hash': hsh})])
    assert one(db, "SELECT deleted FROM contents WHERE id = ?", img) == 1


def test_a_delete_above_h_keeps_the_image_values_folded_below_it(db):
    _c, ids = import_tree(db, n=2, author='u1')
    img = ids['contents'][1]
    db.commit(Value(db.DATE, img, '2024-03-03'), author='u1')
    h = db.commit_ids()[-1]
    db.remove(files=[ids['files'][1]], author='u2')  # above H
    compaction.compact(db.conn, h)
    db.undo('u2')
    assert db.value(db.DATE, img) == codec.parse_date('2024-03-03')


OWNERS = ['instance', 'property', 'tag', 'tag_list', 'image', 'subcontent']


def _owned_log_rows(db, owner, ids):
    where = {
        'instance': ("table_id IN (1, 4) AND k2 = ?", (ids['instance'],)),
        'property': ("table_id IN (1, 2, 4, 5) AND k1 = ?", (db.NUM,)),
        'tag': ("(table_id = 4 AND EXISTS (SELECT 1 FROM json_each(entity_log.value) WHERE value = ?)) "
                "OR (table_id = 1 AND k1 = ? AND value = ?)", (db.A1, db.MONO, db.M1)),
        'tag_list': ("table_id = 22 AND k1 IN (?, ?, ?) OR (table_id = 4 AND EXISTS "
                     "(SELECT 1 FROM json_each(entity_log.value) WHERE value = ?))", (db.A1, db.A2, db.A3, db.A1)),
        'image': ("table_id IN (2, 5) AND k2 IN (?, ?) OR table_id = 14 AND k1 = ?",
                  (ids['image'], ids['sub'], ids['sub'])),
        'subcontent': ("table_id IN (2, 5) AND k2 = ?", (ids['sub'],)),
    }[owner]
    return db.conn.execute(f"SELECT * FROM entity_log WHERE {where[0]}", where[1]).fetchall()


@pytest.mark.parametrize('owner', OWNERS)
def test_a_compacted_delete_keeps_what_its_owner_held_until_erase(db, owner):
    """A compaction keeps what a deleted owner holds; `erase` erases it all."""
    img, hsh = 3, codec.hash_from_hex('%040x' % 3)
    _c, sub = add_sub(db, parent=img)
    db.commit(Value(db.NUM, 3, 7), Value(db.TAGS, 3, [db.A1]), Value(db.MONO, 3, db.M1),
              Value(db.DATE, img, '2024-01-01'), Value(db.IMG_TAGS, img, [db.I1]),
              Value(db.DATE, sub, '2024-02-02'))
    ids = {'instance': 3, 'image': img, 'sub': sub}
    compaction.compact(db.conn, db.commit_ids()[-1])
    assert _owned_log_rows(db, owner, ids) != []
    if owner == 'instance':
        db.commit(Delete(INSTANCES, 3))
    elif owner == 'property':
        db.commit(Delete(PROPERTIES, db.NUM))
    elif owner == 'tag':
        db.commit(Delete(TAGS, db.A1), Delete(TAGS, db.M1))
    elif owner == 'tag_list':
        db.commit(Delete(TAG_LISTS, db.LIST_A))
    elif owner == 'image':
        db.remove(instances=[3], contents=[img])  # an instance delete keeps its content
    else:
        db.commit(Delete(CONTENTS, sub))
    compaction.compact(db.conn, db.commit_ids()[-1])
    db.check()
    held = _owned_log_rows(db, owner, ids)
    horizon = compaction.baseline(db.conn)
    assert held != [] and all(r[3] <= horizon for r in held)
    before = result_rows(db.conn)
    assert compaction.erase(db.conn).count >= 1
    db.check()
    after = result_rows(db.conn)
    assert after == before
    assert _owned_log_rows(db, owner, ids) == []
    assert_no_orphan_log_rows(db.conn)
    assert_ids_kept(db.conn)
    if owner in ('image', 'subcontent'):  # its row and its zone go
        assert one(db, "SELECT count(*) FROM content_zones WHERE content_id = ?", sub) == 0
        assert one(db, "SELECT count(*) FROM contents WHERE id = ?", sub) == 0
    if owner == 'image':  # the hash is free: the same picture gets a new id
        c = db.commit(Content(hsh))
        assert c.new_ids[(CONTENTS, hsh)] > img and db.conn.execute(
            "SELECT 1 FROM contents WHERE id = ?", (img,)).fetchone() is None


def test_a_compacted_delete_keeps_the_id_taken_until_erase(db):
    """A compacted delete keeps its id taken; after an erase, ids still go up."""
    db.set_num(7, instance=3)
    compaction.compact(db.conn, db.commit_ids()[-1])
    db.delete(INSTANCES, 3)
    compaction.compact(db.conn, db.commit_ids()[-1])
    with pytest.raises(WriteError, match='deleted'):
        db.commit(Create(INSTANCES, 3, {'contents': [1]}))
    compaction.erase(db.conn, [(INSTANCES, 3)])
    assert db.conn.execute("SELECT 1 FROM instances WHERE id = 3").fetchone() is None
    j = db.commit(Create(INSTANCES, -1, {'contents': [1]})).new_ids[(INSTANCES, -1)]
    assert j > 3


def test_a_compacted_undone_import_stays_deleted_until_erase(db):
    """The compaction keeps its objects hidden and their hashes taken; only the erase frees them."""
    _c, ids = import_tree(db, n=3, author='u1')
    kept = ids['contents'][0]
    hsh = bytes(one(db, "SELECT hash FROM contents WHERE id = ?", kept))
    db.commit(Value(db.DATE, kept, '2024-05-05'), author='u2')
    seq = db.seq()
    db.undo('u1')
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 0 AND id IN (?, ?, ?)", *ids['contents']) == 0
    assert {(CONTENTS, i) for i in ids['contents']} <= {(t[0], t[1]) for t in db.dead_rows(seq)}
    before = result_rows(db.conn), result_rows(db.conn, hidden=True)
    compaction.compact(db.conn, db.commit_ids()[-1])
    db.check()
    assert result_rows(db.conn) == before[0]
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 1 AND id IN (?, ?, ?)", *ids['contents']) == 3
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 2 AND k2 = ?", kept) == 1  # u2's value
    with pytest.raises(WriteError):
        db.writer.commit('import', 'u1', [Create(CONTENTS, db.writer.reserve_ids('contents', 1)[0], {'hash': hsh})])
    with pytest.raises(WriteError):  # its folder still holds its place
        db.commit(Create(FOLDERS, -1, {'source_id': ids['source'], 'parent': None, 'name': ''}), author='u1')
    assert set(ids['contents']) <= set(compaction.erase(db.conn).content_ids)
    db.check()
    _assert_forgotten(db, {CONTENTS: ids['contents'], FILES: ids['files'], FOLDERS: [ids['root'], ids['sub']],
                           INSTANCES: ids['instances'], FILE_SOURCES: [ids['source']]})
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 2 AND k2 = ?", kept) == 0
    c = db.commit(Content(hsh), author='u1')
    assert c.new_ids[(CONTENTS, hsh)] != kept and db.value(db.DATE, c.new_ids[(CONTENTS, hsh)]) is None
    db.check()


def test_compaction_keeps_the_contents_nothing_uses(db):
    h = codec.hash_from_hex('%040x' % 0xbee0)
    i = add_contents(db.writer, [h])[h]
    compaction.compact(db.conn, db.commit_ids()[-1])
    assert one(db, "SELECT deleted FROM contents WHERE id = ?", i) == 0
    seq = db.seq()
    compaction.compact(db.conn, 10 ** 9)
    assert db.seq() == seq
    db.check()


def test_compaction_keeps_the_files_of_an_import_undone_above_h(db):
    """The import can still be redone."""
    h = db.set_num(1, author='u2').id
    _c, ids = import_tree(db, n=2, author='u1')
    db.undo('u1')
    compaction.compact(db.conn, h)
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 0 AND id IN (?, ?)", *ids['contents']) == 0
    db.redo('u1')
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 0 AND id IN (?, ?)", *ids['contents']) == 2
    assert one(db, "SELECT count(*) FROM files WHERE deleted = 0 AND id IN (?, ?)", *ids['files']) == 2


def _forgotten(conn, table_id, i) -> bool:
    """Neither a row nor a log row is left."""
    return i is not None and conn.execute(f"SELECT 1 FROM {TABLES[table_id].table} WHERE id = ?", (i,)).fetchone() is None \
        and conn.execute("SELECT 1 FROM entity_log WHERE table_id = ? AND k1 = ? LIMIT 1", (table_id, i)).fetchone() is None


def assert_same(a, b):
    """The tables of `a` (never compacted) equal those of `b`: a compaction changes no row."""
    assert result_rows(a.conn) == result_rows(b.conn)


def assert_same_but_erased(a, b):
    """The tables of `a` (never compacted) equal those of `b`, once what `b` erased and the
    references to it are left out."""
    ra, rb = result_rows(a.conn), result_rows(b.conn)
    gone = lambda t, i: _forgotten(b.conn, t, i)
    fa, fb = ra.pop('contents'), rb.pop('contents')
    assert fb <= fa
    assert all(gone(CONTENTS, r[0]) for r in fa - fb)
    owners = {'files': ((0, FILES), (1, FOLDERS), (2, CONTENTS)), 'folders': ((0, FOLDERS), (1, FILE_SOURCES), (2, FOLDERS)),
              'instances': ((0, INSTANCES),), 'file_sources': ((0, FILE_SOURCES),), 'tags': ((0, TAGS), (1, TAG_LISTS)),
              'properties': ((0, PROPERTIES), (5, TAG_LISTS)), 'tag_lists': ((0, TAG_LISTS),), 'property_groups': ((0, PROPERTY_GROUPS),),
              'instance_values': ((0, PROPERTIES), (1, INSTANCES)), 'content_values': ((0, PROPERTIES), (1, CONTENTS)),
              'instance_tag_values': ((0, PROPERTIES), (1, INSTANCES), (2, TAGS)),
              'content_tag_values': ((0, PROPERTIES), (1, CONTENTS), (2, TAGS))}
    soft = {'properties': {7: PROPERTY_GROUPS}}  # {column index: table it refers to}

    def as_b(table, row):
        if any(gone(t, row[n]) for n, t in owners.get(table, ())):
            return None
        row = list(row)
        for n, t in soft.get(table, {}).items():
            if n < len(row) and gone(t, row[n]):
                row[n] = None
        if table == 'instances' and row[1] is not None:
            kept = [c for c in json.loads(row[1]) if not gone(CONTENTS, c)]
            row[1] = json.dumps(kept, separators=(',', ':'))
        if table == 'tags' and row[2] is not None:
            row[2] = json.dumps([p for p in json.loads(row[2]) if not gone(TAGS, p)], separators=(',', ':'))
        return tuple(row)
    for table, rows in ra.items():
        seen = {r for r in (as_b(table, r) for r in rows) if r is not None}
        if table in ('instance_values', 'content_values'):  # a `tag` cell of an erased tag
            seen = {r for r in seen if not (isinstance(r[2], int) and gone(TAGS, r[2]) and r not in rb[table])}
        assert seen == rb[table], table


def assert_no_orphan_log_rows(conn):
    """No log row is left of an entity whose owner has neither a row nor a log row."""
    def orphans(sql):
        return conn.execute(sql).fetchall()
    gone = "NOT EXISTS (SELECT 1 FROM {t} WHERE id = {c}) AND NOT EXISTS " \
           "(SELECT 1 FROM entity_log o WHERE o.table_id = {tid} AND o.{k} = {c})"
    checks = {
        'property': f"table_id IN (1, 2, 4, 5) AND " + gone.format(t='properties', c='e.k1', tid=20, k='k1'),
        'instance': f"table_id IN (1, 4) AND " + gone.format(t='instances', c='e.k2', tid=10, k='k1'),
        'content': f"table_id IN (2, 5) AND " + gone.format(t='contents', c='e.k2', tid=14, k='k1'),
        'tag': "table_id IN (4, 5) AND EXISTS (SELECT 1 FROM json_each(e.value) j WHERE "
               + gone.format(t='tags', c="iif(j.type = 'array', json_extract(j.value, '$[0]'), j.value)", tid=22, k='k1') + ")",
        'subcontent parent': f"table_id = 14 AND k1 IN (SELECT z.content_id FROM content_zones z WHERE "
                             + gone.format(t='contents', c='z.parent_id', tid=14, k='k1') + ")",
    }
    for owner, where in checks.items():
        assert orphans(f"SELECT * FROM entity_log e WHERE {where}") == [], f"log rows of a gone {owner}"


@pytest.mark.parametrize('seed', range(8))
def test_compaction_in_a_random_structural_history_changes_no_resolution(tmp_path, seed):
    """With structure, subcontents and deletes: a compacted copy stays equal to the original."""
    rng = random.Random(1000 + seed)
    db = Db(tmp_path / 'a.db')
    who = db.commit(Create(PROPERTIES, -1, {'dtype': 'text', 'mode': 'content', 'name': 'who'}),
                    author=None).new_ids[(PROPERTIES, -1)]
    for _ in range(80):
        action = rng.choices(['write', 'undo', 'redo', 'delete'], weights=[6, 2, 1, 2])[0]
        author = rng.choice(['u1', 'u2', None])
        try:
            if action == 'write':
                db.commit(*_random_structural_write(db, rng, who), author=author)
            elif action == 'undo':
                db.undo(author)
            elif action == 'redo':
                db.redo(author)
            else:
                table, kw = rng.choice([('instances', 'instances'), ('file_sources', 'sources'),
                                        ('folders', 'folders'), ('files', 'files')])
                ids = [r[0] for r in db.conn.execute(f"SELECT id FROM {table}")]
                if ids:
                    db.remove(**{kw: [rng.choice(ids)]}, author=author)
        except (WriteError, ValueTypeError):
            pass
    db.check()
    db.close()
    shutil.copy(tmp_path / 'a.db', tmp_path / 'b.db')
    a, b = Db.__new__(Db), Db.__new__(Db)
    for d, name in ((a, 'a.db'), (b, 'b.db')):
        d.conn = open_data_db(tmp_path / name)
        d.writer = AppWriter(d.conn)
        d.writer.undone = {k: set(v) for k, v in db.writer.undone.items()}
    h = rng.choice(a.commit_ids())
    compaction.compact(b.conn, h, batch_size=rng.choice([1, 7, 1000]))
    assert_same(a, b)
    b.check()
    for _ in range(40):
        author = rng.choice(['u1', 'u2', None])
        op = rng.choice(['undo', 'redo'])
        fb = getattr(b.writer, op)(author)
        for c in fb:
            a.writer.set_commit_active(c.id, op == 'redo')
        assert_same(a, b)
        b.check()
    assert_no_orphan_log_rows(b.conn)
    assert_ids_kept(b.conn)
    compaction.compact(b.conn, 10 ** 9)
    assert_same(a, b)
    b.check()
    assert_no_orphan_log_rows(b.conn)
    assert_ids_kept(b.conn)
    compaction.erase(b.conn)
    assert_same_but_erased(a, b)
    b.check()
    assert_no_orphan_log_rows(b.conn)
    assert_ids_kept(b.conn)
    assert one(b, "SELECT count(*) FROM entity_log WHERE commit_id <= (SELECT horizon FROM baseline) "
                  "AND op = 3") == 0
    a.close()
    b.close()


@pytest.mark.parametrize('seed', range(8))
def test_compaction_in_a_random_history_changes_no_resolution(tmp_path, seed):
    """The same later operations on a history and its compacted copy give the same tables."""
    rng = random.Random(seed)
    db = Db(tmp_path / 'a.db')
    for _ in range(60):
        action = rng.choices(['write', 'undo', 'redo'], weights=[6, 2, 1])[0]
        author = rng.choice(['u1', 'u2', None])
        try:
            if action == 'write':
                db.commit(*_random_write(db, rng, None), author=author)
            elif action == 'undo':
                db.undo(author)
            else:
                db.redo(author)
        except (WriteError, ValueTypeError):
            pass
    db.close()
    shutil.copy(tmp_path / 'a.db', tmp_path / 'b.db')
    a, b = Db.__new__(Db), Db.__new__(Db)
    for d, name in ((a, 'a.db'), (b, 'b.db')):
        d.conn = open_data_db(tmp_path / name)
        d.writer = AppWriter(d.conn)
        d.writer.undone = {k: set(v) for k, v in db.writer.undone.items()}
    ids = a.commit_ids()
    h = rng.choice(ids)
    compaction.compact(b.conn, h, batch_size=rng.choice([1, 7, 1000]))
    assert_same(a, b)
    b_ids = set(b.commit_ids())
    for _ in range(40):
        author = rng.choice(['u1', 'u2', None])
        op = rng.choice(['undo', 'redo', 'flip'])
        if op == 'flip':
            if not b_ids:
                continue
            cid = rng.choice(sorted(b_ids))
            active = rng.random() < 0.5
            a.writer.set_commit_active(cid, active)
            b.writer.set_commit_active(cid, active)
        else:
            # `b` cannot flip what it folded: flip in `a` what flipped in `b`
            fb = getattr(b.writer, op)(author)
            for c in fb:
                a.writer.set_commit_active(c.id, op == 'redo')
        assert_same(a, b)
    b.check()
    assert_no_orphan_log_rows(b.conn)
    assert_ids_kept(b.conn)
    compaction.compact(b.conn, 10 ** 9)
    assert_same(a, b)
    b.check()
    assert_no_orphan_log_rows(b.conn)
    assert_ids_kept(b.conn)
    compaction.erase(b.conn)
    assert_same_but_erased(a, b)
    b.check()
    assert_no_orphan_log_rows(b.conn)
    assert_ids_kept(b.conn)
    assert one(b, "SELECT count(*) FROM entity_log WHERE commit_id <= (SELECT horizon FROM baseline) "
                  "AND op = 3") == 0
    a.close()
    b.close()


# `erase`

def test_erase_erases_a_delete_that_is_still_undoable(db):
    db.set_num(4, instance=3)
    d = db.delete(INSTANCES, 3)
    before = result_rows(db.conn)
    assert compaction.erase(db.conn).count == 1
    assert result_rows(db.conn) == before  # readers see no change
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id IN (1, 10) AND k2 IN (0, 3) "
                   "AND (k1 = 3 OR k2 = 3)") == 0
    assert d.id not in db.commit_ids()  # left empty, the delete commit goes
    assert db.row('instances', 3) is None
    db.undo()  # nothing brings it back
    assert db.row('instances', 3) is None


def test_erase_leaves_an_object_whose_delete_is_undone(db):
    db.delete(INSTANCES, 3)
    db.undo()
    assert compaction.erase(db.conn).count == 0
    assert db.row('instances', 3) is not None


def test_erase_erases_what_a_deleted_property_owns(db):
    p = db.commit(Create(PROPERTIES, -1, {'dtype': 'number', 'mode': 'instance', 'name': 'p'}),
                  Value(-1, 4, 7)).new_ids[(PROPERTIES, -1)]
    db.set(p, 5, 8)
    db.delete(PROPERTIES, p)
    assert compaction.erase(db.conn, [(PROPERTIES, p)]).count == 1
    assert one(db, "SELECT count(*) FROM entity_log WHERE (table_id = 20 AND k1 = ?) "
                   "OR (table_id = 1 AND k1 = ?)", p, p) == 0


def test_erase_keeps_the_replay_over_random_histories(tmp_path):
    rnd = random.Random(7)
    for run in range(6):
        d = Db(tmp_path / f'r{run}.db')
        try:
            for _ in range(40):
                author = rnd.choice(['u1', 'u2'])
                try:
                    if rnd.random() < 0.2:
                        d.undo(author)
                    else:
                        d.commit(*_random_write(d, rnd, None), author=author)
                except (WriteError, ValueTypeError):
                    pass
                if rnd.random() < 0.15 and d.commit_ids()[1:]:
                    d.flip(rnd.choice(d.commit_ids()[1:]), rnd.random() < 0.3)
                    d.check()
                if rnd.random() < 0.05:
                    before = result_rows(d.conn)
                    compaction.erase(d.conn)
                    after = result_rows(d.conn)
                    assert after == before
                    d.check()
        finally:
            d.close()


# what names an erased object is erased too or forgets it, for good

def _assert_forgotten(db, gone, contents=()):
    for table_id, ids in gone.items():
        for i in ids:
            assert _forgotten(db.conn, table_id, i), (table_id, i)
    assert not {r[0] for r in db.conn.execute("SELECT content_id FROM instance_contents")} & set(contents)
    for (changes,) in db.conn.execute(f"SELECT changes FROM entity_log WHERE table_id = {INSTANCES} AND changes IS NOT NULL"):
        assert not set(json.loads(changes).get('contents') or ()) & set(contents)
    for (changes,) in db.conn.execute(f"SELECT changes FROM entity_log WHERE table_id = {FILES} AND changes IS NOT NULL"):
        c = json.loads(changes)
        assert c.get('content_id') not in contents and c.get('folder_id') not in gone.get(FOLDERS, ())


def _assert_never_back(db, gone, contents=()):
    """Flip every commit off and on, then undo and redo every author: nothing erased returns."""
    _assert_forgotten(db, gone, contents)
    for cid in db.commit_ids():
        for active in (False, True):
            db.flip(cid, active)
            _assert_forgotten(db, gone, contents)
            db.check()
    for author in ('u1', 'u2', 'u3', None):
        for op in ('undo', 'undo', 'redo', 'redo'):
            getattr(db.writer, op)(author)
            _assert_forgotten(db, gone, contents)
            db.check()


def test_erasing_a_folder_alone_erases_its_subfolders_and_files(db):
    _c, ids = import_tree(db, n=4, author='u1')
    db.remove(folders=[ids['root']], author='u3')  # with its files and instances
    assert compaction.erase(db.conn, [(FOLDERS, ids['root'])]).count == 1
    db.check()
    gone = {FOLDERS: [ids['root'], ids['sub']], FILES: ids['files']}
    assert one(db, "SELECT count(*) FROM hidden_links") == 0
    # the source stays; the instances forget the erased files
    assert one(db, "SELECT count(*) FROM file_sources WHERE id = ?", ids['source']) == 1
    _assert_never_back(db, gone)


def test_erasing_a_source_erases_its_folders_and_files(db):
    _c, ids = import_tree(db, n=4, author='u1')
    db.remove(sources=[ids['source']], author='u3')
    assert compaction.erase(db.conn, [(FILE_SOURCES, ids['source'])]).count == 1
    db.check()
    gone = {FILE_SOURCES: [ids['source']], FOLDERS: [ids['root'], ids['sub']], FILES: ids['files']}
    _assert_never_back(db, gone)


def test_erasing_a_content_erases_its_files_and_strips_the_instances(db):
    """Another author's file on it goes too. Their instances stay, without it."""
    _c, ids = import_tree(db, n=2, author='u1')
    hx = codec.hash_from_hex('%040x' % 0xfeed)
    a = db.commit(Content(hx), author='u1')
    cx = a.new_ids[(CONTENTS, hx)]
    keep = ids['contents'][0]
    b = db.commit(Create(FILES, -1, {'folder_id': ids['root'], 'content_id': cx, 'name': 'x.jpg'}),
                  Create(INSTANCES, -1, {'contents': [cx]}),
                  Create(INSTANCES, -2, {'contents': [keep, cx]}),
                  author='u2')
    fx, only, both = (b.new_ids[k] for k in ((FILES, -1), (INSTANCES, -1), (INSTANCES, -2)))
    db.commit(Update(INSTANCES, both, {'contents': [cx, keep]}), author='u2')
    db.flip(a, False)
    assert compaction.erase(db.conn).count
    db.check()
    gone = {CONTENTS: [cx], FILES: [fx]}
    assert one(db, "SELECT deleted FROM instances WHERE id = ?", only) == 0
    assert one(db, "SELECT json_group_array(content_id) FROM instance_contents WHERE instance_id = ?", both) == f'[{keep}]'
    _assert_never_back(db, gone, contents=[cx])
    assert one(db, "SELECT count(*) FROM instances WHERE id = ?", both) == 1


def test_erasing_a_compacted_undone_import_strips_its_contents_from_later_instances(db):
    """A later file in the erased import goes too. The later instances stay, without its contents."""
    _c, ids = import_tree(db, n=2, author='u1')
    c1 = ids['contents'][0]
    h2 = codec.hash_from_hex('%040x' % 0xbeef)
    w = db.commit(Content(h2), Create(INSTANCES, -1, {'contents': [c1, h2]}),
                  Create(INSTANCES, -2, {'contents': [c1]}),
                  Create(FILES, -1, {'folder_id': ids['sub'], 'content_id': h2, 'name': 'late.jpg'}),
                  author='u2')
    c2 = w.new_ids[(CONTENTS, h2)]
    mixed, only, late = (w.new_ids[k] for k in ((INSTANCES, -1), (INSTANCES, -2), (FILES, -1)))
    db.undo('u1')
    top = db.commit(Create(TAG_LISTS, -1, {'name': 'x'}), author='u3')
    before = result_rows(db.conn)
    compaction.compact(db.conn, top.id)
    db.check()
    assert result_rows(db.conn) == before
    compaction.erase(db.conn)
    db.check()
    gone = {CONTENTS: ids['contents'], FILES: ids['files'] + [late], INSTANCES: ids['instances'],
            FOLDERS: [ids['root'], ids['sub']], FILE_SOURCES: [ids['source']]}
    assert one(db, "SELECT json_group_array(content_id) FROM instance_contents WHERE instance_id = ?", mixed) == f'[{c2}]'
    _assert_never_back(db, gone, contents=ids['contents'])


def test_every_client_reloads_after_a_compaction_or_an_erase(db):
    """One that does nothing asks for nothing."""
    r = Reader(db.conn)

    def reload_asked(action, *args) -> bool:
        seq = r.sequence()
        action(db.conn, *args)
        assert r.changes_since(r.sequence()) is not None
        assert r.sequence() == r.erasure() if r.sequence() > seq else r.changes_since(seq) is not None
        return r.changes_since(seq) is None

    assert not reload_asked(compaction.erase)
    db.commit(Delete(INSTANCES, 3))
    assert reload_asked(compaction.erase) and not reload_asked(compaction.erase)
    top = db.set_num(2)
    assert reload_asked(compaction.compact, top.id) and not reload_asked(compaction.compact, top.id)
    db.check()


def test_a_client_older_than_a_compaction_never_keeps_an_undone_value(db):
    """The tag is deleted, then its value undone and compacted: the tag comes back, not the value."""
    value = db.commit(Value(db.MONO, 1, db.M1))
    seen = db.seq()
    gone = db.commit(Delete(TAGS, db.M1))
    db.flip(value.id, False)
    compaction.compact(db.conn, value.id)
    db.flip(gone.id, False)
    assert db.mono() is None and Reader(db.conn).changes_since(seen) is None


# erased tags and `tag` cells

@pytest.mark.parametrize('compacted', [False, True])
@pytest.mark.parametrize('what', ['tag', 'list'])
@pytest.mark.parametrize('prop, tag, tag_list', [('MONO', 'M1', 'LIST_M'), ('IMG_MONO', 'I1', 'LIST_I')])
def test_an_erased_tag_leaves_the_tag_cells(db, prop, tag, tag_list, what, compacted):
    pid = getattr(db, prop)
    db.set(pid, 1, getattr(db, tag))
    done = db.delete(TAGS, getattr(db, tag)) if what == 'tag' else db.delete(TAG_LISTS, getattr(db, tag_list))
    if compacted:
        compaction.compact(db.conn, done.id)
    assert compaction.erase(db.conn).count >= 1
    assert db.value(pid, 1) is None
    db.check()


def test_erasing_a_tag_whose_creation_is_off_clears_its_cells(db):
    made = db.commit(Create(TAGS, -1, {'list_id': db.LIST_M, 'value': 'new'}), author='a')
    tag = made.new_ids[(TAGS, -1)]
    db.set(db.MONO, 1, tag)
    db.flip(made, False)
    assert compaction.erase(db.conn).count == 1
    assert db.value(db.MONO, 1) is None and tag not in db.tag_ids()


def test_a_compaction_keeps_a_later_restore(db):
    """The creation is compacted while off: the restore still decides, before and after."""
    made = db.commit(Create(PROPERTY_GROUPS, -1, {'name': 'g'}))
    group = made.new_ids[(PROPERTY_GROUPS, -1)]
    gone = db.commit(Delete(PROPERTY_GROUPS, group))
    back = db.commit(Restore(PROPERTY_GROUPS, group))
    db.flip(made.id, False)
    shown = lambda: group in Reader(db.conn).property_groups()
    assert shown()
    compaction.compact(db.conn, gone.id)
    assert shown()
    db.flip(back, False)
    assert not shown()
    db.check()


def test_a_compacted_commit_leaves_its_group(db):
    first = db.set_num(1)
    db.commit(Create(PROPERTY_GROUPS, -1, {'name': 'g'}), group_id=first.id)
    compaction.compact(db.conn, db.commit_ids()[-1])
    groups = db.conn.execute("SELECT group_id FROM commits WHERE id > 0").fetchall()
    assert groups and set(groups) == {(None,)}


# `erase_source`: a scoped erase keeps everything that is not the source's own

def _source_with_files(db, root, content_ids, author='u1'):
    """A source with root and sub folder and one file per content, in one commit."""
    w = [Create(FILE_SOURCES, -1, {'dtype': 'local', 'name': root, 'root_url': root}),
         Create(FOLDERS, -1, {'source_id': -1, 'parent': None, 'name': ''}),
         Create(FOLDERS, -2, {'source_id': -1, 'parent': -1, 'name': 'sub'})]
    for i, content_id in enumerate(content_ids, 1):
        w.append(Create(FILES, -i, {'folder_id': -1 if i % 2 else -2, 'content_id': content_id,
                                    'name': f'f{i}.jpg'}))
    c = db.commit(*w, author=author)
    n = c.new_ids
    return {'commit': c, 'source': n[(FILE_SOURCES, -1)], 'root': n[(FOLDERS, -1)], 'sub': n[(FOLDERS, -2)],
            'files': [n[(FILES, -i)] for i in range(1, len(content_ids) + 1)]}


def _log_of_key(db, table_id, key):
    return db.conn.execute("SELECT * FROM entity_log WHERE table_id = ? AND k1 = ? ORDER BY k2, commit_id",
                           (table_id, key)).fetchall()


def test_a_scoped_erase_of_a_source_leaves_everything_else(db):
    hashes = [codec.hash_from_hex(H[i]) for i in range(1, 8)]
    c1, c2, c3, c4, c5 = (add_contents(db.writer, [h])[h] for h in hashes[:5])
    sub1 = add_sub(db, parent=c1)[1]
    sub1b = add_sub(db, parent=c1, coords=(1, 1, 2, 2))[1]
    sub5 = add_sub(db, parent=c5)[1]
    sub4 = add_sub(db, parent=c4)[1]
    db.commit(Value(db.DATE, c1, '2024-01-01'), Value(db.IMG_TAGS, sub1, [db.I1]),
              Value(db.DATE, sub5, '2024-02-02'), author='u1')
    inst = db.commit(Create(INSTANCES, -1, {'contents': [c1, sub1]}), author='u1').new_ids[(INSTANCES, -1)]

    a = _source_with_files(db, '/a', [c1, c2, c5])
    b = _source_with_files(db, '/b', [c2, c3])
    c = _source_with_files(db, '/c', [c4])
    dead_b_file = b['files'][1]
    b_file = db.conn.execute("SELECT folder_id, name FROM files WHERE id = ?", (dead_b_file,)).fetchone()
    db.commit(Delete(FILES, dead_b_file), author='u3')

    # unrelated deleted objects: an instance, a tag, a property, a content and source C
    del_inst = db.commit(Delete(INSTANCES, 2), author='u2')
    del_tag = db.commit(Delete(TAGS, db.M3), author='u2')
    prop = db.commit(Create(PROPERTIES, -1, {'dtype': 'number', 'mode': 'instance', 'name': 'gone'}),
                     author='u2').new_ids[(PROPERTIES, -1)]
    db.commit(Value(prop, 3, 9), author='u2')
    del_prop = db.commit(Delete(PROPERTIES, prop), author='u2')
    del_c = db.remove(sources=[c['source']], contents=[c4], author='u2')
    # an unrelated cleared cell (dead cell)
    db.set_num(5, instance=3)
    db.set_num(None, instance=3)
    assert one(db, "SELECT count(*) FROM instance_values WHERE property_id = ? AND instance_id = 3 "
                   "AND deleted = 1", db.NUM) == 1

    # soft delete source A and its contents only there (c2 is shared with alive B)
    db.remove(sources=[a['source']], contents=[c1, c5], author='u1')
    assert one(db, "SELECT deleted FROM contents WHERE id = ?", c2) == 0

    # snapshots of the unrelated rows, logs and commits that the scoped erase must not touch
    unrelated_keys = [(INSTANCES, 2), (TAGS, db.M3), (PROPERTIES, prop), (CONTENTS, c4),
                      (CONTENTS, sub4), (FILE_SOURCES, c['source']), (FILES, dead_b_file)]
    before_rows = {k: db.conn.execute(
        f"SELECT * FROM {TABLES[k[0]].table} WHERE id = ?", (k[1],)).fetchall() for k in unrelated_keys}
    before_logs = {k: _log_of_key(db, *k) for k in unrelated_keys}
    unrelated_commits = [del_inst.id, del_tag.id, del_prop.id, del_c.commit.id, b['commit'].id, c['commit'].id]
    before_dead = _log_of_key(db, INSTANCES, inst)

    done = compaction.erase_source(db.conn, a['source'], [c1, c5])
    assert done.count == 3
    assert done.content_ids == tuple(sorted([c1, c5, sub1, sub1b, sub5]))
    assert done.file_ids == tuple(sorted(a['files']))
    assert done.skipped_content_ids == ()

    # A, its folders/files, its root contents and their subcontents/values/log rows are gone
    for table_id, ids in ((FILE_SOURCES, [a['source']]), (FOLDERS, [a['root'], a['sub']]),
                          (FILES, a['files']), (CONTENTS, [c1, c5, sub1, sub1b, sub5])):
        for i in ids:
            assert _forgotten(db.conn, table_id, i), (table_id, i)
    assert one(db, "SELECT count(*) FROM content_values WHERE content_id IN (?, ?, ?)", c1, sub1, sub5) == 0
    assert one(db, "SELECT count(*) FROM content_tag_values WHERE content_id = ?", sub1) == 0
    assert one(db, "SELECT count(*) FROM content_zones WHERE content_id IN (?, ?, ?)",
               sub1, sub1b, sub5) == 0
    # surviving shared content and B's files stay alive
    assert one(db, "SELECT deleted FROM contents WHERE id = ?", c2) == 0
    assert one(db, "SELECT count(*) FROM files WHERE deleted = 0 AND content_id = ?", c2) == 1
    assert one(db, "SELECT deleted FROM contents WHERE id = ?", c3) == 0
    # the instance stays with the erased content stripped
    assert one(db, "SELECT deleted FROM instances WHERE id = ?", inst) == 0
    assert [r[0] for r in db.conn.execute(
        "SELECT content_id FROM instance_contents WHERE instance_id = ?", (inst,))] == []
    assert _log_of_key(db, INSTANCES, inst) != before_dead   # its log row was stripped

    # unrelated deleted objects keep their rows, logs and commits
    for k in unrelated_keys:
        assert db.conn.execute(f"SELECT * FROM {TABLES[k[0]].table} WHERE id = ?", (k[1],)).fetchall() == before_rows[k]
        assert _log_of_key(db, *k) == before_logs[k]
    kept_commits = {r[0] for r in db.conn.execute("SELECT id FROM commits")}
    assert set(unrelated_commits) <= kept_commits
    assert _log_of_key(db, INSTANCES, 2) == before_logs[(INSTANCES, 2)]
    assert one(db, "SELECT count(*) FROM instance_values WHERE property_id = ? AND instance_id = 3 "
                   "AND deleted = 1", db.NUM) == 1
    # its unique key stays taken
    with pytest.raises(ConflictError, match='keeps its place'):
        db.commit(Create(FILES, -1, {'folder_id': b_file[0], 'content_id': c3, 'name': b_file[1]}), author='u3')
    # an unrelated deleted object is still restorable
    db.undo('u2')   # source C and its content
    assert one(db, "SELECT deleted FROM file_sources WHERE id = ?", c['source']) == 0
    assert one(db, "SELECT deleted FROM contents WHERE id = ?", c4) == 0
    db.check()

    # re-purge is a no-op without a reload; a missing source too
    seq = db.seq()
    assert compaction.erase_source(db.conn, a['source'], [c1, c5]) == compaction.Erased(0)
    assert compaction.erase_source(db.conn, 10_000, [c1]) == compaction.Erased(0)
    assert db.seq() == seq
    # an alive source is refused, and an explicit subcontent is skipped
    with pytest.raises(WriteError, match='not deleted'):
        compaction.erase_source(db.conn, b['source'])
    assert db.seq() == seq


def test_a_content_shared_with_a_deleted_source_is_skipped_and_reported(db):
    hx, hy = (codec.hash_from_hex(H[i]) for i in (10, 11))
    ids = add_contents(db.writer, [hx, hy])
    x, y = ids[hx], ids[hy]
    a = _source_with_files(db, '/a', [x, y])
    b = _source_with_files(db, '/b', [x])
    db.remove(sources=[b['source']], author='u2')          # B is deleted, its file row and folder stay
    db.remove(sources=[a['source']], contents=[x, y], author='u1')

    before_b_file = db.conn.execute("SELECT * FROM files WHERE id = ?", (b['files'][0],)).fetchall()
    before_b_log = _log_of_key(db, FILES, b['files'][0])
    before_x_log = _log_of_key(db, CONTENTS, x)
    done = compaction.erase_source(db.conn, a['source'], [x, y])
    assert done.skipped_content_ids == (x,)
    assert done.content_ids == (y,)
    assert done.file_ids == tuple(sorted(a['files']))
    # y and source A's tree are gone; x, its B file and B's deleted source stay
    assert _forgotten(db.conn, CONTENTS, y)
    for table_id, ids in ((FILE_SOURCES, [a['source']]), (FOLDERS, [a['root'], a['sub']]),
                          (FILES, a['files'])):
        for i in ids:
            assert _forgotten(db.conn, table_id, i)
    assert one(db, "SELECT deleted FROM contents WHERE id = ?", x) == 1
    assert one(db, "SELECT deleted FROM file_sources WHERE id = ?", b['source']) == 1
    assert db.conn.execute("SELECT * FROM files WHERE id = ?", (b['files'][0],)).fetchall() == before_b_file
    assert _log_of_key(db, FILES, b['files'][0]) == before_b_log
    assert _log_of_key(db, CONTENTS, x) == before_x_log
    db.check()
    # once B is the only remaining source owner of x, B's purge can take it
    done = compaction.erase_source(db.conn, b['source'], [x])
    assert done.content_ids == (x,) and done.skipped_content_ids == ()
    assert _forgotten(db.conn, CONTENTS, x)
    db.check()


def test_subcontents_are_never_selected_on_their_own(db):
    hashes = [codec.hash_from_hex(H[i]) for i in range(20, 26)]
    root_u, sub_u, root_r, sub_r1, sub_r2, root_d = (add_contents(db.writer, [h])[h] for h in hashes)
    sub_u = add_sub(db, parent=root_u)[1]
    sub_r1 = add_sub(db, parent=root_r)[1]
    sub_r2 = add_sub(db, parent=root_r, coords=(2, 2, 5, 5))[1]
    sub_d = add_sub(db, parent=root_d)[1]
    db.commit(Value(db.DATE, sub_r1, '2024-03-03'), Value(db.IMG_TAGS, sub_r2, [db.I2]),
              Value(db.DATE, sub_u, '2024-04-04'), author='u1')
    inst = db.commit(Create(INSTANCES, -1, {'contents': [root_r, sub_r1]}), author='u1').new_ids[(INSTANCES, -1)]

    alive = _source_with_files(db, '/alive', [root_u])     # owns root_u; sub_u is independently deleted
    a = _source_with_files(db, '/a', [root_r])
    d = _source_with_files(db, '/d', [root_d])
    db.commit(Delete(CONTENTS, sub_u), author='u2')        # zero files, deleted subcontent of a live root

    db.remove(sources=[a['source']], contents=[root_r], author='u1')
    db.remove(sources=[d['source']], contents=[root_d], author='u1')

    # an explicit subcontent id is skipped; the root cascades to its own subcontents
    done = compaction.erase_source(db.conn, a['source'], [root_r, sub_u])
    assert done.skipped_content_ids == (sub_u,)
    assert done.content_ids == tuple(sorted([root_r, sub_r1, sub_r2]))
    assert done.file_ids == tuple(sorted(a['files']))
    assert _forgotten(db.conn, CONTENTS, root_r)
    for sub in (sub_r1, sub_r2):
        assert _forgotten(db.conn, CONTENTS, sub)
        assert one(db, "SELECT count(*) FROM content_zones WHERE content_id = ?", sub) == 0
    assert one(db, "SELECT count(*) FROM content_values WHERE content_id = ?", sub_r1) == 0
    assert one(db, "SELECT count(*) FROM content_tag_values WHERE content_id = ?", sub_r2) == 0
    # the instance is kept, stripped of the erased contents
    assert one(db, "SELECT deleted FROM instances WHERE id = ?", inst) == 0
    assert one(db, "SELECT count(*) FROM instance_contents WHERE instance_id = ?", inst) == 0
    # the unrelated deleted subcontent with no file is untouched
    assert one(db, "SELECT deleted FROM contents WHERE id = ?", sub_u) == 1
    assert one(db, "SELECT count(*) FROM content_zones WHERE content_id = ?", sub_u) == 1
    assert _log_of_key(db, CONTENTS, sub_u) != []
    db.check()

    # fallback selection (content_ids=None) selects roots only, not zero-file subcontents
    seq = db.seq()
    done = compaction.erase_source(db.conn, d['source'])
    assert done.content_ids == tuple(sorted([root_d, sub_d]))
    assert _forgotten(db.conn, CONTENTS, root_d) and _forgotten(db.conn, CONTENTS, sub_d)
    assert one(db, "SELECT deleted FROM contents WHERE id = ?", sub_u) == 1
    assert one(db, "SELECT deleted FROM contents WHERE id = ?", root_u) == 0
    assert db.seq() > seq
    db.check()


@pytest.mark.parametrize('seed', range(4))
def test_random_scoped_source_erases_keep_the_model_valid(tmp_path, seed):
    rng = random.Random(100 + seed)
    db = Db(tmp_path / f'scoped{seed}.db')
    made = 0

    def new_source():
        nonlocal made
        hs = [codec.hash_from_hex('%040x' % (10 ** 6 + seed * 1000 + made + k)) for k in range(3)]
        made += 3
        ids = add_contents(db.writer, hs)
        roots = [ids[h] for h in hs[:2]]
        a = _source_with_files(db, f'/r{seed}/{made}', roots)
        add_sub(db, parent=roots[0])
        add_sub(db, parent=roots[1], coords=(1, 2, 3, 4))
        return a

    try:
        for _ in range(4):
            new_source()
        for _ in range(30):
            op = rng.choices(['new_source', 'soft_delete', 'delete_sub', 'purge', 'undo', 'redo'],
                             [1, 3, 2, 3, 2, 1])[0]
            try:
                if op == 'new_source':
                    new_source()
                elif op == 'soft_delete':
                    sources = [r[0] for r in db.conn.execute(
                        "SELECT id FROM file_sources WHERE deleted = 0")]
                    if sources:
                        sid = rng.choice(sources)
                        roots = [r[0] for r in db.conn.execute(
                            "SELECT DISTINCT f.content_id FROM files f JOIN folders fo ON fo.id = f.folder_id "
                            "WHERE fo.source_id = ? AND f.deleted = 0", (sid,))]
                        db.remove(sources=[sid], contents=roots, author=rng.choice(['u1', 'u2']))
                elif op == 'delete_sub':
                    subs = [r[0] for r in db.conn.execute(
                        "SELECT c.id FROM contents c JOIN content_zones z ON z.content_id = c.id "
                        "WHERE c.deleted = 0")]
                    if subs:
                        db.commit(Delete(CONTENTS, rng.choice(subs)), author=rng.choice(['u1', 'u2']))
                elif op == 'purge':
                    deleted = [r[0] for r in db.conn.execute(
                        "SELECT id FROM file_sources WHERE deleted = 1")]
                    if deleted:
                        sid = rng.choice(deleted)
                        seq = db.seq()
                        done = compaction.erase_source(db.conn, sid)
                        assert db.seq() > seq and done.count >= 1
                        # a second erase is a no-op without a new sequence
                        seq2 = db.seq()
                        again = compaction.erase_source(db.conn, sid)
                        assert again == compaction.Erased(0) and db.seq() == seq2
                elif op == 'undo':
                    db.undo(rng.choice(['u1', 'u2']))
                else:
                    db.redo(rng.choice(['u1', 'u2']))
            except (WriteError, ValueTypeError):
                pass
            db.check()
            assert db.conn.execute("SELECT 1 FROM content_zones z LEFT JOIN contents p ON p.id = z.parent_id "
                                   "WHERE p.id IS NULL LIMIT 1").fetchone() is None
            assert db.conn.execute("SELECT 1 FROM content_zones z LEFT JOIN contents c ON c.id = z.content_id "
                                   "WHERE c.id IS NULL LIMIT 1").fetchone() is None
        assert db.conn.execute("PRAGMA integrity_check").fetchone() == ('ok',)
    finally:
        db.close()
