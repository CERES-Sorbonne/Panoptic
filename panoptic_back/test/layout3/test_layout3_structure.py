"""Writer: structure (10-13), images, observed state, subcontents, undoable structural
deletes and *delete folder / files*."""
import json
import random

import pytest

from layout3_harness import N_ROWS, Db, SHA, Content, add_contents
from panoptic.core.databases.layout3 import codec, placeholders
from panoptic.core.databases.layout3.codec import ValueTypeError
from panoptic.core.databases.layout3.errors import ConflictError, DeadContentError, WriteError
from panoptic.core.databases.layout3.table_ids import (
    FILES, FILE_SOURCES, FOLDERS, CONTENTS, INSTANCES, PROPERTIES,
)
from panoptic.core.databases.layout3.writer import CommitGroup, Delete, Create, Update, Value

H = ['%040x' % (0xabc000 + i) for i in range(40)]   # hashes of the imported images

# instances with their first image, as layout 3 stored them
INST = ("(SELECT i.id, i.key, ii.content_id, ii.file_id FROM instances i LEFT JOIN instance_files ii "
        "ON ii.instance_id = i.id AND ii.position = 0 WHERE i.deleted = 0)")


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
        w += [Content(h, 100 + i),
              Create(FILES, -i, {'folder_id': -1 if i % 2 else -2, 'content_id': h, 'name': f'p{i}.jpg',
                                      'size': 100 + i, 'mtime': 1000 + i}),
              Create(INSTANCES, -i, {'contents': [[h, -i]]})]
        if values:
            w.append(Value(db.NUM, -i, i * 10))
    c = db.commit(*w, author=author, source=source, group_id=group_id)
    n_ = c.new_ids
    ids = {'source': n_[(FILE_SOURCES, -1)], 'root': n_[(FOLDERS, -1)], 'sub': n_[(FOLDERS, -2)],
           'contents': [c.new_ids[(CONTENTS, codec.hash_from_hex(H[i]))] for i in range(1, n + 1)],
           'files': [n_[(FILES, -i)] for i in range(1, n + 1)],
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
    assert kinds == [1, 10, 11, 12, 13, 14]       # files (contents) are logged too
    file_row = [r for r in log if r[0] == FILES][0]
    assert set(__import__('json').loads(file_row[6])) == {'folder_id', 'content_id', 'name', 'created_at'}
    inst_row = [r for r in log if r[0] == INSTANCES][0]
    assert json.loads(inst_row[6]) == {'key': str(ids['instances'][0]),
                                       'contents': [[ids['contents'][0], ids['files'][0]]]}
    inst = rows(db, f"SELECT id, key, content_id, file_id FROM {INST} WHERE id IN (?, ?)",
                *ids['instances'][:2])
    assert inst == [(ids['instances'][0], str(ids['instances'][0]), ids['contents'][0], ids['files'][0]),
                    (ids['instances'][1], str(ids['instances'][1]), ids['contents'][1], ids['files'][1])]
    assert one(db, "SELECT size FROM files WHERE deleted = 0 AND id = ?", ids['files'][0]) == 101   # observed, in the Create
    seq = db.seq()

    assert [x.id for x in db.undo()] == [c.id]
    # every structural row goes with its own dead row; the values go with their instance
    tomb = db.dead_rows(seq)
    assert {(t[0], t[1]) for t in tomb if t[0] in (10, 11, 12, 13)} == (
        {(13, ids['source']), (12, ids['root']), (12, ids['sub'])}
        | {(11, f) for f in ids['files']} | {(10, i) for i in ids['instances']})
    assert not [t for t in tomb if t[0] == 1]
    assert one(db, "SELECT count(*) FROM files WHERE deleted = 0") == 0
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 0 AND id IN (?, ?)", *ids['contents'][:2]) == 0   # created by the import
    assert {(14, f) for f in ids['contents']} <= {(t[0], t[1]) for t in tomb}
    assert db.num(ids['instances'][0]) is None
    db.check()

    db.redo()
    assert db.num(ids['instances'][0]) == 10
    # observed state is not restored by an undo / redo: unknown until the next scan
    assert rows(db, "SELECT size, mtime, status FROM files WHERE deleted = 0 AND id = ?", ids['files'][0]) == [(0, 0, 0)]
    assert one(db, "SELECT created_at FROM files WHERE deleted = 0 AND id = ?", ids['files'][0]) > 0   # logged


def test_updates_of_each_structural_entity_undo_one_by_one(db):
    c, ids = import_tree(db)
    f1, f2 = ids['files'][:2]
    steps = [
        Update(FILES, f1, {'name': 'renamed.jpg'}),
        Update(FILES, f1, {'folder_id': ids['sub']}),                         # a move
        Update(FOLDERS, ids['sub'], {'name': 'sub2'}),
        Update(FILE_SOURCES, ids['source'], {'root_url': '/moved/photos', 'metadata': {'k': [1]}}),
        Update(INSTANCES, ids['instances'][0], {'contents': [[ids['contents'][1], None]], 'key': 'sample-1'}),
    ]
    before = []
    for w in steps:
        before.append(db.conn.execute("SELECT id, folder_id, content_id, name, size, mtime, created_at, status, sequence FROM files WHERE deleted = 0").fetchall()
                      + db.conn.execute(f"SELECT id, key, content_id, file_id FROM {INST}").fetchall()
                      + db.conn.execute("SELECT id, name FROM folders WHERE deleted = 0").fetchall()
                      + db.conn.execute("SELECT id, root_url, metadata FROM file_sources WHERE deleted = 0").fetchall())
        assert db.commit(w) is not None
        db.check()
    assert one(db, "SELECT metadata FROM file_sources WHERE deleted = 0") == '{"k":[1]}'
    for snapshot in reversed(before):
        db.undo()
        now = (db.conn.execute("SELECT id, folder_id, content_id, name, size, mtime, created_at, "
                               "status, sequence FROM files WHERE deleted = 0").fetchall()
               + db.conn.execute(f"SELECT id, key, content_id, file_id FROM {INST}").fetchall()
               + db.conn.execute("SELECT id, name FROM folders WHERE deleted = 0").fetchall()
               + db.conn.execute("SELECT id, root_url, metadata FROM file_sources WHERE deleted = 0").fetchall())
        # sequences differ; compare without them
        assert [r[:-1] if len(r) == 9 else r for r in now] == [r[:-1] if len(r) == 9 else r for r in snapshot]


def test_structural_writes_are_checked(db):
    c, ids = import_tree(db)
    bad = [
        [Create(FILES, -1, {'folder_id': 999, 'content_id': ids['contents'][0], 'name': 'x'})],   # dead folder
        [Create(FILES, -1, {'folder_id': ids['root'], 'content_id': 999, 'name': 'x'})],        # no image
        [Create(FILES, -1, {'folder_id': ids['root'], 'name': 'x'})],                         # image required
        [Create(FOLDERS, -1, {'source_id': ids['source'], 'name': ''})],         # second root: unique
        [Create(FILES, -1, {'folder_id': ids['root'], 'content_id': ids['contents'][0], 'name': 'p1.jpg'})],
        [Create(INSTANCES, -1, {'key': str(ids['instances'][0])})],                           # key taken
        [Create(INSTANCES, -1, {'contents': [[999, None]]})],                                   # no image
        [Create(INSTANCES, -1, {'contents': [[ids['contents'][0], None], [ids['contents'][0], None]]})],  # twice
        [Create(INSTANCES, -1, {'contents': [[ids['contents'][0], 999]]})],                       # no file
        [Create(INSTANCES, -1, {'contents': [ids['contents'][0]]})],                              # not a pair
        [Update(FOLDERS, ids['sub'], {'source_id': 99})],                                      # set once
        [Update(FOLDERS, ids['root'], {'parent': ids['sub']})],                                # a cycle
        [Create(CONTENTS, -1, {})],
        [Value(db.NUM, 999, 1)],                                                            # no instance
        [Create(FILE_SOURCES, -1, {'dtype': 'local'})],                                        # root_url
        [Update(FILE_SOURCES, ids['source'], {'metadata': {1, 2}})],                           # not JSON
    ]
    seq = db.seq()
    for writes in bad:
        with pytest.raises(WriteError):
            db.commit(*writes)
    assert db.seq() == seq
    # a file cannot move to another source
    c2, ids2 = import_tree(db, n=1, root='/other')
    with pytest.raises(WriteError, match='another file source'):
        db.commit(Update(FILES, ids['files'][0], {'folder_id': ids2['root']}))


def test_a_flip_hides_what_hangs_on_what_it_removes(db):
    """Replay order (layout §3 notes): u1's import is undone although u2 added a file in one of its
    folders; u2's file is hidden while its folder is away, and comes back with it."""
    c, ids = import_tree(db, author='u1')
    h = codec.hash_from_hex(H[30])
    c2 = db.commit(Content(h, 1),
                   Create(FILES, -1, {'folder_id': ids['sub'], 'content_id': h, 'name': 'late.jpg'}),
                   author='u2')
    late = c2.new_ids[(FILES, -1)]
    # a write may not hide anything: a folder moved into its own subfolder is refused
    deep = db.commit(Create(FOLDERS, -1, {'source_id': ids['source'], 'parent': ids['sub'], 'name': 'deep'}),
                     author='u3').new_ids[(FOLDERS, -1)]
    with pytest.raises(ConflictError, match='inside itself'):
        db.commit(Update(FOLDERS, ids['sub'], {'parent': deep}), author='u3')
    db.undo('u3')
    assert [x.id for x in db.undo('u1')] == [c.id]
    assert rows(db, "SELECT id FROM folders WHERE deleted = 0") == [] and rows(db, "SELECT id FROM files WHERE deleted = 0") == []
    assert rows(db, "SELECT owner_table, owner_id, table_id, id FROM hidden_links") == \
        [(FOLDERS, ids['sub'], FILES, late)]
    db.check()
    db.redo('u1')
    assert one(db, "SELECT folder_id FROM files WHERE deleted = 0 AND id = ?", late) == ids['sub']
    assert rows(db, "SELECT * FROM hidden_links") == []
    db.check()
    db.undo('u2')
    # a deleted file keeps its location while undo can bring it back: taking it is refused
    f1 = ids['files'][0]
    d = db.commit(Delete(FILES, f1), author='u1')
    with pytest.raises(ConflictError, match='only undo or redo brings it back'):
        db.commit(Create(FILES, -1, {'folder_id': ids['root'], 'content_id': ids['contents'][1],
                                     'name': 'p1.jpg'}), author='u2')
    db.flip(d, False)
    assert one(db, "SELECT name FROM files WHERE deleted = 0 AND id = ?", f1) == 'p1.jpg'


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
                     Create(FILES, -3, {'folder_id': -2, 'content_id': ids['contents'][0], 'name': 'in_b.jpg'}),
                     author='u0')
    a, b, f = made.new_ids[(FOLDERS, -1)], made.new_ids[(FOLDERS, -2)], made.new_ids[(FILES, -3)]
    db.commit(Update(FOLDERS, a, {'parent': b}), author='u1')
    db.undo('u1')
    db.commit(Update(FOLDERS, b, {'parent': a}), author='u2')
    db.redo('u1')
    assert rows(db, "SELECT id FROM folders WHERE deleted = 0 AND id IN (?, ?)", a, b) == []
    assert rows(db, "SELECT id FROM files WHERE deleted = 0 AND id = ?", f) == []
    # b hidden on a, a on b, the file on b
    assert hidden_links(db) == [(FOLDERS, a, FOLDERS, b), (FOLDERS, b, FILES, f), (FOLDERS, b, FOLDERS, a)]
    db.check()
    db.undo('u2')                                   # b back under the root: a under b
    assert rows(db, "SELECT id, parent FROM folders WHERE deleted = 0 AND id IN (?, ?) ORDER BY id", a, b) == [(a, b), (b, root)]
    assert one(db, "SELECT folder_id FROM files WHERE deleted = 0 AND id = ?", f) == b
    assert hidden_links(db) == []
    db.check()


