"""The built-in properties, and what is read from the files instead."""
import pytest

from harness import Content, Db
from panoptic.panoptic_databases.data import codec
from panoptic.panoptic_databases.data.errors import WriteError
from panoptic.panoptic_databases.data.reader import Reader
from panoptic.panoptic_databases.data.table_ids import (
    CONTENTS, FILES, FILE_SOURCES, FOLDERS, INSTANCES, SYSTEM_PROPERTY_IDS as P,
)
from panoptic.panoptic_databases.data.writer import Create, Delete, Value

H = '%040x' % 0xabc


@pytest.fixture
def db(tmp_path):
    d = Db(tmp_path / 'data.db')
    yield d
    d.check()
    d.close()


def scraped(db):
    """One image scraped twice, and two instances of it."""
    h = codec.hash_from_hex(H)
    c = db.commit(Create(FILE_SOURCES, -1, {'dtype': 'local', 'root_url': '/away/pics'}),
                  Create(FOLDERS, -1, {'source_id': -1, 'name': ''}),
                  Create(FOLDERS, -2, {'source_id': -1, 'parent': -1, 'name': 'monday'}),
                  Create(FOLDERS, -3, {'source_id': -1, 'parent': -1, 'name': 'friday'}),
                  Content(h),
                  Create(FILES, -1, {'folder_id': -2, 'content_id': h, 'name': 'cat.jpg', 'created_at': 1000}),
                  Create(FILES, -2, {'folder_id': -3, 'content_id': h, 'name': 'cat.jpg', 'created_at': 5000}),
                  Create(INSTANCES, -1, {'contents': [h]}), Create(INSTANCES, -2, {'contents': [h]}))
    n = c.new_ids
    return ([n[(INSTANCES, -1)], n[(INSTANCES, -2)]], [n[(FILES, -1)], n[(FILES, -2)]],
            [n[(FOLDERS, -2)], n[(FOLDERS, -3)]], n[(CONTENTS, h)])


def column(db, key, rows=None):
    col = Reader(db.conn).load_column(P[key], rows=rows)
    return dict(zip(col.ids, col.values))


def test_the_files_of_a_content_are_read_with_their_paths(db):
    _instances, files, folders, content = scraped(db)
    r = Reader(db.conn)
    got = r.files(content_ids=[content])
    assert [(f['id'], f['folder_id'], f['name'], f['created_at']) for f in got] == [
        (files[0], folders[0], 'cat.jpg', 1000), (files[1], folders[1], 'cat.jpg', 5000)]
    assert r.file_paths(got) == {files[0]: '/away/pics/monday/cat.jpg', files[1]: '/away/pics/friday/cat.jpg'}
    db.commit(Delete(FILES, files[0]))
    assert [f['id'] for f in r.files(content_ids=[content])] == [files[1]]
    db.commit(Delete(FILES, files[1]))
    assert r.files(content_ids=[content]) == []


def test_an_iiif_url_is_the_path(db):
    h = codec.hash_from_hex(H)
    c = db.commit(Create(FILE_SOURCES, -1, {'dtype': 'iiif', 'root_url': 'https://x.org/manifest'}),
                  Create(FOLDERS, -1, {'source_id': -1, 'name': ''}), Content(h),
                  Create(FILES, -1, {'folder_id': -1, 'content_id': h, 'name': 'https://x.org/1.jpg', 'created_at': 0}))
    f, r = c.new_ids[(FILES, -1)], Reader(db.conn)
    assert r.file_paths(r.files(ids=[f])) == {f: 'https://x.org/1.jpg'}


def test_the_facts_of_an_image_are_values_of_its_content(db):
    content = scraped(db)[3]
    facts = {'width': 800, 'height': 600, 'format': 'jpg', 'size': 12345}
    db.commit(*[Value(P[key], content, v) for key, v in facts.items()], source='system')
    for key, v in facts.items():
        assert column(db, key, [content]) == {content: v}
    with pytest.raises(WriteError):
        db.commit(Create(CONTENTS, codec.hash_from_hex('%040x' % 0xdef), {'size': 5}))


def test_the_built_ins_are_four(db):
    r = Reader(db.conn)
    built_in = {i: p for i, p in r.properties().items() if i <= 100}
    assert {p['name']: i for i, p in built_in.items()} == P
    assert {p['writer'] for p in built_in.values()} == {'system'}
    assert all(r.property(i) == p for i, p in built_in.items())
    assert set(P) == {'width', 'height', 'format', 'size'}
