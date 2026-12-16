"""Compaction (01 §7 rule 11, layout3_plan.md step 4): horizon, freeze, fold in
batches owned rows first, end, resume after a crash, idempotence. Deleted objects are kept as
markers with what they own; never-created ones are dropped; `erase_deleted` erases."""
import random
import shutil

import pytest

from layout3_harness import Db
from test_layout3_structure import import_tree, add_sub, SUB
from panoptic.core.databases.layout3 import compaction
from panoptic.core.databases.layout3.codec import ValueTypeError
from panoptic.core.databases.layout3.errors import ConflictError, WriteError
from panoptic.core.databases.layout3.replay import result_rows
from panoptic.core.databases.layout3.schema import open_data_db
from panoptic.core.databases.layout3 import codec
from panoptic.core.databases.layout3.table_ids import (
    FILE_PATHS, FILES, INSTANCES, PROPERTIES, SUBIMAGES, TAGS, TAG_LISTS,
)
from panoptic.core.databases.layout3.writer import Delete, Image, Create, Update, Value
from test_layout3_structure import _random_structural_write
from test_layout3_writer import _random_write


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
    """01 §3, hidden rows: a dead tag's rows stay until a vacuum, and compaction ends with one.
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


def test_compaction_folds_into_commit_0_and_keeps_the_state(db):
    p, undone = history(db)
    later = db.set_num(9, instance=7, author='u2')
    before = result_rows(db.conn)
    h = later.id - 1
    assert compaction.compact(db.conn, h) == h
    assert result_rows(db.conn) == before
    assert compaction.baseline(db.conn) == (h, None)
    assert db.commit_ids() == [later.id]
    assert one(db, "SELECT count(*) FROM entity_log WHERE commit_id > 0 AND commit_id <= ?", h) == 0
    # a deleted object is kept: one marker row (op 3, its last state), and what it owns
    assert db.conn.execute("SELECT table_id, commit_id, op, value FROM entity_log WHERE table_id IN (1, 20) "
                           "AND k1 = ? ORDER BY table_id", (p,)).fetchall() == [(1, 0, 1, 7), (20, 0, 3, None)]
    assert one(db, "SELECT json_extract(changes, '$.name') FROM entity_log WHERE table_id = 20 AND k1 = ?", p) == 'p'
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 4 AND k2 = 3") == 1
    # an undone write leaves no row
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 1 AND k2 = 6") == 0
    # one row per live entity: num of instance 1 once, with its last value
    assert db.conn.execute("SELECT commit_id, op, value FROM entity_log WHERE table_id = 1 AND k1 = ? "
                           "AND k2 = 1", (db.NUM,)).fetchall() == [(0, 1, 2)]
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
    assert compaction.compact(db.conn, g1.id) == a.id
    assert set(db.commit_ids()) == {g1.id, g2.id, b.id}
    assert len(db.undo()) == 1 and len(db.undo()) == 2               # the group is still whole


def test_horizon_is_lowered_below_an_open_plugin_commit(db):
    a = db.set_num(1)
    cid = db.writer.open_plugin_commit('plugin:p', None)
    b = db.set_num(2, instance=2)
    assert compaction.effective_horizon(db.conn, b.id) == a.id
    assert compaction.compact(db.conn, b.id) == a.id
    db.writer.flush_plugin_commit(cid, [Value(db.NUM, 3, 3)])
    assert db.writer.apply_plugin_commit(cid).active == 1
    assert compaction.compact(db.conn, b.id) == b.id


def test_freeze_stops_flips_of_frozen_commits(db):
    a = db.set_num(1)
    b = db.set_num(2)
    compaction.freeze(db.conn, a.id)
    assert one(db, "SELECT undoable FROM commits WHERE id = ?", a.id) == 0
    assert [c.id for c in db.undo()] == [b.id]
    assert db.undo() == []                                           # a is frozen
    compaction.resume(db.conn)


def test_crash_mid_fold_then_resume_gives_the_same_log(db, tmp_path):
    history(db)
    _c, sub = add_sub(db)
    db.commit(Value(db.DATE, sub, '2024-01-01', level=SUB), Value(db.IMG_TAGS, sub, [db.I1], level=SUB))
    import_tree(db, n=6)
    h = db.commit_ids()[-1]
    db.set_num(3, instance=8, author='u2')
    db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")      # the copy must hold the WAL's pages
    shutil.copy(tmp_path / 'data.db', tmp_path / 'ref.db')
    ref = open_data_db(tmp_path / 'ref.db')
    compaction.compact(ref, h)

    compaction.freeze(db.conn, h)
    assert compaction.fold_batches(db.conn, batch_size=2, max_batches=3) == 3
    # owned rows fold before their owners: the first batches took tag rows of instances
    left = {r[0] for r in db.conn.execute(
        "SELECT DISTINCT table_id FROM entity_log WHERE commit_id > 0 AND commit_id <= ?", (h,))}
    assert 23 in left and 10 in left
    db.check()                                                        # mid-fold: same state
    db.close()
    db.conn = open_data_db(tmp_path / 'data.db')                      # "crash", reopen
    db.writer.conn = db.conn
    assert compaction.baseline(db.conn)[1] == h
    assert compaction.resume(db.conn) == h
    log = "SELECT * FROM entity_log ORDER BY table_id, k1, k2, k3, commit_id"
    assert db.conn.execute(log).fetchall() == ref.execute(log).fetchall()
    assert db.conn.execute("SELECT * FROM commits").fetchall()[1:] == ref.execute("SELECT * FROM commits").fetchall()[1:]
    ref.close()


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
    """An owner deleted at H (a purged image, a deleted property) keeps a marker, and what it owns
    folds like any row: hidden by the resolver while the owner is dead."""
    h_ = codec.hash_from_hex('%040x' % 0xfeed)
    img = db.writer.add_files([(h_, 3)])[h_]
    _c, sub = add_sub(db, image=img)
    db.commit(Value(db.DATE, sub, '2024-01-01', level=SUB), Value(db.IMG_TAGS, sub, [db.I1], level=SUB))
    _c, ids = import_tree(db, n=2)
    db.writer.purge_files([img])                              # image purged at H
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
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 8 AND k1 = ?", img) == 1
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id IN (6, 7) AND k2 = ?", sub) == 2
    # the values of NUM fold normally: undoing its delete still finds them in the baseline
    db.undo('u2')
    assert db.num(ids['instances'][0]) == 10


# ---------------------------------------------------------------------------------------------
# compaction keeps what was deleted; `erase_deleted` erases it (D23)

def test_a_folded_purge_is_kept_until_erase_deleted_which_reports_its_media(db):
    _c, ids = import_tree(db, n=2, author='u1')
    img = ids['files'][1]
    hsh = bytes(one(db, "SELECT hash FROM files WHERE id = ?", img))
    sha1 = codec.hex_from_hash(hsh)
    r = db.writer.remove_files(path_ids=[ids['file_paths'][1]], author='u1')
    assert r.orphan_images == [img]
    later = db.set_num(3, instance=1, author='u2')
    erased = []
    assert compaction.compact(db.conn, r.commit.id, on_purged=erased.extend) == r.commit.id
    assert erased == []
    # kept as markers: the image, its instance and its path; the delete itself is history
    assert db.conn.execute("SELECT commit_id, op FROM entity_log WHERE table_id = 14").fetchall() == [(0, 3)]
    for t, k in ((10, ids['instances'][1]), (11, ids['file_paths'][1])):
        assert db.conn.execute("SELECT commit_id, op FROM entity_log WHERE table_id = ? AND k1 = ?",
                               (t, k)).fetchall() == [(0, 3)]
    assert db.undo('u1') == []
    assert compaction.erase_deleted(db.conn, on_purged=erased.extend) == 3
    db.check()
    assert erased == [sha1]
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 14") == 0
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 10 AND k1 = ?", ids['instances'][1]) == 0
    assert [c.id for c in db.undo('u2')] == [later.id]
    # the same picture imported again is a new image
    c = db.commit(Image(hsh, 1), author='u1')
    assert c is None and one(db, "SELECT id FROM files WHERE hash = ?", hsh) != img


def test_a_scan_brings_back_an_image_whose_purge_was_compacted(db):
    """A compacted purge keeps the image's marker: the same picture found again is the same
    image, with its values (decision B for images, `Writer._revive`)."""
    _c, ids = import_tree(db, n=2, author='u1')
    img = ids['files'][1]
    db.commit(Value(db.DATE, img, '2024-03-03'), author='u1')
    hsh = bytes(one(db, "SELECT hash FROM files WHERE id = ?", img))
    db.writer.remove_files(path_ids=[ids['file_paths'][1]], author='u1')
    compaction.compact(db.conn, db.commit_ids()[-1])
    c = db.commit(Image(hsh, 1), Create(INSTANCES, -1, {'files': [[hsh, None]]}), author='u2')
    assert c.image_ids[hsh] == img
    assert db.value(db.DATE, img) == codec.parse_date('2024-03-03')


def test_a_purge_above_h_keeps_the_image_values_folded_below_it(db):
    _c, ids = import_tree(db, n=2, author='u1')
    img = ids['files'][1]
    db.commit(Value(db.DATE, img, '2024-03-03'), author='u1')
    h = db.commit_ids()[-1]
    db.writer.remove_files(path_ids=[ids['file_paths'][1]], author='u2')   # purge above H
    erased = []
    compaction.compact(db.conn, h, on_purged=erased.extend)
    assert erased == []
    db.undo('u2')
    assert db.value(db.DATE, img) == codec.parse_date('2024-03-03')


def test_a_purge_at_h_with_a_revival_above_keeps_a_baseline_purge_row(db):
    _c, ids = import_tree(db, n=2, author='u1')
    img = ids['files'][1]
    hsh = bytes(one(db, "SELECT hash FROM files WHERE id = ?", img))
    r = db.writer.remove_files(path_ids=[ids['file_paths'][1]], author='u1')
    again = db.commit(Image(hsh, 1), Create(INSTANCES, -1, {'files': [[hsh, None]]}), author='u2')
    assert again.image_ids[hsh] == img                       # revived above H
    erased = []
    compaction.compact(db.conn, r.commit.id, on_purged=erased.extend)
    assert erased == []                                            # still in use
    assert db.conn.execute("SELECT commit_id, op FROM entity_log WHERE table_id = 14 ORDER BY commit_id"
                           ).fetchall() == [(0, 3), (again.id, 1)]
    db.undo('u2')                                                  # the revival: dead again
    assert one(db, "SELECT count(*) FROM files WHERE id = ?", img) == 0
    db.redo('u2')
    assert one(db, "SELECT count(*) FROM files WHERE id = ?", img) == 1


def test_the_values_of_an_image_purged_at_h_and_revived_above_survive_compaction(db):
    """An image purged at H that a scan brought back above H is kept, not erased: its values
    and subimages fold like those of an alive image (the resolver hides them while it is dead)."""
    _c, ids = import_tree(db, n=2, author='u1')
    img = ids['files'][1]
    _c, sub = add_sub(db, image=img)
    db.commit(Value(db.DATE, img, '2024-03-03'), Value(db.IMG_TAGS, img, [db.I1]),
              Value(db.DATE, sub, '2024-04-04', level=SUB), author='u1')
    hsh = bytes(one(db, "SELECT hash FROM files WHERE id = ?", img))
    r = db.writer.remove_files(path_ids=[ids['file_paths'][1]], author='u1')
    db.commit(Image(hsh, 1), Create(INSTANCES, -1, {'files': [[hsh, None]]}), author='u2')
    compaction.compact(db.conn, r.commit.id)
    db.check()
    for _ in range(2):   # the revival undone (dead again), then redone: its rows come back
        db.undo('u2')
        db.redo('u2')
        assert db.value(db.DATE, img) == codec.parse_date('2024-03-03')
        assert db.image_tags(img) == [db.I1]
        assert one(db, "SELECT value FROM subimage_values WHERE property_id = ? AND subimage_id = ?",
                   db.DATE, sub) == codec.parse_date('2024-04-04')


OWNERS = ['instance', 'property', 'tag', 'tag_list', 'image', 'subimage']


def _owned_log_rows(db, owner, ids):
    where = {
        'instance': ("table_id IN (1, 4) AND k2 = ?", (ids['instance'],)),
        'property': ("table_id IN (1, 2, 4, 5, 6, 7) AND k1 = ?", (db.NUM,)),
        'tag': ("(k3 = ? AND k3 > 0) OR (table_id = 1 AND k1 = ? AND value = ?)", (db.A1, db.MONO, db.M1)),
        'tag_list': ("table_id = 22 AND k1 IN (?, ?, ?) OR (k3 = ? AND k3 > 0)", (db.A1, db.A2, db.A3, db.A1)),
        'image': ("table_id IN (2, 5) AND k2 = ? OR table_id = 8 AND k1 = ? OR table_id IN (6, 7) AND k2 = ?",
                  (ids['image'], ids['image'], ids['sub'])),
        'subimage': ("table_id IN (6, 7) AND k2 = ?", (ids['sub'],)),
    }[owner]
    return db.conn.execute(f"SELECT * FROM entity_log WHERE {where[0]}", where[1]).fetchall()


@pytest.mark.parametrize('owner', OWNERS)
def test_a_compacted_delete_keeps_what_its_owner_held_until_erase_deleted(db, owner):
    """Rows folded into the baseline by one compaction, whose owner is deleted after it, stay
    through the next compaction (the owner is a marker), and `erase_deleted` erases them all."""
    img, hsh = 3, codec.hash_from_hex('%040x' % 3)
    _c, sub = add_sub(db, image=img)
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
        db.writer.remove(instances=[3])       # image 3's only user: purged with it
    else:
        db.commit(Delete(SUBIMAGES, sub))
    compaction.compact(db.conn, db.commit_ids()[-1])
    db.check()
    held = _owned_log_rows(db, owner, ids)
    assert held != [] and all(r[4] == 0 for r in held)   # folded into the baseline
    before = result_rows(db.conn)
    assert compaction.erase_deleted(db.conn) >= 1
    db.check()
    assert result_rows(db.conn) == before
    assert _owned_log_rows(db, owner, ids) == []
    assert_no_orphan_log_rows(db.conn)
    if owner == 'image':   # erased for good: the same picture again is a new image
        c = db.commit(Image(hsh, 1))
        assert c is None and one(db, "SELECT id FROM files WHERE hash = ?", hsh) != img


def test_a_compacted_delete_keeps_the_id_taken_until_erase_deleted(db):
    """A deleted id stays taken through compaction (its marker): no create can reuse it, so a
    CSV row with it is reported as deleted. Once erased, a new row with that id starts empty."""
    db.set_num(7, instance=3)
    compaction.compact(db.conn, db.commit_ids()[-1])
    db.delete(INSTANCES, 3)
    compaction.compact(db.conn, db.commit_ids()[-1])
    with pytest.raises(WriteError, match='deleted'):
        db.commit(Create(INSTANCES, 3, {'files': [[1, None]], 'key': 'new'}))
    compaction.erase_deleted(db.conn, keys=[(INSTANCES, 3, 0, 0)])
    db.commit(Create(INSTANCES, 3, {'files': [[1, None]], 'key': 'new'}))
    assert db.num(3) is None


def test_compaction_erases_the_files_an_undone_import_left_unless_they_hold_values(db):
    """File rows are not logged: undoing an import leaves them. Compaction erases those that
    nothing uses or remembers, with a tombstone and their media; one holding a value stays."""
    _c, ids = import_tree(db, n=3, author='u1')
    kept = ids['files'][0]
    db.commit(Value(db.DATE, kept, '2024-05-05'), author='u2')
    db.undo('u1')                                             # the import: its paths go, its files stay
    assert one(db, "SELECT count(*) FROM files WHERE id IN (?, ?, ?)", *ids['files']) == 3
    sha1s = {i: codec.hex_from_hash(bytes(one(db, "SELECT hash FROM files WHERE id = ?", i)))
             for i in ids['files']}
    seq = db.seq()
    erased = []
    compaction.compact(db.conn, db.commit_ids()[-1], on_purged=erased.extend)
    gone = ids['files'][1:]
    assert sorted(erased) == sorted(sha1s[i] for i in gone)
    assert [r[0] for r in db.conn.execute("SELECT id FROM files WHERE id IN (?, ?, ?)", ids['files'])] == [kept]
    assert sorted((t[0], t[1]) for t in db.tombstones(seq) if t[0] == FILES) == sorted((FILES, i) for i in gone)
    # nothing left to erase: the next compaction takes no sequence
    seq = db.seq()
    compaction.compact(db.conn, 10 ** 9)
    assert db.seq() == seq


def test_compaction_keeps_the_files_of_an_import_undone_above_h(db):
    """An import undone above H can be redone: its log still names its files, so they stay."""
    h = db.set_num(1, author='u2').id
    _c, ids = import_tree(db, n=2, author='u1')
    db.undo('u1')
    compaction.compact(db.conn, h)
    assert one(db, "SELECT count(*) FROM files WHERE id IN (?, ?)", *ids['files']) == 2
    db.redo('u1')
    assert one(db, "SELECT count(*) FROM file_paths WHERE id IN (?, ?)", *ids['file_paths']) == 2


def assert_same_but_erased_files(a, b):
    """The result tables of `a` (never compacted) and `b` (compacted) are equal, except the
    files b's compaction erased as unused (`erase_unused_files`): `a` holds them, unused."""
    ra, rb = result_rows(a.conn), result_rows(b.conn)
    fa, fb = ra.pop('files'), rb.pop('files')
    assert ra == rb
    assert fb <= fa
    used = {r[0] for r in a.conn.execute("SELECT file_id FROM file_paths UNION SELECT file_id FROM instance_files")}
    assert not {r[0] for r in fa - fb} & used


