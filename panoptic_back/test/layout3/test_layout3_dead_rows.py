"""No id is ever handed out twice: a compacted delete keeps a marker, and dead rows keep every id that has a base row. An
erase forgets: the row goes, its keys are free, and only the AUTOINCREMENT counter (which never
goes back) keeps its id from being handed out again."""
import pytest

from layout3_harness import Db, Content, add_contents, assert_ids_kept, to_layout7
from panoptic.core.databases.layout3 import codec, compaction
from panoptic.core.databases.layout3.errors import ConflictError, ContentHashTaken, DeadContentError, WriteError
from panoptic.core.databases.layout3.reader import Reader, DeltaFloor, erase_dead_cells
from panoptic.core.databases.layout3.table_ids import (
    CONTENTS, FILE_SOURCES, FILES, FOLDERS, INSTANCE_TAG_VALUES, INSTANCE_VALUES, INSTANCES,
    PROPERTIES, TAG_LISTS, TAGS,
)
from panoptic.core.databases.layout3.schema import ensure_dead_rows, ids_without_row, open_data_db, write_transaction
from panoptic.core.databases.layout3.writer import Writer
from panoptic.core.databases.layout3.writer import Create, Delete, Update, write_observed


@pytest.fixture
def db(tmp_path):
    d = Db(tmp_path / 'data.db')
    yield d
    d.check()
    d.close()


def compact(db):
    compaction.compact(db.conn, db.commit_ids()[-1])


def forgotten(db, table, i):
    """An erased id: no row, no log row, and the table's counter at or above it."""
    from panoptic.core.databases.layout3.table_ids import TABLE_IDS
    c = db.conn
    assert c.execute(f"SELECT 1 FROM {table} WHERE id = ?", (i,)).fetchone() is None
    assert c.execute("SELECT 1 FROM entity_log WHERE table_id = ? AND k1 = ?",
                     (TABLE_IDS[table], i)).fetchone() is None
    assert c.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)).fetchone()[0] >= i


def new_folder(db):
    """A source, then a commit creating its root folder: (that commit, folder id, a create
    payload for the same id)."""
    src = db.commit(Create(FILE_SOURCES, -1, {'dtype': 'local', 'name': 's', 'root_url': '/x'})
                    ).new_ids[(FILE_SOURCES, -1)]
    c = db.commit(Create(FOLDERS, -1, {'source_id': src, 'parent': None, 'name': ''}))
    return c, c.new_ids[(FOLDERS, -1)], {'source_id': src, 'parent': None, 'name': 'again'}


def new_property(db):
    return db.commit(Create(PROPERTIES, -1, {'dtype': 'number', 'mode': 'instance', 'name': 'p'})
                     ).new_ids[(PROPERTIES, -1)]


PROP = {'dtype': 'number', 'mode': 'instance', 'name': 'q'}


def test_no_id_reuse_after_delete_and_compaction(db):
    """After a delete and a compaction, the op 3 marker and the dead row both hold the id."""
    p = new_property(db)
    _c, f, folder = new_folder(db)
    db.delete(PROPERTIES, p)
    db.delete(INSTANCES, 3)
    db.delete(TAGS, db.A1)
    db.delete(FOLDERS, f)
    compact(db)
    for write in (Create(PROPERTIES, p, PROP),
                  Create(INSTANCES, 3, {'contents': [[1, None]], 'key': 'new'}),
                  Create(TAGS, db.A1, {'list_id': db.LIST_A, 'value': 'again', 'parents': []}),
                  Create(FOLDERS, f, folder)):
        with pytest.raises(WriteError):
            db.commit(write)


def test_no_id_reuse_after_undone_create_and_compaction(db):
    c = db.commit(Create(INSTANCES, -1, {'contents': [[1, None]]}))
    i = c.new_ids[(INSTANCES, -1)]
    db.undo()
    compact(db)
    forgotten(db, 'instances', i)
    j = db.commit(Create(INSTANCES, -1, {'contents': [[1, None]]})).new_ids[(INSTANCES, -1)]
    assert j > i   # a new create gets a new id from the counter


def test_no_id_reuse_after_erase_deleted(db):
    db.delete(TAGS, db.A1)
    assert compaction.erase_deleted(db.conn) >= 1
    forgotten(db, 'tags', db.A1)
    t = db.commit(Create(TAGS, -1, {'list_id': db.LIST_A, 'value': 'again', 'parents': []})).new_ids[(TAGS, -1)]
    assert t > db.A1


