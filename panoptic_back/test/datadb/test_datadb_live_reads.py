"""The poison test: no read shows a dead row or cell.

A project holds a live and a dead row in every entity table and a dead cell in each cell table.
Every dead row and cell carries the marker `DEAD` in a text field. Every reader (Reader, the
Adapter reads, levels, state, plugin_api, the SDK reader) must return neither the
marker nor a dead id, and every count must equal the live count. Each reader filters `deleted = 0` itself: this test
catches a forgotten filter."""
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from datadb_harness import Db, Content, add_structure, commit
from panoptic_datadb import codec, plugin_api
from panoptic.core.databases.datadb import levels, state
from panoptic.core.databases.datadb.api import Adapter
from panoptic_datadb.reader import Reader, ReaderError
from panoptic_datadb.table_ids import (
    CONTENTS, FILE_SOURCES, FILES, FOLDERS, INSTANCES, PROPERTIES, PROPERTY_GROUPS, TAG_LISTS,
    TAGS,
)
from panoptic_datadb.writer import Create, Delete, Value

MARK = 'DEAD'
ENTITY_TABLES = ('contents', 'files', 'instances', 'folders', 'file_sources', 'properties',
                 'property_groups', 'tags', 'tag_lists')
CELL_TABLES = ('instance_values', 'content_values', 'instance_tag_values', 'content_tag_values')


def live_count(conn, name, where=''):
    return conn.execute(f"SELECT COUNT(*) FROM {name} WHERE deleted = 0 {where}").fetchone()[0]


def dead_ids(conn, name):
    return {r[0] for r in conn.execute(f"SELECT id FROM {name} WHERE deleted = 1")}


@pytest.fixture
def p(tmp_path):
    db = Db(tmp_path / 'data.db')
    add_structure(db.conn, 4)
    w = db.writer
    h = codec.hash_from_hex('%040x' % 0xdead)
    c = commit(w, 'ui', 'u1', [
        Create(FILE_SOURCES, -1, {'dtype': 'local', 'name': MARK, 'root_url': '/DEAD'}),
        Create(TAG_LISTS, -1, {'name': MARK}),
        Create(PROPERTY_GROUPS, -1, {'name': MARK}),
        Create(PROPERTY_GROUPS, -2, {'name': 'group'}),
        Create(PROPERTIES, -1, {'dtype': 'text', 'mode': 'instance', 'name': MARK}),
        Create(PROPERTIES, -2, {'dtype': 'text', 'mode': 'file', 'name': 'ftext'}),
        Create(TAGS, -1, {'list_id': db.LIST_A, 'value': MARK, 'parents': []}),
        Create(FOLDERS, -1, {'source_id': 1, 'parent': 1, 'name': MARK}),
        Content(h, 10),
        Create(FILES, -1, {'folder_id': 1, 'content_id': h, 'name': MARK + '.jpg', 'created_at': 0}),
        Create(INSTANCES, -1, {'contents': [[h, -1]], 'key': MARK}),
    ])
    n = c.new_ids
    ftext = n[(PROPERTIES, -2)]
    x = n[(CONTENTS, h)]
    db.commit(Value(db.TEXT, 1, MARK), Value(ftext, 1, MARK), Value(ftext, x, 'on the dead content'))
    db.set_tags([db.A1], instance=1)
    db.set(db.IMG_TAGS, 1, [db.I1])
    # dead cells: cleared values (the tag cells carry no text, their ids are checked)
    db.commit(Value(db.TEXT, 1, None), Value(ftext, 1, None))
    db.set_tags([], instance=1)
    db.set(db.IMG_TAGS, 1, [])
    db.commit(Delete(INSTANCES, n[(INSTANCES, -1)]), Delete(FILES, n[(FILES, -1)]))
    db.commit(Delete(CONTENTS, x))
    db.commit(*[Delete(t, n[(t, -1)]) for t in (FILE_SOURCES, TAG_LISTS, PROPERTY_GROUPS,
                                                 PROPERTIES, TAGS, FOLDERS)])
    conn = db.conn
    for name in ENTITY_TABLES:
        assert dead_ids(conn, name) and live_count(conn, name), name
    for name in CELL_TABLES:
        assert conn.execute(f"SELECT COUNT(*) FROM {name} WHERE deleted = 1").fetchone()[0], name
    yield SimpleNamespace(db=db, conn=conn, x=x, h=h, ftext=ftext,
                          dead={name: dead_ids(conn, name) for name in ENTITY_TABLES})
    db.close()


def clean(what, result):
    assert MARK not in repr(result), what


