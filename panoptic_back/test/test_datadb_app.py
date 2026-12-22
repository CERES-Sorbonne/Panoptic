"""The app on data.db: open and migration, new projects, file
sources per root, import and plugin-call groups, observed sizes, undo
conflicts, dead-cell erase, CSV cell checks, plugin dates."""
import hashlib
import shutil
import sqlite3
from datetime import date, datetime
from pathlib import Path

import pytest
from instance_helpers import add_instance_per_path

from panoptic.core.databases.data.models import (
    DataCommit, FileSource, InstanceValue, UpsertCommit,
)
from panoptic.core.databases.datadb import migrate as datadb_migrate
from panoptic_datadb.errors import ConflictError
from panoptic.core.databases.datadb.migrate_source import KIND_CURRENT, detect
from panoptic.core.file_source.base import FolderNode, import_folder_tree
from panoptic.core.project.project import Project
from panoptic.core.project.write_group import write_group

DATA = Path(__file__).parent / 'data'
IMAGES = DATA / 'images'
V2 = DATA / 'datadb' / 'v2'


def _start(folder) -> Project:
    p = Project(Path(folder))
    p.start()
    return p


@pytest.fixture
def project(tmp_path):
    p = _start(tmp_path / 'proj')
    yield p
    p.close()


_SOURCE_IMAGES = {f.name: f for f in IMAGES.rglob('number_*.png')}


def _image(name: str) -> Path:
    return _SOURCE_IMAGES[name]


def _tree(root: Path, layout: dict[str, list[str]]) -> Path:
    """Copy images of test/data/images into `root`: {relative folder: [image names]}."""
    for rel, names in layout.items():
        d = root / rel
        d.mkdir(parents=True, exist_ok=True)
        for n in names:
            shutil.copy(_image(n), d / n)
    return root


def _sha1(path: Path) -> str:
    return hashlib.sha1(path.read_bytes()).hexdigest()


# ---------------------------------------------------------------------------------------------
# open, migration, new project

def test_new_project_is_current_layout_with_one_system_commit(project):
    assert detect(project.data_db_path)[0] == KIND_CURRENT
    assert project.migration is None
    commits = project.get_commits()
    assert [c.source for c in commits] == ['system']
    sources = project.get_file_sources()
    assert [(s.dtype, s.root_url) for s in sources] == [('local', None)]


def test_open_migrates_a_v2_project(tmp_path):
    folder = tmp_path / 'p'
    shutil.copytree(V2 / 'full', folder)
    src = sqlite3.connect(folder / 'data.db')
    n_instances = src.execute("SELECT COUNT(*) FROM instances").fetchone()[0]
    src.close()

    p = _start(folder)
    try:
        assert detect(folder / 'data.db')[0] == KIND_CURRENT
        m = p.migration
        assert m and Path(m['backup']).is_file() and Path(m['report']).is_file()
        assert m['source_kind'] == 'v2'
        assert len(p.get_instances()) == n_instances
    finally:
        p.close()
    # the next open has nothing to migrate
    p = _start(folder)
    try:
        assert p.migration is None
    finally:
        p.close()


def test_failed_migration_does_not_open_and_leaves_the_file(tmp_path, monkeypatch):
    folder = tmp_path / 'p'
    shutil.copytree(V2 / 'full', folder)
    before = (folder / 'data.db').read_bytes()

    def refuse(_builder):
        raise datadb_migrate.MigrationError('check failed (test)')
    monkeypatch.setattr(datadb_migrate, 'check_state', refuse)
    p = Project(folder)
    with pytest.raises(datadb_migrate.MigrationError):
        p.start()
    p.close()
    assert (folder / 'data.db').read_bytes() == before
    assert not list(folder.glob('data.db.backup-*')) and not list(folder.glob('data.db.migrating*'))


# ---------------------------------------------------------------------------------------------
# file sources: one per root, sizes, one group per import