def test_no_id_reuse_after_erase_commit(db):
    c, f, folder = new_folder(db)
    assert compaction.erase_commit(db.conn, c.id)
    forgotten(db, 'folders', f)
    g = db.commit(Create(FOLDERS, -1, folder)).new_ids[(FOLDERS, -1)]   # the root key is free
    assert g > f


# --- dead rows ----------------------------------------------------------------------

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
    """Delete, undo, redo: the base row stays, `deleted` flips, `sequence` is stamped each
    time, and the view shows what it showed."""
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
    x = db.commit(Content(h, 5)).new_ids[(CONTENTS, h)]
    assert_dead_cycle(db, 'contents', CONTENTS, x)


def test_undone_create_leaves_a_dead_row(db):
    c = db.commit(Create(INSTANCES, -1, {'contents': [[1, None]], 'key': 'k'}))
    i = c.new_ids[(INSTANCES, -1)]
    db.undo()
    assert base(db, 'instances', i)[0] == 1
    with pytest.raises(WriteError, match='was used before'):
        db.commit(Create(INSTANCES, i, {'contents': [[1, None]], 'key': 'k2'}))
    db.redo()
    assert base(db, 'instances', i)[0] == 0


def test_unique_key_held_by_a_dead_row_after_delete(db):
    """a dead row holds its key before and after a compaction past its delete
    (the file, instance and subfolder cases are the `*_is_never_taken_again` tests); a dead
    root folder holds its source."""
    folder, f = new_file(db)
    db.delete(FILES, f)
    content = db.conn.execute("SELECT min(id) FROM contents WHERE deleted = 0").fetchone()[0]
    again = Create(FILES, -1, {'folder_id': folder, 'content_id': content, 'name': 'a.jpg'})
    with pytest.raises(WriteError):   # an undo can bring F back: the place is held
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


def test_revived_file_gets_unknown_observed_values(db):
    _folder, f = new_file(db)
    with write_transaction(db.conn) as (cur, seq):
        write_observed(cur, seq, FILES, {f: {'size': 5, 'mtime': 7, 'status': 1}})
    db.delete(FILES, f)
    assert db.conn.execute("SELECT size, mtime FROM files WHERE id = ?", (f,)).fetchone() == (5, 7)
    db.undo()
    assert db.conn.execute("SELECT size, mtime, status FROM files WHERE id = ?", (f,)).fetchone() == (0, 0, 0)


def test_revived_tag_is_born_again(db):
    born = db.conn.execute("SELECT born FROM tags WHERE id = ?", (db.A1,)).fetchone()[0]
    db.delete(TAGS, db.A1)
    db.undo()
    again = db.conn.execute("SELECT born FROM tags WHERE id = ?", (db.A1,)).fetchone()[0]
    assert again > born
    db.commit(Create(TAGS, -1, {'list_id': db.LIST_A, 'value': 'x', 'parents': []}))   # no effect on A1
    assert db.conn.execute("SELECT born FROM tags WHERE id = ?", (db.A1,)).fetchone()[0] == again


def test_hidden_at_birth_gets_a_dead_row(db):
    _c, f1, _p = new_folder(db)
    src = db.conn.execute("SELECT source_id FROM folders WHERE id = ?", (f1,)).fetchone()[0]
    f2 = db.commit(Create(FOLDERS, -1, {'source_id': src, 'parent': f1, 'name': 'f2'})).new_ids[(FOLDERS, -1)]
    content = db.conn.execute("SELECT min(id) FROM contents").fetchone()[0]
    cp = db.commit(Create(FILES, -1, {'folder_id': f2, 'content_id': content, 'name': 'p.jpg'}))
    p = cp.new_ids[(FILES, -1)]
    db.flip(cp, False)
    # as a layout 7 file left it: an undone create had no row
    db.conn.execute("DELETE FROM files WHERE id = ?", (p,))
    db.conn.commit()
    db.commit(Delete(FOLDERS, f1))
    db.flip(cp, True)   # P alive by its log, hidden: its folder is dead
    assert db.conn.execute("SELECT 1 FROM files WHERE deleted = 0 AND id = ?", (p,)).fetchone() is None
    assert db.conn.execute("SELECT name, deleted FROM files WHERE id = ?", (p,)).fetchone() == ('p.jpg', 1)