def test_a_source_undone_under_another_authors_folder_hides_it(db):
    made = db.commit(Create(FILE_SOURCES, -1, {'dtype': 'local', 'name': 's', 'root_url': '/s'}),
                     Create(FOLDERS, -2, {'source_id': -1, 'parent': None, 'name': ''}), author='u1')
    src, root = made.new_ids[(FILE_SOURCES, -1)], made.new_ids[(FOLDERS, -2)]
    h = codec.hash_from_hex(H[31])
    c2 = db.commit(Content(h, 1), Create(FOLDERS, -1, {'source_id': src, 'parent': root, 'name': 'x'}),
                   Create(FILES, -2, {'folder_id': -1, 'content_id': h, 'name': 'f.jpg'}), author='u2')
    x, f = c2.new_ids[(FOLDERS, -1)], c2.new_ids[(FILES, -2)]
    db.undo('u1')
    assert rows(db, "SELECT id FROM folders WHERE deleted = 0") == [] and rows(db, "SELECT id FROM files WHERE deleted = 0") == []
    assert hidden_links(db) == [(FOLDERS, root, FOLDERS, x), (FOLDERS, x, FILES, f)]
    db.check()
    db.redo('u1')
    assert rows(db, "SELECT id FROM folders WHERE deleted = 0 ORDER BY id") == [(root,), (x,)]
    assert rows(db, "SELECT id FROM files WHERE deleted = 0") == [(f,)] and hidden_links(db) == []
    db.check()
    # the source alone: its root is hidden on it
    db.commit(Delete(FILES, f), Delete(FOLDERS, x), author='u2')
    gone = db.commit(Delete(FOLDERS, root), author='u1')
    db.commit(Delete(FILE_SOURCES, src), author='u1')
    db.flip(gone, False)                            # the root again, under a dead source
    assert rows(db, "SELECT id FROM folders WHERE deleted = 0") == [] and hidden_links(db) == [(FILE_SOURCES, src, FOLDERS, root)]
    db.check()
    db.undo('u1')                                   # the source back: its root shows
    assert rows(db, "SELECT id FROM folders WHERE deleted = 0") == [(root,)] and hidden_links(db) == []
    db.check()


