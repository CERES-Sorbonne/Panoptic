"""Writer: structure (10-13), images, observed state, subimages (8, 6, 7), undoable structural
deletes and *delete folder / files* (layout3_plan.md steps 4 and 9; sql-changes.md step 2)."""
import json
import random

import pytest

from layout3_harness import Db, SHA
from panoptic.core.databases.layout3 import codec, placeholders
from panoptic.core.databases.layout3.codec import ValueTypeError
from panoptic.core.databases.layout3.errors import ConflictError, WriteError
from panoptic.core.databases.layout3.table_ids import (
    SUBIMAGES, FILE_PATHS, FILE_SOURCES, FOLDERS, FILES, INSTANCES, PROPERTIES,
)
from panoptic.core.databases.layout3.writer import CommitGroup, Delete, Image, Create, Update, Value

H = ['%040x' % (0xabc000 + i) for i in range(40)]   # hashes of the imported images

# instances with their first image, as layout 3 stored them
INST = ("(SELECT i.id, i.key, ii.file_id, ii.path_id FROM instances i LEFT JOIN instance_files ii "
        "ON ii.instance_id = i.id AND ii.position = 0)")


@pytest.fixture
def db(tmp_path):
    d = Db(tmp_path / 'data.db')
    yield d
    d.check()
    d.close()


def rows(db, sql, *params):
    return db.conn.execute(sql, params).fetchall()


def one(db, sql, *params):
    r = db.conn.execute(sql, params).fetchone()
    return None if r is None else (r[0] if len(r) == 1 else r)


def import_tree(db, n=4, author='u1', root='/data/photos', source='import', group_id=None, values=True):
    """A source with root folder and subfolder 'sub', n images, files (half in 'sub') and
    instances with a NUM value each. Returns (commit, ids by kind)."""
    w = [Create(FILE_SOURCES, -1, {'dtype': 'local', 'name': 'photos', 'root_url': root}),
         Create(FOLDERS, -1, {'source_id': -1, 'parent': None, 'name': ''}),
         Create(FOLDERS, -2, {'source_id': -1, 'parent': -1, 'name': 'sub'})]
    for i in range(1, n + 1):
        h = codec.hash_from_hex(H[i])
        w += [Image(h, 100 + i),
              Create(FILE_PATHS, -i, {'folder_id': -1 if i % 2 else -2, 'file_id': h, 'name': f'p{i}.jpg',
                                      'size': 100 + i, 'mtime': 1000 + i}),
              Create(INSTANCES, -i, {'files': [[h, -i]]})]
        if values:
            w.append(Value(db.NUM, -i, i * 10))
    c = db.commit(*w, author=author, source=source, group_id=group_id)
    n_ = c.new_ids
    ids = {'source': n_[(FILE_SOURCES, -1)], 'root': n_[(FOLDERS, -1)], 'sub': n_[(FOLDERS, -2)],
           'files': [c.image_ids[codec.hash_from_hex(H[i])] for i in range(1, n + 1)],
           'file_paths': [n_[(FILE_PATHS, -i)] for i in range(1, n + 1)],
           'instances': [n_[(INSTANCES, -i)] for i in range(1, n + 1)]}
    return c, ids


def log_of(db, commit_id):
    return sorted(rows(db, "SELECT table_id, k1, k2, k3, op, value, changes FROM entity_log "
                           "WHERE commit_id = ?", commit_id))


# ---------------------------------------------------------------------------------------------
# structural entities through commit, undo and redo

def test_import_logs_structure_and_undo_redo_round_trips(db):
    c, ids = import_tree(db)
    log = log_of(db, c.id)
    kinds = sorted({r[0] for r in log})
    assert kinds == [1, 10, 11, 12, 13]           # images are not logged
    file_row = [r for r in log if r[0] == FILE_PATHS][0]
    assert set(__import__('json').loads(file_row[6])) == {'folder_id', 'file_id', 'name', 'created_at'}
    inst_row = [r for r in log if r[0] == INSTANCES][0]
    assert json.loads(inst_row[6]) == {'key': str(ids['instances'][0]),
                                       'files': [[ids['files'][0], ids['file_paths'][0]]]}
    inst = rows(db, f"SELECT id, key, file_id, path_id FROM {INST} WHERE id IN (?, ?)",
                *ids['instances'][:2])
    assert inst == [(ids['instances'][0], str(ids['instances'][0]), ids['files'][0], ids['file_paths'][0]),
                    (ids['instances'][1], str(ids['instances'][1]), ids['files'][1], ids['file_paths'][1])]
    assert one(db, "SELECT size FROM file_paths WHERE id = ?", ids['file_paths'][0]) == 101   # observed, in the Create
    seq = db.seq()

    assert [x.id for x in db.undo()] == [c.id]
    # every structural row goes with its own tombstone; the values go with their instance
    tomb = db.tombstones(seq)
    assert {(t[0], t[1]) for t in tomb if t[0] in (10, 11, 12, 13)} == (
        {(13, ids['source']), (12, ids['root']), (12, ids['sub'])}
        | {(11, f) for f in ids['file_paths']} | {(10, i) for i in ids['instances']})
    assert not [t for t in tomb if t[0] == 1]
    assert one(db, "SELECT count(*) FROM file_paths") == 0
    assert one(db, "SELECT count(*) FROM files WHERE id IN (?, ?)", *ids['files'][:2]) == 2   # images stay
    assert db.num(ids['instances'][0]) is None
    db.check()

    db.redo()
    assert db.num(ids['instances'][0]) == 10
    # observed state is not restored by an undo / redo: unknown until the next scan
    assert rows(db, "SELECT size, mtime, status FROM file_paths WHERE id = ?", ids['file_paths'][0]) == [(0, 0, 0)]
    assert one(db, "SELECT created_at FROM file_paths WHERE id = ?", ids['file_paths'][0]) > 0   # logged