def test_tags_of_a_dead_list_keep_their_rows(db):
    tags = (db.A1, db.A2, db.A3)
    db.delete(TAG_LISTS, db.LIST_A)
    assert [base(db, 'tags', t)[0] for t in tags] == [1, 1, 1]
    db.undo()
    assert [base(db, 'tags', t)[0] for t in tags] == [0, 0, 0]


# ---------------------------------------------------------------------------------------------
# delta from dead rows

def test_delta_returns_dead_rows(db):
    """Each delete reaches `changes_since` as a `(table_id, k1, k2, k3, sequence)` tuple built
    from its dead row, stamped with the sequence of the write that killed it."""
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
    # a window after a delete holds nothing of it
    assert r.changes_since(seqs[INSTANCE_VALUES]).dead_rows == [
        (INSTANCE_TAG_VALUES, db.TAGS, 2, db.A1, seqs[INSTANCE_TAG_VALUES]),
        (FOLDERS, folder, 0, 0, seqs[FOLDERS])]
    # the tags of a dead list come as deletes of their own
    s = r.sequence()
    db.delete(TAG_LISTS, db.LIST_A)
    assert {t[:2] for t in r.changes_since(s).dead_rows} == {
        (TAG_LISTS, db.LIST_A), (TAGS, db.A1), (TAGS, db.A2), (TAGS, db.A3)}


def dead_cells(db):
    return sum(db.conn.execute(f"SELECT COUNT(*) FROM {t} WHERE deleted = 1").fetchone()[0]
               for t in ('instance_values', 'content_values', 'instance_tag_values', 'content_tag_values'))


def test_erase_dead_cells_below_floor(db):
    """The floor's erase removes the dead cells every front has seen, never a dead entity row;
    a front behind the floor horizon is stale (it reloads)."""
    db.set_num(1)
    db.set_num(None)
    db.delete(INSTANCES, 4)
    r = Reader(db.conn)
    mid = r.sequence()
    db.set_tags([db.A1])
    db.set_tags([])
    assert dead_cells(db) == 2
    floor = DeltaFloor()
    floor.caught_up('a', mid)
    assert floor.erase_seen(db.conn) == 1
    assert dead_cells(db) == 1
    assert [t[0] for t in db.dead_rows()] == [INSTANCE_TAG_VALUES, INSTANCES]   # sorted by table id
    assert base(db, 'instances', 4)[0] == 1                       # dead entity rows stay
    assert floor.stale(mid - 1) and not floor.stale(mid) and not floor.stale(0)


def test_dead_cells_erased_at_project_open(db, tmp_path):
    """Project open erases every dead cell; dead entity rows stay."""
    db.set_num(1)
    db.set_num(None)
    db.set_tags([db.A1])
    db.set_tags([])
    db.delete(INSTANCES, 4)
    seq = db.seq()
    assert dead_cells(db) == 2
    assert erase_dead_cells(db.conn) == 2
    assert dead_cells(db) == 0 and db.seq() == seq               # no sequence taken
    assert db.dead_rows() == [(INSTANCES, 4, 0, 0, seq)]


# ---------------------------------------------------------------------------------------------
# backfill of dead rows and the ids-kept invariant

def test_upgrade_7_to_8_gives_every_logged_id_a_row(db, tmp_path):
    """A layout 7 file has no row for a deleted object, an undone create, a compacted delete
    (an op 3 marker) or a hidden file. The upgrade gives each a dead row with its last state,
    and none of those ids can be created again."""
    p = new_property(db)                                       # deleted, then compacted: a marker
    db.delete(PROPERTIES, p)
    compact(db)   # an undone create compacted away leaves nothing to find: compact first
    i = db.commit(Create(INSTANCES, -1, {'contents': [[1, None]], 'key': 'k'})).new_ids[(INSTANCES, -1)]
    db.undo()                                                  # an undone create
    folder, f = new_file(db, 'h.jpg')
    db.commit(Delete(FOLDERS, folder))                         # its file is hidden
    db.delete(TAGS, db.A1)                                     # a deleted object
    db.conn.execute("BEGIN IMMEDIATE")
    to_layout7(db.conn)
    db.conn.execute("COMMIT")
    db.conn.close()
    db.conn = open_data_db(tmp_path / 'data.db')
    db.writer = Writer(db.conn)
    assert_ids_kept(db.conn)
    row = lambda sql, *a: db.conn.execute(sql, a).fetchone()
    assert row("SELECT name, dtype, deleted, sequence FROM properties WHERE id = ?", p) == ('p', 'number', 1, 0)
    assert row("SELECT key, deleted FROM instances WHERE id = ?", i) == ('k', 1)
    assert row("SELECT name, folder_id, deleted FROM files WHERE id = ?", f) == ('h.jpg', folder, 1)
    assert row("SELECT name, deleted FROM folders WHERE id = ?", folder) == ('', 1)
    assert row("SELECT value, born, deleted FROM tags WHERE id = ?", db.A1) == ('a1', 0, 1)
    for write in (Create(PROPERTIES, p, PROP),
                  Create(INSTANCES, i, {'contents': [[1, None]], 'key': 'k3'}),
                  Create(TAGS, db.A1, {'list_id': db.LIST_A, 'value': 'again', 'parents': []}),
                  Create(FOLDERS, folder, {'source_id': 1, 'parent': None, 'name': 'x'})):
        with pytest.raises(WriteError):
            db.commit(write)