def test_a_delete_redone_under_another_authors_file_hides_it(db):
    c, ids = import_tree(db, author='u1')
    img = ids['contents'][1]
    r = db.writer.remove(files=[ids['files'][1]], instances=[ids['instances'][1]], author='u1')   # deletes img
    db.undo('u1')                                   # img back
    late = db.commit(Create(FILES, -1, {'folder_id': ids['root'], 'content_id': img, 'name': 'late.jpg'}),
                     author='u2').new_ids[(FILES, -1)]
    db.redo('u1')                                   # the delete again: u2's file is hidden
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 0 AND id = ?", img) == 0
    assert rows(db, "SELECT id FROM files WHERE deleted = 0 AND id = ?", late) == []
    assert (CONTENTS, img, FILES, late) in hidden_links(db)
    db.check()
    db.undo('u1')
    assert one(db, "SELECT content_id FROM files WHERE deleted = 0 AND id = ?", late) == img
    assert hidden_links(db) == []
    db.check()


def test_a_compaction_erases_what_hangs_on_a_never_created_folder(db):
    """u2's file in u1's undone import is hidden (a `hidden_links` row). A compaction past both
    erases the import's folders (never created at H) and, by reference, u2's file in them: no
    row, no log row, no hidden row; no undo or redo brings it back."""
    from panoptic.core.databases.layout3 import compaction
    c, ids = import_tree(db, author='u1')
    h = codec.hash_from_hex(H[32])
    c2 = db.commit(Content(h, 1),
                   Create(FILES, -1, {'folder_id': ids['sub'], 'content_id': h, 'name': 'late.jpg'}),
                   author='u2')
    late = c2.new_ids[(FILES, -1)]
    db.undo('u1')                                   # u2's file hidden
    top = db.commit(Create(FILE_SOURCES, -1, {'dtype': 'local', 'name': 'other', 'root_url': '/o'}), author='u3')
    compaction.compact(db.conn, top.id)
    assert hidden_links(db) == []
    assert one(db, "SELECT count(*) FROM files WHERE id = ?", late) == 0
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = ? AND k1 = ?", FILES, late) == 0
    db.check()


def test_observed_state_takes_a_sequence_and_no_commit(db):
    c, ids = import_tree(db)
    f1 = ids['files'][0]
    commits, log = db.commit_ids(), one(db, "SELECT count(*) FROM entity_log")
    seq = db.seq()
    assert db.writer.observe(files={f1: {'status': 1, 'size': 5}}, folders={ids['sub']: {'status': 1}}) == seq + 1
    assert rows(db, "SELECT status, size, sequence FROM files WHERE deleted = 0 AND id = ?", f1) == [(1, 5, seq + 1)]
    assert one(db, "SELECT status FROM folders WHERE deleted = 0 AND id = ?", ids['sub']) == 1
    assert db.commit_ids() == commits and one(db, "SELECT count(*) FROM entity_log") == log
    assert db.writer.observe(files={f1: {'status': 1}}) is None      # nothing changes: no sequence
    assert db.seq() == seq + 1
    with pytest.raises(WriteError):
        db.writer.observe(files={f1: {'name': 'x'}})                  # a logged field
    # a logged change leaves observed state alone
    db.commit(Update(FILES, f1, {'name': 'n.jpg'}))
    db.undo()
    assert rows(db, "SELECT status, size FROM files WHERE deleted = 0 AND id = ?", f1) == [(1, 5)]
    with pytest.raises(WriteError):
        db.writer.observe(files={f1: {'status_scan_id': 1}})          # scan ids are in project.db