def test_updates_of_each_structural_entity_undo_one_by_one(db):
    c, ids = import_tree(db)
    f1, f2 = ids['file_paths'][:2]
    steps = [
        Update(FILE_PATHS, f1, {'name': 'renamed.jpg'}),
        Update(FILE_PATHS, f1, {'folder_id': ids['sub']}),                         # a move
        Update(FOLDERS, ids['sub'], {'name': 'sub2'}),
        Update(FILE_SOURCES, ids['source'], {'root_url': '/moved/photos', 'metadata': {'k': [1]}}),
        Update(INSTANCES, ids['instances'][0], {'files': [[ids['files'][1], None]], 'key': 'sample-1'}),
    ]
    before = []
    for w in steps:
        before.append(db.conn.execute("SELECT * FROM file_paths").fetchall()
                      + db.conn.execute(f"SELECT id, key, file_id, path_id FROM {INST}").fetchall()
                      + db.conn.execute("SELECT id, name FROM folders").fetchall()
                      + db.conn.execute("SELECT id, root_url, metadata FROM file_sources").fetchall())
        assert db.commit(w) is not None
        db.check()
    assert one(db, "SELECT metadata FROM file_sources") == '{"k":[1]}'
    for snapshot in reversed(before):
        db.undo()
        now = (db.conn.execute("SELECT * FROM file_paths").fetchall()
               + db.conn.execute(f"SELECT id, key, file_id, path_id FROM {INST}").fetchall()
               + db.conn.execute("SELECT id, name FROM folders").fetchall()
               + db.conn.execute("SELECT id, root_url, metadata FROM file_sources").fetchall())
        # sequences differ; compare without them
        assert [r[:-1] if len(r) == 11 else r for r in now] == [r[:-1] if len(r) == 11 else r for r in snapshot]


def test_structural_writes_are_checked(db):
    c, ids = import_tree(db)
    bad = [
        [Create(FILE_PATHS, -1, {'folder_id': 999, 'file_id': ids['files'][0], 'name': 'x'})],   # dead folder
        [Create(FILE_PATHS, -1, {'folder_id': ids['root'], 'file_id': 999, 'name': 'x'})],        # no image
        [Create(FILE_PATHS, -1, {'folder_id': ids['root'], 'name': 'x'})],                         # image required
        [Create(FOLDERS, -1, {'source_id': ids['source'], 'name': ''})],         # second root: unique
        [Create(FILE_PATHS, -1, {'folder_id': ids['root'], 'file_id': ids['files'][0], 'name': 'p1.jpg'})],
        [Create(INSTANCES, -1, {'key': str(ids['instances'][0])})],                           # key taken
        [Create(INSTANCES, -1, {'files': [[999, None]]})],                                   # no image
        [Create(INSTANCES, -1, {'files': [[ids['files'][0], None], [ids['files'][0], None]]})],  # twice
        [Create(INSTANCES, -1, {'files': [[ids['files'][0], 999]]})],                       # no file
        [Create(INSTANCES, -1, {'files': [ids['files'][0]]})],                              # not a pair
        [Update(FOLDERS, ids['sub'], {'source_id': 99})],                                      # set once
        [Update(FOLDERS, ids['root'], {'parent': ids['sub']})],                                # a cycle
        [Delete(FILES, ids['files'][0])],                                 # used: not purged
        [Create(FILES, -1, {})],
        [Value(db.NUM, 999, 1)],                                                            # no instance
        [Create(FILE_SOURCES, -1, {'dtype': 'local'})],                                        # root_url
        [Update(FILE_SOURCES, ids['source'], {'excludes': {1, 2}})],                           # not JSON
    ]
    seq = db.seq()
    for writes in bad:
        with pytest.raises(WriteError):
            db.commit(*writes)
    assert db.seq() == seq
    # a file cannot move to another source
    c2, ids2 = import_tree(db, n=1, root='/other')
    with pytest.raises(WriteError, match='another file source'):
        db.commit(Update(FILE_PATHS, ids['file_paths'][0], {'folder_id': ids2['root']}))


def test_a_flip_hides_what_hangs_on_what_it_removes(db):
    """Replay order (01 §3 notes): u1's import is undone although u2 added a file in one of its
    folders; u2's file is hidden while its folder is away, and comes back with it."""
    c, ids = import_tree(db, author='u1')
    h = codec.hash_from_hex(H[30])
    c2 = db.commit(Image(h, 1),
                   Create(FILE_PATHS, -1, {'folder_id': ids['sub'], 'file_id': h, 'name': 'late.jpg'}),
                   author='u2')
    late = c2.new_ids[(FILE_PATHS, -1)]
    # a write may not hide anything: a folder moved into its own subfolder is refused
    deep = db.commit(Create(FOLDERS, -1, {'source_id': ids['source'], 'parent': ids['sub'], 'name': 'deep'}),
                     author='u3').new_ids[(FOLDERS, -1)]
    with pytest.raises(ConflictError, match='inside itself'):
        db.commit(Update(FOLDERS, ids['sub'], {'parent': deep}), author='u3')
    db.undo('u3')
    assert [x.id for x in db.undo('u1')] == [c.id]
    assert rows(db, "SELECT id FROM folders") == [] and rows(db, "SELECT id FROM file_paths") == []
    assert rows(db, "SELECT owner_table, owner_id, table_id, id FROM hidden_links") == \
        [(FOLDERS, ids['sub'], FILE_PATHS, late)]
    db.check()
    db.redo('u1')
    assert one(db, "SELECT folder_id FROM file_paths WHERE id = ?", late) == ids['sub']
    assert rows(db, "SELECT * FROM hidden_links") == []
    db.check()
    db.undo('u2')
    # a location taken again while a deleted file is away: bringing it back is refused
    f1 = ids['file_paths'][0]
    d = db.commit(Delete(FILE_PATHS, f1), author='u1')
    db.commit(Create(FILE_PATHS, -1, {'folder_id': ids['root'], 'file_id': ids['files'][0], 'name': 'p1.jpg'}),
              author='u2')
    with pytest.raises(ConflictError):
        db.flip(d, False)


def hidden_links(db):
    return rows(db, "SELECT owner_table, owner_id, table_id, id FROM hidden_links ORDER BY 1, 2, 3, 4")