def test_one_local_source_per_root(project, tmp_path):
    x = _tree(tmp_path / 'x', {'a': ['number_1.png'], 'a/sub': ['number_2.png']})
    y = _tree(tmp_path / 'y', {'.': ['number_3.png']})

    project.import_folder(str(x / 'a' / 'sub')).wait()   # the empty default source takes it
    project.import_folder(str(y)).wait()                 # another root: a new source
    project.import_folder(str(x / 'a')).wait()           # holds the first root: a new source...
    sources = {s.root_url: s for s in project.get_file_sources()}
    assert set(sources) == {str(x / 'a' / 'sub'), str(y), str(x / 'a')}
    assert sources[str(x / 'a' / 'sub')].id == 1        # the default source of the project
    # ... which leaves the subtree another source owns to it
    files = project.get_files()
    assert sorted(f.name for f in files) == ['number_1.png', 'number_2.png', 'number_3.png']
    paths = project._data_reader
    with paths() as r:
        full = sorted(r.file_system_values('path', [f.id for f in files]).values())
    assert full == sorted([str(x / 'a' / 'number_1.png'), str(x / 'a' / 'sub' / 'number_2.png'),
                           str(y / 'number_3.png')])

    # a folder inside a source's root reuses that source, with the folders in between
    z = _tree(tmp_path / 'z', {'deep/er': ['number_4.png']})
    project.import_folder(str(z)).wait()
    n_sources = len(project.get_file_sources())
    project.import_folder(str(z / 'deep' / 'er')).wait()   # already imported: nothing new
    assert len(project.get_file_sources()) == n_sources
    assert len([f for f in project.get_files() if f.name == 'number_4.png']) == 1


def test_import_is_one_group_with_observed_sizes(project, tmp_path):
    root = _tree(tmp_path / 'imgs', {'.': ['number_1.png', 'number_2.png'], 'b': ['number_3.png']})
    project.import_folder(str(root)).wait()
    imports = [c for c in project.get_commits() if c.source != 'system']
    assert imports and len({c.group_id for c in imports}) == 1

    with project._data_reader() as r:
        rows = r.conn.execute(
            "SELECT f.name, f.size, i.size FROM files f JOIN contents i ON i.id = f.content_id").fetchall()
    sizes = {name: (fsize, isize) for name, fsize, isize in rows}
    for name in ('number_1.png', 'number_2.png', 'number_3.png'):
        disk = _image(name).stat().st_size
        assert sizes[name] == (disk, disk)
    # width / height / format are image system values, shown on the files as before
    f = next(f for f in project.get_files() if f.name == 'number_1.png')
    assert f.width and f.height and f.format == 'png'


def _resync(project, root):
    source = next(s for s in project.get_file_sources() if s.root_url == str(root))
    for task in project.resync_file_source(source.id):
        task.wait()
    return next(s for s in project.get_file_sources() if s.id == source.id)


def _status(project, table, row_id):
    with project._data_reader() as r:
        return r.conn.execute(f"SELECT status, deleted FROM {table} WHERE id = ?", (row_id,)).fetchone()


def _log_rows(project):
    with project._data_reader() as r:
        # files and folders only: the sync status is a logged field of the source
        return r.conn.execute("SELECT COUNT(*) FROM entity_log WHERE table_id IN (11, 12)").fetchone()[0]


def test_resync_marks_files_gone_from_disk_missing(project, tmp_path):
    """A resync never deletes: the file gone from disk stays, marked missing (`status` 1),
    and so does its instance."""
    root = _tree(tmp_path / 'imgs', {'.': ['number_1.png', 'number_2.png']})
    project.import_folder(str(root)).wait()
    add_instance_per_path(project)          # a scan creates no instance
    gone = next(f for f in project.get_files() if f.name == 'number_2.png')
    (root / 'number_2.png').unlink()
    source = _resync(project, root)
    assert sorted(f.name for f in project.get_files()) == ['number_1.png', 'number_2.png']
    assert _status(project, 'files', gone.id) == (1, 0)
    assert len(project.get_instances()) == 2
    assert source.sync_status['removed_count'] == 1