def test_ensure_dead_rows_fills_contents_and_zones(db):
    """A content known only by its log gets a dead row; its hash stays NULL when a live row
    holds it. A subcontent with a zone and no row gets one too."""
    h = codec.hash_from_hex('%040x' % 4242)
    x = db.commit(Content(h, 5)).new_ids[(CONTENTS, h)]
    db.delete(CONTENTS, x)
    holder = db.conn.execute("SELECT hash FROM contents WHERE id = 1").fetchone()[0]
    with write_transaction(db.conn):
        db.conn.execute("DELETE FROM contents WHERE id = ?", (x,))
        db.conn.execute("UPDATE entity_log SET changes = json_set(changes, '$.hash', ?) "
                        "WHERE table_id = ? AND k1 = ?", (holder.hex(), CONTENTS, x))
        db.conn.execute("INSERT INTO content_zones (content_id, parent_id, x0, y0, x1, y1) "
                        "VALUES (9999, 1, 0, 0, 1, 1)")
        assert sorted(ids_without_row(db.conn)) == [('contents', x), ('contents', 9999)]
        assert ensure_dead_rows(db.conn) == 2
    assert ids_without_row(db.conn) == []
    assert db.conn.execute("SELECT kind, hash, size, deleted FROM contents WHERE id = ?",
                           (x,)).fetchone() == (1, None, 5, 1)
    assert db.conn.execute("SELECT deleted FROM contents WHERE id = 9999").fetchone() == (1,)
    with write_transaction(db.conn):   # not a real subcontent: leave the fixture sound
        db.conn.execute("DELETE FROM content_zones WHERE content_id = 9999")
        db.conn.execute("DELETE FROM contents WHERE id = 9999")


# --- the register is contents ----------------------------------------------------

def test_register_writes_no_row(db):
    """`register_contents` only reads and reserves: no row in `contents`, no sequence. The same
    new hash registered twice before a create may get two ids; the first create wins."""
    h = codec.hash_from_hex('%040x' % 777)
    r = Reader(db.conn)
    s = r.sequence()
    before = db.conn.execute("SELECT COUNT(*) FROM contents").fetchone()[0]
    x = db.writer.register_contents([h])[h]
    y = db.writer.register_contents([h])[h]
    assert x != y                                               # no row: a second reservation
    assert db.conn.execute("SELECT COUNT(*) FROM contents").fetchone()[0] == before
    assert r.sequence() == s                                    # no sequence taken
    assert r.content_ids([codec.hex_from_hash(h)]) == {}
    assert db.writer.commit('import', 'u1', [Create(CONTENTS, y, {'size': 7, 'hash': h})]) is not None
    assert db.conn.execute("SELECT size, deleted FROM contents WHERE id = ?", (y,)).fetchone() == (7, 0)
    assert db.writer.register_contents([h]) == {h: y}           # the row holds it now
    with pytest.raises(ContentHashTaken):
        db.writer.commit('import', 'u1', [Create(CONTENTS, x, {'size': 7, 'hash': h})])
    assert db.conn.execute("SELECT 1 FROM contents WHERE id = ?", (x,)).fetchone() is None


