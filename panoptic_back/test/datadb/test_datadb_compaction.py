"""Compaction (layout §7 rule 11): horizon, freeze, fold in
batches owned rows first, end, resume after a crash, idempotence. Deleted objects are kept as
markers with what they own; never-created ones are dropped; `erase_deleted` erases."""
import json
import random
import shutil

import pytest

from datadb_harness import Db, Content, add_contents, assert_ids_kept
from test_datadb_structure import import_tree, add_sub, SUB
from panoptic.core.databases.datadb import compaction
from panoptic_datadb.codec import ValueTypeError
from panoptic_datadb.errors import ConflictError, DeadContentError, WriteError
from panoptic_datadb.reader import Reader
from panoptic.core.databases.datadb.replay import result_rows
from panoptic_datadb.schema import open_data_db
from panoptic_datadb import codec
from panoptic_datadb.table_ids import (
    FILES, CONTENTS, INSTANCES, PROPERTIES, TAGS, TAG_LISTS, FOLDERS, FILE_SOURCES, PROPERTY_GROUPS, TABLES,
)
from panoptic_datadb.writer import Delete, Create, Update, Value
from test_datadb_structure import _random_structural_write
from test_datadb_writer import _random_write


@pytest.fixture
def db(tmp_path):
    d = Db(tmp_path / 'data.db')
    yield d
    d.check()
    d.close()


def one(db, sql, *params):
    return db.conn.execute(sql, params).fetchone()[0]


def history(db):
    """A history with every kind of dead entity below the horizon."""
    db.set_num(1, instance=1)                                  # overwritten below
    db.set_num(2, instance=1)
    db.set_tags([db.A1, db.A2], instance=2)
    c, tid = db.add_tag('gone')
    db.set_tags([tid], instance=3)
    db.delete(TAGS, tid)                                      # deleted tag: kept, its rows too
    p = db.commit(Create(PROPERTIES, -1, {'dtype': 'number', 'mode': 'instance', 'name': 'p'}),
                  Value(-1, 4, 7)).new_ids[(PROPERTIES, -1)]
    db.delete(PROPERTIES, p)                                  # deleted property: kept, its values too
    undone = db.set_num(5, instance=6)
    db.undo()                                                 # an undone value: gone
    return p, undone


def test_compaction_removes_the_hidden_rows_of_dead_tags(db):
    """layout §3, hidden rows: a dead tag's rows stay until a vacuum, and compaction ends with one.
    A tag that died above the horizon can still come back: its rows are rebuilt from the log."""
    db.set_tags([db.A1, db.A2], instance=1)
    db.delete(TAGS, db.A1)                                    # below the horizon: for good
    h = db.commit_ids()[-1]
    db.delete(TAGS, db.A2, author='u2')                       # above it: may be undone
    assert one(db, "SELECT count(*) FROM instance_tag_values") == 2   # both hidden
    compaction.compact(db.conn, h)
    assert one(db, "SELECT count(*) FROM instance_tag_values") == 0
    assert db.tags(1) == []
    db.undo('u2')
    assert db.tags(1) == [db.A2]


def test_compaction_folds_into_the_baseline_and_keeps_the_state(db):
    p, undone = history(db)
    later = db.set_num(9, instance=7, author='u2')
    before = result_rows(db.conn)
    h = later.id - 1
    assert compaction.compact(db.conn, h).horizon == h
    assert result_rows(db.conn) == before
    assert compaction.baseline(db.conn) == (h, None)
    assert db.commit_ids() == [later.id]
    # one row per entity up to H, in commit 0 or left in place in a frozen commit
    assert one(db, "SELECT count(*) FROM (SELECT 1 FROM entity_log WHERE commit_id <= ? "
                   "GROUP BY table_id, k1, k2, k3 HAVING count(*) > 1)", h) == 0
    assert one(db, "SELECT count(*) FROM commits WHERE id > 0 AND id <= ? AND undoable = 1", h) == 0
    # a deleted object is kept: one marker row (op 3, its last state), and what it owns
    assert db.conn.execute("SELECT table_id, commit_id <= ?, op, value FROM entity_log WHERE table_id IN (1, 20) "
                           "AND k1 = ? ORDER BY table_id", (h, p)).fetchall() == [(1, 1, 1, 7), (20, 1, 3, None)]
    assert one(db, "SELECT json_extract(changes, '$.name') FROM entity_log WHERE table_id = 20 AND k1 = ?", p) == 'p'
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 4 AND k2 = 3") == 1
    # an undone write leaves no row
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 1 AND k2 = 6") == 0
    # one row per live entity: num of instance 1 once, with its last value
    assert db.conn.execute("SELECT commit_id <= ?, op, value FROM entity_log WHERE table_id = 1 AND k1 = ? "
                           "AND k2 = 1", (h, db.NUM)).fetchall() == [(1, 1, 2)]
    # history above H keeps working
    assert [c.id for c in db.undo('u2')] == [later.id]
    assert db.num(7) is None
    db.redo('u2')
    assert compaction.compact(db.conn, h) is None             # nothing new to fold


def test_horizon_is_lowered_below_a_group_crossing_it_and_open_commits(db):
    a = db.set_num(1)
    g1 = db.set_num(2, instance=2)
    g2 = db.commit(Value(db.NUM, 3, 3), group_id=g1.id)
    b = db.set_num(4, instance=4)
    assert compaction.effective_horizon(db.conn, g1.id) == a.id     # g1..g2 crosses g1
    assert compaction.effective_horizon(db.conn, g2.id) == g2.id
    assert compaction.effective_horizon(db.conn, b.id, open_commits=[g2.id]) == a.id
    assert compaction.effective_horizon(db.conn, 10 ** 9) == b.id
    assert compaction.compact(db.conn, g1.id).horizon == a.id
    assert set(db.commit_ids()) == {g1.id, g2.id, b.id}
    assert len(db.undo()) == 1 and len(db.undo()) == 2               # the group is still whole