def test_file_moved_on_disk_keeps_its_picture(project, tmp_path):
    """A file moved to another folder: the old path stays (missing), the picture stays alive
    and the new path references it, with its values."""
    root = _tree(tmp_path / 'imgs', {'a': ['number_1.png'], 'b': ['number_2.png']})
    project.import_folder(str(root)).wait()
    old = next(f for f in project.get_files() if f.name == 'number_1.png')
    with project._data_reader() as r:
        cid = r.conn.execute("SELECT content_id FROM files WHERE id = ?", (old.id,)).fetchone()[0]
    shutil.move(str(root / 'a' / 'number_1.png'), str(root / 'b' / 'number_1.png'))
    _resync(project, root)
    moved = [f for f in project.get_files() if f.name == 'number_1.png' and f.id != old.id]
    assert len(moved) == 1
    with project._data_reader() as r:
        assert r.conn.execute("SELECT content_id FROM files WHERE id = ?", (moved[0].id,)).fetchone()[0] == cid
        assert r.conn.execute("SELECT deleted FROM contents WHERE id = ?", (cid,)).fetchone()[0] == 0
    assert _status(project, 'files', old.id) == (1, 0)


def test_file_back_on_disk_is_present_again(project, tmp_path):
    """Missing, then back: the same row is present again, no new row, no commit."""
    root = _tree(tmp_path / 'imgs', {'.': ['number_1.png', 'number_2.png']})
    project.import_folder(str(root)).wait()
    f = next(f for f in project.get_files() if f.name == 'number_2.png')
    keep = tmp_path / 'keep.png'
    shutil.move(str(root / 'number_2.png'), str(keep))
    _resync(project, root)
    assert _status(project, 'files', f.id) == (1, 0)
    log = _log_rows(project)
    shutil.move(str(keep), str(root / 'number_2.png'))
    _resync(project, root)
    assert _status(project, 'files', f.id) == (0, 0)
    assert [x.id for x in project.get_files() if x.name == 'number_2.png'] == [f.id]
    assert _log_rows(project) == log


def test_folder_back_on_disk_is_present_again(project, tmp_path):
    root = _tree(tmp_path / 'imgs', {'sub': ['number_1.png'], 'other': ['number_2.png']})
    project.import_folder(str(root)).wait()
    sub = next(f for f in project.get_folders() if f.name == 'sub')
    shutil.move(str(root / 'sub'), str(tmp_path / 'sub'))
    _resync(project, root)
    assert _status(project, 'folders', sub.id) == (1, 0)
    log = _log_rows(project)
    shutil.move(str(tmp_path / 'sub'), str(root / 'sub'))
    _resync(project, root)
    assert _status(project, 'folders', sub.id) == (0, 0)
    assert [f.id for f in project.get_folders() if f.name == 'sub'] == [sub.id]
    assert _log_rows(project) == log


def test_resync_never_creates_a_second_row_for_a_known_path(project, tmp_path):
    root = _tree(tmp_path / 'imgs', {'.': ['number_1.png', 'number_2.png']})
    project.import_folder(str(root)).wait()
    ids = sorted(f.id for f in project.get_files())
    for _ in range(2):
        _resync(project, root)
    assert sorted(f.id for f in project.get_files()) == ids


def test_iiif_tree_matches_repeated_labels(project):
    sid = project.allocate_file_sources(1)
    commit = UpsertCommit()
    commit.file_sources[sid] = FileSource(id=sid, dtype='iiif', name='m', root_url='https://h/m')
    project.apply_upsert_commit('iiif_import', commit)
    nodes = [FolderNode('https://h/m', 'Root', None),
             FolderNode('https://h/c1', 'Vol', 'https://h/m'),
             FolderNode('https://h/c2', 'Vol', 'https://h/m'),
             FolderNode('https://h/c2/x', 'Part', 'https://h/c2')]
    first = import_folder_tree(project, sid, nodes, 'iiif_import')
    names = {f.id: f.name for f in project.get_folders(source_id=sid)}
    assert names[first['https://h/c1']] == 'Vol' and names[first['https://h/c2']] == 'Vol (2)'
    assert import_folder_tree(project, sid, nodes, 'iiif_import') == first   # a resync: same ids
    assert len(project.get_folders(source_id=sid)) == 4


# ---------------------------------------------------------------------------------------------
# plugin calls, dates

def _instances(project, tmp_path, n=2) -> list[int]:
    names = [f'number_{i}.png' for i in range(1, n + 1)]
    project.import_folder(str(_tree(tmp_path / 'imgs', {'.': names}))).wait()
    add_instance_per_path(project)          # a scan creates no instance
    return sorted(i.id for i in project.get_instances())


