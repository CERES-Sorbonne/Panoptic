"""A deleted object keeps its row, id and unique keys until it is erased; no id is used twice."""
import pytest

from harness import Db, leftovers, Content, add_contents
from panoptic_db.data import codec
from panoptic_db.data import compaction
from panoptic_db.data.errors import ConflictError, ContentHashTaken, WriteError
from panoptic_db.data.reader import Reader
from panoptic_db.data.table_ids import (
    CONTENTS, FILE_SOURCES, FILES, FOLDERS, INSTANCE_TAG_VALUES, INSTANCE_VALUES, INSTANCES,
    PROPERTIES, TAG_LISTS, TAGS,
)
from panoptic_db.data.schema import write_transaction
from panoptic_db.data.writer import Create, Delete


@pytest.fixture
def db(tmp_path):
    d = Db(tmp_path / 'data.db')
    yield d
    d.check()
    d.close()


def compact(db):
    compaction.compact(db.conn, db.commit_ids()[-1])


def forgotten(db, table, i):
    """Erased: no row, no log row, and the table's counter stays at or above the id."""
    from panoptic_db.data.table_ids import TABLE_IDS
    c = db.conn
    assert c.execute(f"SELECT 1 FROM {table} WHERE id = ?", (i,)).fetchone() is None
    assert c.execute("SELECT 1 FROM entity_log WHERE table_id = ? AND k1 = ?",
                     (TABLE_IDS[table], i)).fetchone() is None
    assert c.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)).fetchone()[0] >= i


def new_folder(db):
    """(commit creating a root folder, folder id, fields to create one there again)."""
    src = db.commit(Create(FILE_SOURCES, -1, {'dtype': 'local', 'name': 's', 'root_url': '/x'})
                    ).new_ids[(FILE_SOURCES, -1)]
    c = db.commit(Create(FOLDERS, -1, {'source_id': src, 'parent': None, 'name': ''}))
    return c, c.new_ids[(FOLDERS, -1)], {'source_id': src, 'parent': None, 'name': 'again'}


def new_property(db):
    return db.commit(Create(PROPERTIES, -1, {'dtype': 'number', 'mode': 'instance', 'name': 'p'})
                     ).new_ids[(PROPERTIES, -1)]


PROP = {'dtype': 'number', 'mode': 'instance', 'name': 'q'}


def test_no_id_reuse_after_delete_and_compaction(db):
    p = new_property(db)
    _c, f, folder = new_folder(db)
    db.delete(PROPERTIES, p)
    db.delete(INSTANCES, 3)
    db.delete(TAGS, db.A1)
    db.delete(FOLDERS, f)
    compact(db)
    for write in (Create(PROPERTIES, p, PROP),
                  Create(INSTANCES, 3, {'contents': [1]}),
                  Create(TAGS, db.A1, {'list_id': db.LIST_A, 'value': 'again', 'parents': []}),
                  Create(FOLDERS, f, folder)):
        with pytest.raises(WriteError):
            db.commit(write)


def test_a_compacted_undone_create_keeps_its_id_and_name_taken(db):
    """Like a deleted object: only an erase frees them."""
    folder, _f = new_file(db)
    fields = {'folder_id': folder, 'content_id': 1, 'name': 'b.jpg'}
    f = db.commit(Create(FILES, -1, fields)).new_ids[(FILES, -1)]
    db.undo()
    compact(db)
    db.check()
    assert base(db, 'files', f)[0] == 1
    for i in (f, -1):   # the same id, then the same place
        with pytest.raises(WriteError):
            db.commit(Create(FILES, i, fields))
    compaction.erase(db.conn)
    forgotten(db, 'files', f)
    assert db.commit(Create(FILES, -1, fields)).new_ids[(FILES, -1)] > f


def test_no_id_reuse_after_erase(db):
    db.delete(TAGS, db.A1)
    assert compaction.erase(db.conn).count >= 1
    forgotten(db, 'tags', db.A1)
    t = db.commit(Create(TAGS, -1, {'list_id': db.LIST_A, 'value': 'again', 'parents': []})).new_ids[(TAGS, -1)]
    assert t > db.A1


@pytest.mark.parametrize('compacted', (False, True))
def test_an_erase_treats_a_delete_and_an_undone_create_the_same(db, compacted):
    a, b = (db.commit(Create(INSTANCES, -1, {'contents': [1]})) for _ in range(2))
    a_id, b_id = (c.new_ids[(INSTANCES, -1)] for c in (a, b))
    db.delete(INSTANCES, a_id)
    db.flip(b, False)
    if compacted:
        compact(db)
    assert compaction.erase(db.conn).count == 2
    for i in (a_id, b_id):
        forgotten(db, 'instances', i)
    assert db.flip(b, True) == []  # nothing left to bring back
    db.check()