def _dump(conn) -> list:
    """Every row of every table, the sequence counter included."""
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")]
    return [(t, sorted(map(tuple, conn.execute(f"SELECT * FROM {t}")), key=repr)) for t in tables]


def test_an_error_mid_compaction_leaves_the_file_as_it_was(db, monkeypatch):
    """Compaction is one write transaction: an error after some batches folded (and erased a
    never-created folder) rolls everything back, so nothing is half done."""
    history(db)
    _c, sub = add_sub(db)
    db.commit(Value(db.DATE, sub, '2024-01-01', level=SUB), Value(db.IMG_TAGS, sub, [db.I1], level=SUB))
    import_tree(db, n=6)
    h = db.commit_ids()[-1]
    db.undo()                                                         # the import: never created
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
    log = "SELECT * FROM entity_log ORDER BY table_id, k1, k2, k3, commit_id"
    before = db.conn.execute(log).fetchall()
    active = {0: 1}
    cur = db.conn.cursor()
    cur.execute("BEGIN IMMEDIATE")
    for table_id in compaction.FOLD_ORDER:
        keys = cur.execute("SELECT DISTINCT k1, k2, k3 FROM entity_log WHERE table_id = ? AND commit_id = 0",
                           (table_id,)).fetchall()
        if keys:
            compaction._fold(cur, table_id, keys, h, active)
    cur.execute("COMMIT")
    assert db.conn.execute(log).fetchall() == before


def test_compaction_keeps_what_a_deleted_owner_holds(db):
    """An owner deleted at H (a deleted content, a deleted property) keeps a marker, and what it owns
    folds like any row: hidden by the resolver while the owner is dead."""
    h_ = codec.hash_from_hex('%040x' % 0xfeed)
    img = add_contents(db.writer, [(h_, 3)])[h_]
    _c, sub = add_sub(db, parent=img)
    db.commit(Value(db.DATE, sub, '2024-01-01', level=SUB), Value(db.IMG_TAGS, sub, [db.I1], level=SUB))
    _c, ids = import_tree(db, n=2)
    db.writer.delete_contents([img])                              # content deleted at H
    db.commit(Delete(PROPERTIES, db.DATE))                     # property deleted at H
    h = db.commit_ids()[-1]
    db.commit(Delete(PROPERTIES, db.NUM), author='u2')         # deleted above H
    before = result_rows(db.conn)
    compaction.compact(db.conn, h)
    assert result_rows(db.conn) == before
    assert db.conn.execute("SELECT commit_id, op FROM entity_log WHERE table_id = 14 AND k1 = ?",
                           (img,)).fetchall() == [(0, 3)]
    assert db.conn.execute("SELECT commit_id, op FROM entity_log WHERE table_id = 20 AND k1 = ?",
                           (db.DATE,)).fetchall() == [(0, 3)]
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 14 AND k1 = ?", sub) == 1
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id IN (2, 5) AND k2 = ?", sub) == 2
    # the values of NUM fold normally: undoing its delete still finds them in the baseline
    db.undo('u2')
    assert db.num(ids['instances'][0]) == 10


# ---------------------------------------------------------------------------------------------
# compaction keeps what was deleted; `erase_deleted` erases it

def test_a_folded_delete_is_kept_until_erase_deleted_which_reports_its_media(db):
    _c, ids = import_tree(db, n=2, author='u1')
    img = ids['contents'][1]
    hsh = bytes(one(db, "SELECT hash FROM contents WHERE id = ?", img))
    # its file and its instance deleted together: the picture is left unused and goes too
    r = db.writer.remove(files=[ids['files'][1]], instances=[ids['instances'][1]], author='u1')
    assert r.contents == [img]
    later = db.set_num(3, instance=1, author='u2')
    done = compaction.compact(db.conn, r.commit.id)
    assert done.horizon == r.commit.id and done.content_ids == ()
    # kept as markers: the image, its instance and its path; the delete itself is history
    assert db.conn.execute("SELECT commit_id, op FROM entity_log WHERE table_id = 14 AND k1 = ?",
                           (img,)).fetchall() == [(0, 3)]
    for t, k in ((10, ids['instances'][1]), (11, ids['files'][1])):
        assert db.conn.execute("SELECT commit_id, op FROM entity_log WHERE table_id = ? AND k1 = ?",
                               (t, k)).fetchall() == [(0, 3)]
    assert db.undo('u1') == []
    done = compaction.erase_deleted(db.conn)
    assert done.count == 3
    db.check()
    assert done.content_ids == (img,)   # the contents erased
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 14 AND k1 = ?", img) == 0
    assert db.conn.execute("SELECT 1 FROM contents WHERE id = ?", (img,)).fetchone() is None   # forgotten
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 10 AND k1 = ?", ids['instances'][1]) == 0
    assert [c.id for c in db.undo('u2')] == [later.id]
    # erased, the hash is free: the same picture imported again gets a new id
    c = db.commit(Content(hsh, 1), author='u1')
    assert c.new_ids[(CONTENTS, hsh)] != img and one(db, "SELECT id FROM contents WHERE hash = ?", hsh) != img


def test_a_scan_of_an_image_whose_delete_was_compacted_is_refused(db):
    """A compacted delete keeps the image dead: the same picture named again is refused
    (`DeadContentError`) until it is erased."""
    _c, ids = import_tree(db, n=2, author='u1')
    img = ids['contents'][1]
    db.commit(Value(db.DATE, img, '2024-03-03'), author='u1')
    hsh = bytes(one(db, "SELECT hash FROM contents WHERE id = ?", img))
    db.writer.remove(files=[ids['files'][1]], instances=[ids['instances'][1]], author='u1')
    compaction.compact(db.conn, db.commit_ids()[-1])
    with pytest.raises(DeadContentError):
        db.commit(Content(hsh, 1), Create(INSTANCES, -1, {'contents': [[hsh, None]]}), author='u2')
    assert one(db, "SELECT deleted FROM contents WHERE id = ?", img) == 1