def test_plugin_action_call_is_one_group(project, tmp_path):
    ids = _instances(project, tmp_path)
    iface = project.make_plugin_interface('plugin')
    done = []

    def label(ctx):
        """Label the instances."""
        prop = iface.add_property('label', 'text', 'id')
        iface.set_instance_values(prop.id, {i: 'x' for i in ctx.instance_ids})
        done.append(prop.id)

    iface.register_action(label)
    from panoptic.models.action_models import ActionContext
    project.action.call('plugin.label', ActionContext(instance_ids=ids))
    commits = [c for c in project.get_commits() if c.source == 'plugin:plugin']
    assert len(commits) == 2 and len({c.group_id for c in commits}) == 1
    # outside a call, each write is its own group
    iface.set_instance_values(done[0], {ids[0]: 'y'})
    commits = [c for c in project.get_commits() if c.source == 'plugin:plugin']
    assert len({c.group_id for c in commits}) == 2


def test_plugin_task_outside_a_call_is_one_group(project, tmp_path):
    """Step 7 open point (7b): a task queued outside an action call is its own unit."""
    from panoptic.core.task.task import Task
    ids = _instances(project, tmp_path)
    iface = project.make_plugin_interface('plugin')
    prop = iface.add_property('label', 'text', 'id')

    class Label(Task):
        def start(self):
            for v in ('a', 'b'):
                iface.set_instance_values(prop.id, {i: v for i in ids})

    iface.add_task(Label()).wait()
    iface.add_task(Label()).wait()
    commits = sorted((c for c in project.get_commits() if c.source == 'plugin:plugin'), key=lambda c: c.id)[1:]
    groups = [c.group_id for c in commits]   # after add_property
    assert len(groups) == 4 and groups[0] == groups[1] != groups[2] == groups[3]


def test_plugin_dates_are_api_strings(project, tmp_path):
    ids = _instances(project, tmp_path)
    iface = project.make_plugin_interface('plugin')
    prop = iface.add_property('when', 'date', 'id')
    iface.set_instance_values(prop.id, {ids[0]: datetime(2024, 5, 3, 14, 0, 7, 250000),
                                        ids[1]: date(2023, 1, 2)})
    values = {v.instance_id: v.value for v in iface.get_instance_values(property_id=prop.id)}
    assert values == {ids[0]: '2024-05-03T14:00:07.250Z', ids[1]: '2023-01-02T00:00:00.000Z'}


# ---------------------------------------------------------------------------------------------
# undo conflicts, dead cells, CSV checks

def test_reimport_leaves_out_a_folder_whose_delete_undo_can_revert(project, tmp_path):
    """A deleted folder keeps its place while undo can bring it back: a re-import leaves it
    out (and its files), and the undo then brings it back without a conflict."""
    root = _tree(tmp_path / 'imgs', {'sub': ['number_1.png'], 'other': ['number_2.png']})
    project.import_folder(str(root)).wait()
    sub = next(f for f in project.get_folders() if f.name == 'sub')
    n_files = len(project.get_files())
    project.delete_folders([sub.id], author='u1')
    project.import_folder(str(root)).wait()              # 'sub' is still on disk
    assert [f for f in project.get_folders() if f.name == 'sub'] == []
    assert len(project.get_files()) == n_files - 1
    project.undo(author='u1')
    assert [f.id for f in project.get_folders() if f.name == 'sub'] == [sub.id]
    assert len(project.get_files()) == n_files


def test_reimport_leaves_out_a_file_whose_delete_undo_can_revert(project, tmp_path):
    root = _tree(tmp_path / 'imgs', {'sub': ['number_1.png', 'number_2.png']})
    project.import_folder(str(root)).wait()
    f = next(f for f in project.get_files() if f.name == 'number_1.png')
    project.delete_files([f.id], author='u1')
    project.import_folder(str(root)).wait()
    assert [x.id for x in project.get_files() if x.name == 'number_1.png'] == []
    source = next(s for s in project.get_file_sources())
    assert source.sync_status['skipped_count'] == 1
    project.undo(author='u1')
    assert [x.id for x in project.get_files() if x.name == 'number_1.png'] == [f.id]