@pytest.mark.parametrize('compacted', (False, True))
def test_a_create_can_name_an_erased_id(db, compacted):
    """A CSV import creates instances with its own ids; some are deleted, erased, then imported again."""
    rows = [Create(INSTANCES, i, {'contents': [1]}) for i in (501, 502, 503)]
    db.commit(*rows)
    db.set_num(5, instance=502)
    db.delete(INSTANCES, 502)
    with pytest.raises(WriteError):
        db.commit(rows[1])  # deleted, not erased: the id is taken
    if compacted:
        compact(db)
    assert compaction.erase(db.conn).count == 1
    db.commit(rows[1])
    assert base(db, 'instances', 502)[0] == 0
    assert db.num(502) is None  # nothing of the old one
    db.check()


# dead rows

def base(db, table, row_id):
    """`(deleted, sequence)` of the base row, None when there is none."""
    return db.conn.execute(f"SELECT deleted, sequence FROM {table} WHERE id = ?", (row_id,)).fetchone()


def visible(db, table):
    return db.conn.execute(f"SELECT * FROM {table} WHERE deleted = 0 ORDER BY 1").fetchall()


def new_file(db, name='a.jpg'):
    """A source, its root folder and one file on the first content: (folder id, file id)."""
    _c, folder, _f = new_folder(db)
    content = db.conn.execute("SELECT min(id) FROM contents").fetchone()[0]
    c = db.commit(Create(FILES, -1, {'folder_id': folder, 'content_id': content, 'name': name}))
    return folder, c.new_ids[(FILES, -1)]


def assert_dead_cycle(db, table, table_id, row_id):
    """Delete, undo and redo flip `deleted` on the same row and stamp its `sequence`."""
    before = visible(db, table)
    assert base(db, table, row_id)[0] == 0
    db.delete(table_id, row_id)
    dead, seq1 = base(db, table, row_id)
    assert dead == 1
    gone = visible(db, table)
    assert len(gone) == len(before) - 1
    db.undo()
    alive, seq2 = base(db, table, row_id)
    assert alive == 0 and seq2 > seq1
    assert len(visible(db, table)) == len(before)
    db.redo()
    dead, seq3 = base(db, table, row_id)
    assert dead == 1 and seq3 > seq2
    assert len(visible(db, table)) == len(gone)


def test_delete_undo_redo_flips_the_dead_row(db):
    assert_dead_cycle(db, 'instances', INSTANCES, 3)
    assert_dead_cycle(db, 'tags', TAGS, db.A2)
    assert_dead_cycle(db, 'properties', PROPERTIES, db.TEXT)
    folder, f = new_file(db)
    assert_dead_cycle(db, 'files', FILES, f)
    assert_dead_cycle(db, 'folders', FOLDERS, folder)
    h = codec.hash_from_hex('%040x' % 777)
    x = db.commit(Content(h)).new_ids[(CONTENTS, h)]
    assert_dead_cycle(db, 'contents', CONTENTS, x)


def test_undone_create_leaves_a_dead_row(db):
    c = db.commit(Create(INSTANCES, -1, {'contents': [1]}))
    i = c.new_ids[(INSTANCES, -1)]
    db.undo()
    assert base(db, 'instances', i)[0] == 1
    with pytest.raises(WriteError, match='was used before'):
        db.commit(Create(INSTANCES, i, {'contents': [1]}))
    db.redo()
    assert base(db, 'instances', i)[0] == 0


def test_unique_key_held_by_a_dead_row_after_delete(db):
    """A deleted file keeps its place, and so does a deleted root folder."""
    folder, f = new_file(db)
    db.delete(FILES, f)
    content = db.conn.execute("SELECT min(id) FROM contents WHERE deleted = 0").fetchone()[0]
    again = Create(FILES, -1, {'folder_id': folder, 'content_id': content, 'name': 'a.jpg'})
    with pytest.raises(WriteError):  # undo can bring the first one back
        db.commit(again)
    compact(db)
    with pytest.raises(ConflictError):
        db.commit(again)
    assert db.conn.execute("SELECT name, deleted FROM files WHERE id = ?", (f,)).fetchone() == ('a.jpg', 1)
    src = db.conn.execute("SELECT source_id FROM folders WHERE id = ?", (folder,)).fetchone()[0]
    db.delete(FOLDERS, folder)
    compact(db)
    with pytest.raises(ConflictError):
        db.commit(Create(FOLDERS, -1, {'source_id': src, 'parent': None, 'name': ''}))
    assert base(db, 'folders', folder)[0] == 1