def test_a_delete_above_h_keeps_the_image_values_folded_below_it(db):
    _c, ids = import_tree(db, n=2, author='u1')
    img = ids['contents'][1]
    db.commit(Value(db.DATE, img, '2024-03-03'), author='u1')
    h = db.commit_ids()[-1]
    db.writer.remove_files(file_ids=[ids['files'][1]], author='u2')   # delete above H
    assert compaction.compact(db.conn, h).content_ids == ()
    db.undo('u2')
    assert db.value(db.DATE, img) == codec.parse_date('2024-03-03')


OWNERS = ['instance', 'property', 'tag', 'tag_list', 'image', 'subcontent']


def _owned_log_rows(db, owner, ids):
    where = {
        'instance': ("table_id IN (1, 4) AND k2 = ?", (ids['instance'],)),
        'property': ("table_id IN (1, 2, 4, 5) AND k1 = ?", (db.NUM,)),
        'tag': ("(k3 = ? AND k3 > 0) OR (table_id = 1 AND k1 = ? AND value = ?)", (db.A1, db.MONO, db.M1)),
        'tag_list': ("table_id = 22 AND k1 IN (?, ?, ?) OR (k3 = ? AND k3 > 0)", (db.A1, db.A2, db.A3, db.A1)),
        'image': ("table_id IN (2, 5) AND k2 IN (?, ?) OR table_id = 14 AND k1 = ?",
                  (ids['image'], ids['sub'], ids['sub'])),
        'subcontent': ("table_id IN (2, 5) AND k2 = ?", (ids['sub'],)),
    }[owner]
    return db.conn.execute(f"SELECT * FROM entity_log WHERE {where[0]}", where[1]).fetchall()


@pytest.mark.parametrize('owner', OWNERS)
def test_a_compacted_delete_keeps_what_its_owner_held_until_erase_deleted(db, owner):
    """Rows folded into the baseline by one compaction, whose owner is deleted after it, stay
    through the next compaction (the owner is a marker), and `erase_deleted` erases them all."""
    img, hsh = 3, codec.hash_from_hex('%040x' % 3)
    _c, sub = add_sub(db, parent=img)
    db.commit(Value(db.NUM, 3, 7), Value(db.TAGS, 3, [db.A1]), Value(db.MONO, 3, db.M1),
              Value(db.DATE, img, '2024-01-01'), Value(db.IMG_TAGS, img, [db.I1]),
              Value(db.DATE, sub, '2024-02-02', level=SUB))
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
        db.writer.remove(instances=[3], contents=[img])   # an instance delete never takes its content
    else:
        db.commit(Delete(CONTENTS, sub))
    compaction.compact(db.conn, db.commit_ids()[-1])
    db.check()
    held = _owned_log_rows(db, owner, ids)
    horizon = compaction.baseline(db.conn)[0]
    assert held != [] and all(r[4] <= horizon for r in held)   # folded into the baseline
    before = result_rows(db.conn)
    assert compaction.erase_deleted(db.conn).count >= 1
    db.check()
    after = result_rows(db.conn)
    if owner == 'tag_list':   # its properties forget it (a soft reference, erase by reference)
        assert one(db, "SELECT count(*) FROM properties WHERE tag_list_id = ?", db.LIST_A) == 0
        after.pop('properties'), before.pop('properties')
    assert after == before
    assert _owned_log_rows(db, owner, ids) == []
    assert_no_orphan_log_rows(db.conn)
    assert_ids_kept(db.conn)
    if owner in ('image', 'subcontent'):   # an erased subcontent loses its row and its zone
        assert one(db, "SELECT count(*) FROM content_zones WHERE content_id = ?", sub) == 0
        assert one(db, "SELECT count(*) FROM contents WHERE id = ?", sub) == 0
    if owner == 'image':   # erased: the hash is free, the same picture again gets a new id
        c = db.commit(Content(hsh, 1))
        assert c.new_ids[(CONTENTS, hsh)] > img and db.conn.execute(
            "SELECT 1 FROM contents WHERE id = ?", (img,)).fetchone() is None


def test_a_compacted_delete_keeps_the_id_taken_until_erase_deleted(db):
    """A deleted id stays taken through compaction (its marker): no create can reuse it, so a
    CSV row with it is reported as deleted. Erased, it is forgotten: the row goes, the key is free,
    and a new create gets a new id from the counter."""
    db.set_num(7, instance=3)
    compaction.compact(db.conn, db.commit_ids()[-1])
    db.delete(INSTANCES, 3)
    compaction.compact(db.conn, db.commit_ids()[-1])
    with pytest.raises(WriteError, match='deleted'):
        db.commit(Create(INSTANCES, 3, {'contents': [[1, None]], 'key': 'new'}))
    key = one(db, "SELECT key FROM instances WHERE id = 3")
    compaction.erase_deleted(db.conn, keys=[(INSTANCES, 3, 0, 0)])
    assert db.conn.execute("SELECT 1 FROM instances WHERE id = 3").fetchone() is None
    assert key is not None
    j = db.commit(Create(INSTANCES, -1, {'contents': [[1, None]], 'key': key})).new_ids[(INSTANCES, -1)]
    assert j > 3   # the key is free, the id comes from the counter


