"""Creating a project in a folder that holds files, and deleting only what Panoptic wrote."""
import sys
from pathlib import Path

import pytest

from panoptic.core.panoptic import panoptic as panoptic_module
from panoptic.core.panoptic.panoptic import Panoptic
from panoptic.core.project import project_files
from panoptic.core.project.project_conns import create_databases
from panoptic.core.file_source.local_reader import LocalFileSourceReader
from panoptic.core.project.project import create_project

IMAGES = Path(__file__).parent / 'data' / 'images'


@pytest.fixture
def panoptic(tmp_path):
    with Panoptic(tmp_path / 'app' / 'panoptic.db') as p:
        yield p


def _write(path: Path, data: bytes = b'x') -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def test_delete_keeps_the_files_of_the_user(panoptic, tmp_path):
    folder = tmp_path / 'photos'
    mine = [_write(folder / n) for n in (
        'holiday.png', 'data.csv', 'my.db', 'sub/data.db', 'atlas/map.png', 'imports/list.csv',
        'exports/mine/notes.txt', 'exports/mine/data.csv', 'atlas/0_0.png')]
    key = panoptic.create_project('P', folder)
    owned = [_write(folder / n) for n in (
        'data.db.backup-20260921-204105', 'data.db.migration-20260921-204105.json',
        f'imports/{"a" * 32}/x.csv', 'exports/run/data.csv', 'exports/run/images/a.png',
        'exports/run/.DS_Store', 'plugin_data/ml/model.bin', 'media.db-wal')]
    panoptic.delete_project(key, delete_files=True)
    assert [p for p in mine if not p.exists()] == []
    assert [p for p in owned if p.exists()] == []
    assert sorted(p.relative_to(folder) for p in folder.rglob('*') if p.is_file()) == \
        sorted(p.relative_to(folder) for p in mine)


def test_delete_a_used_project_removes_the_folder(panoptic, tmp_path):
    folder = tmp_path / 'p'
    key = panoptic.create_project('P', folder)
    project = panoptic.load_project(key)
    project.task_manager.add_task(project.import_task(LocalFileSourceReader(project, str(IMAGES)))).wait()
    project.exporter.export(name='x', level='content', copy_images=True)
    _write(folder / '.DS_Store')
    panoptic.delete_project(key, delete_files=True)
    assert not folder.exists()
    assert len(list(IMAGES.rglob('*.png'))) == 10
    panoptic.create_project('again', folder)


@pytest.mark.skipif(sys.platform == 'win32', reason='links need rights on Windows')
def test_delete_does_not_follow_links(panoptic, tmp_path):
    outside = _write(tmp_path / 'outside' / 'model.bin')
    folder = tmp_path / 'p'
    key = panoptic.create_project('P', folder)
    (folder / 'plugin_data').symlink_to(outside.parent, target_is_directory=True)
    panoptic.delete_project(key, delete_files=True)
    assert outside.exists()


def test_delete_when_the_folder_is_gone(panoptic, tmp_path):
    folder = tmp_path / 'p'
    key = panoptic.create_project('P', folder)
    folder.rename(tmp_path / 'moved')
    panoptic.delete_project(key, delete_files=True)
    assert panoptic.projects() == []


def test_create_in_a_folder_with_files(panoptic, tmp_path):
    photo = _write(tmp_path / 'photos' / 'a.png')
    panoptic.create_project('P', photo.parent)
    assert photo.exists() and (photo.parent / 'project.db').exists()


def test_create_refuses_a_folder_that_holds_a_project(panoptic, tmp_path):
    folder = tmp_path / 'p'
    create_project(folder, 'first')
    with pytest.raises(ValueError, match='already holds a project'):
        panoptic.create_project('second', folder)
    key = panoptic.import_project(folder)
    assert [(p.id, p.name) for p in panoptic.projects()] == [(key, 'first')]


def test_create_refuses_a_file(panoptic, tmp_path):
    with pytest.raises(ValueError, match='not a folder'):
        panoptic.create_project('P', _write(tmp_path / 'file'))


def test_failed_creation_can_be_tried_again(panoptic, tmp_path, monkeypatch):
    photo = _write(tmp_path / 'p' / 'a.png')
    with monkeypatch.context() as m:
        def fail(folder, name):
            create_databases(folder, name)
            raise RuntimeError('boom')
        m.setattr(panoptic_module, 'create_project', fail)
        with pytest.raises(RuntimeError):
            panoptic.create_project('P', photo.parent)
    assert project_files.held_databases(photo.parent) == [] and photo.exists()
    panoptic.create_project('P', photo.parent)
