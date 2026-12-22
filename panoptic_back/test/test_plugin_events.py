"""Plugin events of a real project: folder delete. The params a plugin reads at start, and a
plugin disabled while it loads."""
import sys
import textwrap
import threading
import time
from enum import Enum
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel

from panoptic.core.databases.data.models import DeleteCommit
from panoptic.core.databases.panoptic.models import PluginKey
from panoptic.core.plugin.plugin import APlugin
from panoptic.core.project.project import Project
from panoptic.routes import project_routes

IMAGES = Path(__file__).parent / 'data' / 'images'


@pytest.fixture
def project(tmp_path):
    p = Project(tmp_path / 'proj')
    p.start()
    p.import_folder(str(IMAGES)).wait()
    yield p
    p.close()


@pytest.fixture
def iface(project):
    return project.make_plugin_interface('plugin')


def _wait_events(project):
    end = time.monotonic() + 10
    while time.monotonic() < end:
        if all(s.finished for s in project.get_task_states()):
            return
        time.sleep(0.01)
    raise AssertionError('tasks still running')


def _root(project):
    return next(f for f in project.get_folders() if f.parent is None)


def test_folder_delete_tells_the_deleted_folders(project, iface):
    got = []
    # the delete is committed when plugins hear of it
    iface.on_folder_delete(lambda folders: got.append((folders, project.get_folders())))
    everything = project.get_folders()
    root = _root(project)
    child = next(f for f in everything if f.parent == root.id)

    app = FastAPI()
    app.include_router(project_routes.project_router)
    app.dependency_overrides[project_routes._dep] = lambda: project
    r = TestClient(app).delete('/projects/p/folder', params={'folder_id': child.id})
    assert r.status_code == 200, r.text
    _wait_events(project)
    assert got == [([child], [f for f in everything if f.id != child.id])]

    # its undo and redo tell nothing
    project.undo()
    project.redo()
    project.undo()
    _wait_events(project)
    assert len(got) == 1

    # subfolders are told too
    project.delete_folders([root.id])
    _wait_events(project)
    assert sorted(f.id for f in got[1][0]) == sorted(f.id for f in everything)
    assert all(f.path for f in got[1][0]) and got[1][1] == []

    # nothing deleted: no event
    project.delete_folders([root.id])
    _wait_events(project)
    assert len(got) == 2


@pytest.mark.parametrize('delete', [
    lambda p, root: p.delete_file_sources([root.source_id]),
    lambda p, root: p.apply_delete_commit('ui', DeleteCommit(folders={root.id})),
    lambda p, root: p.apply_delete_commit('ui', DeleteCommit(file_sources={root.source_id})),
])
def test_every_delete_of_folders_tells_it(project, iface, delete):
    got = []
    iface.on_folder_delete(got.append)
    ids = sorted(f.id for f in project.get_folders())
    delete(project, _root(project))
    _wait_events(project)
    assert [sorted(f.id for f in folders) for folders in got] == [ids]


def test_a_failing_plugin_does_not_break_the_delete(project, iface):
    got = []

    def fail(folders):
        raise RuntimeError('broken plugin')
    iface.on_folder_delete(fail)
    project.make_plugin_interface('other').on_folder_delete(got.append)
    project.delete_folders([_root(project).id])
    _wait_events(project)
    assert project.get_folders() == [] and len(got) == 1


def test_folder_delete_does_not_wait_and_keeps_its_own_undo_step(project, iface):
    go, note = threading.Event(), iface.ensure_property('note', 'Note', 'text', mode='sha1')
    sha1 = next(iter(iface.file_sha1s().values()))

    def slow(folders):
        assert go.wait(10)
        iface.set_sha1_values(note.id, {sha1: 'x'})
    iface.on_folder_delete(slow)
    child = next(f for f in project.get_folders() if f.parent is not None)
    project.delete_folders([child.id])   # returns while the plugin still waits
    delete = project.get_commits()[-1]
    go.set()
    _wait_events(project)
    write = max(project.get_commits(), key=lambda c: c.id)
    assert write.source == 'plugin:plugin' and write.group_id != delete.group_id


def test_stopped_plugin_hears_nothing(project, iface):
    got = []
    iface.on_folder_delete(got.append)
    project.unload_plugin('plugin')
    project.delete_folders([_root(project).id])
    _wait_events(project)
    assert got == []


# ---------------------------------------------------------------------------
# Params
# ---------------------------------------------------------------------------

class Model(Enum):
    clip = 'clip'
    dino = 'dino'


class Params(BaseModel):
    model: Model = Model.clip
    key: str = ''
    size: int = 1


def test_a_refused_stored_param_does_not_lose_the_others(iface):
    iface.save_params({'model': 'removed', 'key': 'secret', 'size': 3})
    plugin = APlugin('plugin', iface, '')
    plugin.params = Params()
    plugin.start()
    assert plugin.params == Params(key='secret', size=3)


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------

def test_plugin_disabled_while_it_starts_is_stopped(tmp_path):
    name = 'slow_start_plugin'
    folder = tmp_path / name
    folder.mkdir()
    (folder / '__init__.py').write_text(textwrap.dedent('''
        import threading
        from panoptic.core.plugin.plugin import APlugin
        STARTING, GO, STOPPED = threading.Event(), threading.Event(), threading.Event()

        class P(APlugin):
            def _start(self):
                STARTING.set()
                GO.wait(10)

            def _stop(self):
                STOPPED.set()

        plugin_class = P
    '''))
    key = PluginKey(id=name, install_path=str(folder), source_type='path', source_path=str(folder))
    project = Project(tmp_path / 'proj', plugin_keys=[key])
    project.start()
    try:
        end = time.monotonic() + 10
        while name not in sys.modules and time.monotonic() < end:
            time.sleep(0.01)
        module = sys.modules[name]
        assert module.STARTING.wait(10)
        project.set_plugin_keys([])
        module.GO.set()
        _wait_events(project)
        assert module.STOPPED.is_set() and not project.is_plugin_loaded(name)
    finally:
        project.close()
        sys.modules.pop(name, None)