def test_a_folder_cycle_from_flips_hides_its_folders_until_it_opens(db):
    """Replay order: u1 moves `a` under `b` and undoes it, u2 moves `b` under `a`, u1 redoes.
    No folder of the cycle reaches the root: both are hidden, with their files; undoing u2's
    move opens the cycle and everything comes back."""
    c, ids = import_tree(db, author='u0')
    src, root = ids['source'], ids['root']
    made = db.commit(Create(FOLDERS, -1, {'source_id': src, 'parent': root, 'name': 'a'}),
                     Create(FOLDERS, -2, {'source_id': src, 'parent': root, 'name': 'b'}),
                     Create(FILE_PATHS, -3, {'folder_id': -2, 'file_id': ids['files'][0], 'name': 'in_b.jpg'}),
                     author='u0')
    a, b, f = made.new_ids[(FOLDERS, -1)], made.new_ids[(FOLDERS, -2)], made.new_ids[(FILE_PATHS, -3)]
    db.commit(Update(FOLDERS, a, {'parent': b}), author='u1')
    db.undo('u1')
    db.commit(Update(FOLDERS, b, {'parent': a}), author='u2')
    db.redo('u1')
    assert rows(db, "SELECT id FROM folders WHERE id IN (?, ?)", a, b) == []
    assert rows(db, "SELECT id FROM file_paths WHERE id = ?", f) == []
    # b hidden on a, a on b, the file on b
    assert hidden_links(db) == [(FOLDERS, a, FOLDERS, b), (FOLDERS, b, FILE_PATHS, f), (FOLDERS, b, FOLDERS, a)]
    db.check()
    db.undo('u2')                                   # b back under the root: a under b
    assert rows(db, "SELECT id, parent FROM folders WHERE id IN (?, ?) ORDER BY id", a, b) == [(a, b), (b, root)]
    assert one(db, "SELECT folder_id FROM file_paths WHERE id = ?", f) == b
    assert hidden_links(db) == []
    db.check()


def test_a_source_undone_under_another_authors_folder_hides_it(db):
    made = db.commit(Create(FILE_SOURCES, -1, {'dtype': 'local', 'name': 's', 'root_url': '/s'}),
                     Create(FOLDERS, -2, {'source_id': -1, 'parent': None, 'name': ''}), author='u1')
    src, root = made.new_ids[(FILE_SOURCES, -1)], made.new_ids[(FOLDERS, -2)]
    h = codec.hash_from_hex(H[31])
    c2 = db.commit(Image(h, 1), Create(FOLDERS, -1, {'source_id': src, 'parent': root, 'name': 'x'}),
                   Create(FILE_PATHS, -2, {'folder_id': -1, 'file_id': h, 'name': 'f.jpg'}), author='u2')
    x, f = c2.new_ids[(FOLDERS, -1)], c2.new_ids[(FILE_PATHS, -2)]
    db.undo('u1')
    assert rows(db, "SELECT id FROM folders") == [] and rows(db, "SELECT id FROM file_paths") == []
    assert hidden_links(db) == [(FOLDERS, root, FOLDERS, x), (FOLDERS, x, FILE_PATHS, f)]
    db.check()
    db.redo('u1')
    assert rows(db, "SELECT id FROM folders ORDER BY id") == [(root,), (x,)]
    assert rows(db, "SELECT id FROM file_paths") == [(f,)] and hidden_links(db) == []
    db.check()
    # the source alone: its root is hidden on it
    db.commit(Delete(FILE_PATHS, f), Delete(FOLDERS, x), author='u2')
    gone = db.commit(Delete(FOLDERS, root), author='u1')
    db.commit(Delete(FILE_SOURCES, src), author='u1')
    db.flip(gone, False)                            # the root again, under a dead source
    assert rows(db, "SELECT id FROM folders") == [] and hidden_links(db) == [(FILE_SOURCES, src, FOLDERS, root)]
    db.check()
    db.undo('u1')                                   # the source back: its root shows
    assert rows(db, "SELECT id FROM folders") == [(root,)] and hidden_links(db) == []
    db.check()


def test_a_purge_redone_under_another_authors_file_hides_it(db):
    c, ids = import_tree(db, author='u1')
    img = ids['files'][1]
    r = db.writer.remove_files(path_ids=[ids['file_paths'][1]], author='u1')   # purges img
    db.undo('u1')                                   # img back
    late = db.commit(Create(FILE_PATHS, -1, {'folder_id': ids['root'], 'file_id': img, 'name': 'late.jpg'}),
                     author='u2').new_ids[(FILE_PATHS, -1)]
    db.redo('u1')                                   # the purge again: u2's file is hidden
    assert one(db, "SELECT count(*) FROM files WHERE id = ?", img) == 0
    assert rows(db, "SELECT id FROM file_paths WHERE id = ?", late) == []
    assert (FILES, img, FILE_PATHS, late) in hidden_links(db)
    db.check()
    db.undo('u1')
    assert one(db, "SELECT file_id FROM file_paths WHERE id = ?", late) == img
    assert hidden_links(db) == []
    db.check()


def test_hidden_rows_survive_a_compaction(db):
    from panoptic.core.databases.layout3 import compaction
    c, ids = import_tree(db, author='u1')
    h = codec.hash_from_hex(H[32])
    c2 = db.commit(Image(h, 1),
                   Create(FILE_PATHS, -1, {'folder_id': ids['sub'], 'file_id': h, 'name': 'late.jpg'}),
                   author='u2')
    late = c2.new_ids[(FILE_PATHS, -1)]
    db.undo('u1')                                   # u2's file hidden
    top = db.commit(Create(FILE_SOURCES, -1, {'dtype': 'local', 'name': 'other', 'root_url': '/o'}), author='u3')
    compaction.compact(db.conn, top.id)
    assert hidden_links(db) == [(FOLDERS, ids['sub'], FILE_PATHS, late)]
    db.check()