def test_contents_get_ids_by_hash_and_are_created_once(db):
    new, old = codec.hash_from_hex(H[20]), codec.hash_from_hex(SHA[0])
    seq = db.seq()
    got = db.writer.register_contents([new, old, new])
    assert got[old] == 1 and got[new] > N_ROWS         # 1 made by Db; a new hash, a new id
    again = db.writer.register_contents([new])[new]      # no row is written: a new reservation
    assert again != got[new] and db.seq() == seq            # no sequence
    assert one(db, "SELECT count(*) FROM contents WHERE id IN (?, ?)", got[new], again) == 0   # registered, not created
    c = db.commit(Create(CONTENTS, got[new], {'size': 7, 'hash': new}), author=None)
    assert log_of(db, c.id) == [(14, got[new], 0, 0, 1, None,
                                 json.dumps({'kind': 1, 'hash': new.hex(), 'size': 7}, separators=(',', ':')))]
    # a content is created once: a create of an alive one is refused; named by its hash, it is
    # a reference (the create is dropped, nothing logged)
    with pytest.raises(WriteError, match='created once'):
        db.commit(Create(CONTENTS, got[new], {'hash': new}), author=None)
    assert db.commit(Content(new, 9), author=None) is None
    assert one(db, "SELECT size FROM contents WHERE deleted = 0 AND id = ?", got[new]) == 7
    with pytest.raises(WriteError, match='hash'):
        db.commit(Create(CONTENTS, 10_000, {}))
    # reserved content ids are for subcontents: one with no zone is refused
    free = db.writer.reserve_ids('contents', 1)[0]
    with pytest.raises(WriteError, match='parent_id'):
        db.commit(Create(CONTENTS, free, {}))
    db.check()


def test_an_import_in_batches_is_one_group(db):
    group = CommitGroup(db.writer, 'import', 'u1')

    class g:   # the group's commits, placeholders resolved
        def commit(writes):
            changes, new_ids = placeholders.resolve(db.conn, db.writer.reserve_ids, writes,
                                                    register=db.writer.register_contents)
            c = group.commit(changes)
            c.new_ids = new_ids
            return c

    c1 = g.commit([Create(FILE_SOURCES, -1, {'dtype': 'local', 'root_url': '/g'}),
                   Create(FOLDERS, -1, {'source_id': -1, 'name': ''})])
    root = c1.new_ids[(FOLDERS, -1)]
    for i in range(3):
        h = codec.hash_from_hex(H[i])
        g.commit([Content(h, 1),
                  Create(FILES, -1, {'folder_id': root, 'content_id': h, 'name': f'{i}.jpg'}),
                  Create(INSTANCES, -1, {'contents': [[h, -1]]})])
    assert len(db.undo('u1')) == 4
    assert one(db, "SELECT count(*) FROM files WHERE deleted = 0") == 0 and one(db, "SELECT count(*) FROM file_sources WHERE deleted = 0") == 0
    assert len(db.redo('u1')) == 4


# ---------------------------------------------------------------------------------------------
# folders: per-row undoable delete

def test_folder_delete_logs_and_deletes_each_subfolder_and_file(db):
    c, ids = import_tree(db, n=4)
    deep = db.commit(Create(FOLDERS, -1, {'source_id': ids['source'], 'parent': ids['sub'], 'name': 'deep'}),
                     Content(codec.hash_from_hex(H[30]), 1),
                     Create(FILES, -1, {'folder_id': -1, 'content_id': codec.hash_from_hex(H[30]),
                                             'name': 'd.jpg'}))
    deep_id, deep_file = deep.new_ids[(FOLDERS, -1)], deep.new_ids[(FILES, -1)]
    deep_content = deep.new_ids[(CONTENTS, codec.hash_from_hex(H[30]))]
    seq = db.seq()
    d = db.commit(Delete(FOLDERS, ids['sub']))
    sub_files = [f for i, f in enumerate(ids['files'], 1) if i % 2 == 0] + [deep_file]
    # the contents left with no file go, and the instances that showed only them
    sub_contents = [c for i, c in enumerate(ids['contents'], 1) if i % 2 == 0] + [deep_content]
    sub_instances = [n for i, n in enumerate(ids['instances'], 1) if i % 2 == 0]
    gone = [(FOLDERS, ids['sub']), (FOLDERS, deep_id)] + [(FILES, f) for f in sub_files] \
        + [(CONTENTS, c) for c in sub_contents] + [(INSTANCES, i) for i in sub_instances]
    assert sorted((r[0], r[1], r[4]) for r in log_of(db, d.id)) == sorted((t, i, 3) for t, i in gone)
    assert sorted((t[0], t[1]) for t in db.dead_rows(seq)) == sorted(gone)
    db.undo()
    assert one(db, "SELECT count(*) FROM files WHERE deleted = 0") == 5
    assert db.num(ids['instances'][1]) == 20
    assert one(db, "SELECT name FROM folders WHERE deleted = 0 AND id = ?", deep_id) == 'deep'


# ---------------------------------------------------------------------------------------------
# subcontents (layout §3 notes, subcontents): contents rows with a zone in content_zones,
# values in content_values / content_tag_values at the 'subcontent' level

SUB = 'subcontent'


def add_sub(db, parent=1, coords=(0, 0, 100, 200), author='u1', label=None, polygon=None):
    sub = db.writer.reserve_ids('contents', 1)[0]
    zone = {'parent_id': parent, **dict(zip(('x0', 'y0', 'x1', 'y1'), coords))}
    if label is not None:
        zone['label'] = label
    if polygon is not None:
        zone['polygon'] = polygon
    c = db.commit(Create(CONTENTS, sub, zone), author=author)
    return c, sub