def assert_no_orphan_log_rows(conn):
    """No log row is left of an entity whose owner is gone: an owner with neither a result row
    nor a log row (never created and compacted, or erased: 01 §3 owned rows, §7 rule 11)."""
    def orphans(sql):
        return conn.execute(sql).fetchall()
    gone = "NOT EXISTS (SELECT 1 FROM {t} WHERE id = {c}) AND NOT EXISTS " \
           "(SELECT 1 FROM entity_log o WHERE o.table_id = {tid} AND o.{k} = {c})"
    checks = {
        'property': f"table_id IN (1, 2, 4, 5, 6, 7) AND " + gone.format(t='properties', c='e.k1', tid=20, k='k1'),
        'instance': f"table_id IN (1, 4) AND " + gone.format(t='instances', c='e.k2', tid=10, k='k1'),
        'image': f"table_id IN (2, 5) AND " + gone.format(t='files', c='e.k2', tid=14, k='k1'),
        'subimage': f"table_id IN (6, 7) AND " + gone.format(t='subimages', c='e.k2', tid=8, k='k2'),
        'tag': f"table_id IN (4, 5, 7) AND " + gone.format(t='tags', c='e.k3', tid=22, k='k1'),
        'subimage image': f"table_id = 8 AND " + gone.format(t='files', c='e.k1', tid=14, k='k1'),
    }
    for owner, where in checks.items():
        assert orphans(f"SELECT * FROM entity_log e WHERE {where}") == [], f"log rows of a gone {owner}"