def test_deleted_content_create_is_refused(db):
    """A deleted content named again by its hash is refused; undo of the delete brings it back
    with its values and subcontents."""
    from test_layout3_structure import SUB, Value
    h = codec.hash_from_hex('%040x' % 888)
    x = db.commit(Content(h, 5)).new_ids[(CONTENTS, h)]
    sub = db.writer.reserve_ids('contents', 1)[0]
    db.commit(Create(CONTENTS, sub, {'parent_id': x, 'x0': 0, 'y0': 0, 'x1': 1, 'y1': 1}))
    db.commit(Value(db.DATE, x, '2024-01-01'), Value(db.DATE, sub, '2024-01-02', level=SUB))
    values = db.value(db.DATE, x), db.value(db.DATE, sub)
    assert None not in values
    db.delete(CONTENTS, x)
    assert db.value(db.DATE, x) is None
    with pytest.raises(DeadContentError):
        db.commit(Content(h, 5))
    with pytest.raises(WriteError):   # by id too: a content is created once
        db.writer.commit('import', 'u1', [Create(CONTENTS, x, {'size': 5, 'hash': h})])
    db.undo()
    assert sorted(i for (i,) in db.conn.execute(
        "SELECT id FROM contents WHERE id IN (?, ?) AND deleted = 0", (x, sub))) == sorted([x, sub])
    assert (db.value(db.DATE, x), db.value(db.DATE, sub)) == values


def test_upgrade_7_to_8_folds_content_ids(db, tmp_path):
    """The layout 7 register goes: a registered, never created hash gets no row (its id is a
    hole below the counter), and `content_ids` is dropped."""
    h = codec.hash_from_hex('%040x' % 555)
    x = db.writer.register_contents([h])[h]
    db.conn.execute("BEGIN IMMEDIATE")
    to_layout7(db.conn)
    db.conn.execute("INSERT INTO content_ids (hash, id) VALUES (?, ?)", (h, x))   # layout 7 registered it
    db.conn.execute("COMMIT")
    db.conn.close()
    db.conn = open_data_db(tmp_path / 'data.db')
    db.writer = Writer(db.conn)
    assert db.conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'content_ids'").fetchone() is None
    assert db.conn.execute("SELECT 1 FROM contents WHERE id = ? OR hash = ?", (x, h)).fetchone() is None
    assert db.writer.register_contents([h])[h] > x


# ---------------------------------------------------------------------------------------------
# The key rule: a key held by any row, alive or dead, is never taken again; only undo and
# redo revive; only an erase frees a key (an id stays out of reservations).

def test_dead_file_path_is_never_taken_again(db):
    folder, f = new_file(db)
    db.delete(FILES, f)
    compact(db)   # past the delete: no flip can bring F back, only its dead row holds the path
    content = db.conn.execute("SELECT min(id) FROM contents").fetchone()[0]
    with pytest.raises(WriteError):
        db.commit(Create(FILES, -1, {'folder_id': folder, 'content_id': content, 'name': 'a.jpg'}))


def test_dead_instance_key_is_never_taken_again(db):
    i = db.commit(Create(INSTANCES, -1, {'contents': [[1, None]], 'key': 'kk'})).new_ids[(INSTANCES, -1)]
    db.delete(INSTANCES, i)
    compact(db)
    with pytest.raises(WriteError):
        db.commit(Create(INSTANCES, -1, {'contents': [[1, None]], 'key': 'kk'}))


def test_dead_folder_place_is_never_taken_again(db):
    _c, root, _p = new_folder(db)
    src = db.conn.execute("SELECT source_id FROM folders WHERE id = ?", (root,)).fetchone()[0]
    sub = db.commit(Create(FOLDERS, -1, {'source_id': src, 'parent': root, 'name': 'sub'})).new_ids[(FOLDERS, -1)]
    db.delete(FOLDERS, sub)
    compact(db)
    with pytest.raises(WriteError):
        db.commit(Create(FOLDERS, -1, {'source_id': src, 'parent': root, 'name': 'sub'}))


def test_deleted_content_is_not_created_by_hash(db):
    h = codec.hash_from_hex('%040x' % 0xd1)
    x = db.commit(Content(h, 5)).new_ids[(CONTENTS, h)]
    db.delete(CONTENTS, x)
    with pytest.raises(DeadContentError):   # only undo brings it back
        db.commit(Content(h, 5))
    assert db.conn.execute("SELECT deleted FROM contents WHERE id = ?", (x,)).fetchone() == (1,)


def test_erased_content_gets_a_new_id(db):
    h = codec.hash_from_hex('%040x' % 0xd2)
    x = db.commit(Content(h, 5)).new_ids[(CONTENTS, h)]
    erased = []
    compaction.compact(db.conn, db.commit_ids()[-1], on_erased=erased.extend)   # erases unused contents
    assert codec.hex_from_hash(h) in erased
    forgotten(db, 'contents', x)
    y = db.writer.register_contents([h])[h]
    assert y != x
    z = db.commit(Content(h, 5)).new_ids[(CONTENTS, h)]   # register writes no row: a new reservation
    assert z not in (x, y)