def test_subcontent_create_log_and_refused_update(db):
    c, sub = add_sub(db, label='face')
    assert rows(db, "SELECT content_id, parent_id, label, x0, y0, x1, y1, polygon FROM content_zones") == [
        (sub, 1, 'face', 0, 0, 100, 200, None)]
    kind = one(db, "SELECT kind FROM contents WHERE deleted = 0 AND id = 1")
    assert rows(db, "SELECT kind, hash, size FROM contents WHERE deleted = 0 AND id = ?", sub) == [(kind, None, 0)]
    (t, k1, k2, _k3, op, _v, changes), = log_of(db, c.id)
    assert (t, k1, k2, op) == (CONTENTS, sub, 0, 1)
    assert json.loads(changes) == {'kind': kind, 'hash': None, 'size': 0}   # the zone is not logged
    seq = db.seq()
    with pytest.raises(WriteError):
        db.commit(Create(CONTENTS, sub, {'parent_id': 1, 'x0': 0, 'y0': 0, 'x1': 300, 'y1': 200}))
    for coords in ((200, 0, 100, 200), (0, 0, 10001, 5), (0, -1, 5, 5), (0, 0, 1.5, 5)):
        with pytest.raises((WriteError, ValueTypeError)):
            add_sub(db, coords=coords)
    with pytest.raises(WriteError, match='not alive'):
        add_sub(db, parent=999)
    with pytest.raises((WriteError, ValueTypeError)):
        add_sub(db, polygon=[0, 0, 50, 0])                          # fewer than 3 points
    with pytest.raises((WriteError, ValueTypeError)):
        add_sub(db, polygon=[0, 0, 500, 0, 0, 100])                 # out of the box
    assert db.seq() == seq
    # the same zone again is refused (a content is created once); two identical rectangles
    # are two subcontents
    with pytest.raises(WriteError, match='created once'):
        db.commit(Create(CONTENTS, sub, {'parent_id': 1, 'x0': 0, 'y0': 0, 'x1': 100, 'y1': 200}))
    assert one(db, "SELECT count(*) FROM content_zones") == 1
    _c, sub2 = add_sub(db, polygon=[0, 0, 100, 0, 50, 200])
    assert sub2 != sub and one(db, "SELECT count(*) FROM content_zones") == 2
    assert json.loads(one(db, "SELECT polygon FROM content_zones WHERE content_id = ?", sub2)) == [
        0, 0, 100, 0, 50, 200]


def test_nested_subcontents_die_with_their_parent(db):
    _c, sub = add_sub(db)
    _c, inner = add_sub(db, parent=sub, coords=(10, 10, 20, 20))
    db.commit(Value(db.DATE, inner, '2024-01-01', level=SUB))
    with pytest.raises(WriteError, match='cycle|alive|zone|created once'):
        db.commit(Create(CONTENTS, sub, {'parent_id': inner, 'x0': 0, 'y0': 0, 'x1': 1, 'y1': 1}))
    seq = db.seq()
    db.commit(Delete(CONTENTS, sub))
    gone = {(t[0], t[1]) for t in db.dead_rows(seq)}
    assert {(CONTENTS, sub), (CONTENTS, inner)} <= gone
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 0 AND id IN (?, ?)", sub, inner) == 0
    assert one(db, "SELECT count(*) FROM content_zones") == 2          # the register stays
    assert db.value(db.DATE, inner) is None
    db.check()
    db.undo()
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 0 AND id IN (?, ?)", sub, inner) == 2
    assert one(db, "SELECT value FROM content_values WHERE content_id = ?", inner) == \
        codec.parse_date('2024-01-01')


def test_subcontent_values_and_delete_with_undo(db):
    _c, sub = add_sub(db)
    db.commit(Value(db.DATE, sub, '2024-01-01', level=SUB), Value(db.IMG_TAGS, sub, [db.I1, db.I2], level=SUB))
    assert rows(db, "SELECT property_id, content_id, value FROM content_values WHERE content_id = ?", sub) == [
        (db.DATE, sub, codec.parse_date('2024-01-01'))]
    assert sorted(r[0] for r in rows(db, "SELECT tag_id FROM content_tag_values WHERE content_id = ?", sub)) \
        == [db.I1, db.I2]
    assert db.value(db.DATE, 1) is None                    # a subcontent cell is not its parent's
    seq = db.seq()
    db.commit(Delete(CONTENTS, sub))
    assert [(t[0], t[1]) for t in db.dead_rows(seq)] == [(CONTENTS, sub)]
    assert one(db, "SELECT count(*) FROM content_values WHERE content_id = ?", sub) == 0
    assert one(db, "SELECT count(*) FROM content_tag_values WHERE content_id = ?", sub) == 0
    with pytest.raises(WriteError):
        db.commit(Value(db.DATE, sub, '2024-01-02', level=SUB))   # a dead subcontent holds no values
    db.undo()
    assert one(db, "SELECT value FROM content_values WHERE content_id = ?", sub) == codec.parse_date('2024-01-01')
    db.commit(Delete(PROPERTIES, db.DATE))
    assert one(db, "SELECT count(*) FROM content_values WHERE content_id = ?", sub) == 0
    db.undo()
    assert one(db, "SELECT count(*) FROM content_values WHERE content_id = ?", sub) == 1


def test_subcontent_levels(db):
    _c, sub = add_sub(db)
    with pytest.raises(WriteError):
        db.commit(Value(db.NUM, sub, 1, level=SUB))           # instance property
    with pytest.raises(WriteError):
        db.commit(Value(db.DATE, 1, '2024-01-01', level=SUB))  # a root content is not a subcontent
    with pytest.raises(WriteError):
        db.commit(Value(db.DATE, sub, '2024-01-01', level='file'))
    with pytest.raises(WriteError):
        db.commit(Value(db.DATE, 1, '2024-01-01', level='box'))
    db.commit(Value(db.DATE, sub, '2024-01-01', level='subimage'))   # the old name is an alias
    db.commit(Value(db.DATE, 1, '2024-01-02'))                        # no level: any content


