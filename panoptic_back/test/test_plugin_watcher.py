"""PluginWatcher: which plugin a changed file reloads, and the modules a reload forgets."""
import asyncio
import sys
import textwrap
import time

import pytest

from panoptic.core.databases.panoptic.models import PluginKey
from panoptic.core.plugin import plugin_watcher
from panoptic.core.plugin.plugin_watcher import PluginWatcher
from panoptic.core.project.project import Project


class FakeProject:
    def __init__(self):
        self.reloaded = []

    def unload_plugin(self, name):
        pass

    def load_plugin(self, name):
        self.reloaded.append(name)


def _key(path, id_=None) -> PluginKey:
    path.mkdir(parents=True, exist_ok=True)
    (path / '__init__.py').touch()
    return PluginKey(id=id_ or path.name, install_path=str(path), source_type='path', source_path=str(path))


def _change(watcher, *paths):
    asyncio.run(watcher._handle_changes({(1, str(p)) for p in paths}))


@pytest.fixture
def watcher(monkeypatch):
    async def no_sleep(_):
        pass
    monkeypatch.setattr(plugin_watcher.asyncio, 'sleep', no_sleep)
    return PluginWatcher(FakeProject())


def test_a_folder_with_a_longer_name_is_another_plugin(watcher, tmp_path):
    watcher.watch(_key(tmp_path / 'ml'))
    watcher.watch(_key(tmp_path / 'ml_extra'))
    _change(watcher, tmp_path.resolve() / 'ml_extra' / 'a.py')
    assert watcher._project.reloaded == ['ml_extra']


def test_ignored_names_count_inside_the_plugin_only(watcher, tmp_path):
    root = tmp_path / 'work.tmp' / 'ml'
    watcher.watch(_key(root))
    _change(watcher, root.resolve() / '__pycache__' / 'a.pyc', root.resolve() / '.git' / 'index')
    assert watcher._project.reloaded == []
    _change(watcher, root.resolve() / 'a.py')
    assert watcher._project.reloaded == ['ml']


def test_missing_folder_is_not_watched(watcher, tmp_path):
    watcher.watch(PluginKey(id='gone', install_path=str(tmp_path / 'gone'), source_type='path', source_path=''))
    assert watcher._watching == {}


def test_reload_reads_the_changed_code(tmp_path):
    """A module the plugin imports by its package name is read again too, when the plugin is
    registered under another name."""
    folder = tmp_path / 'watched_pkg'
    key = _key(folder, id_='WatchedPlugin')
    (folder / '__init__.py').write_text(textwrap.dedent('''
        from panoptic.core.plugin.plugin import APlugin
        from watched_pkg.version import VERSION

        class P(APlugin):
            version = VERSION

        plugin_class = P
    '''))
    (folder / 'version.py').write_text('VERSION = 1\n')
    project = Project(tmp_path / 'proj', plugin_keys=[key])
    project.start()

    def wait_version(version):
        end = time.monotonic() + 10
        while time.monotonic() < end:
            if any(p.version == version for p in project.plugins):
                return True
            time.sleep(0.02)
        return False
    try:
        assert wait_version(1)
        (folder / 'version.py').write_text('VERSION = 20\n')
        asyncio.run(PluginWatcher(project)._reload(key))
        assert wait_version(20)
    finally:
        project.close()
        for name in [n for n in sys.modules if n.split('.')[0] in ('watched_pkg', 'WatchedPlugin')]:
            del sys.modules[name]
        sys.path[:] = [p for p in sys.path if p != str(tmp_path)]