def test_undoing_an_import_deletes_its_files_and_compaction_erases_them(db):
    """Files are logged: undoing the import that created them deletes them (a dead row each),
    a value set on one is hidden with it. A compaction past the undone import erases them as
    never created at H: no marker, their rows, values and log rows go (their media reported), the
    hashes are free. The same picture imported again gets a new id, empty."""
    _c, ids = import_tree(db, n=3, author='u1')
    kept = ids['contents'][0]
    hsh = bytes(one(db, "SELECT hash FROM contents WHERE id = ?", kept))
    db.commit(Value(db.DATE, kept, '2024-05-05'), author='u2')
    seq = db.seq()
    db.undo('u1')                                             # the import: its paths and files go
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 0 AND id IN (?, ?, ?)", *ids['contents']) == 0
    assert {(CONTENTS, i) for i in ids['contents']} <= {(t[0], t[1]) for t in db.dead_rows(seq)}
    with pytest.raises(DeadContentError):                     # only the redo brings them back
        db.commit(Content(hsh, 1), author='u1')
    db.check()
    erased = compaction.compact(db.conn, db.commit_ids()[-1]).content_ids
    db.check()
    assert set(ids['contents']) <= set(erased)
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 14 AND k1 IN (?, ?, ?)", *ids['contents']) == 0
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 2 AND k2 = ?", kept) == 0
    assert one(db, "SELECT count(*) FROM contents WHERE id IN (?, ?, ?)", *ids['contents']) == 0
    c = db.commit(Content(hsh, 1), author='u1')
    assert c.new_ids[(CONTENTS, hsh)] != kept and db.value(db.DATE, c.new_ids[(CONTENTS, hsh)]) is None
    db.check()


def test_compaction_erases_the_alive_files_nothing_uses_unless_they_hold_values(db):
    """A file with no path, no instance and no history above commit 0 (a path that moved to
    another content left it) is erased by the sweep after a compaction (its row removed, no
    dead row: nothing showed it), its id in the result. One holding a value stays, and so does one the caller keeps."""
    hs = [codec.hash_from_hex('%040x' % (0xbee0 + i)) for i in range(3)]
    got = add_contents(db.writer, [(h, 1) for h in hs])
    db.commit(Value(db.DATE, got[hs[0]], '2024-05-05'), author='u2')
    seq = db.seq()
    done = compaction.compact(db.conn, db.commit_ids()[-1], keep_content_ids=[got[hs[2]]])
    assert done.content_ids == (got[hs[1]],)
    assert sorted(r[0] for r in db.conn.execute("SELECT id FROM contents WHERE deleted = 0 AND id IN (?, ?, ?)",
                                               [got[h] for h in hs])) == sorted([got[hs[0]], got[hs[2]]])
    assert [(t[0], t[1]) for t in db.dead_rows(seq) if t[0] == CONTENTS] == []
    assert db.conn.execute("SELECT 1 FROM contents WHERE id = ?", (got[hs[1]],)).fetchone() is None
    db.check()
    # nothing left to erase: the next compaction takes no sequence
    seq = db.seq()
    compaction.compact(db.conn, 10 ** 9, keep_content_ids=[got[hs[2]]])
    assert db.seq() == seq


def test_compaction_keeps_the_files_of_an_import_undone_above_h(db):
    """An import undone above H can be redone: its files come back with it."""
    h = db.set_num(1, author='u2').id
    _c, ids = import_tree(db, n=2, author='u1')
    db.undo('u1')
    compaction.compact(db.conn, h)
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 0 AND id IN (?, ?)", *ids['contents']) == 0
    db.redo('u1')
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 0 AND id IN (?, ?)", *ids['contents']) == 2
    assert one(db, "SELECT count(*) FROM files WHERE deleted = 0 AND id IN (?, ?)", *ids['files']) == 2


def _forgotten(conn, table_id, i) -> bool:
    """No row (any state) and no log row: erased."""
    return i is not None and conn.execute(f"SELECT 1 FROM {TABLES[table_id].table} WHERE id = ?", (i,)).fetchone() is None \
        and conn.execute("SELECT 1 FROM entity_log WHERE table_id = ? AND k1 = ? LIMIT 1", (table_id, i)).fetchone() is None


def assert_same_but_erased_files(a, b):
    """The result tables of `a` (never compacted) and `b` (compacted, maybe erased) are equal,
    except what b forgot (no row, no log row): the unused contents (`erase_unused_contents`)
    and what an erase took by reference (compaction `_add_gone`, `_strip_references`). a's rows
    are read as b would show them: a row of a forgotten object, or hanging on one, is left out;
    a reference to one is stripped."""
    ra, rb = result_rows(a.conn), result_rows(b.conn)
    gone = lambda t, i: _forgotten(b.conn, t, i)
    fa, fb = ra.pop('contents'), rb.pop('contents')
    assert fb <= fa
    assert all(gone(CONTENTS, r[0]) for r in fa - fb)
    owners = {'files': ((0, FILES), (1, FOLDERS), (2, CONTENTS)), 'folders': ((0, FOLDERS), (1, FILE_SOURCES), (2, FOLDERS)),
              'instances': ((0, INSTANCES),), 'file_sources': ((0, FILE_SOURCES),), 'tags': ((0, TAGS), (1, TAG_LISTS)),
              'properties': ((0, PROPERTIES),), 'tag_lists': ((0, TAG_LISTS),), 'property_groups': ((0, PROPERTY_GROUPS),),
              'instance_values': ((0, PROPERTIES), (1, INSTANCES)), 'content_values': ((0, PROPERTIES), (1, CONTENTS)),
              'instance_tag_values': ((0, PROPERTIES), (1, INSTANCES), (2, TAGS)),
              'content_tag_values': ((0, PROPERTIES), (1, CONTENTS), (2, TAGS))}
    soft = {'properties': {5: TAG_LISTS, 7: PROPERTY_GROUPS}}   # (id, dtype, mode, name, access, tag_list_id, system_key, group)

    def as_b(table, row):
        if any(gone(t, row[n]) for n, t in owners.get(table, ())):
            return None
        row = list(row)
        for n, t in soft.get(table, {}).items():
            if n < len(row) and gone(t, row[n]):
                row[n] = None
        if table == 'instances' and row[2] is not None:
            pairs = [[c, None if gone(FILES, f) else f] for c, f in json.loads(row[2]) if not gone(CONTENTS, c)]
            row[2] = json.dumps(pairs, separators=(',', ':'))
        if table == 'tags' and row[2] is not None:
            row[2] = json.dumps([p for p in json.loads(row[2]) if not gone(TAGS, p)], separators=(',', ':'))
        return tuple(row)
    for table, rows in ra.items():
        seen = {r for r in (as_b(table, r) for r in rows) if r is not None}
        if table in ('instance_values', 'content_values'):   # a `tag` cell of a forgotten tag
            seen = {r for r in seen if not (isinstance(r[2], int) and gone(TAGS, r[2]) and r not in rb[table])}
        assert seen == rb[table], table