def test_subcontent_dead_owners(db):
    p = db.commit(Create(PROPERTIES, -1, {'dtype': 'text', 'mode': 'file', 'name': 'who'}), author='u1')
    who = p.new_ids[(PROPERTIES, -1)]
    _c, sub = add_sub(db, author='u2')
    db.commit(Value(who, sub, 'x', level=SUB), author='u2')
    seq = db.seq()
    db.undo('u1')
    assert {t[0] for t in db.dead_rows(seq)} == {PROPERTIES}
    db.check()
    db.redo('u1')
    assert one(db, "SELECT value FROM content_values WHERE content_id = ?", sub) == 'x'
    db.undo('u2')
    db.commit(Value(who, sub, 'y', level=SUB), author='u1')
    seq = db.seq()
    db.undo('u2')                                           # the subcontent's creation
    assert [(t[0], t[1]) for t in db.dead_rows(seq)] == [(CONTENTS, sub)]
    assert one(db, "SELECT count(*) FROM content_values WHERE content_id = ?", sub) == 0
    db.redo('u2')
    assert one(db, "SELECT value FROM content_values WHERE content_id = ?", sub) == 'y'


# ---------------------------------------------------------------------------------------------
# instance, source and image deletes: undoable commits (layout §3 deletes, rule 8)

def _state(db):
    return {t: rows(db, f"SELECT * FROM {t} ORDER BY 1, 2") for t in (
        'contents', 'file_sources', 'folders', 'instances', 'instance_files', 'instance_values',
        'content_values', 'content_tag_values', 'content_zones')}


def _strip_seq(state):
    """Result rows without `sequence` and observed columns (an undo restamps them)."""
    out = {}
    for t, rs in state.items():
        cols = {'contents': 3, 'file_sources': 5, 'folders': 4, 'instances': 2, 'instance_files': 4,
                'instance_values': 3, 'content_values': 3, 'content_tag_values': 3,
                'content_zones': 8}[t]
        out[t] = [r[:cols] for r in rs]
    return out


def test_instance_delete_is_a_commit_and_undo_brings_back_its_values(db):
    c, ids = import_tree(db, author='u1')
    free = db.commit(Value(db.TEXT, 2, 'free'), author='u2')
    iid = ids['instances'][0]
    before = _strip_seq(_state(db))
    seq = db.seq()
    r = db.writer.delete_instances([iid, 12345], author='u2')
    assert r.instances == [iid] and r.commit is not None and r.contents == []   # the file keeps it
    assert db.seq() == seq + 1
    assert db.dead_rows(seq) == [(INSTANCES, iid, 0, 0, seq + 1)]            # one dead row
    assert one(db, "SELECT count(*) FROM instance_values WHERE instance_id = ?", iid) == 0
    # nothing is locked: every commit stays undoable
    assert one(db, "SELECT count(*) FROM commits WHERE id > 0 AND undoable = 0") == 0
    db.check()
    assert [x.id for x in db.undo('u2')] == [r.commit.id]
    assert _strip_seq(_state(db)) == before and db.num(iid) == 10
    db.check()
    assert [x.id for x in db.redo('u2')] == [r.commit.id]
    assert one(db, "SELECT count(*) FROM instances WHERE deleted = 0 AND id = ?", iid) == 0
    db.check()
    assert [x.id for x in db.undo('u2')] == [r.commit.id]
    assert [x.id for x in db.undo('u2')] == [free.id]
    assert db.writer.delete_instances([12345]).commit is None   # nothing alive: no sequence
    db.check()


def test_source_delete_is_per_row_and_undo_brings_everything_back(db):
    c, ids = import_tree(db, author='u1')
    d = db.commit(Delete(FILES, ids['files'][0]), author='u1')            # a dead file of the source
    db.commit(Value(db.DATE, ids['contents'][1], '2024-02-02'), author='u1')
    before = _strip_seq(_state(db))
    files_before = one(db, "SELECT count(*) FROM files WHERE deleted = 0")
    instances_before = one(db, "SELECT count(*) FROM instances WHERE deleted = 0")
    seq = db.seq()
    r = db.writer.delete_file_sources([ids['source']], author='u1')
    assert r.sources == [ids['source']] and r.folders == sorted([ids['root'], ids['sub']])
    assert r.files == ids['files'][1:]
    # the contents left with no file go, and the instances that showed only them
    assert r.instances == ids['instances'][1:] and r.contents == ids['contents'][1:]
    tomb = {(t[0], t[1]) for t in db.dead_rows(seq)}
    assert (FILE_SOURCES, ids['source']) in tomb and (FOLDERS, ids['sub']) in tomb
    assert {(FILES, f) for f in r.files} <= tomb
    assert one(db, "SELECT count(*) FROM folders WHERE deleted = 0") == 0 and one(db, "SELECT count(*) FROM files WHERE deleted = 0") == 0
    assert one(db, "SELECT count(*) FROM instances WHERE deleted = 0") == instances_before - 3
    assert db.value(db.DATE, ids['contents'][1]) is None
    db.check()
    db.undo('u1')
    assert _strip_seq(_state(db)) == before and one(db, "SELECT count(*) FROM files WHERE deleted = 0") == files_before
    assert db.value(db.DATE, ids['contents'][1]) == codec.parse_date('2024-02-02')
    db.check()
    db.redo('u1')
    assert one(db, "SELECT count(*) FROM file_sources WHERE deleted = 0") == 0
    db.check()
    db.undo('u1')
    db.undo('u1')        # the date
    db.undo('u1')        # the file delete
    assert one(db, "SELECT count(*) FROM files WHERE deleted = 0") == 4
    db.check()