def test_observed_state_takes_a_sequence_and_no_commit(db):
    c, ids = import_tree(db)
    f1 = ids['file_paths'][0]
    commits, log = db.commit_ids(), one(db, "SELECT count(*) FROM entity_log")
    seq = db.seq()
    assert db.writer.observe(files={f1: {'status': 1, 'size': 5}}, folders={ids['sub']: {'status': 1}}) == seq + 1
    assert rows(db, "SELECT status, size, sequence FROM file_paths WHERE id = ?", f1) == [(1, 5, seq + 1)]
    assert one(db, "SELECT status FROM folders WHERE id = ?", ids['sub']) == 1
    assert db.commit_ids() == commits and one(db, "SELECT count(*) FROM entity_log") == log
    assert db.writer.observe(files={f1: {'status': 1}}) is None      # nothing changes: no sequence
    assert db.seq() == seq + 1
    with pytest.raises(WriteError):
        db.writer.observe(files={f1: {'name': 'x'}})                  # a logged field
    # a logged change leaves observed state alone
    db.commit(Update(FILE_PATHS, f1, {'name': 'n.jpg'}))
    db.undo()
    assert rows(db, "SELECT status, size FROM file_paths WHERE id = ?", f1) == [(1, 5)]
    # scans and pending changes: sequenced, no commit
    scan = db.writer.start_scan(ids['source'], 1)
    db.writer.replace_pending_changes(scan, [f1], [(f1, ids['files'][0])])
    db.writer.finish_scan(scan, new_count=0, missing_count=1)
    assert one(db, "SELECT missing_count FROM scans WHERE id = ?", scan) == 1
    assert rows(db, "SELECT path_id, old_file_id, decision FROM pending_changes") == [(f1, ids['files'][0], None)]


def test_images_are_not_logged_and_found_by_hash(db):
    got = db.writer.add_files([(codec.hash_from_hex(H[20]), 7), (codec.hash_from_hex(SHA[0]), 10)])
    assert got[codec.hash_from_hex(SHA[0])] == 1      # made by Db
    seq = db.seq()
    again = db.writer.add_files([(codec.hash_from_hex(H[20]), 7)])
    assert again == {codec.hash_from_hex(H[20]): got[codec.hash_from_hex(H[20])]} and db.seq() == seq
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = 14") == 0


def test_an_import_in_batches_is_one_group(db):
    group = CommitGroup(db.writer, 'import', 'u1')

    class g:   # the group's commits, placeholders resolved
        def commit(writes):
            changes, new_ids = placeholders.resolve(db.conn, db.writer.reserve_ids, writes)
            c = group.commit(changes)
            c.new_ids = new_ids
            return c

    c1 = g.commit([Create(FILE_SOURCES, -1, {'dtype': 'local', 'root_url': '/g'}),
                   Create(FOLDERS, -1, {'source_id': -1, 'name': ''})])
    root = c1.new_ids[(FOLDERS, -1)]
    for i in range(3):
        h = codec.hash_from_hex(H[i])
        g.commit([Image(h, 1),
                  Create(FILE_PATHS, -1, {'folder_id': root, 'file_id': h, 'name': f'{i}.jpg'}),
                  Create(INSTANCES, -1, {'files': [[h, -1]]})])
    assert len(db.undo('u1')) == 4
    assert one(db, "SELECT count(*) FROM file_paths") == 0 and one(db, "SELECT count(*) FROM file_sources") == 0
    assert len(db.redo('u1')) == 4


# ---------------------------------------------------------------------------------------------
# folders: per-row undoable delete

def test_folder_delete_logs_and_tombstones_each_subfolder_and_file(db):
    c, ids = import_tree(db, n=4)
    deep = db.commit(Create(FOLDERS, -1, {'source_id': ids['source'], 'parent': ids['sub'], 'name': 'deep'}),
                     Image(codec.hash_from_hex(H[30]), 1),
                     Create(FILE_PATHS, -1, {'folder_id': -1, 'file_id': codec.hash_from_hex(H[30]),
                                             'name': 'd.jpg'}))
    deep_id, deep_file = deep.new_ids[(FOLDERS, -1)], deep.new_ids[(FILE_PATHS, -1)]
    seq = db.seq()
    d = db.commit(Delete(FOLDERS, ids['sub']))
    sub_files = [f for i, f in enumerate(ids['file_paths'], 1) if i % 2 == 0] + [deep_file]
    assert sorted((r[0], r[1], r[4]) for r in log_of(db, d.id)) == sorted(
        [(12, ids['sub'], 3), (12, deep_id, 3)] + [(11, f, 3) for f in sub_files])
    assert sorted((t[0], t[1]) for t in db.tombstones(seq)) == sorted(
        [(12, ids['sub']), (12, deep_id)] + [(11, f) for f in sub_files])
    # instances keep their (now dangling) file hint and their values: a file delete costs no value
    assert one(db, f"SELECT path_id FROM {INST} WHERE id = ?", ids['instances'][1]) == ids['file_paths'][1]
    assert db.num(ids['instances'][1]) == 20
    db.undo()
    assert one(db, "SELECT count(*) FROM file_paths") == 5
    assert one(db, "SELECT name FROM folders WHERE id = ?", deep_id) == 'deep'


# ---------------------------------------------------------------------------------------------
# subimages (01 §3 notes, subimages): table 8 keyed (file_id, id), values in 6 / 7

SUB = 'subimage'


def add_sub(db, image=1, coords=(0, 0, 100, 200), author='u1'):
    c = db.commit(Create(SUBIMAGES, -1, {'file_id': image, **dict(zip(('x0', 'y0', 'x1', 'y1'), coords))}),
                  author=author)
    return c, c.new_ids[(SUBIMAGES, -1)]


def test_subimage_create_log_and_refused_update(db):
    c, sub = add_sub(db)
    assert rows(db, "SELECT id, file_id, x0, y0, x1, y1 FROM subimages") == [(sub, 1, 0, 0, 100, 200)]
    (t, k1, k2, _k3, op, _v, changes), = log_of(db, c.id)
    assert (t, k1, k2, op) == (SUBIMAGES, 1, sub, 1)
    assert json.loads(changes) == {'x0': 0, 'y0': 0, 'x1': 100, 'y1': 200}   # file_id is k1
    seq = db.seq()
    for bad in ({'x1': 300}, {'file_id': 2}, {'x0': 0, 'y0': 0, 'x1': 100, 'y1': 200}):
        with pytest.raises(WriteError, match='not editable'):
            db.commit(Update(SUBIMAGES, sub, bad))
    for coords in ((200, 0, 100, 200), (0, 0, 10001, 5), (0, -1, 5, 5), (0, 0, 1.5, 5)):
        with pytest.raises((WriteError, ValueTypeError)):
            add_sub(db, coords=coords)
    with pytest.raises(WriteError, match='file_id'):
        db.commit(Create(SUBIMAGES, -1, {'x0': 0, 'y0': 0, 'x1': 1, 'y1': 1}))   # image required
    with pytest.raises(WriteError, match='alive'):
        add_sub(db, image=999)                                                 # no such image
    assert db.seq() == seq
    # two identical rectangles are two subimages
    _c, sub2 = add_sub(db)
    assert sub2 != sub and one(db, "SELECT count(*) FROM subimages") == 2