def test_revived_tag_is_born_again(db):
    born = db.conn.execute("SELECT born FROM tags WHERE id = ?", (db.A1,)).fetchone()[0]
    db.delete(TAGS, db.A1)
    db.undo()
    again = db.conn.execute("SELECT born FROM tags WHERE id = ?", (db.A1,)).fetchone()[0]
    assert again > born
    db.commit(Create(TAGS, -1, {'list_id': db.LIST_A, 'value': 'x', 'parents': []}))   # no effect on A1
    assert db.conn.execute("SELECT born FROM tags WHERE id = ?", (db.A1,)).fetchone()[0] == again


def test_tags_of_a_dead_list_keep_their_rows(db):
    tags = (db.A1, db.A2, db.A3)
    db.delete(TAG_LISTS, db.LIST_A)
    assert [base(db, 'tags', t)[0] for t in tags] == [1, 1, 1]
    db.undo()
    assert [base(db, 'tags', t)[0] for t in tags] == [0, 0, 0]


# deletes in `changes_since`

def test_delta_returns_dead_rows(db):
    """Each delete comes as `(table_id, k1, k2, k3, sequence)`, with the sequence of its write."""
    _c, folder, _f = new_folder(db)
    db.set_num(5, instance=2)
    db.set_tags([db.A1, db.A2], instance=2)
    r = Reader(db.conn)
    s = r.sequence()
    seqs = {}
    db.delete(INSTANCES, 3)
    seqs[INSTANCES] = r.sequence()
    db.set_num(None, instance=2)
    seqs[INSTANCE_VALUES] = r.sequence()
    db.set_tags([db.A2], instance=2)
    seqs[INSTANCE_TAG_VALUES] = r.sequence()
    db.delete(FOLDERS, folder)
    seqs[FOLDERS] = r.sequence()
    ch = r.changes_since(s)
    assert ch.dead_rows == [
        (INSTANCES, 3, 0, 0, seqs[INSTANCES]),
        (INSTANCE_VALUES, db.NUM, 2, 0, seqs[INSTANCE_VALUES]),
        (INSTANCE_TAG_VALUES, db.TAGS, 2, db.A1, seqs[INSTANCE_TAG_VALUES]),
        (FOLDERS, folder, 0, 0, seqs[FOLDERS]),
    ]
    assert ch.instance_lists == {3: None}
    assert ch.tag_cells == {(INSTANCE_TAG_VALUES, db.TAGS, 2): [db.A2]}
    # a window after a delete does not hold it
    assert r.changes_since(seqs[INSTANCE_VALUES]).dead_rows == [
        (INSTANCE_TAG_VALUES, db.TAGS, 2, db.A1, seqs[INSTANCE_TAG_VALUES]),
        (FOLDERS, folder, 0, 0, seqs[FOLDERS])]
    # the tags and properties of a dead list come too
    s = r.sequence()
    db.delete(TAG_LISTS, db.LIST_A)
    assert {t[:2] for t in r.changes_since(s).dead_rows} == {
        (TAG_LISTS, db.LIST_A), (PROPERTIES, db.TAGS), (TAGS, db.A1), (TAGS, db.A2), (TAGS, db.A3)}


def dead_cells(db):
    return sum(db.conn.execute(f"SELECT COUNT(*) FROM {t} WHERE deleted = 1").fetchone()[0]
               for t in ('instance_values', 'content_values', 'instance_tag_values', 'content_tag_values'))


def test_an_erase_removes_the_dead_cells(db):
    """Even with no deleted object. The dead objects stay."""
    db.set_num(1)
    db.set_num(None)
    db.set_tags([db.A1])
    db.set_tags([])
    seq = db.seq()
    assert dead_cells(db) == 2
    assert compaction.erase(db.conn).count == 0
    assert dead_cells(db) == 0 and db.seq() == seq               # no sequence taken
    assert Reader(db.conn).changes_since(seq - 1) is None and Reader(db.conn).changes_since(seq) is not None
    db.set_num(1)
    db.set_num(None)
    db.delete(INSTANCES, 4)
    assert leftovers(db.conn, compaction._erase_dead_cells) == 1
    assert db.dead_rows() == [(INSTANCES, 4, 0, 0, db.seq())]


# contents by hash