@pytest.mark.parametrize('seed', range(8))
def test_compaction_in_a_random_structural_history_changes_no_resolution(tmp_path, seed):
    """As below, with structure, subimages and every kind of delete (D23)."""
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
                                        ('folders', 'folders'), ('file_paths', 'files')])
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
        d.writer = __import__('panoptic.core.databases.layout3.writer', fromlist=['Writer']).Writer(d.conn)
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
    compaction.compact(b.conn, 10 ** 9)   # a second fold: what died above H goes too
    assert_same_but_erased_files(a, b)
    b.check()
    assert_no_orphan_log_rows(b.conn)
    compaction.erase_deleted(b.conn)      # readers see no change; nothing deleted is left
    assert_same_but_erased_files(a, b)
    b.check()
    assert_no_orphan_log_rows(b.conn)
    assert one(b, "SELECT count(*) FROM entity_log WHERE commit_id = 0 AND op = 3") == 0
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
        d.writer = __import__('panoptic.core.databases.layout3.writer', fromlist=['Writer']).Writer(d.conn)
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
    compaction.compact(b.conn, 10 ** 9)   # a second fold: what died above H goes too
    assert_same_but_erased_files(a, b)
    b.check()
    assert_no_orphan_log_rows(b.conn)
    compaction.erase_deleted(b.conn)      # readers see no change; nothing deleted is left
    assert_same_but_erased_files(a, b)
    b.check()
    assert_no_orphan_log_rows(b.conn)
    assert one(b, "SELECT count(*) FROM entity_log WHERE commit_id = 0 AND op = 3") == 0
    a.close()
    b.close()