def test_reimport_after_compaction_still_leaves_out_a_deleted_file(project, tmp_path):
    """Past a compaction the delete can no longer be undone: the dead file still holds its
    path, so a scan keeps leaving it out."""
    root = _tree(tmp_path / 'imgs', {'sub': ['number_1.png', 'number_2.png']})
    project.import_folder(str(root)).wait()
    f = next(f for f in project.get_files() if f.name == 'number_1.png')
    project.delete_files([f.id], author='u1')
    project.compact(max(c.id for c in project.get_commits()))
    project.import_folder(str(root)).wait()
    assert [x for x in project.get_files() if x.name == 'number_1.png'] == []
    source = next(s for s in project.get_file_sources())
    assert source.sync_status['skipped_count'] == 1


def test_scan_skips_a_picture_deleted_in_panoptic(project, tmp_path):
    """The picture of a deleted file is dead: copied under a new name, a rescan leaves it out
    (no crash), counted in `skipped_count`."""
    root = _tree(tmp_path / 'imgs', {'.': ['number_1.png', 'number_2.png']})
    project.import_folder(str(root)).wait()
    f = next(f for f in project.get_files() if f.name == 'number_1.png')
    project.delete_files([f.id], author='u1')
    shutil.copy(root / 'number_1.png', root / 'copy.png')
    project.import_folder(str(root)).wait()
    assert sorted(x.name for x in project.get_files()) == ['number_2.png']
    source = next(s for s in project.get_file_sources())
    assert source.sync_status['skipped_count'] == 2   # the dead path and the dead picture


def _media_rows(project, content_id):
    """(has an image, has a vector) of the content."""
    return (content_id in project._media.content_ids(), content_id in project._vectors.content_ids())


def test_erase_drops_the_images_and_vectors_of_the_erased_contents(project, tmp_path):
    """An erase is a project action: data.db erases, then media.db and vectors.db drop the
    erased contents, and the `erase_pending` flag is clear again."""
    from panoptic.core.databases.media.models import Image, Vector, VectorType
    import numpy as np
    root = _tree(tmp_path / 'imgs', {'.': ['number_1.png', 'number_2.png']})
    project.import_folder(str(root)).wait()
    with project._data_reader() as r:
        by_name = dict(r.conn.execute("SELECT name, content_id FROM files"))
    gone, kept = by_name['number_1.png'], by_name['number_2.png']
    project._vectors.upsert_vector_type(VectorType(id=1, source='t', params={}))
    project._vectors.upsert_vectors([Vector(1, c, np.ones(2, np.float32)) for c in (gone, kept)])
    project._media.upsert_images([Image(1, c, b'j') for c in (gone, kept)])
    f = next(f for f in project.get_files() if f.name == 'number_1.png')
    project.delete_files([f.id], author='u1')
    assert _media_rows(project, gone) == (True, True)   # a delete keeps them: undo may come
    assert project.erase_deleted() >= 1
    assert _media_rows(project, gone) == (False, False)
    assert _media_rows(project, kept) == (True, True)
    with project._project_db() as db:
        assert db.get_flag('erase_pending') is False


def test_open_after_a_stopped_erase_drops_what_it_left(tmp_path):
    """Stopped after data.db erased but before media.db and vectors.db followed, the flag is
    still set: the next open drops every image and vector of a content data.db does not hold."""
    from panoptic.core.databases.media.models import Image, Vector, VectorType
    import numpy as np
    folder = tmp_path / 'proj'
    p = _start(folder)
    root = _tree(tmp_path / 'imgs', {'.': ['number_1.png']})
    p.import_folder(str(root)).wait()
    with p._data_reader() as r:
        held = r.conn.execute("SELECT content_id FROM files").fetchone()[0]
    orphan = held + 1000
    p._vectors.upsert_vector_type(VectorType(id=1, source='t', params={}))
    p._vectors.upsert_vectors([Vector(1, c, np.ones(2, np.float32)) for c in (held, orphan)])
    p._media.upsert_images([Image(1, c, b'j') for c in (held, orphan)])
    p._set_erase_pending(True)
    p.close()
    p = _start(folder)
    try:
        assert _media_rows(p, orphan) == (False, False)
        assert _media_rows(p, held) == (True, True)
        with p._project_db() as db:
            assert db.get_flag('erase_pending') is False
    finally:
        p.close()