def assert_no_orphan_log_rows(conn):
    """No log row is left of an entity whose owner is gone: an owner with neither a result row
    nor a log row (never created and compacted, or erased: layout §3 owned rows, §7 rule 11)."""
    def orphans(sql):
        return conn.execute(sql).fetchall()
    gone = "NOT EXISTS (SELECT 1 FROM {t} WHERE id = {c}) AND NOT EXISTS " \
           "(SELECT 1 FROM entity_log o WHERE o.table_id = {tid} AND o.{k} = {c})"
    checks = {
        'property': f"table_id IN (1, 2, 4, 5) AND " + gone.format(t='properties', c='e.k1', tid=20, k='k1'),
        'instance': f"table_id IN (1, 4) AND " + gone.format(t='instances', c='e.k2', tid=10, k='k1'),
        'content': f"table_id IN (2, 5) AND " + gone.format(t='contents', c='e.k2', tid=14, k='k1'),
        'tag': f"table_id IN (4, 5) AND " + gone.format(t='tags', c='e.k3', tid=22, k='k1'),
        'subcontent parent': f"table_id = 14 AND k1 IN (SELECT z.content_id FROM content_zones z WHERE "
                             + gone.format(t='contents', c='z.parent_id', tid=14, k='k1') + ")",
    }
    for owner, where in checks.items():
        assert orphans(f"SELECT * FROM entity_log e WHERE {where}") == [], f"log rows of a gone {owner}"


@pytest.mark.parametrize('seed', range(8))
def test_compaction_in_a_random_structural_history_changes_no_resolution(tmp_path, seed):
    """As below, with structure, subcontents and every kind of delete."""
    rng = random.Random(1000 + seed)
    db = Db(tmp_path / 'a.db')
    who = db.commit(Create(PROPERTIES, -1, {'dtype': 'text', 'mode': 'file', 'name': 'who'}),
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
                    db.writer.remove(**{kw: [rng.choice(ids)]}, author=author)
        except (WriteError, ValueTypeError):
            pass
    db.check()
    db.close()
    shutil.copy(tmp_path / 'a.db', tmp_path / 'b.db')
    a, b = Db.__new__(Db), Db.__new__(Db)
    for d, name in ((a, 'a.db'), (b, 'b.db')):
        d.conn = open_data_db(tmp_path / name)
        d.writer = __import__('panoptic_datadb.writer', fromlist=['Writer']).Writer(d.conn)
    h = rng.choice(a.commit_ids())
    compaction.compact(b.conn, h, batch_size=rng.choice([1, 7, 1000]))
    assert_same_but_erased_files(a, b)
    b.check()
    for _ in range(40):
        author = rng.choice(['u1', 'u2', None])
        op = rng.choice(['undo', 'redo'])
        try:
            fb = getattr(b.writer, op)(author)
        except ConflictError:
            continue
        for c in fb:
            a.writer.set_commit_active(c.id, op == 'redo')
        assert_same_but_erased_files(a, b)
        b.check()
    assert_no_orphan_log_rows(b.conn)
    assert_ids_kept(b.conn)
    compaction.compact(b.conn, 10 ** 9)   # a second fold: what died above H goes too
    assert_same_but_erased_files(a, b)
    b.check()
    assert_no_orphan_log_rows(b.conn)
    assert_ids_kept(b.conn)
    compaction.erase_deleted(b.conn)      # readers see no change; nothing deleted is left
    assert_same_but_erased_files(a, b)
    b.check()
    assert_no_orphan_log_rows(b.conn)
    assert_ids_kept(b.conn)
    assert one(b, "SELECT count(*) FROM entity_log WHERE commit_id <= (SELECT horizon FROM baseline) "
                  "AND op = 3") == 0
    a.close()
    b.close()


@pytest.mark.parametrize('seed', range(8))
def test_compaction_in_a_random_history_changes_no_resolution(tmp_path, seed):
    """Two copies of a random history; one compacted at a random horizon. The same later
    operations give the same result tables on both."""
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
        d.writer = __import__('panoptic_datadb.writer', fromlist=['Writer']).Writer(d.conn)
    ids = a.commit_ids()
    h = rng.choice(ids)
    compaction.compact(b.conn, h, batch_size=rng.choice([1, 7, 1000]))
    assert_same_but_erased_files(a, b)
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
            # only the commits above H can flip in b: flip the same commits in a
            fb = getattr(b.writer, op)(author)
            for c in fb:
                a.writer.set_commit_active(c.id, op == 'redo')
        assert_same_but_erased_files(a, b)
    b.check()
    assert_no_orphan_log_rows(b.conn)
    assert_ids_kept(b.conn)
    compaction.compact(b.conn, 10 ** 9)   # a second fold: what died above H goes too
    assert_same_but_erased_files(a, b)
    b.check()
    assert_no_orphan_log_rows(b.conn)
    assert_ids_kept(b.conn)
    compaction.erase_deleted(b.conn)      # readers see no change; nothing deleted is left
    assert_same_but_erased_files(a, b)
    b.check()
    assert_no_orphan_log_rows(b.conn)
    assert_ids_kept(b.conn)
    assert one(b, "SELECT count(*) FROM entity_log WHERE commit_id <= (SELECT horizon FROM baseline) "
                  "AND op = 3") == 0
    a.close()
    b.close()


# `erase_deleted` erases what is deleted now, compacted or not; `erase_commit` erases one commit

def test_erase_deleted_erases_a_delete_that_is_still_undoable(db):
    db.set_num(4, instance=3)
    d = db.delete(INSTANCES, 3)
    before = result_rows(db.conn)
    assert compaction.erase_deleted(db.conn).count == 1
    assert result_rows(db.conn) == before                     # readers see no change
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id IN (1, 10) AND k2 IN (0, 3) "
                   "AND (k1 = 3 OR k2 = 3)") == 0
    assert d.id not in db.commit_ids()                        # the delete commit is left empty
    assert db.row('instances', 3) is None
    db.undo()                                                 # nothing brings it back
    assert db.row('instances', 3) is None


