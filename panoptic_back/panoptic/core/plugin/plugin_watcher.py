"""PluginWatcher — hot-reloads plugins when their source files change.

Enabled by `watch_plugins` in the config (or PANOPTIC_WATCH_PLUGINS=1).
Each changed plugin is cleared from the Python module cache, removed from
the project's plugin list, and re-loaded via a fresh LoadPluginTask.
"""
from __future__ import annotations

import asyncio
import logging
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from watchfiles import awatch

from panoptic.panoptic_databases.panoptic.reader import Plugin

if TYPE_CHECKING:
    from panoptic.core.project.project import Project

logger = logging.getLogger(__name__)

# parts of a changed file's path inside the plugin folder
_IGNORE = ('__pycache__', '.pyc', '.pyo', '.pyd', '.swp', '.tmp', '~', '.git', '.DS_Store')


class PluginWatcher:
    def __init__(self, project: Project) -> None:
        self._project = project
        self._watching: dict[str, Plugin] = {}  # watched dir path → key

    def watch(self, key: Plugin) -> None:
        path = Path(key.folder)
        if path.is_file():
            path = path.parent
        if not path.exists():
            logger.warning('plugin %r is not watched: %s does not exist', key.name, path)
            return
        self._watching[str(path.resolve())] = key   # changes come with resolved paths
        logger.debug('plugin %r: watching %s', key.name, path)

    async def run(self) -> None:
        if not self._watching:
            return
        logger.info('watching plugins: %s', ', '.join(self._watching))
        try:
            async for changes in awatch(*self._watching.keys()):
                await self._handle_changes(changes)
        except asyncio.CancelledError:
            pass   # the project closes
        except Exception:
            logger.exception('the plugin watcher stopped')

    async def _handle_changes(self, changes: set[tuple]) -> None:
        to_reload: dict[str, Plugin] = {}
        for _, file_path in changes:
            path = Path(file_path)
            for watched, key in self._watching.items():
                if not path.is_relative_to(watched):
                    continue
                inside = str(path.relative_to(watched))
                if not any(p in inside for p in _IGNORE):
                    logger.debug('plugin %r: %s changed', key.name, inside)
                    to_reload[key.name] = key

        if not to_reload:
            return

        await asyncio.sleep(0.3)  # debounce: wait for editor to finish writing
        for key in to_reload.values():
            await self._reload(key)

    async def _reload(self, key: Plugin) -> None:
        try:
            # Unload first so the old instance's actions, callbacks and tasks are gone
            await asyncio.to_thread(self._project.plugin_host.unload, key.name)
            _clear_module_cache(key)
            self._project.plugin_host.load(key.name)
            logger.info('plugin %r changed: reloading it', key.name)
        except Exception:
            logger.exception('could not reload plugin %r', key.name)


def _clear_module_cache(key: Plugin) -> None:
    """Forget the plugin's modules: those under its id, and those loaded from its folder under
    another name (`from my_plugin.x import y`, with a plugin registered as `MyPlugin`)."""
    root = Path(key.folder)
    # a one-file plugin has no folder of its own: only its id counts
    roots = {root, root.resolve()} if root.is_dir() else set()
    to_remove = [name for name, module in list(sys.modules.items())
                 if name == key.name or name.startswith(f'{key.name}.')
                 or any(_is_inside(module, r) for r in roots)]
    for name in to_remove:
        sys.modules.pop(name, None)
    logger.debug('plugin %r: %d cached modules dropped', key.name, len(to_remove))


def _is_inside(module, root: Path) -> bool:
    """The module's file is in `root`, but not in a virtual environment kept there."""
    file = getattr(module, '__file__', None)
    if not isinstance(file, str):
        return False
    path = Path(file)
    return path.is_relative_to(root) and 'site-packages' not in path.relative_to(root).parts