def test_scan_after_erase_imports_again(project, tmp_path):
    """Erased, the file's path and its picture's hash are free: a rescan imports them under
    new ids (the old rows are gone; the counter never goes back)."""
    root = _tree(tmp_path / 'imgs', {'.': ['number_1.png', 'number_2.png']})
    project.import_folder(str(root)).wait()
    f = next(f for f in project.get_files() if f.name == 'number_1.png')
    project.delete_files([f.id], author='u1')
    assert project.erase_deleted() >= 1
    project.import_folder(str(root)).wait()
    again = next(x for x in project.get_files() if x.name == 'number_1.png')
    assert again.id > f.id
    with project._data_reader() as r:
        assert r.conn.execute("SELECT 1 FROM files WHERE id = ?", (f.id,)).fetchone() is None
        assert r.conn.execute("SELECT COUNT(*) FROM contents WHERE deleted = 1").fetchone()[0] == 0


def test_reimport_after_undone_import_skips_until_redo(project, tmp_path):
    """An undone import leaves its pictures dead: importing the folder again imports none of
    them; re-enabling the first import (the timeline) brings it all back."""
    root = _tree(tmp_path / 'imgs', {'.': ['number_1.png', 'number_2.png']})
    project.import_folder(str(root)).wait()
    first = sorted(c.id for c in project.get_commits() if c.source == 'import')
    project.undo()
    assert project.get_files() == []
    project.import_folder(str(root)).wait()
    assert project.get_files() == []
    project.set_commit_active(first[0], True)
    assert sorted(x.name for x in project.get_files()) == ['number_1.png', 'number_2.png']


def test_undo_conflict_is_refused_with_409(project, monkeypatch):
    """A structure the writer refuses on undo answers 409, nothing changes."""
    from fastapi import HTTPException
    from panoptic.routes.project_routes import undo_route

    def refuse(**_kw):
        raise ConflictError('the result would break a unique key')
    monkeypatch.setattr(project, 'undo', refuse)
    with pytest.raises(HTTPException) as e:
        undo_route(project, user_id='u1')
    assert e.value.status_code == 409


def test_dead_cells_erased_below_every_client(project, tmp_path):
    ids = _instances(project, tmp_path)
    prop = project.apply_upsert_commit('ui', _prop_commit(project))
    pid = max(p.id for p in project.get_properties())
    project.apply_commit('ui', DataCommit(instance_values=[
        InstanceValue(property_id=pid, instance_id=ids[0], value='a')]))
    project.apply_commit('ui', DataCommit(instance_values=[
        InstanceValue(property_id=pid, instance_id=ids[0], value=None)]))   # a dead cell
    assert prop is not None

    def dead_cells():
        with project._data_reader() as r:
            return r.conn.execute("SELECT COUNT(*) FROM instance_values WHERE deleted = 1").fetchone()[0]

    assert dead_cells() == 1
    seq = project.get_sequence()
    project.client_caught_up('c2', 0)        # c2 has not seen it yet
    project.client_caught_up('c1', seq)
    assert project.erase_seen_dead_cells() == 0 and dead_cells() == 1
    project.forget_client('c2')              # c2 left
    assert project.erase_seen_dead_cells() == 1 and dead_cells() == 0


def test_dead_cells_erased_at_open(tmp_path):
    """Project open erases every dead cell (dead entity rows stay); a client from before the
    open is behind the horizon and must reload."""
    p = _start(tmp_path / 'proj')
    try:
        ids = _instances(p, tmp_path)
        p.apply_upsert_commit('ui', _prop_commit(p))
        pid = max(x.id for x in p.get_properties())
        p.apply_commit('ui', DataCommit(instance_values=[
            InstanceValue(property_id=pid, instance_id=ids[0], value='a')]))
        before = p.get_sequence()
        p.apply_commit('ui', DataCommit(instance_values=[
            InstanceValue(property_id=pid, instance_id=ids[0], value=None)]))
        with p._data_reader() as r:
            assert r.conn.execute("SELECT COUNT(*) FROM instance_values WHERE deleted = 1").fetchone()[0] == 1
    finally:
        p.close()
    p = _start(tmp_path / 'proj')
    try:
        with p._data_reader() as r:
            assert r.conn.execute("SELECT COUNT(*) FROM instance_values WHERE deleted = 1").fetchone()[0] == 0
        with p._data_reader() as r:
            assert r.reader.stale(before)
            assert not r.reader.stale(p.get_sequence())
    finally:
        p.close()