def test_erase_deleted_leaves_an_object_whose_delete_is_undone(db):
    db.delete(INSTANCES, 3)
    db.undo()
    assert compaction.erase_deleted(db.conn).count == 0
    assert db.row('instances', 3) is not None


def test_erase_deleted_erases_what_a_deleted_property_owns(db):
    p = db.commit(Create(PROPERTIES, -1, {'dtype': 'number', 'mode': 'instance', 'name': 'p'}),
                  Value(-1, 4, 7)).new_ids[(PROPERTIES, -1)]
    db.set(p, 5, 8)
    db.delete(PROPERTIES, p)
    assert compaction.erase_deleted(db.conn, keys=[(PROPERTIES, p, 0, 0)]).count == 1
    assert one(db, "SELECT count(*) FROM entity_log WHERE (table_id = 20 AND k1 = ?) "
                   "OR (table_id = 1 AND k1 = ?)", p, p) == 0


def test_erase_commit_of_an_active_value_shows_the_value_before_it(db):
    db.set_num(1)
    c = db.set_num(2)
    seq = db.seq()
    assert compaction.erase_commit(db.conn, c.id)
    assert db.num() == 1
    assert c.id not in db.commit_ids()
    assert db.seq() == seq + 1                                # a visible change: one sequence
    assert db.undo() and db.num() is None                     # the stack moved on to the first


def test_erase_commit_of_an_inactive_commit_changes_nothing_visible(db):
    db.set_num(1)
    c = db.set_num(2)
    db.undo()
    before = result_rows(db.conn)
    assert compaction.erase_commit(db.conn, c.id)
    assert result_rows(db.conn) == before
    assert db.redo() == []                                    # gone from the redo stack


def test_erase_commit_of_a_create_erases_what_the_object_owns_later(db):
    c = db.commit(Create(PROPERTIES, -1, {'dtype': 'number', 'mode': 'instance', 'name': 'p'}))
    p = c.new_ids[(PROPERTIES, -1)]
    db.set(p, 4, 7, author='u2')
    db.rename_prop('q', author='u2', pid=p)
    assert compaction.erase_commit(db.conn, c.id)
    assert db.row('properties', p) is None
    # the id is free again: no row of it or of its cells is left to come back
    assert one(db, "SELECT count(*) FROM entity_log WHERE (table_id = 20 AND k1 = ?) "
                   "OR (table_id = 1 AND k1 = ?)", p, p) == 0


def test_erase_commit_refuses_commit_0_and_frozen_commits(db):
    seq = db.seq()
    assert not compaction.erase_commit(db.conn, 0)
    c = db.set_num(1)
    db.set_num(2, author='u2')
    compaction.compact(db.conn, c.id)
    assert not compaction.erase_commit(db.conn, c.id)          # folded: no longer a commit
    assert db.seq() >= seq


def test_erase_commit_and_erase_deleted_keep_the_replay_over_random_histories(tmp_path):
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
                except (WriteError, ConflictError, ValueTypeError):
                    pass
                if rnd.random() < 0.15 and d.commit_ids()[1:]:
                    compaction.erase_commit(d.conn, rnd.choice(d.commit_ids()[1:]))
                    d.check()
                if rnd.random() < 0.05:
                    before = result_rows(d.conn)
                    compaction.erase_deleted(d.conn)
                    assert result_rows(d.conn) == before
                    d.check()
        finally:
            d.close()


# ---------------------------------------------------------------------------------------------
# erase by reference: what names an erased object is
# erased with it or forgets it, and no undo, redo or flip brings any of it back

def _assert_forgotten(db, gone, contents=(), files=()):
    for table_id, ids in gone.items():
        for i in ids:
            assert _forgotten(db.conn, table_id, i), (table_id, i)
    assert not {r[0] for r in db.conn.execute("SELECT content_id FROM instance_files")} & set(contents)
    assert not {r[0] for r in db.conn.execute("SELECT file_id FROM instance_files")} & set(files)
    for (changes,) in db.conn.execute(f"SELECT changes FROM entity_log WHERE table_id = {INSTANCES} AND changes IS NOT NULL"):
        for c, f in json.loads(changes).get('contents') or ():
            assert c not in contents and f not in files
    for (changes,) in db.conn.execute(f"SELECT changes FROM entity_log WHERE table_id = {FILES} AND changes IS NOT NULL"):
        c = json.loads(changes)
        assert c.get('content_id') not in contents and c.get('folder_id') not in gone.get(FOLDERS, ())


