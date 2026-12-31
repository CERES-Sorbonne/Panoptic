"""LoadPluginTask — imports and starts plugins during project startup."""
from __future__ import annotations

import importlib
import importlib.util
import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from panoptic.panoptic_databases.panoptic.reader import Plugin
from panoptic.core.task.task import Task

if TYPE_CHECKING:
    from panoptic.core.project.project import Project

logger = logging.getLogger(__name__)


class LoadPluginTask(Task):
    def __init__(self, project: Project, plugins: list[Plugin]):
        super().__init__()
        self.name = 'Load Plugins'
        self._project    = project
        self._plugins = plugins
        self.state.total = len(plugins)

    def start(self) -> None:
        self.state.running = True
        self._notify()

        for key in self._plugins:
            if self._cancel_event.is_set():
                break
            if not self._enabled(key):   # disabled since the task was queued
                self.state.done += 1
                continue
            if self._project.plugin_host.is_loaded(key.name):
                self.state.done += 1
                continue
            self.set_step('Loading plugin', detail=key.name)
            try:
                module = _import_plugin(key)
                interface = self._project.plugin_host.make_interface(key.name)
                plugin = module.plugin_class(
                    project=interface,
                    plugin_path=key.folder,
                    name=key.name,
                )
                plugin.start()
                self._project.plugin_host.add(plugin)
                if not self._enabled(key):   # disabled while it was starting
                    self._project.plugin_host.unload(key.name)
                self.state.done += 1
                logger.info(f'Loaded plugin {key.name!r}')
            except BaseException as e:
                # Drop whatever the plugin registered before it failed or was interrupted
                self._project.plugin_host.unload(key.name)
                if not isinstance(e, Exception):
                    raise
                logger.exception(f'Failed to load plugin {key.name!r}')
            self._notify()

        self.state.running  = False
        self.state.finished = True
        self._finished_event.set()
        self._notify()

    def _enabled(self, key: Plugin) -> bool:
        return any(p.name == key.name for p in self._project.plugin_host.enabled)


# ---------------------------------------------------------------------------
# Import helpers
# ---------------------------------------------------------------------------

def _import_plugin(key: Plugin):
    """Import a plugin module from pip package or local path."""
    path = key.folder

    # pip-installed package: import by module name (same as install_path for pip)
    init = Path(path) / '__init__.py'
    if not init.exists():
        module = importlib.import_module(path)
        return module

    # local / git path: load from filesystem
    module_name = key.name
    file_path = str(init)

    parent = str(Path(path).parent)
    if parent not in sys.path:
        sys.path.insert(0, parent)

    spec = importlib.util.spec_from_file_location(module_name, file_path)
    if spec is None or spec.loader is None:
        raise ImportError(f'Could not load plugin from {file_path}')

    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module