def test_delete_is_a_commit_and_undo_brings_back_values_and_subcontents(db):
    h = codec.hash_from_hex(H[33])
    img = add_contents(db.writer, [(h, 3)])[h]
    db.commit(Value(db.DATE, img, '2024-01-01'), author='u2')
    _c, sub = add_sub(db, parent=img, author='u2')
    _c, sub2 = add_sub(db, parent=img, coords=(1, 1, 2, 2), author='u2')
    db.commit(Value(db.DATE, sub, '2024-03-03', level=SUB), Value(db.IMG_TAGS, sub2, [db.I2], level=SUB),
              author='u2')
    before = _strip_seq(_state(db))
    seq = db.seq()
    r = db.writer.delete_contents([img], author='u2')
    assert r.contents == [img]
    # every content that dies has a dead row; each stands for its values
    assert sorted(db.dead_rows(seq)) == sorted((CONTENTS, i, 0, 0, seq + 1) for i in (img, sub, sub2))
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 0 AND id IN (?, ?)", sub, sub2) == 0
    assert one(db, "SELECT count(*) FROM content_values WHERE content_id = ?", sub) == 0
    assert one(db, "SELECT count(*) FROM content_tag_values WHERE content_id = ?", sub2) == 0
    assert db.value(db.DATE, img) is None
    logged = rows(db, "SELECT op, changes FROM entity_log WHERE table_id = 14 AND commit_id = ?", r.commit.id)
    assert logged == [(3, None)]
    with pytest.raises(WriteError):
        add_sub(db, parent=img)                      # a deleted content takes no subcontent
    db.check()
    db.undo('u2')                                    # the parent comes back, its subcontents with it
    assert _strip_seq(_state(db)) == before
    assert rows(db, "SELECT content_id, tag_id FROM content_tag_values WHERE content_id = ?", sub2) == [(sub2, db.I2)]
    db.check()
    db.redo('u2')
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 0 AND id IN (?, ?, ?)", img, sub, sub2) == 0
    db.check()


def test_a_subcontent_of_an_undone_commit_stays_dead_while_its_parent_is_deleted(db):
    img = add_contents(db.writer, [(codec.hash_from_hex(H[34]), 3)])[codec.hash_from_hex(H[34])]
    c, sub = add_sub(db, parent=img, author='u2')
    db.undo('u2')
    p = db.writer.delete_contents([img], author='u1')
    db.redo('u2')                                  # resolves to nothing: its parent is deleted
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 0 AND id = ?", sub) == 0
    db.check()
    db.undo('u1')                                  # the delete: the parent and its subcontent come back
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 0 AND id = ?", sub) == 1
    db.check()


def test_a_deleted_picture_named_again_is_refused_until_undo(db):
    """A picture deleted with its last file is dead: an import naming it is refused
    (`DeadContentError`); only the undo of the delete brings it back, with its value."""
    c, ids = import_tree(db, author='u1')
    img, hsh = ids['contents'][1], one(db, "SELECT hash FROM contents WHERE deleted = 0 AND id = ?", ids['contents'][1])
    db.commit(Value(db.DATE, img, '2024-02-02'), author='u1')
    # its file and its instance deleted together: nothing holds the picture, it goes too
    r = db.writer.remove(files=[ids['files'][1]], instances=[ids['instances'][1]], author='u1')
    assert r.contents == [img]
    hsh = bytes(hsh)
    with pytest.raises(DeadContentError):
        db.commit(Content(hsh, 5),
                  Create(FILES, -1, {'folder_id': ids['root'], 'content_id': hsh, 'name': 'again.jpg'}),
                  Create(INSTANCES, -1, {'contents': [[hsh, None]]}), author='u1')
    assert one(db, "SELECT deleted FROM contents WHERE id = ?", img) == 1
    db.undo('u1')                                  # the remove: the picture is back
    assert one(db, "SELECT deleted FROM contents WHERE id = ?", img) == 0
    assert db.value(db.DATE, img) == codec.parse_date('2024-02-02')
    db.check()


def test_a_redo_naming_a_deleted_content_leaves_it_out(db):
    c, ids = import_tree(db, author='u1')
    img = ids['contents'][1]
    extra = db.commit(Create(INSTANCES, -1, {'contents': [[img, None]]}), author='u2')
    iid = extra.new_ids[(INSTANCES, -1)]
    db.undo('u2')                                  # the extra instance is undone
    db.writer.remove(files=[ids['files'][1]], instances=[ids['instances'][1]], author='u1')   # deletes img
    db.redo('u2')                                  # its instance: alive, its deleted content left out
    assert one(db, "SELECT count(*) FROM instances WHERE deleted = 0 AND id = ?", iid) == 1
    assert rows(db, "SELECT content_id FROM instance_files WHERE instance_id = ?", iid) == []
    db.check()
    db.undo('u1')                                  # the delete: the image is back in its list
    assert rows(db, "SELECT content_id FROM instance_files WHERE instance_id = ?", iid) == [(img,)]
    db.check()


# ---------------------------------------------------------------------------------------------
# delete folder / files (instances stay)

def test_remove_files_is_one_undoable_commit_with_what_follows(db):
    """Deleting files deletes the contents left with no file; they leave every instance list,
    and an instance left empty is deleted: one commit, one undo."""
    c, ids = import_tree(db, author='u1')
    clone = db.commit(Create(INSTANCES, -1, {'contents': [[ids['contents'][1], ids['files'][1]]]}),
                      author='u1').new_ids[(INSTANCES, -1)]
    db.commit(Value(db.DATE, ids['contents'][1], '2024-02-02'), author='u1')       # an image value
    db.commit(Value(db.NUM, clone, 7), author='u1')
    before = _strip_seq(_state(db))
    seq = db.seq()
    r = db.writer.remove_files(folder_ids=[ids['sub']], author='u1')
    sub_files = [ids['files'][1], ids['files'][3]]
    assert db.seq() == seq + 1                                               # one transaction
    assert r.folders == [ids['sub']] and r.files == sub_files
    assert r.contents == [ids['contents'][1], ids['contents'][3]]
    assert r.instances == sorted([ids['instances'][1], ids['instances'][3], clone])
    assert one(db, "SELECT count(*) FROM commits WHERE id > 0 AND undoable = 0") == 0
    tomb = {(t[0], t[1]) for t in db.dead_rows(seq)}
    assert (FOLDERS, ids['sub']) in tomb and (INSTANCES, clone) in tomb
    db.check()
    # one undo brings back files, folders, contents, instances and their values
    assert [x.id for x in db.undo('u1')] == [r.commit.id]
    assert _strip_seq(_state(db)) == before and one(db, "SELECT count(*) FROM files WHERE deleted = 0") == 4
    assert db.num(clone) == 7
    db.check()
    db.redo('u1')
    db.check()
    db.undo('u1')
    # one file: its content and its instance go with it
    r2 = db.writer.remove_files(file_ids=[ids['files'][0]])
    assert r2.instances == [ids['instances'][0]] and r2.folders == [] and r2.contents == [ids['contents'][0]]
    assert db.writer.remove_files(file_ids=[ids['files'][0]]).commit is None    # already gone
    # an instance alone: its content stays
    r3 = db.writer.remove(instances=[ids['instances'][2]])
    assert r3.instances == [ids['instances'][2]] and r3.contents == []
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 0 AND id = ?", ids['contents'][2]) == 1
    db.check()