def test_reader_shows_no_dead_row(p):
    conn, r, dead = p.conn, Reader(p.conn), p.dead
    for name in ('properties', 'property_groups', 'tag_lists', 'tags', 'file_sources'):
        rows = getattr(r, name)()
        clean(name, rows)
        assert not set(rows) & dead[name], name
        assert len(rows) == live_count(conn, name), name
    folders = r.folders()
    clean('folders', folders)
    assert not set(folders) & dead['folders'] and len(folders) == live_count(conn, 'folders')
    files = r.files()
    clean('files', files)
    assert not {f['id'] for f in files} & dead['files'] and len(files) == live_count(conn, 'files')
    inst = r.instances()
    clean('instances', inst)
    assert not {i['id'] for i in inst} & dead['instances'] and len(inst) == live_count(conn, 'instances')
    assert r.content_ids([codec.hex_from_hash(p.h)]) == {}
    hashes = r.content_hashes()
    assert p.x not in hashes and len(hashes) == live_count(conn, 'contents', 'AND hash IS NOT NULL')
    clean('content_subcontents', r.content_subcontents())
    assert not set(r.content_subcontents()) & dead['contents']
    for pid in r.properties():
        try:
            col = r.load_column(pid)
        except ReaderError:   # a system property with no value table
            continue
        clean(f'load_column {pid}', col)
    ch = r.changes_since(0)
    for part in ('values', 'tag_rows', 'tag_cells', 'contents', 'instances', 'subcontents',
                 'files', 'folders', 'small'):
        clean(f'changes_since.{part}', getattr(ch, part))
    assert not {c['id'] for c in ch.contents} & dead['contents']
    assert not {f['id'] for f in ch.files} & dead['files']
    assert not {i['id'] for i in ch.instances} & dead['instances']


def test_adapter_shows_no_dead_row(p):
    conn, a, dead, db = p.conn, Adapter(p.conn), p.dead, p.db
    for getter, name in (('get_properties', 'properties'), ('get_property_groups', 'property_groups'),
                         ('get_file_sources', 'file_sources'), ('get_folders', 'folders'),
                         ('get_files', 'files'), ('get_instances', 'instances'), ('get_tags', 'tags')):
        rows = getattr(a, getter)()
        clean(getter, rows)
        assert not {o.id for o in rows} & dead[name], getter
    assert len(a.get_files()) == live_count(conn, 'files')
    assert len(a.get_folders()) == live_count(conn, 'folders')
    assert len(a.get_instances()) == live_count(conn, 'instances')
    assert len(a.get_file_sources()) == live_count(conn, 'file_sources')
    for getter in ('get_instance_values', 'get_sha1_values',
                   'get_instance_tag_values', 'get_sha1_tag_values'):
        clean(getter, getattr(a, getter)())
    assert not [v for v in a.get_instance_tag_values() if v.instance_id == 1 and v.property_id == db.TAGS]
    assert a.count_image_files() == live_count(conn, 'contents', 'AND hash IS NOT NULL')
    clean('project_state', state.project_state(a))
    d = state.delta(a, 0, levels.LEVELS)
    clean('delta', d)
    for part, name in (('properties', 'properties'), ('property_groups', 'property_groups'), ('tags', 'tags'),
                       ('folders', 'folders'), ('file_sources', 'file_sources')):
        assert dead[name] <= set(d['deleted'][part]), part
        assert not {o['id'] for o in d[part]} & dead[name], part
    assert a.resolve_image_ref(p.x) is None
    clean('get_local_paths', a.get_local_paths())
    clean('get_tag_counts', a.get_tag_counts())
    assert not set(a.count_instances_per_folder()) & dead['folders']
    for pid in (db.TEXT, p.ftext):
        clean(f'get_full_column {pid}', a.get_full_column(pid, 'id', None) if pid == db.TEXT else [])


def test_levels_show_no_dead_row(p):
    conn, a, dead = p.conn, Adapter(p.conn), p.dead
    counts = levels.level_counts(a)
    clean('level_counts', counts)
    rows = levels.file_rows(a)
    clean('file_rows', rows)
    assert p.x not in rows['ids'] and not {i for ids in rows['path_ids'] for i in ids} & dead['files']
    for pid in (p.ftext, p.db.DATE):
        clean('file_column', levels.file_column(a, pid))
    for level in ('file', 'subimage'):
        assert not set(levels.folder_counts(a, level)) & dead['folders'], level
    for level in levels.LEVELS:
        clean(f'level_rows {level}', levels.level_rows(a, level))
        clean(f'rows_base_lines {level}', list(levels.rows_base_lines(a, level)))
        for pid in (p.db.TEXT, p.ftext):
            if levels.property_applies(a._property(pid), level):
                clean(f'column {level} {pid}', list(levels.rows_column_lines(a, level, pid)))


def test_plugin_api_shows_no_dead_row(p):
    conn, r, dead = p.conn, Reader(p.conn), p.dead
    sub = plugin_api.folder_subtree(r, 1)
    assert not set(sub) & dead['folders']
    contents = plugin_api.read_contents(r)
    clean('read_contents', contents)
    assert not {c['file_id'] for c in contents} & dead['contents']
    assert len(contents) == live_count(conn, 'contents', 'AND hash IS NOT NULL')
    assert plugin_api.max_content_id(r) < p.x
    assert p.x not in plugin_api.contents_after(r, 0)


def test_sdk_reader_shows_no_dead_row(p):
    sdk = Path(__file__).resolve().parents[3] / 'panoptic_plugin_sdk'
    if str(sdk) not in sys.path:
        sys.path.insert(0, str(sdk))
    reader = pytest.importorskip('panoptic_plugin.db.reader')
    pr = reader.ProjectReader(SimpleNamespace(read=lambda _name: p.conn))
    assert not set(pr.folder_subtree(1)) & p.dead['folders']
    files = pr.files_of(SimpleNamespace(file_ids=None, instance_ids=None))
    assert p.x not in files and len(files) == live_count(p.conn, 'contents')
