"""Compaction (01 §7 rule 11, layout3_plan.md step 4): horizon, freeze, fold in
batches owners first, end, resume after a crash, idempotence, dead entities dropped."""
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
from panoptic.core.databases.layout3.table_ids import FILE_PATHS, FILES, INSTANCES, PROPERTIES, TAGS
from panoptic.core.databases.layout3.writer import Delete, Image, Row, Value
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
    db.delete(TAGS, tid)                                      # dead tag: its rows go
    p = db.commit(Row(PROPERTIES, -1, {'dtype': 'number', 'mode': 'instance', 'name': 'p'}),
                  Value(-1, 4, 7)).new_ids[(PROPERTIES, -1)]
    db.delete(PROPERTIES, p)                                  # dead property: its values go
    undone = db.set_num(5, instance=6)
    db.undo()                                                 # undone creation: gone
    return p, undone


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
    # dead entities left no row
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id IN (1, 20) AND k1 = ?", p) == 0
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 1 AND k2 = 6") == 0
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 4 AND k2 = 3") == 0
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
    # owners fold first: the first batches took tag lists (three of them, two per batch)
    left = {r[0] for r in db.conn.execute(
        "SELECT DISTINCT table_id FROM entity_log WHERE commit_id > 0 AND commit_id <= ?", (h,))}
    assert 23 not in left and 1 in left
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


def test_entities_under_a_dead_owner_at_h_are_dropped_and_a_delete_above_h_keeps_them(db):
    h_ = codec.hash_from_hex('%040x' % 0xfeed)
    img = db.writer.add_files([(h_, 3)])[h_]
    _c, sub = add_sub(db, image=img)
    db.commit(Value(db.DATE, sub, '2024-01-01', level=SUB), Value(db.IMG_TAGS, sub, [db.I1], level=SUB))
    _c, sub2 = add_sub(db, image=1)
    db.commit(Value(db.DATE, sub2, '2024-01-02', level=SUB))
    _c, ids = import_tree(db, n=2)
    db.writer.purge_files([img])                              # image purged at H
    db.commit(Delete(PROPERTIES, db.DATE))                     # property dead at H
    h = db.commit_ids()[-1]
    db.commit(Delete(PROPERTIES, db.NUM), author='u2')         # deleted above H
    compaction.compact(db.conn, h)
    # a subimage under a purged image gets no row, nor its values; a dead property's values go
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 8 AND k1 = ?", img) == 0
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id IN (6, 7) AND k2 = ?", sub) == 0
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 6") == 0
    assert db.conn.execute("SELECT k1, k2, commit_id, op, changes FROM entity_log WHERE table_id = 8"
                           ).fetchall() == [(1, sub2, 0, 1, '{"x0":0,"y0":0,"x1":100,"y1":200}')]
    # the values of NUM fold normally: undoing its delete still finds them in the baseline
    db.undo('u2')
    assert db.num(ids['instances'][0]) == 10


# ---------------------------------------------------------------------------------------------
# compaction is the only erase (D23): deletes and purges folded past H

def test_compaction_erases_a_folded_purge_and_reports_its_media(db):
    _c, ids = import_tree(db, n=2, author='u1')
    img = ids['files'][1]
    sha1 = codec.hex_from_hash(bytes(one(db, "SELECT hash FROM files WHERE id = ?", img)))
    r = db.writer.remove_files(path_ids=[ids['file_paths'][1]], author='u1')
    assert r.orphan_images == [img]
    later = db.set_num(3, instance=1, author='u2')
    erased = []
    assert compaction.compact(db.conn, r.commit.id, on_purged=erased.extend) == r.commit.id
    assert erased == [sha1]
    # gone for good: no log row of the image, the instance or the file; nothing to undo
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 14") == 0
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 10 AND k1 = ?", ids['instances'][1]) == 0
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 11 AND k1 = ?", ids['file_paths'][1]) == 0
    assert db.undo('u1') == []
    assert [c.id for c in db.undo('u2')] == [later.id]
    # the same picture imported again is a new image
    c = db.commit(Image(-1, codec.hash_from_hex(sha1), 1), author='u1')
    assert c is None and one(db, "SELECT id FROM files WHERE hash = ?", codec.hash_from_hex(sha1)) != img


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
    again = db.commit(Image(-1, hsh, 1), Row(INSTANCES, -1, {'files': [[-1, None]]}), author='u2')
    assert again.new_ids[(FILES, -1)] == img                       # revived above H
    erased = []
    compaction.compact(db.conn, r.commit.id, on_purged=erased.extend)
    assert erased == []                                            # still in use
    assert db.conn.execute("SELECT commit_id, op FROM entity_log WHERE table_id = 14 ORDER BY commit_id"
                           ).fetchall() == [(0, 3), (again.id, 1)]
    db.undo('u2')                                                  # the revival: dead again
    assert one(db, "SELECT count(*) FROM files WHERE id = ?", img) == 0
    db.redo('u2')
    assert one(db, "SELECT count(*) FROM files WHERE id = ?", img) == 1


@pytest.mark.parametrize('seed', range(8))
def test_compaction_in_a_random_structural_history_changes_no_resolution(tmp_path, seed):
    """As below, with structure, subimages and every kind of delete (D23)."""
    rng = random.Random(1000 + seed)
    db = Db(tmp_path / 'a.db')
    who = db.commit(Row(PROPERTIES, -1, {'dtype': 'text', 'mode': 'file', 'name': 'who'}),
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
    assert result_rows(a.conn) == result_rows(b.conn)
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
        assert result_rows(a.conn) == result_rows(b.conn)
        b.check()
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
    assert result_rows(a.conn) == result_rows(b.conn)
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
        assert result_rows(a.conn) == result_rows(b.conn)
    b.check()
    a.close()
    b.close()