def test_erased_keys_are_free(db):
    folder, f = new_file(db)
    i = db.commit(Create(INSTANCES, -1, {'contents': [[1, None]], 'key': 'kk'})).new_ids[(INSTANCES, -1)]
    db.delete(FILES, f)
    db.delete(INSTANCES, i)
    assert compaction.erase_deleted(db.conn) >= 2
    row = lambda sql, *a: db.conn.execute(sql, a).fetchone()
    forgotten(db, 'files', f)
    forgotten(db, 'instances', i)
    content = row("SELECT min(id) FROM contents")[0]
    g = db.commit(Create(FILES, -1, {'folder_id': folder, 'content_id': content, 'name': 'a.jpg'})).new_ids[(FILES, -1)]
    j = db.commit(Create(INSTANCES, -1, {'contents': [[content, None]], 'key': 'kk'})).new_ids[(INSTANCES, -1)]
    assert g > f and j > i   # new ids from the counter, which never goes back


# full unique indexes, NULL keys

def test_upgrade_7_to_8_keeps_keys_nullable(db, tmp_path):
    db.conn.execute("BEGIN IMMEDIATE")
    to_layout7(db.conn)
    db.conn.execute("COMMIT")
    counters = dict(db.conn.execute("SELECT name, seq FROM sqlite_sequence"))
    db.conn.close()
    db.conn = open_data_db(tmp_path / 'data.db')
    db.writer = Writer(db.conn)
    for table, col in (('files', 'name'), ('folders', 'name'), ('folders', 'source_id'),
                       ('instances', 'key')):
        notnull = {r[1]: r[3] for r in db.conn.execute(f"PRAGMA table_info({table})")}
        assert notnull[col] == 0, (table, col)
    assert dict(db.conn.execute("SELECT name, seq FROM sqlite_sequence")) == counters


def test_backfilled_dead_row_loses_a_taken_key(tmp_path):
    """A layout 7 history where a deleted file's path was taken again: at 7 -> 8 the live row
    keeps the path, the backfilled dead row gets name NULL. (Own Db, no replay check: the
    reused path is written by hand, with no log row.)"""
    db = Db(tmp_path / 'b.db')
    folder, f = new_file(db)
    db.delete(FILES, f)
    content = db.conn.execute("SELECT min(id) FROM contents WHERE deleted = 0").fetchone()[0]
    db.conn.execute("BEGIN IMMEDIATE")
    to_layout7(db.conn)
    g = f + 100
    db.conn.execute("INSERT INTO files (id, folder_id, content_id, name, size, mtime, created_at, "
                    "status, sequence) VALUES (?, ?, ?, 'a.jpg', 0, 0, 0, 0, 1)", (g, folder, content))
    db.conn.execute("COMMIT")
    db.conn.close()
    db.conn = open_data_db(tmp_path / 'b.db')
    db.writer = Writer(db.conn)
    rows = dict((i, (d, n)) for i, d, n in db.conn.execute(
        "SELECT id, deleted, name FROM files WHERE id IN (?, ?)", (f, g)))
    assert rows == {f: (1, None), g: (0, 'a.jpg')}
    assert_ids_kept(db.conn)


# one op 1 per entity, no revive outside undo/redo, erase frees keys

def test_one_create_row_per_content(db):
    """Two imports of one picture: one op 1 for the content; the second commit logs only its
    file and instance rows, which reference it."""
    _c, folder, _f = new_folder(db)
    h = codec.hash_from_hex('%040x' % 0xa1)
    a = db.commit(Content(h, 5), Create(FILES, -1, {'folder_id': folder, 'content_id': h, 'name': 'a.jpg'}),
                  Create(INSTANCES, -1, {'contents': [[h, -1]]}))
    b = db.commit(Content(h, 5), Create(FILES, -1, {'folder_id': folder, 'content_id': h, 'name': 'b.jpg'}),
                  Create(INSTANCES, -1, {'contents': [[h, -1]]}))
    x = a.new_ids[(CONTENTS, h)]
    assert b.new_ids[(CONTENTS, h)] == x
    assert db.conn.execute("SELECT commit_id FROM entity_log WHERE table_id = ? AND k1 = ? AND op = 1",
                           (CONTENTS, x)).fetchall() == [(a.id,)]
    assert sorted(t for (t,) in db.conn.execute("SELECT table_id FROM entity_log WHERE commit_id = ?",
                                                (b.id,))) == [INSTANCES, FILES]