def _prop_commit(project):
    from panoptic.core.databases.data.models import Property
    pid = project.allocate_properties(1)
    c = UpsertCommit()
    c.properties[pid] = Property(id=pid, dtype='text', mode='id', name='note', access='write',
                                 tag_list_id=None, operation=1)
    return c


def test_csv_import_counts_bad_date_cells(project, tmp_path):
    root = _tree(tmp_path / 'imgs', {'.': ['number_1.png', 'number_2.png']})
    project.import_folder(str(root)).wait()
    csv = tmp_path / 'dates.csv'
    csv.write_text('path;When[date]\n'
                   f'{root / "number_1.png"};2024-01-02\n'
                   f'{root / "number_2.png"};02/01/2024\n', encoding='utf-8')
    project.importer.parse_headers(str(csv))
    project.importer.verify_mapping(relative=False)
    job = project.importer._take_import(None, None)
    results = list(job.run())
    assert results[-1] == (2, 1)            # 2 rows, 1 cell refused (rule 9)
    pid = next(p.id for p in project.get_properties() if p.name == 'When')
    values = [v.value for v in project.get_sha1_values(property_id=pid)] + \
             [v.value for v in project.get_instance_values(property_id=pid)]
    assert values == ['2024-01-02T00:00:00.000Z']
    commits = [c for c in project.get_commits() if c.source == 'import']
    csv_commits = commits[:2]   # newest first: properties, values
    assert len({c.group_id for c in csv_commits}) == 1


def test_integrity_check_queued_only_after_an_unclean_close(tmp_path, monkeypatch):
    """Open never runs quick_check. A clean close stamps data.db; with no stamp (a crash) or a
    changed file, the open queues the check as a background task."""
    import panoptic.core.project.project as project_module
    checks, queued = [], []
    real_open = project_module.open_data_db

    def spy(path, *args, check=False, **kwargs):
        checks.append(check)
        return real_open(path, *args, check=check, **kwargs)
    monkeypatch.setattr(project_module, 'open_data_db', spy)

    def open_close(crash=False):
        checks.clear()
        p = _start(tmp_path / 'proj')
        queued.append(p._unclean_close)   # start() queues IntegrityCheckTask on it
        if not crash:
            p.close()
        assert True not in checks
        return queued[-1]

    assert open_close() is True                      # new project: never stamped
    assert (tmp_path / 'proj' / 'data.db.sound').exists()
    assert open_close() is False                     # unchanged since the clean close
    assert open_close(crash=True) is False           # opening removes the stamp...
    assert open_close() is True                      # ...so after a crash the check is queued
    (tmp_path / 'proj' / 'data.db.sound').write_text('[1, 2, null, null]')   # a file changed since
    assert open_close() is True


def test_integrity_check_finds_damage(tmp_path):
    """check_integrity reports nothing on a sound file and the damage of a broken index."""
    import sqlite3
    from panoptic.core.databases.datadb.integrity import check_integrity
    p = _start(tmp_path / 'proj')
    p.close()
    conn = sqlite3.connect(tmp_path / 'proj' / 'data.db')
    fractions = []
    assert check_integrity(conn, lambda t, f: fractions.append(f)) == []
    assert fractions[-1] == 1.0 and fractions == sorted(fractions)
    rootpage = conn.execute("SELECT rootpage FROM sqlite_schema WHERE type = 'index' "
                            "AND sql IS NOT NULL LIMIT 1").fetchone()[0]
    conn.close()
    path = tmp_path / 'proj' / 'data.db'
    page = 8192
    data = bytearray(path.read_bytes())
    data[(rootpage - 1) * page:(rootpage - 1) * page + 16] = b'\xff' * 16   # garble the index root
    path.write_bytes(bytes(data))
    conn = sqlite3.connect(path)
    assert check_integrity(conn) != []
