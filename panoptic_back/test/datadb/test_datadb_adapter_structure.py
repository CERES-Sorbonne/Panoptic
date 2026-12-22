"""API adapter, structural writes: the structural payloads through `ApiWriter`."""
from datetime import datetime

import pytest

from datadb_harness import SHA, make_api, set_values
from panoptic.core.databases.data.models import (
    DeleteCommit, File, FileSource, Folder, Instance, InstanceValue, UpsertCommit,
)
from panoptic_datadb.errors import ConflictError, WriteError
from panoptic_datadb.reader import Reader
from panoptic.core.project.project_erasure import DeltaFloor
from panoptic.core.databases.datadb.replay import replay, result_rows

NEW = ['%040x' % (0xfeed00 + i) for i in range(10)]


@pytest.fixture
def api(tmp_path):
    a = make_api(tmp_path / 'data.db')
    yield a
    expected, got = replay(a.conn), result_rows(a.conn)
    assert got == expected
    a.conn.close()


def v2_import(api, root='/data/new', iiif=False, n=3, author=None):
    """A v2-shaped import: source (root_url None for local), folder tree, files, instances,
    with ids reserved through `allocate`."""
    (sid,) = api.w.allocate('file_sources', 1)
    f_root, f_sub = api.w.allocate('folders', 2)
    files = api.w.allocate('files', n)
    insts = api.w.allocate('instances', n)
    src = FileSource(id=sid, dtype='iiif' if iiif else 'local', name='manifest' if iiif else 'local_filesystem',
                     root_url=root if iiif else None, metadata={'a': 1})
    folders = [Folder(id=f_root, source_id=sid, path=root, name='new', parent=None),
               Folder(id=f_sub, source_id=sid, path=root + '/x', name='x', parent=f_root)]
    fs = [File(id=fid, name=(f'https://img/{i}/full.jpg' if iiif else f'n{i}.jpg'),
               folder_id=f_sub if i % 2 else f_root, sha1=NEW[i], width=640 + i, height=480, format='jpeg',
               created_at=datetime(2024, 5, 3, 14, 0, 7, 250000) if not iiif else None)
          for i, fid in enumerate(files)]
    ins = [Instance(id=iid, file_id=fid, sha1=NEW[i]) for i, (iid, fid) in enumerate(zip(insts, files))]
    c = api.w.add_structural([src], folders, fs, ins, author=author)
    return c, sid, f_root, f_sub, list(files), list(insts)


def test_a_v2_import_is_one_commit_with_d21_naming(api):
    c, sid, f_root, f_sub, files, insts = v2_import(api)
    assert c.source == 'import'
    src = api.a.get_file_sources(id=sid)[0]
    assert src.root_url == '/data/new' and src.metadata == {'a': 1}      # from its root folder
    folders = {f.id: f for f in api.a.get_folders(source_id=sid)}
    assert api.conn.execute("SELECT name FROM folders WHERE id = ?", (f_root,)).fetchone()[0] == ''
    assert folders[f_root].path == '/data/new' and folders[f_sub].path == '/data/new/x'
    f = api.a.get_files(id=files[0])[0]
    assert (f.sha1, f.width, f.height, f.format) == (NEW[0], 640, 480, 'jpeg')
    assert f.created_at == datetime(2024, 5, 3, 14, 0, 7, 250000)        # round trips
    assert [(i.id, i.file_id, i.sha1) for i in api.a.get_instances(id=insts)] == \
        [(i, fid, NEW[k]) for k, (i, fid) in enumerate(zip(insts, files))]
    assert api.conn.execute("SELECT key FROM instances WHERE id = ?", (insts[0],)).fetchone()[0] == str(insts[0])
    # undo takes the whole import away, redo brings it back
    assert api.w.undo(None).id == c.id
    assert api.a.get_instances(id=insts) == [] and api.a.get_files(id=files) == []
    api.w.redo(None)
    assert len(api.a.get_instances(id=insts)) == 3


def test_a_second_root_in_one_source_is_refused(api):
    _c, sid, *_ = v2_import(api)
    (fid,) = api.w.allocate('folders', 1)
    with pytest.raises(ConflictError):
        api.w.add_structural(folders=[Folder(id=fid, source_id=sid, path='/elsewhere', name='e', parent=None)])


def test_iiif_names_and_unique_sibling_labels(api):
    c, sid, f_root, f_sub, files, insts = v2_import(api, root='https://ex.org/manifest.json', iiif=True)
    assert api.a.get_file_sources(id=sid)[0].root_url == 'https://ex.org/manifest.json'
    assert api.a.get_folders(id=f_root)[0].name == 'manifest'           # the source's name
    assert api.a.resolve_image_ref(api.a.reader.content_ids([NEW[0]])[NEW[0]]) == {'kind': 'iiif', 'url': 'https://img/0/full.jpg', 'source_id': sid}
    a, b = api.w.allocate('folders', 2)
    api.w.add_structural(folders=[Folder(id=a, source_id=sid, path='u1', name='x', parent=f_root),
                                  Folder(id=b, source_id=sid, path='u2', name='x', parent=f_root)])
    names = {f.id: f.name for f in api.a.get_folders(source_id=sid)}
    assert (names[f_sub], names[a], names[b]) == ('x', 'x (2)', 'x (3)')


def test_upsert_commit_with_structure_and_values_is_one_commit(api):
    (iid,) = api.w.allocate('instances', 1)
    c = api.w.apply_upsert_commit('import', UpsertCommit(
        instances={iid: Instance(id=iid, file_id=0, sha1=SHA[0])},             # a clone, v2 file_id 0
        instance_values={api.P['text']: [InstanceValue(property_id=api.P['text'], instance_id=iid, value='c')]}))
    assert api.a.get_instances(id=iid)[0].file_id is None
    assert api.a.instance_values([iid], [api.P['text']]) == {iid: {api.P['text']: 'c'}}
    assert len(api.a.get_commits(limit=1)) == 1 and c is not None