def test_subimage_values_and_delete_with_undo(db):
    _c, sub = add_sub(db)
    db.commit(Value(db.DATE, sub, '2024-01-01', level=SUB), Value(db.IMG_TAGS, sub, [db.I1, db.I2], level=SUB))
    assert rows(db, "SELECT property_id, subimage_id, value FROM subimage_values") == [
        (db.DATE, sub, codec.parse_date('2024-01-01'))]
    assert sorted(r[0] for r in rows(db, "SELECT tag_id FROM subimage_tag_values")) == [db.I1, db.I2]
    assert db.value(db.DATE, 1) is None                    # a subimage cell is not its image's
    seq = db.seq()
    db.commit(Delete(SUBIMAGES, sub))
    # the subimage's tombstone stands for its values (owned rows)
    assert [(t[0], t[1], t[2]) for t in db.tombstones(seq)] == [(SUBIMAGES, 1, sub)]
    assert one(db, "SELECT count(*) FROM subimage_values") == 0
    assert one(db, "SELECT count(*) FROM subimage_tag_values") == 0
    with pytest.raises(WriteError):
        db.commit(Value(db.DATE, sub, '2024-01-02', level=SUB))   # a dead subimage holds no values
    db.undo()
    assert one(db, "SELECT value FROM subimage_values") == codec.parse_date('2024-01-01')
    # a tag delete hides its subimage tag rows too (01 §3, hidden rows)
    db.commit(Delete(22, db.I1))
    assert [r[0] for r in rows(db, "SELECT tag_id FROM subimage_tag_values WHERE "
                                   "tag_id IN (SELECT id FROM tags)")] == [db.I2]
    db.undo()
    # a property delete takes its subimage cells, its undo brings them back
    db.commit(Delete(PROPERTIES, db.DATE))
    assert one(db, "SELECT count(*) FROM subimage_values") == 0
    db.undo()
    assert one(db, "SELECT count(*) FROM subimage_values") == 1


def test_subimage_levels(db):
    _c, sub = add_sub(db)
    with pytest.raises(WriteError, match='no .subimage. cells'):
        db.commit(Value(db.NUM, sub, 1, level=SUB))           # instance property
    with pytest.raises(WriteError, match='not alive'):
        db.commit(Value(db.DATE, 999, '2024-01-01', level=SUB))
    with pytest.raises(WriteError):
        db.commit(Value(db.DATE, 1, '2024-01-01', level='box'))
    # a `tag` property at the subimage level, and its tag delete
    db.commit(Value(db.IMG_MONO, sub, db.I1, level=SUB))
    assert rows(db, "SELECT property_id, value FROM subimage_values") == [(db.IMG_MONO, db.I1)]
    db.commit(Delete(22, db.I1))
    assert one(db, "SELECT count(*) FROM subimage_values WHERE value IN (SELECT id FROM tags)") == 0
    db.undo()
    assert rows(db, "SELECT property_id, value FROM subimage_values") == [(db.IMG_MONO, db.I1)]
    # tag <-> multi_tags moves the subimage cells too
    db.commit(Update(PROPERTIES, db.IMG_MONO, {'dtype': 'multi_tags'}))
    assert rows(db, "SELECT subimage_id, tag_id FROM subimage_tag_values WHERE property_id = ?",
                db.IMG_MONO) == [(sub, db.I1)]
    db.undo()
    assert rows(db, "SELECT property_id, value FROM subimage_values") == [(db.IMG_MONO, db.I1)]


def test_subimage_dead_owners(db):
    p = db.commit(Create(PROPERTIES, -1, {'dtype': 'text', 'mode': 'file', 'name': 'who'}), author='u1')
    who = p.new_ids[(PROPERTIES, -1)]
    _c, sub = add_sub(db, author='u2')
    db.commit(Value(who, sub, 'x', level=SUB), author='u2')
    # u1 undoes the property's creation: u2's value is skipped, no tombstone of its own
    seq = db.seq()
    db.undo('u1')
    assert {t[0] for t in db.tombstones(seq)} == {PROPERTIES}
    assert one(db, "SELECT count(*) FROM subimages") == 1 and one(db, "SELECT count(*) FROM subimage_values") == 0
    db.check()
    db.redo('u1')
    assert one(db, "SELECT value FROM subimage_values") == 'x'
    # u2 undoes the value then the subimage; u1's later value on it is skipped while it is dead
    db.undo('u2')
    db.commit(Value(who, sub, 'y', level=SUB), author='u1')
    seq = db.seq()
    db.undo('u2')                                           # the subimage's creation
    assert [(t[0], t[1], t[2]) for t in db.tombstones(seq)] == [(SUBIMAGES, 1, sub)]
    assert one(db, "SELECT count(*) FROM subimage_values") == 0
    db.redo('u2')
    assert one(db, "SELECT value FROM subimage_values") == 'y'


# ---------------------------------------------------------------------------------------------
# instance, source and image deletes: undoable commits (01 §3 deletes, rule 8, D23)

def _state(db):
    return {t: rows(db, f"SELECT * FROM {t} ORDER BY 1, 2") for t in (
        'files', 'file_sources', 'folders', 'instances', 'instance_files', 'instance_values',
        'file_values', 'subimages', 'subimage_values', 'subimage_tag_values')}