def test_register_writes_no_row(db):
    """One new hash registered twice gets two ids; the first create wins."""
    h = codec.hash_from_hex('%040x' % 777)
    r = Reader(db.conn)
    s = r.sequence()
    before = db.conn.execute("SELECT COUNT(*) FROM contents").fetchone()[0]
    x = db.writer.register_contents([h])[h]
    y = db.writer.register_contents([h])[h]
    assert x != y
    assert db.conn.execute("SELECT COUNT(*) FROM contents").fetchone()[0] == before
    assert r.sequence() == s
    assert r.content_ids([codec.hex_from_hash(h)]) == {}
    assert db.writer.commit('import', 'u1', [Create(CONTENTS, y, {'hash': h})]) is not None
    assert db.conn.execute("SELECT deleted FROM contents WHERE id = ?", (y,)).fetchone() == (0,)
    assert db.writer.register_contents([h]) == {h: y}  # held by its row
    with pytest.raises(ContentHashTaken):
        db.writer.commit('import', 'u1', [Create(CONTENTS, x, {'hash': h})])
    assert db.conn.execute("SELECT 1 FROM contents WHERE id = ?", (x,)).fetchone() is None


def test_deleted_content_create_is_refused(db):
    """Undo brings it back with its values and subcontents."""
    from test_structure import Value
    h = codec.hash_from_hex('%040x' % 888)
    x = db.commit(Content(h)).new_ids[(CONTENTS, h)]
    sub = db.writer.reserve_ids('contents', 1)[0]
    db.commit(Create(CONTENTS, sub, {'parent_id': x, 'x0': 0, 'y0': 0, 'x1': 1, 'y1': 1}))
    db.commit(Value(db.DATE, x, '2024-01-01'), Value(db.DATE, sub, '2024-01-02'))
    values = db.value(db.DATE, x), db.value(db.DATE, sub)
    assert None not in values
    db.delete(CONTENTS, x)
    assert db.value(db.DATE, x) is None
    with pytest.raises(ContentHashTaken):
        db.writer.commit('import', 'u1', [Create(CONTENTS, db.writer.reserve_ids('contents', 1)[0], {'hash': h})])
    with pytest.raises(WriteError):  # nor by its id
        db.writer.commit('import', 'u1', [Create(CONTENTS, x, {'hash': h})])
    db.undo()
    assert sorted(i for (i,) in db.conn.execute(
        "SELECT id FROM contents WHERE id IN (?, ?) AND deleted = 0", (x, sub))) == sorted([x, sub])
    assert (db.value(db.DATE, x), db.value(db.DATE, sub)) == values


# unique keys of dead rows

def test_dead_folder_place_is_never_taken_again(db):
    _c, root, _p = new_folder(db)
    src = db.conn.execute("SELECT source_id FROM folders WHERE id = ?", (root,)).fetchone()[0]
    sub = db.commit(Create(FOLDERS, -1, {'source_id': src, 'parent': root, 'name': 'sub'})).new_ids[(FOLDERS, -1)]
    db.delete(FOLDERS, sub)
    compact(db)
    with pytest.raises(WriteError):
        db.commit(Create(FOLDERS, -1, {'source_id': src, 'parent': root, 'name': 'sub'}))


def test_erased_content_gets_a_new_id(db):
    h = codec.hash_from_hex('%040x' % 0xd2)
    x = db.commit(Content(h)).new_ids[(CONTENTS, h)]
    db.delete(CONTENTS, x)
    assert compaction.erase(db.conn).content_ids == (x,)
    forgotten(db, 'contents', x)
    y = db.writer.register_contents([h])[h]
    assert y != x
    z = db.commit(Content(h)).new_ids[(CONTENTS, h)]  # registering writes no row: another id
    assert z not in (x, y)


def test_erased_keys_are_free(db):
    folder, f = new_file(db)
    i = db.commit(Create(INSTANCES, -1, {'contents': [1]})).new_ids[(INSTANCES, -1)]
    db.delete(FILES, f)
    db.delete(INSTANCES, i)
    assert compaction.erase(db.conn).count >= 2
    row = lambda sql, *a: db.conn.execute(sql, a).fetchone()
    forgotten(db, 'files', f)
    forgotten(db, 'instances', i)
    content = row("SELECT min(id) FROM contents")[0]
    g = db.commit(Create(FILES, -1, {'folder_id': folder, 'content_id': content, 'name': 'a.jpg'})).new_ids[(FILES, -1)]
    j = db.commit(Create(INSTANCES, -1, {'contents': [content]})).new_ids[(INSTANCES, -1)]
    assert g > f and j > i


# creates and erases