def test_undo_first_import_hides_the_later_files_of_its_pictures(db):
    """Imports A then B of one picture; undo A: the content dies, B's file on it is hidden (a
    `hidden_links` row), B's instance shows without it; redo A brings it all back."""
    _c, folder, _f = new_folder(db)
    h = codec.hash_from_hex('%040x' % 0xa2)
    a = db.commit(Content(h, 5), Create(FILES, -1, {'folder_id': folder, 'content_id': h, 'name': 'a.jpg'}),
                  Create(INSTANCES, -1, {'contents': [[h, -1]]}), author='u1')
    b = db.commit(Content(h, 5), Create(FILES, -1, {'folder_id': folder, 'content_id': h, 'name': 'b.jpg'}),
                  Create(INSTANCES, -1, {'contents': [[h, -1]]}), author='u2')
    x, fb, ib = a.new_ids[(CONTENTS, h)], b.new_ids[(FILES, -1)], b.new_ids[(INSTANCES, -1)]
    db.undo('u1')
    one = lambda sql, *p: db.conn.execute(sql, p).fetchone()
    assert one("SELECT deleted FROM contents WHERE id = ?", x) == (1,)
    assert one("SELECT deleted FROM files WHERE id = ?", fb) == (1,)
    assert one("SELECT 1 FROM hidden_links WHERE table_id = ? AND id = ?", FILES, fb) == (1,)
    assert one("SELECT deleted FROM instances WHERE id = ?", ib) == (0,)
    assert one("SELECT COUNT(*) FROM instance_files WHERE instance_id = ?", ib) == (0,)
    db.check()
    db.redo('u1')
    assert one("SELECT deleted FROM contents WHERE id = ?", x) == (0,)
    assert one("SELECT deleted FROM files WHERE id = ?", fb) == (0,)
    assert one("SELECT content_id FROM instance_files WHERE instance_id = ?", ib) == (x,)


def test_create_of_an_alive_content_is_refused(db):
    with pytest.raises(WriteError, match='created once'):
        db.writer.commit('import', 'u1', [Create(CONTENTS, 1, {'size': 3, 'hash': codec.hash_from_hex(SHA_0)})])


SHA_0 = '%040x' % 1


def test_hash_race_second_create_retries(db, monkeypatch):
    """Two registrations of one new hash give i != j; the commit with i wins; the one with j
    raises `ContentHashTaken`; through `ApiWriter` it resolves again and references i."""
    from panoptic.core.databases.layout3 import placeholders
    from panoptic.core.databases.layout3.adapter_writes import ApiWriter
    h = codec.hash_from_hex('%040x' % 0xa3)
    i = db.writer.register_contents([h])[h]
    j = db.writer.register_contents([h])[h]
    assert i != j
    db.writer.commit('import', 'u1', [Create(CONTENTS, i, {'size': 1, 'hash': h})])
    with pytest.raises(ContentHashTaken) as e:
        db.writer.commit('import', 'u2', [Create(CONTENTS, j, {'size': 1, 'hash': h})])
    assert e.value.holder_id == i
    api = ApiWriter(db.conn)
    real_states, real_register = placeholders.hash_states, api.writer.register_contents
    calls = {'n': 0}

    def stale_states(cur, hashes):   # the first resolve read before the other commit landed
        calls['n'] += 1
        return {} if calls['n'] == 1 else real_states(cur, hashes)

    def stale_register(hashes):
        return {h: j} if calls['n'] == 1 else real_register(hashes)
    monkeypatch.setattr(placeholders, 'hash_states', stale_states)
    monkeypatch.setattr(api.writer, 'register_contents', stale_register)

    class T:
        def changes(self):
            return [Content(h, 1), Create(INSTANCES, -1, {'contents': [[h, None]]})]
    commit, ids = api._commit_ids(T(), 'import', 'u2')
    assert commit is not None and ids[(CONTENTS, h)] == i
    assert db.conn.execute("SELECT 1 FROM contents WHERE id = ?", (j,)).fetchone() is None


