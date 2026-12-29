"""Sources, folders, files, contents, instances and subcontents: writes, deletes, undo, hidden rows."""
import hashlib
import json
import random

import pytest

from harness import N_ROWS, Db, SHA, Content, add_contents
from panoptic_db.data import codec, compaction
from panoptic_db.data.codec import ValueTypeError, zone_hash
from panoptic_db.data.errors import ConflictError, ContentHashTaken, WriteError
from panoptic_db.data.reader import Reader
from panoptic_db.data.table_ids import (
    FILES, FILE_SOURCES, FOLDERS, CONTENTS, INSTANCES, PROPERTIES,
)
from panoptic_db.data.writer import Delete, Create, Update, Value

H = ['%040x' % (0xabc000 + i) for i in range(40)]  # hashes of the imported contents

# instances with the content at position 0
INST = ("(SELECT i.id, ii.content_id FROM instances i LEFT JOIN instance_contents ii "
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
    """Import a source with a root folder and 'sub', n contents, their files (even ones in 'sub') and
    instances, with a NUM value each. Returns (commit, ids by kind)."""
    w = [Create(FILE_SOURCES, -1, {'dtype': 'local', 'name': 'photos', 'root_url': root}),
         Create(FOLDERS, -1, {'source_id': -1, 'parent': None, 'name': ''}),
         Create(FOLDERS, -2, {'source_id': -1, 'parent': -1, 'name': 'sub'})]
    for i in range(1, n + 1):
        h = codec.hash_from_hex(H[i])
        w += [Content(h),
              Create(FILES, -i, {'folder_id': -1 if i % 2 else -2, 'content_id': h, 'name': f'p{i}.jpg'}),
              Create(INSTANCES, -i, {'contents': [h]})]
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


# commit, undo and redo

def test_import_logs_structure_and_undo_redo_round_trips(db):
    c, ids = import_tree(db)
    log = log_of(db, c.id)
    kinds = sorted({r[0] for r in log})
    assert kinds == [1, 10, 11, 12, 13, 14]
    file_row = [r for r in log if r[0] == FILES][0]
    assert set(__import__('json').loads(file_row[6])) == {'folder_id', 'content_id', 'name'}   # no date was given
    inst_row = [r for r in log if r[0] == INSTANCES][0]
    assert json.loads(inst_row[6]) == {'contents': [ids['contents'][0]]}
    inst = rows(db, f"SELECT id, content_id FROM {INST} WHERE id IN (?, ?)",
                *ids['instances'][:2])
    assert inst == [(ids['instances'][0], ids['contents'][0]), (ids['instances'][1], ids['contents'][1])]
    seq = db.seq()

    assert [x.id for x in db.undo()] == [c.id]
    # each structural row has its dead row; a value goes with its instance
    tomb = db.dead_rows(seq)
    assert {(t[0], t[1]) for t in tomb if t[0] in (10, 11, 12, 13)} == (
        {(13, ids['source']), (12, ids['root']), (12, ids['sub'])}
        | {(11, f) for f in ids['files']} | {(10, i) for i in ids['instances']})
    assert not [t for t in tomb if t[0] == 1]
    assert one(db, "SELECT count(*) FROM files WHERE deleted = 0") == 0
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 0 AND id IN (?, ?)", *ids['contents'][:2]) == 0
    assert {(14, f) for f in ids['contents']} <= {(t[0], t[1]) for t in tomb}
    assert db.num(ids['instances'][0]) is None
    db.check()

    db.redo()
    assert db.num(ids['instances'][0]) == 10
    assert one(db, "SELECT created_at FROM files WHERE deleted = 0 AND id = ?", ids['files'][0]) is None


def test_updates_of_an_instance_undo_one_by_one(db):
    c, ids = import_tree(db)
    steps = [
        Update(INSTANCES, ids['instances'][0], {'contents': [ids['contents'][1]]}),
        Update(INSTANCES, ids['instances'][0], {'contents': []}),
    ]
    before = []
    for w in steps:
        before.append(db.conn.execute("SELECT id, folder_id, content_id, name, created_at, sequence FROM files WHERE deleted = 0").fetchall()
                      + db.conn.execute(f"SELECT id, content_id FROM {INST}").fetchall()
                      + db.conn.execute("SELECT id, name FROM folders WHERE deleted = 0").fetchall()
                      + db.conn.execute("SELECT id, root_url FROM file_sources WHERE deleted = 0").fetchall())
        assert db.commit(w) is not None
        db.check()
    for snapshot in reversed(before):
        db.undo()
        now = (db.conn.execute("SELECT id, folder_id, content_id, name, created_at, "
                               "sequence FROM files WHERE deleted = 0").fetchall()
               + db.conn.execute(f"SELECT id, content_id FROM {INST}").fetchall()
               + db.conn.execute("SELECT id, name FROM folders WHERE deleted = 0").fetchall()
               + db.conn.execute("SELECT id, root_url FROM file_sources WHERE deleted = 0").fetchall())
        # the sequences differ
        assert [r[:-1] if len(r) == 6 else r for r in now] == [r[:-1] if len(r) == 6 else r for r in snapshot]


def test_structural_writes_are_checked(db):
    c, ids = import_tree(db)
    bad = [
        [Create(FILES, -1, {'folder_id': 999, 'content_id': ids['contents'][0], 'name': 'x'})],  # no folder
        [Create(FILES, -1, {'folder_id': ids['root'], 'content_id': 999, 'name': 'x'})],  # no content
        [Create(FILES, -1, {'folder_id': ids['root'], 'name': 'x'})],  # a file needs its content
        [Create(FOLDERS, -1, {'source_id': ids['source'], 'name': ''})],  # second root
        [Create(FILES, -1, {'folder_id': ids['root'], 'content_id': ids['contents'][0], 'name': 'p1.jpg'})],
        [Create(INSTANCES, -1, {'contents': [999]})],  # no content
        [Create(INSTANCES, -1, {'contents': [ids['contents'][0], ids['contents'][0]]})],  # twice
        [Create(FOLDERS, -1, {'source_id': ids['source'], 'parent': -2, 'name': 'a'}),         # a loop
         Create(FOLDERS, -2, {'source_id': ids['source'], 'parent': -1, 'name': 'b'})],
        [Create(CONTENTS, -1, {})],
        [Value(db.NUM, 999, 1)],                                                            # no instance
        [Create(FILE_SOURCES, -1, {'dtype': 'local'})],  # no root_url
        [Create(FILE_SOURCES, -1, {'dtype': 'locl', 'root_url': '/x'})],   # not a type of source
        [Create(CONTENTS, codec.hash_from_hex(H[31]), {'kind': 57})],   # not a kind of content
    ]
    seq = db.seq()
    for writes in bad:
        with pytest.raises(WriteError):
            db.commit(*writes)
    assert db.seq() == seq


def test_folders_and_files_are_never_changed(db):
    """They are created or deleted: a renamed file or folder is a new one."""
    _c, ids = import_tree(db)
    changes = [(FOLDERS, ids['sub'], {'name': 'n', 'parent': None, 'source_id': 99}),
               (FILES, ids['files'][0], {'name': 'n', 'folder_id': ids['sub'], 'content_id': ids['contents'][1],
                                         'created_at': 5})]
    for table_id, row_id, fields in changes:
        for field, value in fields.items():
            with pytest.raises(WriteError, match='never changed'):
                db.commit(Update(table_id, row_id, {field: value}))
    with pytest.raises(WriteError, match='never changed'):   # nor in the commit that creates it
        db.commit(Create(FILES, -1, {'folder_id': ids['root'], 'content_id': ids['contents'][0], 'name': 'a'}),
                  Update(FILES, -1, {'name': 'b'}))


def test_a_source_can_be_renamed_and_moved(db):
    _c, ids = import_tree(db)
    source, r = ids['source'], Reader(db.conn)
    old = r.file_sources()[source]
    seq = db.seq()
    db.commit(Update(FILE_SOURCES, source, {'name': 'n', 'root_url': '/new'}))
    now = r.changes_since(seq).small['file_sources'][source]
    assert (now['name'], now['root_url'], now['dtype']) == ('n', '/new', 'local')
    assert r.folders()[ids['sub']]['path'] == '/new/sub'
    db.check()
    db.undo()
    assert {**r.file_sources()[source], 'sequence': 0} == {**old, 'sequence': 0}
    for fields, match in (({'dtype': 'iiif'}, 'set once'), ({'root_url': None}, 'required')):
        with pytest.raises(WriteError, match=match):
            db.commit(Update(FILE_SOURCES, source, fields))


def test_a_file_name_follows_one_rule_on_every_computer(db):
    _c, ids = import_tree(db)
    content = ids['contents'][0]
    for name in ('', '.', '..', 'a/b', 'a\0b'):
        with pytest.raises(WriteError, match='valid name'):
            db.commit(Create(FILES, -1, {'folder_id': ids['root'], 'content_id': content, 'name': name}))
    db.commit(*[Create(FILES, -i, {'folder_id': ids['root'], 'content_id': content, 'name': name, 'created_at': date})
                for i, (name, date) in enumerate([('photo 12:30.jpg', 0), ('a\\b.jpg', None)], 1)])
    assert [(f['name'], f['created_at']) for f in Reader(db.conn).files(content_ids=[content])][-2:] == [
        ('photo 12:30.jpg', 0), ('a\\b.jpg', None)]


def test_a_flip_hides_what_hangs_on_what_it_removes(db):
    """u2's file in a folder of u1's undone import is hidden, and comes back with the folder."""
    c, ids = import_tree(db, author='u1')
    h = codec.hash_from_hex(H[30])
    c2 = db.commit(Content(h),
                   Create(FILES, -1, {'folder_id': ids['sub'], 'content_id': h, 'name': 'late.jpg'}),
                   author='u2')
    late = c2.new_ids[(FILES, -1)]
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
    # a deleted file keeps its place
    f1 = ids['files'][0]
    d = db.commit(Delete(FILES, f1), author='u1')
    with pytest.raises(ConflictError, match='keeps its place until it is erased'):
        db.commit(Create(FILES, -1, {'folder_id': ids['root'], 'content_id': ids['contents'][1],
                                     'name': 'p1.jpg'}), author='u2')
    db.flip(d, False)
    assert one(db, "SELECT name FROM files WHERE deleted = 0 AND id = ?", f1) == 'p1.jpg'


def hidden_links(db):
    return rows(db, "SELECT owner_table, owner_id, table_id, id FROM hidden_links ORDER BY 1, 2, 3, 4")


def test_a_source_undone_under_another_authors_folder_hides_it(db):
    made = db.commit(Create(FILE_SOURCES, -1, {'dtype': 'local', 'name': 's', 'root_url': '/s'}),
                     Create(FOLDERS, -2, {'source_id': -1, 'parent': None, 'name': ''}), author='u1')
    src, root = made.new_ids[(FILE_SOURCES, -1)], made.new_ids[(FOLDERS, -2)]
    h = codec.hash_from_hex(H[31])
    c2 = db.commit(Content(h), Create(FOLDERS, -1, {'source_id': src, 'parent': root, 'name': 'x'}),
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
    # only the source is dead: its root is hidden
    db.commit(Delete(FILES, f), Delete(FOLDERS, x), author='u2')
    gone = db.commit(Delete(FOLDERS, root), author='u1')
    db.commit(Delete(FILE_SOURCES, src), author='u1')
    db.flip(gone, False)  # the root is back, under a dead source
    assert rows(db, "SELECT id FROM folders WHERE deleted = 0") == [] and hidden_links(db) == [(FILE_SOURCES, src, FOLDERS, root)]
    db.check()
    db.undo('u1')  # the source is back
    assert rows(db, "SELECT id FROM folders WHERE deleted = 0") == [(root,)] and hidden_links(db) == []
    db.check()


def test_a_delete_redone_under_another_authors_file_hides_it(db):
    c, ids = import_tree(db, author='u1')
    img = ids['contents'][1]
    db.remove(contents=[img], author='u1')
    db.undo('u1')                                   # img back
    late = db.commit(Create(FILES, -1, {'folder_id': ids['root'], 'content_id': img, 'name': 'late.jpg'}),
                     author='u2').new_ids[(FILES, -1)]
    db.redo('u1')  # the delete again
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 0 AND id = ?", img) == 0
    assert rows(db, "SELECT id FROM files WHERE deleted = 0 AND id = ?", late) == []
    assert (CONTENTS, img, FILES, late) in hidden_links(db)
    db.check()
    db.undo('u1')
    assert one(db, "SELECT content_id FROM files WHERE deleted = 0 AND id = ?", late) == img
    assert hidden_links(db) == []
    db.check()


def test_an_erase_takes_what_hangs_on_a_never_created_folder(db):
    """The file another author added in an undone import stays hidden after a compaction, and is erased
    with the import's folders."""
    from panoptic_db.data import compaction
    c, ids = import_tree(db, author='u1')
    h = codec.hash_from_hex(H[32])
    c2 = db.commit(Content(h),
                   Create(FILES, -1, {'folder_id': ids['sub'], 'content_id': h, 'name': 'late.jpg'}),
                   author='u2')
    late = c2.new_ids[(FILES, -1)]
    db.undo('u1')  # u2's file is hidden
    top = db.commit(Create(FILE_SOURCES, -1, {'dtype': 'local', 'name': 'other', 'root_url': '/o'}), author='u3')
    compaction.compact(db.conn, top.id)
    db.check()
    assert one(db, "SELECT deleted FROM files WHERE id = ?", late) == 1
    compaction.erase(db.conn)
    assert hidden_links(db) == []
    assert one(db, "SELECT count(*) FROM files WHERE id = ?", late) == 0
    assert one(db, "SELECT count(*) FROM entity_log WHERE table_id = ? AND k1 = ?", FILES, late) == 0
    db.check()


def test_contents_get_ids_by_hash_and_are_created_once(db):
    new, old = codec.hash_from_hex(H[20]), codec.hash_from_hex(SHA[0])
    seq = db.seq()
    got = db.writer.register_contents([new, old, new])
    assert got[old] == 1 and got[new] > N_ROWS  # 1 exists; a new hash takes a new id
    again = db.writer.register_contents([new])[new]  # nothing was written: another id
    assert again != got[new] and db.seq() == seq
    assert one(db, "SELECT count(*) FROM contents WHERE id IN (?, ?)", got[new], again) == 0
    c = db.commit(Create(CONTENTS, got[new], {'hash': new}), author=None)
    assert log_of(db, c.id) == [(14, got[new], 0, 0, 1, None,
                                 json.dumps({'kind': 1, 'hash': new.hex()}, separators=(',', ':')))]
    # a second create is refused; named by its hash, an existing content is only a reference
    with pytest.raises(WriteError, match='created once'):
        db.commit(Create(CONTENTS, got[new], {'hash': new}), author=None)
    assert db.commit(Content(new), author=None) is None
    with pytest.raises(WriteError, match='hash'):
        db.commit(Create(CONTENTS, 10_000, {}))
    # a reserved id is for a subcontent, which needs a zone
    free = db.writer.reserve_ids('contents', 1)[0]
    with pytest.raises(WriteError, match='parent_id'):
        db.commit(Create(CONTENTS, free, {}))
    db.check()


def test_an_import_in_batches_is_one_group(db):
    c1 = db.commit(*[Create(FILE_SOURCES, -1, {'dtype': 'local', 'root_url': '/g'}),
                   Create(FOLDERS, -1, {'source_id': -1, 'name': ''})])
    root = c1.new_ids[(FOLDERS, -1)]
    for i in range(3):
        h = codec.hash_from_hex(H[i])
        db.commit(Content(h),
                  Create(FILES, -1, {'folder_id': root, 'content_id': h, 'name': f'{i}.jpg'}),
                  Create(INSTANCES, -1, {'contents': [h]}), group_id=c1.id)
    assert len(db.undo('u1')) == 4
    assert one(db, "SELECT count(*) FROM files WHERE deleted = 0") == 0 and one(db, "SELECT count(*) FROM file_sources WHERE deleted = 0") == 0
    assert len(db.redo('u1')) == 4


# folder delete

def test_a_folder_delete_logs_one_row_and_hides_each_subfolder_and_file(db):
    c, ids = import_tree(db, n=4)
    deep = db.commit(Create(FOLDERS, -1, {'source_id': ids['source'], 'parent': ids['sub'], 'name': 'deep'}),
                     Content(codec.hash_from_hex(H[30])),
                     Create(FILES, -1, {'folder_id': -1, 'content_id': codec.hash_from_hex(H[30]),
                                             'name': 'd.jpg'}))
    deep_id, deep_file = deep.new_ids[(FOLDERS, -1)], deep.new_ids[(FILES, -1)]
    seq = db.seq()
    d = db.commit(Delete(FOLDERS, ids['sub']))
    sub_files = [f for i, f in enumerate(ids['files'], 1) if i % 2 == 0] + [deep_file]
    gone = [(FOLDERS, ids['sub']), (FOLDERS, deep_id)] + [(FILES, f) for f in sub_files]
    assert [(r[0], r[1], r[4]) for r in log_of(db, d.id)] == [(FOLDERS, ids['sub'], 3)]
    assert sorted((t[0], t[1]) for t in db.dead_rows(seq)) == sorted(gone)
    assert db.num(ids['instances'][1]) == 20  # the contents and instances stay
    db.undo()
    assert one(db, "SELECT count(*) FROM files WHERE deleted = 0") == 5
    assert one(db, "SELECT name FROM folders WHERE deleted = 0 AND id = ?", deep_id) == 'deep'


# subcontents



def add_sub(db, parent=1, coords=(0, 0, 100, 200), author='u1', info=None, polygon=None):
    sub = db.writer.reserve_ids('contents', 1)[0]
    zone = {'parent_id': parent, **dict(zip(('x0', 'y0', 'x1', 'y1'), coords))}
    if info is not None:
        zone['info'] = info
    if polygon is not None:
        zone['polygon'] = polygon
    c = db.commit(Create(CONTENTS, sub, zone), author=author)
    return c, sub


def test_subcontent_create_log_and_refused_update(db):
    c, sub = add_sub(db, info={'label': 'face', 'confidence': .9})
    assert rows(db, "SELECT content_id, parent_id, info, x0, y0, x1, y1, polygon FROM content_zones") == [
        (sub, 1, '{"label":"face","confidence":0.9}', 0, 0, 100, 200, None)]
    kind = one(db, "SELECT kind FROM contents WHERE deleted = 0 AND id = 1")
    assert rows(db, "SELECT kind, hash FROM contents WHERE deleted = 0 AND id = ?", sub) == [(kind, zone_hash(sha(db, 1), (0, 0, 100, 200)))]
    (t, k1, k2, _k3, op, _v, changes), = log_of(db, c.id)
    assert (t, k1, k2, op) == (CONTENTS, sub, 0, 1)
    assert json.loads(changes) == {'kind': kind, 'hash': sha(db, sub).hex()}   # the zone is not logged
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
    # the same id is refused, and so is the same zone under another id, whatever its info
    with pytest.raises(WriteError, match='created once'):
        db.commit(Create(CONTENTS, sub, {'parent_id': 1, 'x0': 0, 'y0': 0, 'x1': 100, 'y1': 200}))
    with pytest.raises(ContentHashTaken) as e:
        add_sub(db, info={'label': 'other'})
    assert e.value.holder_id == sub
    assert one(db, "SELECT count(*) FROM content_zones") == 1
    _c, sub2 = add_sub(db, polygon=[0, 0, 100, 0, 50, 200])
    assert sub2 != sub and one(db, "SELECT count(*) FROM content_zones") == 2
    assert json.loads(one(db, "SELECT polygon FROM content_zones WHERE content_id = ?", sub2)) == [
        0, 0, 100, 0, 50, 200]


def sha(db, content_id):
    return one(db, "SELECT hash FROM contents WHERE id = ?", content_id)


def test_the_hash_of_a_subcontent_is_its_identity(db):
    box = (0, 0, 100, 200)
    assert zone_hash(b'\x01' + bytes(20), (1, 2, 3, 4)).hex() == '01' + hashlib.sha1(
        b'\x01' + bytes(20) + b'1,2,3,4').hexdigest()       # never to change: the hashes are stored
    h = zone_hash(sha(db, 1), box)
    sub = db.writer.register_contents([h])[h]
    c = db.commit(Create(CONTENTS, sub, {'parent_id': 1, 'x0': 0, 'y0': 0, 'x1': 100, 'y1': 200}))
    assert sha(db, sub) == h and db.writer.register_contents([h]) == {h: sub}
    # another parent or another outline is another subcontent
    others = [add_sub(db, parent=2)[1], add_sub(db, polygon=[0, 0, 100, 0, 50, 200])[1]]
    assert len({sha(db, i) for i in [sub, *others]}) == 3
    # hidden, it stays taken; erased, it can come back as a new one
    db.commit(Delete(CONTENTS, sub))
    with pytest.raises(ContentHashTaken):
        add_sub(db)
    db.undo()
    db.writer.set_commit_active(c.id, False)
    with pytest.raises(ContentHashTaken):
        add_sub(db)
    compaction.erase(db.conn)
    assert sha(db, add_sub(db)[1]) == h
    db.check()


def test_a_subcontent_and_its_parent_created_together(db):
    sub, root = 901, 902
    zone = {'x0': 0, 'y0': 0, 'x1': 9, 'y1': 9}
    top = b'\x01' + b'z' * 20
    db.commit(Create(CONTENTS, sub, {'parent_id': root, **zone}), Create(CONTENTS, root, {'hash': top}))
    assert sha(db, sub) == zone_hash(top, (0, 0, 9, 9))
    with pytest.raises(WriteError, match='one hash'):
        db.commit(Create(CONTENTS, 910, {'parent_id': 2, **zone}), Create(CONTENTS, 911, {'parent_id': 2, **zone}))
    db.check()


def test_the_parent_of_a_subcontent_is_a_root_content(db):
    _c, sub = add_sub(db)
    zone = {'x0': 0, 'y0': 0, 'x1': 9, 'y1': 9}
    seq = db.seq()
    for writes in ([Create(CONTENTS, 910, {'parent_id': sub, **zone})],
                   [Create(CONTENTS, 910, {'parent_id': 1, **zone}), Create(CONTENTS, 911, {'parent_id': 910, **zone})],
                   [Create(CONTENTS, 910, {'parent_id': 910, **zone})]):
        with pytest.raises(WriteError, match='expected a root content'):
            db.commit(*writes)
    assert db.seq() == seq


def test_subcontents_die_with_their_parent(db):
    _c, sub = add_sub(db)
    _c, other = add_sub(db, coords=(10, 10, 20, 20))
    db.commit(Value(db.DATE, sub, '2024-01-01'))
    seq = db.seq()
    db.commit(Delete(CONTENTS, 1))
    assert {(CONTENTS, i) for i in (1, sub, other)} <= {(t[0], t[1]) for t in db.dead_rows(seq)}
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 0 AND id IN (1, ?, ?)", sub, other) == 0
    assert one(db, "SELECT count(*) FROM content_zones") == 2  # the zones stay
    assert db.value(db.DATE, sub) is None
    db.check()
    db.undo()
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 0 AND id IN (1, ?, ?)", sub, other) == 3
    assert one(db, "SELECT value FROM content_values WHERE content_id = ?", sub) == codec.parse_date('2024-01-01')
    db.check()


def test_subcontent_values_and_delete_with_undo(db):
    _c, sub = add_sub(db)
    db.commit(Value(db.DATE, sub, '2024-01-01'), Value(db.IMG_TAGS, sub, [db.I1, db.I2]))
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
        db.commit(Value(db.DATE, sub, '2024-01-02'))   # a dead subcontent holds no values
    db.undo()
    assert one(db, "SELECT value FROM content_values WHERE content_id = ?", sub) == codec.parse_date('2024-01-01')
    db.commit(Delete(PROPERTIES, db.DATE))
    assert db.value(db.DATE, sub) is None
    db.undo()
    assert db.value(db.DATE, sub) == codec.parse_date('2024-01-01')


def test_subcontent_dead_owners(db):
    p = db.commit(Create(PROPERTIES, -1, {'dtype': 'text', 'mode': 'content', 'name': 'who'}), author='u1')
    who = p.new_ids[(PROPERTIES, -1)]
    _c, sub = add_sub(db, author='u2')
    db.commit(Value(who, sub, 'x'), author='u2')
    seq = db.seq()
    db.undo('u1')
    assert {t[0] for t in db.dead_rows(seq)} == {PROPERTIES}
    db.check()
    db.redo('u1')
    assert one(db, "SELECT value FROM content_values WHERE content_id = ?", sub) == 'x'
    db.undo('u2')
    db.commit(Value(who, sub, 'y'), author='u1')
    seq = db.seq()
    db.undo('u2')  # the creation of the subcontent
    assert [(t[0], t[1]) for t in db.dead_rows(seq)] == [(CONTENTS, sub)]
    assert one(db, "SELECT count(*) FROM content_values WHERE content_id = ?", sub) == 0
    db.redo('u2')
    assert one(db, "SELECT value FROM content_values WHERE content_id = ?", sub) == 'y'


# deletes and their undo

def _state(db):
    return {t: rows(db, f"SELECT * FROM {t} ORDER BY 1, 2") for t in (
        'contents', 'file_sources', 'folders', 'instances', 'instance_contents', 'instance_values',
        'content_values', 'content_tag_values', 'content_zones')}


def _strip_seq(state):
    """The first columns of each row, without `sequence` nor `deleted`."""
    out = {}
    for t, rs in state.items():
        cols = {'contents': 3, 'file_sources': 4, 'folders': 4, 'instances': 1, 'instance_contents': 3,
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
    r = db.remove(instances=[iid], author='u2')
    assert r.instances == [iid] and r.commit is not None and r.contents == []  # its file keeps the content
    assert db.seq() == seq + 1
    assert db.dead_rows(seq) == [(INSTANCES, iid, 0, 0, seq + 1)]
    assert one(db, "SELECT count(*) FROM instance_values WHERE instance_id = ?", iid) == 0
    # every commit stays undoable
    assert one(db, "SELECT count(*) FROM commits WHERE id > 0 AND active = 0") == 0
    db.check()
    assert [x.id for x in db.undo('u2')] == [r.commit.id]
    assert _strip_seq(_state(db)) == before and db.num(iid) == 10
    db.check()
    assert [x.id for x in db.redo('u2')] == [r.commit.id]
    assert one(db, "SELECT count(*) FROM instances WHERE deleted = 0 AND id = ?", iid) == 0
    db.check()
    assert [x.id for x in db.undo('u2')] == [r.commit.id]
    assert [x.id for x in db.undo('u2')] == [free.id]
    db.check()


def test_a_source_delete_logs_one_row_and_undo_brings_everything_back(db):
    c, ids = import_tree(db, author='u1')
    db.commit(Delete(FILES, ids['files'][0]), author='u1')  # stays deleted
    db.commit(Value(db.DATE, ids['contents'][1], '2024-02-02'), author='u1')
    before = _strip_seq(_state(db))
    files_before = one(db, "SELECT count(*) FROM files WHERE deleted = 0")
    instances_before = one(db, "SELECT count(*) FROM instances WHERE deleted = 0")
    seq = db.seq()
    r = db.remove(sources=[ids['source']], author='u1')
    assert r.sources == [ids['source']] and r.folders == [] and r.files == []
    assert r.instances == [] and r.contents == []
    tomb = {(t[0], t[1]) for t in db.dead_rows(seq)}
    assert tomb == {(FILE_SOURCES, ids['source']), (FOLDERS, ids['root']), (FOLDERS, ids['sub']),
                    *((FILES, f) for f in ids['files'][1:])}
    assert one(db, "SELECT count(*) FROM folders WHERE deleted = 0") == 0 and one(db, "SELECT count(*) FROM files WHERE deleted = 0") == 0
    assert one(db, "SELECT count(*) FROM instances WHERE deleted = 0") == instances_before
    assert db.value(db.DATE, ids['contents'][1]) == codec.parse_date('2024-02-02')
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
    img = add_contents(db.writer, [h])[h]
    db.commit(Value(db.DATE, img, '2024-01-01'), author='u2')
    _c, sub = add_sub(db, parent=img, author='u2')
    _c, sub2 = add_sub(db, parent=img, coords=(1, 1, 2, 2), author='u2')
    db.commit(Value(db.DATE, sub, '2024-03-03'), Value(db.IMG_TAGS, sub2, [db.I2]),
              author='u2')
    before = _strip_seq(_state(db))
    seq = db.seq()
    r = db.remove(contents=[img], author='u2')
    assert r.contents == [img]
    # one dead row per content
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
    db.undo('u2')
    assert _strip_seq(_state(db)) == before
    assert rows(db, "SELECT content_id, tag_id FROM content_tag_values WHERE content_id = ?", sub2) == [(sub2, db.I2)]
    db.check()
    db.redo('u2')
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 0 AND id IN (?, ?, ?)", img, sub, sub2) == 0
    db.check()


def test_a_subcontent_of_an_undone_commit_stays_dead_while_its_parent_is_deleted(db):
    img = add_contents(db.writer, [codec.hash_from_hex(H[34])])[codec.hash_from_hex(H[34])]
    c, sub = add_sub(db, parent=img, author='u2')
    db.undo('u2')
    p = db.remove(contents=[img], author='u1')
    db.redo('u2')  # its parent is deleted
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 0 AND id = ?", sub) == 0
    db.check()
    db.undo('u1')  # the delete
    assert one(db, "SELECT count(*) FROM contents WHERE deleted = 0 AND id = ?", sub) == 1
    db.check()


def test_a_deleted_content_is_refused_until_its_delete_is_off(db):
    """Only switching the delete off brings it back, with its value."""
    c, ids = import_tree(db, author='u1')
    img, hsh = ids['contents'][1], one(db, "SELECT hash FROM contents WHERE deleted = 0 AND id = ?", ids['contents'][1])
    db.commit(Value(db.DATE, img, '2024-02-02'), author='u1')
    db.remove(contents=[img], author='u1')
    hsh = bytes(hsh)
    assert db.writer.register_contents([hsh]) == {hsh: img}   # deleted, it keeps its hash
    for write in (Create(FILES, 900, {'folder_id': ids['root'], 'content_id': img, 'name': 'again.jpg'}),
                  Create(INSTANCES, 900, {'contents': [img]})):
        with pytest.raises(WriteError, match='alive'):
            db.writer.commit('ui', 'u1', [write])
    assert one(db, "SELECT deleted FROM contents WHERE id = ?", img) == 1
    db.undo('u1')
    assert one(db, "SELECT deleted FROM contents WHERE id = ?", img) == 0
    assert db.value(db.DATE, img) == codec.parse_date('2024-02-02')
    db.check()


def test_a_redo_naming_a_deleted_content_leaves_it_out(db):
    c, ids = import_tree(db, author='u1')
    img = ids['contents'][1]
    extra = db.commit(Create(INSTANCES, -1, {'contents': [img]}), author='u2')
    iid = extra.new_ids[(INSTANCES, -1)]
    db.undo('u2')
    db.remove(contents=[img], author='u1')
    db.redo('u2')
    assert one(db, "SELECT count(*) FROM instances WHERE deleted = 0 AND id = ?", iid) == 1
    assert rows(db, "SELECT content_id FROM instance_contents WHERE instance_id = ?", iid) == []
    db.check()
    db.undo('u1')  # the delete
    assert rows(db, "SELECT content_id FROM instance_contents WHERE instance_id = ?", iid) == [(img,)]
    db.check()


# file and folder deletes

def test_a_folder_delete_is_one_undoable_commit(db):
    """It takes its files. The contents and the instances stay, with their values."""
    c, ids = import_tree(db, author='u1')
    clone = db.commit(Create(INSTANCES, -1, {'contents': [ids['contents'][1]]}),
                      author='u1').new_ids[(INSTANCES, -1)]
    db.commit(Value(db.DATE, ids['contents'][1], '2024-02-02'), author='u1')
    db.commit(Value(db.NUM, clone, 7), author='u1')
    before = _strip_seq(_state(db))
    seq = db.seq()
    r = db.remove(folders=[ids['sub']], author='u1')
    assert db.seq() == seq + 1
    assert {(t[0], t[1]) for t in db.dead_rows(seq)} == {(FOLDERS, ids['sub']), (FILES, ids['files'][1]), (FILES, ids['files'][3])}
    assert db.num(clone) == 7 and db.value(db.DATE, ids['contents'][1]) == codec.parse_date('2024-02-02')
    db.check()
    assert [x.id for x in db.undo('u1')] == [r.commit.id]
    assert _strip_seq(_state(db)) == before
    db.redo('u1')
    db.check()
    assert db.remove(files=[ids['files'][1]]).commit is not None    # already gone: it counts
    r3 = db.remove(instances=[ids['instances'][2]])
    assert r3.instances == [ids['instances'][2]] and r3.contents == []
    db.check()


# random histories

def _random_structural_write(db, rng, who):
    alive = lambda t, w='deleted = 0': [r[0] for r in rows(db, f"SELECT id FROM {t} WHERE {w}")]
    folders, files, instances, subs = alive('folders'), alive('files'), alive('instances'), \
        alive('content_zones z JOIN contents c ON c.id = z.content_id', 'c.deleted = 0')
    images = [r[0] for r in rows(db, "SELECT id FROM contents WHERE deleted = 0 AND id NOT IN (SELECT content_id FROM content_zones)")]
    every = alive('contents')
    kind = rng.choice(['import', 'file', 'del_file', 'del_folder', 'instance',
                       'repoint', 'reorder', 'value', 'sub', 'del_sub', 'sub_value', 'sub_tags',
                       'del_prop', 'folder', 'folder', 'source'])
    if kind == 'import' or not folders:
        n = rng.randrange(1, 4)
        root = f'/r{rng.randrange(10 ** 6)}'
        w = [Create(FILE_SOURCES, -1, {'dtype': 'local', 'root_url': root}),
             Create(FOLDERS, -1, {'source_id': -1, 'name': ''}),
             Create(FOLDERS, -2, {'source_id': -1, 'parent': -1, 'name': 's'})]
        for i in range(1, n + 1):
            h = codec.hash_from_hex(H[rng.randrange(40)])
            w += [Content(h),
                  Create(FILES, -i, {'folder_id': -rng.randrange(1, 3), 'content_id': h, 'name': f'{i}.jpg'}),
                  Create(INSTANCES, -i, {'contents': [h]}), Value(db.NUM, -i, i)]
        return w
    if kind == 'file' and images:
        return [Create(FILES, -1, {'folder_id': rng.choice(folders), 'content_id': rng.choice(images),
                                'name': f'f{rng.randrange(6)}.jpg'})]
    if kind == 'folder':
        parent = rng.choice(folders)
        source = one(db, "SELECT source_id FROM folders WHERE deleted = 0 AND id = ?", parent)
        return [Create(FOLDERS, -1, {'source_id': source, 'parent': parent, 'name': f'd{rng.randrange(6)}'})]
    sources = alive('file_sources')
    if kind == 'source' and sources:
        return [Update(FILE_SOURCES, rng.choice(sources), rng.choice([{'name': f's{rng.randrange(9)}'},
                                                                      {'root_url': f'/m{rng.randrange(9)}'}]))]
    if kind == 'del_file' and files:
        return [Delete(FILES, rng.choice(files))]
    if kind == 'del_folder':
        return [Delete(FOLDERS, rng.choice(folders))]
    if kind == 'instance':
        picked = rng.sample(images, min(len(images), rng.randrange(0, 4)))
        return [Create(INSTANCES, -1, {'contents': picked}),
                Value(db.NUM, -1, rng.randrange(9))]
    if kind == 'repoint' and instances:
        picked = rng.sample(every, min(len(every), rng.randrange(1, 3)))
        return [Update(INSTANCES, rng.choice(instances), {'contents': picked})]
    if kind == 'reorder' and instances:
        iid = rng.choice(instances)
        lst = [r[0] for r in rows(db, "SELECT content_id FROM instance_contents WHERE instance_id = ? "
                                      "ORDER BY position", iid)]
        rng.shuffle(lst)
        return [Update(INSTANCES, iid, {'contents': lst})]
    if kind == 'value' and instances:
        return [Value(db.NUM, rng.choice(instances), rng.choice([None, 1, 2]))]
    if kind == 'sub':
        if not images:
            return []
        sub = db.writer.reserve_ids('contents', 1)[0]
        return [Create(CONTENTS, sub, {'parent_id': rng.choice(images), 'x0': 0, 'y0': 0,
                                       'x1': rng.randrange(1, 9), 'y1': 5})]
    if kind == 'del_sub' and subs:
        return [Delete(CONTENTS, rng.choice(subs))]
    if kind == 'sub_value' and subs:
        return [Value(who, rng.choice(subs), rng.choice([None, 'a', 'b']))]
    if kind == 'sub_tags' and subs:
        return [Value(db.IMG_TAGS, rng.choice(subs), rng.sample([db.I1, db.I2], rng.randrange(3)))]
    if kind == 'del_prop':
        return [Delete(PROPERTIES, rng.choice([who, db.IMG_TAGS]))]
    return []


@pytest.mark.parametrize('seed', range(20))
def test_random_structural_history_matches_a_full_replay(tmp_path, seed):
    rng = random.Random(seed)
    db = Db(tmp_path / f's{seed}.db')
    who = db.commit(Create(PROPERTIES, -1, {'dtype': 'text', 'mode': 'content', 'name': 'who'}),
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
                    done = bool(folders) and db.remove(folders=[rng.choice(folders)], author=author).commit is not None
                else:
                    what = rng.choice(['instances', 'sources', 'delete'])
                    if what == 'instances':
                        ids = [r[0] for r in rows(db, "SELECT id FROM instances WHERE deleted = 0")]
                        done = bool(ids) and db.remove(instances=[rng.choice(ids)], author=author).commit is not None
                    elif what == 'sources':
                        ids = [r[0] for r in rows(db, "SELECT id FROM file_sources WHERE deleted = 0")]
                        done = bool(ids) and db.remove(sources=[rng.choice(ids)], author=author).commit is not None
                    else:
                        free = [r[0] for r in rows(db, "SELECT id FROM contents WHERE deleted = 0 AND id NOT IN "
                                                       "(SELECT content_id FROM files) AND id NOT IN "
                                                       "(SELECT content_id FROM instance_contents)")]
                        done = bool(free) and db.remove(contents=[rng.choice(free)], author=author).commit is not None
            except (WriteError, ValueTypeError):
                done = False
            assert db.seq() == seq + (1 if done else 0), f'seed {seed} step {step} {action}'
            db.check()
        for author in authors:
            while db.undo(author):
                pass
        db.check()
    finally:
        db.close()