def test_one_create_row_per_content(db):
    """The second import of a picture logs only its file and its instance."""
    _c, folder, _f = new_folder(db)
    h = codec.hash_from_hex('%040x' % 0xa1)
    a = db.commit(Content(h), Create(FILES, -1, {'folder_id': folder, 'content_id': h, 'name': 'a.jpg'}),
                  Create(INSTANCES, -1, {'contents': [h]}))
    b = db.commit(Content(h), Create(FILES, -1, {'folder_id': folder, 'content_id': h, 'name': 'b.jpg'}),
                  Create(INSTANCES, -1, {'contents': [h]}))
    x = a.new_ids[(CONTENTS, h)]
    assert b.new_ids[(CONTENTS, h)] == x
    assert db.conn.execute("SELECT commit_id FROM entity_log WHERE table_id = ? AND k1 = ? AND op = 1",
                           (CONTENTS, x)).fetchall() == [(a.id,)]
    assert sorted(t for (t,) in db.conn.execute("SELECT table_id FROM entity_log WHERE commit_id = ?",
                                                (b.id,))) == [INSTANCES, FILES]


def test_undo_first_import_hides_the_later_files_of_its_pictures(db):
    """The later file is hidden and the later instance shows without the content, until the redo."""
    _c, folder, _f = new_folder(db)
    h = codec.hash_from_hex('%040x' % 0xa2)
    a = db.commit(Content(h), Create(FILES, -1, {'folder_id': folder, 'content_id': h, 'name': 'a.jpg'}),
                  Create(INSTANCES, -1, {'contents': [h]}), author='u1')
    b = db.commit(Content(h), Create(FILES, -1, {'folder_id': folder, 'content_id': h, 'name': 'b.jpg'}),
                  Create(INSTANCES, -1, {'contents': [h]}), author='u2')
    x, fb, ib = a.new_ids[(CONTENTS, h)], b.new_ids[(FILES, -1)], b.new_ids[(INSTANCES, -1)]
    db.undo('u1')
    one = lambda sql, *p: db.conn.execute(sql, p).fetchone()
    assert one("SELECT deleted FROM contents WHERE id = ?", x) == (1,)
    assert one("SELECT deleted FROM files WHERE id = ?", fb) == (1,)
    assert one("SELECT 1 FROM hidden_links WHERE table_id = ? AND id = ?", FILES, fb) == (1,)
    assert one("SELECT deleted FROM instances WHERE id = ?", ib) == (0,)
    assert one("SELECT COUNT(*) FROM instance_contents WHERE instance_id = ?", ib) == (0,)
    db.check()
    db.redo('u1')
    assert one("SELECT deleted FROM contents WHERE id = ?", x) == (0,)
    assert one("SELECT deleted FROM files WHERE id = ?", fb) == (0,)
    assert one("SELECT content_id FROM instance_contents WHERE instance_id = ?", ib) == (x,)


def test_create_of_an_alive_content_is_refused(db):
    with pytest.raises(WriteError, match='created once'):
        db.writer.commit('import', 'u1', [Create(CONTENTS, 1, {'hash': codec.hash_from_hex('%040x' % 1)})])


def test_hash_race_the_first_commit_wins(db):
    """Two ids for one new hash: the second create is refused."""
    sha1 = '%040x' % 0xa3
    h = codec.hash_from_hex(sha1)
    i = db.writer.register_contents([h])[h]
    j = db.writer.register_contents([h])[h]
    assert i != j
    db.writer.commit('import', 'u1', [Create(CONTENTS, i, {'hash': h})])
    with pytest.raises(ContentHashTaken) as e:
        db.writer.commit('import', 'u2', [Create(CONTENTS, j, {'hash': h})])
    assert e.value.holder_id == i
    assert db.conn.execute("SELECT 1 FROM contents WHERE id = ?", (j,)).fetchone() is None


def test_strict_resolver_refuses_a_revive(db):
    """A log row that creates a dead object again, written without the writer, is refused."""
    import json
    from panoptic_db.data.resolver import Resolver
    db.delete(INSTANCES, 3)
    with pytest.raises(WriteError, match='only a switch or a restore can'):
        with write_transaction(db.conn) as (cur, seq):
            cid = cur.execute("INSERT INTO commits (group_id, source, timestamp, active, "
                              "author) VALUES (NULL, 'x', 0, 1, 'u1') RETURNING id").fetchone()[0]
            cur.execute("INSERT INTO entity_log (table_id, k1, k2, k3, commit_id, op, value, changes) "
                        "VALUES (?, 3, 0, 0, ?, 1, NULL, ?)",
                        (INSTANCES, cid, json.dumps({'contents': [3]})))
            r = Resolver(cur, seq)
            r.add_commits([cid])
            r.run()
    assert db.conn.execute("SELECT deleted FROM instances WHERE id = 3").fetchone() == (1,)