# ---------------------------------------------------------------------------------------------
# randomized: structure, instance lists, subcontents and structural deletes against a full replay

def _random_structural_write(db, rng, who):
    alive = lambda t, w='deleted = 0': [r[0] for r in rows(db, f"SELECT id FROM {t} WHERE {w}")]
    folders, files, instances, subs = alive('folders'), alive('files'), alive('instances'), \
        alive('content_zones z JOIN contents c ON c.id = z.content_id', 'c.deleted = 0')
    images = [r[0] for r in rows(db, "SELECT id FROM contents WHERE deleted = 0 AND hash IS NOT NULL")]
    every = alive('contents')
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
            w += [Content(h, 1),
                  Create(FILES, -i, {'folder_id': -rng.randrange(1, 3), 'content_id': h, 'name': f'{i}.jpg'}),
                  Create(INSTANCES, -i, {'contents': [[h, -i]]}), Value(db.NUM, -i, i)]
        return w
    if kind == 'file' and images:
        return [Create(FILES, -1, {'folder_id': rng.choice(folders), 'content_id': rng.choice(images),
                                'name': f'f{rng.randrange(6)}.jpg'})]
    if kind == 'move' and files:
        return [Update(FILES, rng.choice(files), {'folder_id': rng.choice(folders)})]
    if kind == 'rename' and folders:
        return [Update(FOLDERS, rng.choice(folders), {'name': f'n{rng.randrange(4)}'})]
    if kind == 'folder':
        parent = rng.choice(folders)
        source = one(db, "SELECT source_id FROM folders WHERE deleted = 0 AND id = ?", parent)
        return [Create(FOLDERS, -1, {'source_id': source, 'parent': parent, 'name': f'd{rng.randrange(6)}'})]
    if kind == 'move_folder':
        # a folder under another of its source: a move into its own subtree is refused, one an
        # undo or redo makes leaves a cycle (replay order)
        moved = [r for r in rows(db, "SELECT id, source_id FROM folders WHERE deleted = 0 AND parent IS NOT NULL")]
        if moved:
            fid, source = rng.choice(moved)
            targets = [r[0] for r in rows(db, "SELECT id FROM folders WHERE deleted = 0 AND source_id = ? AND id <> ?", source, fid)]
            if targets:
                return [Update(FOLDERS, fid, {'parent': rng.choice(targets)})]
    if kind == 'del_file' and files:
        return [Delete(FILES, rng.choice(files))]
    if kind == 'del_folder':
        return [Delete(FOLDERS, rng.choice(folders))]
    if kind == 'instance':
        picked = rng.sample(images, min(len(images), rng.randrange(0, 4)))
        return [Create(INSTANCES, -1, {'contents': [[i, rng.choice(files + [None])] for i in picked]}),
                Value(db.NUM, -1, rng.randrange(9))]
    if kind == 'repoint' and instances:
        picked = rng.sample(images, min(len(images), rng.randrange(1, 3)))
        return [Update(INSTANCES, rng.choice(instances), {'contents': [[i, None] for i in picked]})]
    if kind == 'reorder' and instances:
        iid = rng.choice(instances)
        lst = [list(r) for r in rows(db, "SELECT content_id, file_id FROM instance_files WHERE instance_id = ? "
                                         "ORDER BY position", iid)]
        rng.shuffle(lst)
        return [Update(INSTANCES, iid, {'files': lst})]
    if kind == 'value' and instances:
        return [Value(db.NUM, rng.choice(instances), rng.choice([None, 1, 2]))]
    if kind == 'sub':
        if not every:
            return []
        sub = db.writer.reserve_ids('contents', 1)[0]
        return [Create(CONTENTS, sub, {'parent_id': rng.choice(every), 'x0': 0, 'y0': 0,
                                       'x1': rng.randrange(1, 9), 'y1': 5})]
    if kind == 'del_sub' and subs:
        return [Delete(CONTENTS, rng.choice(subs))]
    if kind == 'sub_value' and subs:
        return [Value(who, rng.choice(subs), rng.choice([None, 'a', 'b']), level=SUB)]
    if kind == 'sub_tags' and subs:
        return [Value(db.IMG_TAGS, rng.choice(subs), rng.sample([db.I1, db.I2], rng.randrange(3)),
                      level=SUB)]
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
                    folders = [r[0] for r in rows(db, "SELECT id FROM folders WHERE deleted = 0")]
                    done = bool(folders) and db.writer.remove_files(folder_ids=[rng.choice(folders)], author=author).commit is not None
                else:
                    what = rng.choice(['instances', 'sources', 'delete'])
                    if what == 'instances':
                        ids = [r[0] for r in rows(db, "SELECT id FROM instances WHERE deleted = 0")]
                        done = bool(ids) and db.writer.delete_instances([rng.choice(ids)], author=author).commit is not None
                    elif what == 'sources':
                        ids = [r[0] for r in rows(db, "SELECT id FROM file_sources WHERE deleted = 0")]
                        done = bool(ids) and db.writer.delete_file_sources([rng.choice(ids)], author=author).commit is not None
                    else:
                        free = [r[0] for r in rows(db, "SELECT id FROM contents WHERE deleted = 0 AND id NOT IN "
                                                       "(SELECT content_id FROM files) AND id NOT IN "
                                                       "(SELECT content_id FROM instance_files)")]
                        done = bool(free) and db.writer.delete_contents([rng.choice(free)], author=author).commit is not None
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