def _assert_never_back(db, gone, contents=(), files=()):
    """Flip every commit off and on, then undo and redo every author: nothing erased returns."""
    _assert_forgotten(db, gone, contents, files)
    for cid in db.commit_ids():
        for active in (False, True):
            try:
                db.flip(cid, active)
            except ConflictError:
                continue
            _assert_forgotten(db, gone, contents, files)
            db.check()
    for author in ('u1', 'u2', 'u3', None):
        for op in ('undo', 'undo', 'redo', 'redo'):
            try:
                getattr(db.writer, op)(author)
            except ConflictError:
                continue
            _assert_forgotten(db, gone, contents, files)
            db.check()


def test_erasing_a_folder_alone_erases_its_subfolders_and_files(db):
    _c, ids = import_tree(db, n=4, author='u1')
    db.writer.remove(folders=[ids['root']], author='u3')   # the tree, its files and instances
    assert compaction.erase_deleted(db.conn, keys=[(FOLDERS, ids['root'], 0, 0)]).count == 1
    db.check()
    gone = {FOLDERS: [ids['root'], ids['sub']], FILES: ids['files']}
    assert one(db, "SELECT count(*) FROM hidden_links") == 0
    # the source and contents stay; the instances' file hints forget the erased files
    assert one(db, "SELECT count(*) FROM file_sources WHERE id = ?", ids['source']) == 1
    _assert_never_back(db, gone, files=ids['files'])


def test_erasing_a_source_erases_its_folders_and_files(db):
    _c, ids = import_tree(db, n=4, author='u1')
    db.writer.remove(sources=[ids['source']], author='u3')
    assert compaction.erase_deleted(db.conn, keys=[(FILE_SOURCES, ids['source'], 0, 0)]).count == 1
    db.check()
    gone = {FILE_SOURCES: [ids['source']], FOLDERS: [ids['root'], ids['sub']], FILES: ids['files']}
    _assert_never_back(db, gone, files=ids['files'])


def test_a_folder_moved_away_forgets_the_erased_one(db):
    """A subfolder moved out of a folder before that folder is deleted survives its erase; its
    log forgets the erased parent (no undo moves it back)."""
    _c, ids = import_tree(db, n=2, author='u1')
    sub = ids['sub']
    other = db.commit(Create(FOLDERS, -1, {'source_id': ids['source'], 'parent': ids['root'], 'name': 'o'}),
                      author='u2').new_ids[(FOLDERS, -1)]
    db.commit(Update(FOLDERS, sub, {'parent': other}), author='u2')   # sub moves under o
    db.commit(Update(FOLDERS, sub, {'parent': ids['root']}), author='u2')   # and back
    db.commit(Update(FOLDERS, sub, {'parent': other}), author='u2')   # and under o again
    db.writer.remove(folders=[ids['root']], author='u3')
    db.undo('u3')
    # o is deleted and erased while sub lives elsewhere: delete o alone
    db.commit(Update(FOLDERS, sub, {'parent': ids['root']}), author='u2')
    db.writer.remove(folders=[other], author='u3')
    assert compaction.erase_deleted(db.conn, keys=[(FOLDERS, other, 0, 0)]).count == 1
    db.check()
    assert one(db, "SELECT parent FROM folders WHERE id = ? AND deleted = 0", sub) == ids['root']
    for (c,) in db.conn.execute("SELECT changes FROM entity_log WHERE table_id = ? AND k1 = ? "
                                "AND changes IS NOT NULL", (FOLDERS, sub)):
        assert json.loads(c).get('parent') != other
    _assert_never_back(db, {FOLDERS: [other]})


def test_erasing_a_content_erases_its_files_and_instances_and_strips_the_others(db):
    """A content erased with the commit that created it (`erase_commit`): u2's file on it and
    instance with only it are erased; u2's instance with two contents loses it in every state."""
    _c, ids = import_tree(db, n=2, author='u1')
    hx = codec.hash_from_hex('%040x' % 0xfeed)
    a = db.commit(Content(hx, 7), author='u1')
    cx = a.new_ids[(CONTENTS, hx)]
    keep = ids['contents'][0]
    b = db.commit(Create(FILES, -1, {'folder_id': ids['root'], 'content_id': cx, 'name': 'x.jpg'}),
                  Create(INSTANCES, -1, {'contents': [[cx, -1]]}),
                  Create(INSTANCES, -2, {'contents': [[keep, None], [cx, -1]]}),
                  author='u2')
    fx, only, both = (b.new_ids[k] for k in ((FILES, -1), (INSTANCES, -1), (INSTANCES, -2)))
    db.commit(Update(INSTANCES, both, {'contents': [[cx, fx], [keep, None]]}), author='u2')
    assert compaction.erase_commit(db.conn, a.id)
    db.check()
    gone = {CONTENTS: [cx], FILES: [fx], INSTANCES: [only]}
    assert one(db, "SELECT json_group_array(content_id) FROM instance_files WHERE instance_id = ?", both) == f'[{keep}]'
    _assert_never_back(db, gone, contents=[cx], files=[fx])
    assert one(db, "SELECT count(*) FROM instances WHERE id = ?", both) == 1