def _strip_seq(state):
    """Result rows without `sequence` and observed columns (an undo restamps them)."""
    out = {}
    for t, rs in state.items():
        cols = {'files': 3, 'file_sources': 6, 'folders': 4, 'instances': 2, 'instance_files': 4,
                'instance_values': 3, 'file_values': 3, 'subimages': 6, 'subimage_values': 3,
                'subimage_tag_values': 3}[t]
        out[t] = [r[:cols] for r in rs]
    return out


def test_instance_delete_is_a_commit_and_undo_brings_back_its_values(db):
    c, ids = import_tree(db, author='u1')
    free = db.commit(Value(db.TEXT, 2, 'free'), author='u2')
    iid = ids['instances'][0]
    before = _strip_seq(_state(db))
    seq = db.seq()
    r = db.writer.delete_instances([iid, 12345], author='u2')
    assert r.instances == [iid] and r.commit is not None and r.orphan_images == []   # the file keeps it
    assert db.seq() == seq + 1
    assert db.tombstones(seq) == [(INSTANCES, iid, 0, 0, seq + 1)]            # one tombstone
    assert one(db, "SELECT count(*) FROM instance_values WHERE instance_id = ?", iid) == 0
    # nothing is locked: every commit stays undoable
    assert one(db, "SELECT count(*) FROM commits WHERE id > 0 AND undoable = 0") == 0
    db.check()
    assert [x.id for x in db.undo('u2')] == [r.commit.id]
    assert _strip_seq(_state(db)) == before and db.num(iid) == 10
    db.check()
    assert [x.id for x in db.redo('u2')] == [r.commit.id]
    assert one(db, "SELECT count(*) FROM instances WHERE id = ?", iid) == 0
    db.check()
    assert [x.id for x in db.undo('u2')] == [r.commit.id]
    assert [x.id for x in db.undo('u2')] == [free.id]
    assert db.writer.delete_instances([12345]).commit is None   # nothing alive: no sequence
    db.check()


def test_source_delete_is_per_row_and_undo_brings_everything_back(db):
    c, ids = import_tree(db, author='u1')
    d = db.commit(Delete(FILE_PATHS, ids['file_paths'][0]), author='u1')            # a dead file of the source
    db.commit(Value(db.DATE, ids['files'][1], '2024-02-02'), author='u1')
    before = _strip_seq(_state(db))
    files_before = one(db, "SELECT count(*) FROM file_paths")
    seq = db.seq()
    r = db.writer.delete_file_sources([ids['source']], author='u1')
    assert r.sources == [ids['source']] and r.folders == sorted([ids['root'], ids['sub']])
    assert r.files == ids['file_paths'][1:]
    assert r.instances == ids['instances'][1:]             # the instances of its alive files (D24)
    assert r.orphan_images == ids['files'][1:]            # images[0] keeps its instance
    tomb = {(t[0], t[1]) for t in db.tombstones(seq)}
    assert (FILE_SOURCES, ids['source']) in tomb and (FOLDERS, ids['sub']) in tomb
    assert {(FILE_PATHS, f) for f in r.files} <= tomb and {(FILES, i) for i in r.orphan_images} <= tomb
    assert one(db, "SELECT count(*) FROM folders") == 0 and one(db, "SELECT count(*) FROM file_paths") == 0
    assert db.value(db.DATE, ids['files'][1]) is None
    db.check()
    db.undo('u1')
    assert _strip_seq(_state(db)) == before and one(db, "SELECT count(*) FROM file_paths") == files_before
    assert db.value(db.DATE, ids['files'][1]) == codec.parse_date('2024-02-02')
    db.check()
    db.redo('u1')
    assert one(db, "SELECT count(*) FROM file_sources") == 0
    db.check()
    db.undo('u1')
    db.undo('u1')        # the date
    db.undo('u1')        # the file delete
    assert one(db, "SELECT count(*) FROM file_paths") == 4
    db.check()


def test_purge_is_a_commit_and_undo_brings_back_values_and_subimages(db):
    h = codec.hash_from_hex(H[33])
    img = db.writer.add_files([(h, 3)])[h]
    db.commit(Value(db.DATE, img, '2024-01-01'), author='u2')
    _c, sub = add_sub(db, image=img, author='u2')
    _c, sub2 = add_sub(db, image=img, coords=(1, 1, 2, 2), author='u2')
    db.commit(Value(db.DATE, sub, '2024-03-03', level=SUB), Value(db.IMG_TAGS, sub2, [db.I2], level=SUB),
              author='u2')
    with pytest.raises(WriteError, match='used'):
        db.writer.purge_files([1])                  # instance 1 holds image 1
    before = _strip_seq(_state(db))
    seq = db.seq()
    r = db.writer.purge_files([img], author='u2')
    assert r.orphan_images == [img]
    assert db.tombstones(seq) == [(FILES, img, 0, 0, seq + 1)]   # stands for values and subimages
    assert one(db, "SELECT count(*) FROM subimages") == 0 and one(db, "SELECT count(*) FROM subimage_values") == 0
    assert one(db, "SELECT count(*) FROM subimage_tag_values") == 0
    assert db.value(db.DATE, img) is None
    logged = rows(db, "SELECT op, changes FROM entity_log WHERE table_id = 14")
    assert logged == [(3, json.dumps({'kind': 1, 'hash': h.hex(), 'size': 3}, separators=(',', ':')))]
    with pytest.raises(WriteError):
        add_sub(db, image=img)                       # a purged image takes no subimage
    db.check()
    db.undo('u2')                                    # the (8, file_id) range brings them back
    assert _strip_seq(_state(db)) == before
    assert sorted(r[0] for r in rows(db, "SELECT id FROM subimages")) == sorted([sub, sub2])
    assert rows(db, "SELECT subimage_id, tag_id FROM subimage_tag_values") == [(sub2, db.I2)]
    db.check()
    db.redo('u2')
    assert one(db, "SELECT count(*) FROM files WHERE id = ?", img) == 0
    assert one(db, "SELECT count(*) FROM subimages") == 0
    db.check()


def test_a_purge_is_refused_while_an_instance_holds_the_image_anywhere_in_its_list(db):
    h = codec.hash_from_hex(H[35])
    img = db.writer.add_files([(h, 3)])[h]
    db.commit(Update(INSTANCES, 2, {'files': [[2, None], [img, None]]}))
    with pytest.raises(WriteError, match='used'):
        db.writer.purge_files([img])
    db.undo()
    assert db.writer.purge_files([img]).orphan_images == [img]