def test_deletes_are_undoable_commits(api):
    _c, sid, f_root, f_sub, files, insts = v2_import(api, author='alice')
    cid = api.a.reader.content_ids(NEW[:3])
    set_values(api, iv=[(api.P['num'], insts[1], 5)], sv=[(api.P['date'], NEW[1], '2024-01-01T00:00:00.000Z')])
    # delete folder: one undoable commit for its files and folders; the content left with no
    # file goes too, and the instance that showed only it
    got = api.w.delete_folders([f_sub], author='alice')
    # the commit id lets Project put the delete in an import's group
    assert got == {'deleted_content_ids': [cid[NEW[1]]], 'commit_id': got['commit_id']}
    assert api.a.get_commit_by_id(got['commit_id']).author == 'alice'
    assert api.a.get_instances(id=insts[1]) == []
    api.w.undo('alice')
    assert [i.id for i in api.a.get_instances(id=insts[1])] == [insts[1]]
    assert api.a.instance_values([insts[1]], [api.P['num']]) == {insts[1]: {api.P['num']: 5}}
    assert api.a.get_sha1_values(sha1=NEW[1], property_id=api.P['date'])[0].value == '2024-01-01T00:00:00.000Z'
    api.w.redo('alice')
    assert api.a.get_instances(id=insts[1]) == []
    api.w.undo('alice')
    # delete files: the content left with no file goes, and its instance
    got = api.w.delete_files([files[0]], author='alice')
    assert got == {'deleted_content_ids': [cid[NEW[0]]], 'commit_id': got['commit_id']}
    assert api.a.get_instances(id=insts[0]) == []
    api.w.undo('alice')
    # delete instances: /commit/delete answers reload; undone by the author's undo
    assert api.w.delete({'empty_instances': [1]}, author='alice') == {'ok': True, 'reload': True}
    assert api.a.get_instances(id=1) == []
    api.w.undo('alice')
    assert [i.id for i in api.a.get_instances(id=1)] == [1]
    # delete a source: its folders and files, their contents and instances, undoable
    got = api.w.delete_file_sources([sid], author='alice')
    assert got['deleted_content_ids'] == sorted(cid.values())
    assert api.a.get_file_sources(id=sid) == [] and api.a.get_instances(id=insts) == []
    api.w.undo('alice')
    assert [s.id for s in api.a.get_file_sources(id=sid)] == [sid]
    assert len(api.a.get_instances(id=insts)) == len(insts)
    # DeleteCommit with structural parts
    api.w.apply_delete_commit('ui', DeleteCommit(instances={2}, properties={api.P['cb']}))
    assert api.a.get_instances(id=2) == [] and api.P['cb'] not in {p.id for p in api.a.get_properties()}


def test_one_delete_action_is_one_undo_step(api):
    """Instances and schema rows deleted by one request are one commit: one undo brings back
    all of them (`/commit/delete`, `DeleteCommit`)."""
    def alice_commits():
        return [r[0] for r in api.conn.execute("SELECT id FROM commits WHERE author = 'alice'")]

    set_values(api, iv=[(api.P['num'], 1, 3)])
    before = alice_commits()
    assert api.w.delete({'empty_instances': [1], 'empty_properties': [api.P['text']],
                         'empty_tags': [api.T['m1']]}, author='alice') == {'ok': True, 'reload': True}
    assert len(alice_commits()) == len(before) + 1
    api.w.apply_delete_commit('ui', DeleteCommit(instances={2}, properties={api.P['cb']}), author='alice')
    assert len(alice_commits()) == len(before) + 2
    api.w.undo('alice')
    assert [i.id for i in api.a.get_instances(id=2)] == [2]
    assert api.P['cb'] in {p.id for p in api.a.get_properties()}
    api.w.undo('alice')
    assert [i.id for i in api.a.get_instances(id=1)] == [1]
    assert api.a.instance_values([1], [api.P['num']]) == {1: {api.P['num']: 3}}
    assert {api.P['text']} <= {p.id for p in api.a.get_properties()}
    assert api.T['m1'] in {t.id for t in api.a.get_tags()}
    assert replay(api.conn) == result_rows(api.conn)


def test_the_delta_names_deleted_instances(api):
    s = api.a.reader.sequence()
    api.w.delete_instances([1], author='alice')
    assert api.a.delta_result(s).chunk.empty_instances == [1]
    s2 = api.a.reader.sequence()
    api.w.undo('alice')
    chunk = api.a.delta_result(s2).chunk
    assert chunk.empty_instances is None and [i.id for i in chunk.instances] == [1]


def test_instances_in_an_upsert_body_are_refused(api):
    from panoptic_datadb.adapter_writes import StructuralWriteError
    with pytest.raises(StructuralWriteError):
        api.w.upsert({'instances': [{'id': 9}]})


def test_delta_floor(api):
    set_values(api, iv=[(api.P['num'], 1, 1)])
    set_values(api, iv=[(api.P['num'], 1, None)])
    seq = api.a.reader.sequence()
    floor = DeltaFloor()
    assert floor.erase_seen(api.conn) == 0                  # no front known: nothing dropped
    floor.caught_up('front-a', seq)
    floor.caught_up('front-b', seq - 1)
    assert floor.erase_seen(api.conn) == 0                  # front-b has not seen the delete yet
    r = Reader(api.conn)
    assert not r.stale(seq - 1)
    floor.caught_up('front-b', seq)
    assert floor.erase_seen(api.conn) == 1
    assert r.stale(seq - 1) and not r.stale(seq)   # a front behind must reload