def test_a_compaction_past_an_undone_import_strips_its_contents_from_later_instances(db):
    """u1's import undone, then folded: its contents are erased (never created at H). u2's
    instance naming one of them and one of its own keeps its own; u2's instance naming only
    the import's is erased; u2's file in the import's folder too."""
    _c, ids = import_tree(db, n=2, author='u1')
    c1 = ids['contents'][0]
    h2 = codec.hash_from_hex('%040x' % 0xbeef)
    w = db.commit(Content(h2, 9), Create(INSTANCES, -1, {'contents': [[c1, None], [h2, None]]}),
                  Create(INSTANCES, -2, {'contents': [[c1, None]]}),
                  Create(FILES, -1, {'folder_id': ids['sub'], 'content_id': h2, 'name': 'late.jpg'}),
                  author='u2')
    c2 = w.new_ids[(CONTENTS, h2)]
    mixed, only, late = (w.new_ids[k] for k in ((INSTANCES, -1), (INSTANCES, -2), (FILES, -1)))
    db.undo('u1')
    top = db.commit(Create(TAG_LISTS, -1, {'name': 'x'}), author='u3')
    compaction.compact(db.conn, top.id)
    db.check()
    gone = {CONTENTS: ids['contents'], FILES: ids['files'] + [late], INSTANCES: ids['instances'] + [only],
            FOLDERS: [ids['root'], ids['sub']], FILE_SOURCES: [ids['source']]}
    assert one(db, "SELECT json_group_array(content_id) FROM instance_files WHERE instance_id = ?", mixed) == f'[{c2}]'
    _assert_never_back(db, gone, contents=ids['contents'], files=ids['files'] + [late])


def test_an_erase_that_changes_alive_rows_takes_a_sequence_and_resets(db):
    """An erase that removes or rewrites rows readers see (here a property alive whose
    tag list is erased loses `tag_list_id`; an emptied instance or an alive file of an erased
    folder likewise) has no dead row for the delta: it takes a sequence and raises
    `erasure.horizon` to it before committing. An erase of dead rows only takes none: it raises
    the horizon to the sequence of their deletes, which a client behind them can no longer learn
    from a delta. Both move `erasure.count`."""
    r = Reader(db.conn)
    db.commit(Delete(INSTANCES, 3))
    seq = r.sequence()
    assert compaction.erase_deleted(db.conn).count == 1
    assert r.erasure() == (seq, 1) and r.sequence() == seq
    assert r.stale(seq - 1) and not r.stale(seq)
    db.commit(Delete(TAG_LISTS, db.LIST_A))
    seq = r.sequence()
    assert compaction.erase_deleted(db.conn).count == 1
    assert r.erasure() == (seq + 1, 2) and r.sequence() == seq + 1
    assert r.stale(seq) and not r.stale(seq + 1)


def test_erasure_count_moves_on_every_erase_and_not_on_a_no_op(db):
    """compact, erase_deleted and erase_commit move `erasure.count`; a call that erases nothing
    leaves it."""
    r = Reader(db.conn)
    assert compaction.erase_deleted(db.conn).count == 0 and r.erasure()[1] == 0
    c = db.set_num(1)
    assert compaction.erase_commit(db.conn, c.id) is not None
    after_commit = r.erasure()[1]
    assert after_commit == 1
    assert compaction.erase_commit(db.conn, 0) is None and r.erasure()[1] == after_commit
    top = db.set_num(2)
    assert compaction.compact(db.conn, top.id) is not None
    folded = r.erasure()[1]
    assert folded > after_commit
    assert compaction.compact(db.conn, top.id) is None and r.erasure()[1] == folded
    db.check()



# ---------------------------------------------------------------------------------------------
# erased tags and the `tag` cells that hold them

@pytest.mark.parametrize('compacted', [False, True])
@pytest.mark.parametrize('what', ['tag', 'list'])
@pytest.mark.parametrize('prop, tag, tag_list', [('MONO', 'M1', 'LIST_M'), ('IMG_MONO', 'I1', 'LIST_I')])
def test_an_erased_tag_leaves_the_tag_cells(db, prop, tag, tag_list, what, compacted):
    pid = getattr(db, prop)
    db.set(pid, 1, getattr(db, tag))
    done = db.delete(TAGS, getattr(db, tag)) if what == 'tag' else db.delete(TAG_LISTS, getattr(db, tag_list))
    if compacted:
        compaction.compact(db.conn, done.id)
    assert compaction.erase_deleted(db.conn).count >= 1
    assert db.value(pid, 1) is None
    db.check()


def test_erasing_the_commit_that_made_a_tag_clears_its_cells(db):
    made = db.commit(Create(TAGS, -1, {'list_id': db.LIST_M, 'value': 'new'}), author='a')
    tag = made.new_ids[(TAGS, -1)]
    db.set(db.MONO, 1, tag)
    assert compaction.erase_commit(db.conn, made.id)
    assert db.value(db.MONO, 1) is None and tag not in db.tag_ids()


def test_clear_lost_tag_cells(db):
    """Cells and log rows naming a tag with neither a row nor a log row are cleared, the others
    stay; a client from before loads again."""
    db.set(db.MONO, 1, db.M1)
    db.set(db.MONO, 2, db.M2)
    db.conn.execute("DELETE FROM tags WHERE id = ?", (db.M1,))
    db.conn.execute("DELETE FROM entity_log WHERE table_id = ? AND k1 = ?", (TAGS, db.M1))
    db.conn.commit()
    r = Reader(db.conn)
    seq = r.sequence()
    assert compaction.clear_lost_tag_cells(db.conn) == 2   # the cell, its log row
    assert (db.value(db.MONO, 1), db.value(db.MONO, 2)) == (None, db.M2)
    assert r.stale(seq)
    assert compaction.clear_lost_tag_cells(db.conn) == 0


def test_erase_takes_a_file_hidden_in_the_erased_folder(db):
    """A file moved out of a folder; the folder deleted, then the move undone: the file is back in
    a deleted folder, so it is not shown, and the erase of the folder takes it."""
    _c, ids = import_tree(db, n=1)
    file = db.commit(Create(FILES, -1, {'folder_id': ids['sub'], 'content_id': ids['contents'][0],
                                        'name': 'x.jpg'})).new_ids[(FILES, -1)]
    db.commit(Update(FILES, file, {'folder_id': ids['root']}), author='u2')
    db.delete(FOLDERS, ids['sub'])
    db.undo('u2')
    db.check()
    compaction.erase_deleted(db.conn)
    db.check()
    assert one(db, "SELECT COUNT(*) FROM files WHERE id = ?", file) == 0