def test_a_subimage_of_an_undone_commit_stays_dead_while_its_image_is_purged(db):
    img = db.writer.add_files([(codec.hash_from_hex(H[34]), 3)])[codec.hash_from_hex(H[34])]
    c, sub = add_sub(db, image=img, author='u2')
    db.undo('u2')
    p = db.writer.purge_files([img], author='u1')
    db.redo('u2')                                  # resolves to nothing: its image is purged
    assert one(db, "SELECT count(*) FROM subimages") == 0
    db.check()
    db.undo('u1')                                  # the purge: the image and its subimage come back
    assert rows(db, "SELECT id FROM subimages") == [(sub,)]
    db.check()


def test_a_scan_of_a_purged_picture_brings_the_old_image_back(db):
    c, ids = import_tree(db, author='u1')
    img, hsh = ids['files'][1], one(db, "SELECT hash FROM files WHERE id = ?", ids['files'][1])
    db.commit(Value(db.DATE, img, '2024-02-02'), author='u1')
    r = db.writer.remove_files(path_ids=[ids['file_paths'][1]], author='u1')
    assert r.orphan_images == [img]
    # the picture is imported again: same image id, its value is back
    hsh = bytes(hsh)
    again = db.commit(Image(hsh, 5),
                      Create(FILE_PATHS, -1, {'folder_id': ids['root'], 'file_id': hsh, 'name': 'again.jpg'}),
                      Create(INSTANCES, -1, {'files': [[hsh, None]]}), author='u1')
    assert again.image_ids[hsh] == img
    assert db.value(db.DATE, img) == codec.parse_date('2024-02-02')
    db.check()
    db.undo('u1')                                  # the import: purged again
    assert one(db, "SELECT count(*) FROM files WHERE id = ?", img) == 0
    db.check()


def test_a_redo_naming_a_purged_image_leaves_it_out(db):
    c, ids = import_tree(db, author='u1')
    img = ids['files'][1]
    extra = db.commit(Create(INSTANCES, -1, {'files': [[img, None]]}), author='u2')
    iid = extra.new_ids[(INSTANCES, -1)]
    db.undo('u2')                                  # the extra instance is undone
    db.writer.remove_files(path_ids=[ids['file_paths'][1]], author='u1')   # purges img
    db.redo('u2')                                  # its instance: alive, its purged image left out
    assert one(db, "SELECT count(*) FROM instances WHERE id = ?", iid) == 1
    assert rows(db, "SELECT file_id FROM instance_files WHERE instance_id = ?", iid) == []
    db.check()
    db.undo('u1')                                  # the purge: the image is back in its list
    assert rows(db, "SELECT file_id FROM instance_files WHERE instance_id = ?", iid) == [(img,)]
    db.check()


# ---------------------------------------------------------------------------------------------
# D24: delete folder / files

def test_remove_files_is_one_undoable_commit_with_instances_and_images(db):
    c, ids = import_tree(db, author='u1')
    clone = db.commit(Create(INSTANCES, -1, {'files': [[ids['files'][1], ids['file_paths'][1]]]}),
                      author='u1').new_ids[(INSTANCES, -1)]
    db.commit(Value(db.DATE, ids['files'][1], '2024-02-02'), author='u1')       # an image value
    db.commit(Value(db.NUM, clone, 7), author='u1')
    before = _strip_seq(_state(db))
    seq = db.seq()
    r = db.writer.remove_files(folder_ids=[ids['sub']], author='u1')
    sub_files = [ids['file_paths'][1], ids['file_paths'][3]]
    assert db.seq() == seq + 1                                               # one transaction
    assert r.folders == [ids['sub']] and r.files == sub_files
    assert r.instances == sorted([ids['instances'][1], ids['instances'][3], clone])
    assert r.orphan_images == [ids['files'][1], ids['files'][3]]
    assert one(db, "SELECT count(*) FROM commits WHERE id > 0 AND undoable = 0") == 0
    tomb = {(t[0], t[1]) for t in db.tombstones(seq)}
    assert {(10, i) for i in r.instances} <= tomb and (12, ids['sub']) in tomb
    db.check()
    # one undo brings back files, folders, instances, images and their values
    assert [x.id for x in db.undo('u1')] == [r.commit.id]
    assert _strip_seq(_state(db)) == before and one(db, "SELECT count(*) FROM file_paths") == 4
    assert db.num(clone) == 7 and db.value(db.DATE, ids['files'][1]) == codec.parse_date('2024-02-02')
    db.check()
    db.redo('u1')
    db.check()
    db.undo('u1')
    # files alone
    r2 = db.writer.remove_files(path_ids=[ids['file_paths'][0]])
    assert r2.instances == [ids['instances'][0]] and r2.folders == []
    assert db.writer.remove_files(path_ids=[ids['file_paths'][0]]).commit is None    # already gone


# ---------------------------------------------------------------------------------------------
# randomized: structure, instance lists, subimages and structural deletes against a full replay