def test_dead_content_named_by_hash_is_refused(db):
    hs = [codec.hash_from_hex('%040x' % (0xa4 + n)) for n in range(2)]
    got = add_contents(db.writer, [(h, 1) for h in hs])
    db.commit(*[Delete(CONTENTS, got[h]) for h in hs])
    log = db.conn.execute("SELECT COUNT(*) FROM entity_log").fetchone()
    with pytest.raises(DeadContentError) as e:
        db.commit(Content(hs[0], 1), Create(INSTANCES, -1, {'contents': [[hs[1], None]]}))
    assert e.value.hashes == sorted(hs)
    assert db.conn.execute("SELECT COUNT(*) FROM entity_log").fetchone() == log


def test_strict_resolver_refuses_a_revive(db):
    """A commit written by hand that logs op 1 on a dead id (bypassing the writer's create
    check): the strict resolver refuses it."""
    import json
    from panoptic.core.databases.layout3.resolver import Resolver
    db.delete(INSTANCES, 3)
    with pytest.raises(WriteError, match='outside undo/redo'):
        with write_transaction(db.conn) as (cur, seq):
            cid = cur.execute("INSERT INTO commits (group_id, source, timestamp, active, redoable, "
                              "undoable, author) VALUES (NULL, 'x', 0, 1, 1, 1, 'u1') RETURNING id").fetchone()[0]
            cur.execute("INSERT INTO entity_log (table_id, k1, k2, k3, commit_id, op, value, changes) "
                        "VALUES (?, 3, 0, 0, ?, 1, NULL, ?)",
                        (INSTANCES, cid, json.dumps({'key': '3', 'contents': [[3, None]]})))
            r = Resolver(cur, seq)
            r.add_commits([cid])
            r.run()
    assert db.conn.execute("SELECT deleted FROM instances WHERE id = 3").fetchone() == (1,)


def test_erase_commit_of_a_delete_erases_what_it_deleted(db):
    """Erasing the commit that deleted X does not bring X back: X is erased with it (its row
    removed, its key free)."""
    i = db.commit(Create(INSTANCES, -1, {'contents': [[1, None]], 'key': 'ek'})).new_ids[(INSTANCES, -1)]
    d = db.delete(INSTANCES, i)
    assert compaction.erase_commit(db.conn, d.id)
    forgotten(db, 'instances', i)
    db.commit(Create(INSTANCES, -1, {'contents': [[1, None]], 'key': 'ek'}))   # the key is free


def test_fold_of_an_undone_create_frees_its_keys(db):
    """A compaction past an undone create erases the entity: its row goes, its keys are free,
    a new create gets a new id."""
    folder, f = new_file(db)
    c = db.commit(Create(INSTANCES, -1, {'contents': [[1, None]], 'key': 'uk'}))
    i = c.new_ids[(INSTANCES, -1)]
    db.undo()
    compact(db)
    forgotten(db, 'instances', i)
    j = db.commit(Create(INSTANCES, -1, {'contents': [[1, None]], 'key': 'uk'})).new_ids[(INSTANCES, -1)]
    assert j > i


def test_dead_subcontent_create_refused(db):
    from test_layout3_structure import add_sub
    _c, sub = add_sub(db)
    db.commit(Delete(CONTENTS, sub))
    with pytest.raises(WriteError, match='created once'):
        db.commit(Create(CONTENTS, sub, {'parent_id': 1, 'x0': 0, 'y0': 0, 'x1': 100, 'y1': 200}))


def test_undo_giving_back_a_key_a_dead_row_holds_is_refused(db):
    """One commit renames A away from key k and creates B at k. Undoing it would kill B (dead,
    B keeps k) and give k back to A: impossible, so the undo (and the timeline's disable) is
    refused before anything is written, naming the key and B."""
    c = db.commit(Update(INSTANCES, 1, {'key': 'moved'}),
                  Create(INSTANCES, -1, {'contents': [[1, None]], 'key': '1'}))
    b = c.new_ids[(INSTANCES, -1)]
    seq = db.seq()
    for flip in (db.undo, lambda: db.flip(c, False)):
        with pytest.raises(ConflictError, match=rf"key '1', held by instances {b}"):
            flip()
        assert db.seq() == seq
        assert db.conn.execute("SELECT active FROM commits WHERE id = ?", (c.id,)).fetchone() == (1,)
        assert db.conn.execute("SELECT key, deleted FROM instances WHERE id IN (1, ?) ORDER BY id",
                               (b,)).fetchall() == [('moved', 0), ('1', 0)]