def _random_structural_write(db, rng, who):
    alive = lambda t: [r[0] for r in rows(db, f"SELECT id FROM {t}")]
    folders, files, instances, subs = alive('folders'), alive('file_paths'), alive('instances'), alive('subimages')
    images = alive('files')
    kind = rng.choice(['import', 'file', 'move', 'rename', 'del_file', 'del_folder', 'instance',
                       'repoint', 'reorder', 'value', 'sub', 'del_sub', 'sub_value', 'sub_tags',
                       'del_prop', 'folder', 'move_folder', 'move_folder'])
    if kind == 'import' or not folders:
        n = rng.randrange(1, 4)
        root = f'/r{rng.randrange(10 ** 6)}'
        w = [Create(FILE_SOURCES, -1, {'dtype': 'local', 'root_url': root}),
             Create(FOLDERS, -1, {'source_id': -1, 'name': ''}),
             Create(FOLDERS, -2, {'source_id': -1, 'parent': -1, 'name': 's'})]
        for i in range(1, n + 1):
            h = codec.hash_from_hex(H[rng.randrange(40)])
            w += [Image(h, 1),
                  Create(FILE_PATHS, -i, {'folder_id': -rng.randrange(1, 3), 'file_id': h, 'name': f'{i}.jpg'}),
                  Create(INSTANCES, -i, {'files': [[h, -i]]}), Value(db.NUM, -i, i)]
        return w
    if kind == 'file':
        return [Create(FILE_PATHS, -1, {'folder_id': rng.choice(folders), 'file_id': rng.choice(images),
                                'name': f'f{rng.randrange(6)}.jpg'})]
    if kind == 'move' and files:
        return [Update(FILE_PATHS, rng.choice(files), {'folder_id': rng.choice(folders)})]
    if kind == 'rename' and folders:
        return [Update(FOLDERS, rng.choice(folders), {'name': f'n{rng.randrange(4)}'})]
    if kind == 'folder':
        parent = rng.choice(folders)
        source = one(db, "SELECT source_id FROM folders WHERE id = ?", parent)
        return [Create(FOLDERS, -1, {'source_id': source, 'parent': parent, 'name': f'd{rng.randrange(6)}'})]
    if kind == 'move_folder':
        # a folder under another of its source: a move into its own subtree is refused, one an
        # undo or redo makes leaves a cycle (replay order)
        moved = [r for r in rows(db, "SELECT id, source_id FROM folders WHERE parent IS NOT NULL")]
        if moved:
            fid, source = rng.choice(moved)
            targets = [r[0] for r in rows(db, "SELECT id FROM folders WHERE source_id = ? AND id <> ?", source, fid)]
            if targets:
                return [Update(FOLDERS, fid, {'parent': rng.choice(targets)})]
    if kind == 'del_file' and files:
        return [Delete(FILE_PATHS, rng.choice(files))]
    if kind == 'del_folder':
        return [Delete(FOLDERS, rng.choice(folders))]
    if kind == 'instance':
        picked = rng.sample(images, min(len(images), rng.randrange(0, 4)))
        return [Create(INSTANCES, -1, {'files': [[i, rng.choice(files + [None])] for i in picked]}),
                Value(db.NUM, -1, rng.randrange(9))]
    if kind == 'repoint' and instances:
        picked = rng.sample(images, min(len(images), rng.randrange(1, 3)))
        return [Update(INSTANCES, rng.choice(instances), {'files': [[i, None] for i in picked]})]
    if kind == 'reorder' and instances:
        iid = rng.choice(instances)
        lst = [list(r) for r in rows(db, "SELECT file_id, path_id FROM instance_files WHERE instance_id = ? "
                                         "ORDER BY position", iid)]
        rng.shuffle(lst)
        return [Update(INSTANCES, iid, {'files': lst})]
    if kind == 'value' and instances:
        return [Value(db.NUM, rng.choice(instances), rng.choice([None, 1, 2]))]
    if kind == 'sub':
        return [Create(SUBIMAGES, -1, {'file_id': rng.choice(images), 'x0': 0, 'y0': 0,
                                    'x1': rng.randrange(1, 9), 'y1': 5})]
    if kind == 'del_sub' and subs:
        return [Delete(SUBIMAGES, rng.choice(subs))]
    if kind == 'sub_value' and subs:
        return [Value(who, rng.choice(subs), rng.choice([None, 'a', 'b']), level='subimage')]
    if kind == 'sub_tags' and subs:
        return [Value(db.IMG_TAGS, rng.choice(subs), rng.sample([db.I1, db.I2], rng.randrange(3)),
                      level='subimage')]
    if kind == 'del_prop':
        return [Delete(PROPERTIES, rng.choice([who, db.IMG_TAGS]))]
    return []


@pytest.mark.parametrize('seed', range(20))
def test_random_structural_history_matches_a_full_replay(tmp_path, seed):
    rng = random.Random(seed)
    db = Db(tmp_path / f's{seed}.db')
    who = db.commit(Create(PROPERTIES, -1, {'dtype': 'text', 'mode': 'file', 'name': 'who'}),
                    author=None).new_ids[(PROPERTIES, -1)]
    authors = ['u1', 'u2', None]
    try:
        for step in range(100):
            seq = db.seq()
            action = rng.choices(['write', 'undo', 'redo', 'flip', 'delete', 'remove'],
                                 weights=[8, 2, 2, 1, 0.6, 0.6])[0]
            author = rng.choice(authors)
            try:
                if action == 'write':
                    done = db.commit(*_random_structural_write(db, rng, who), author=author) is not None
                elif action == 'undo':
                    done = db.undo(author) != []
                elif action == 'redo':
                    done = db.redo(author) != []
                elif action == 'flip':
                    done = db.flip(rng.choice(db.commit_ids()), rng.random() < 0.5) != []
                elif action == 'remove':
                    folders = [r[0] for r in rows(db, "SELECT id FROM folders")]
                    done = bool(folders) and db.writer.remove_files(folder_ids=[rng.choice(folders)], author=author).commit is not None
                else:
                    what = rng.choice(['instances', 'sources', 'purge'])
                    if what == 'instances':
                        ids = [r[0] for r in rows(db, "SELECT id FROM instances")]
                        done = bool(ids) and db.writer.delete_instances([rng.choice(ids)], author=author).commit is not None
                    elif what == 'sources':
                        ids = [r[0] for r in rows(db, "SELECT id FROM file_sources")]
                        done = bool(ids) and db.writer.delete_file_sources([rng.choice(ids)], author=author).commit is not None
                    else:
                        free = [r[0] for r in rows(db, "SELECT id FROM files WHERE id NOT IN "
                                                       "(SELECT file_id FROM file_paths) AND id NOT IN "
                                                       "(SELECT file_id FROM instance_files)")]
                        done = bool(free) and db.writer.purge_files([rng.choice(free)], author=author).commit is not None
            except (WriteError, ValueTypeError):
                done = False
            assert db.seq() == seq + (1 if done else 0), f'seed {seed} step {step} {action}'
            db.check()
        for author in authors:
            while True:
                try:
                    if not db.undo(author):
                        break
                except ConflictError:
                    break
        db.check()
    finally:
        db.close()
