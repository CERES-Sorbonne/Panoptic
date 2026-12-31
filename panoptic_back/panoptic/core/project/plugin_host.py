"""PluginHost: the plugins of one project: those enabled, those loaded, the interface each gets, and the events
they subscribe to."""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Callable, Iterable

from panoptic.core.errors import NotFoundError
from panoptic.core.project import data_queries
from panoptic.core.task.task import Task
from panoptic.panoptic_databases.panoptic.reader import Plugin

if TYPE_CHECKING:
    from panoptic.core.project.project import Project

logger = logging.getLogger(__name__)

EVENTS = ('import_complete', 'new_contents', 'folder_delete', 'vector_type_delete')


class PluginHost:
    def __init__(self, project: Project, plugins: Iterable[Plugin] = ()):
        self._project = project
        self.enabled: list[Plugin] = list(plugins)
        self.loaded: list = []   # of APlugin
        self._callbacks: list[tuple[str, str, Callable]] = []   # event, plugin, callback
        self.on_changed: Callable[[], None] | None = None   # a plugin started or stopped, set by the server

    def add(self, plugin) -> None:
        self.loaded.append(plugin)

    def descriptions(self) -> list:
        """The enabled plugins, those not running with `running` false."""
        from panoptic.models.action_models import PluginBaseParamsDescription, PluginDescription
        loaded = {p.name: p for p in self.loaded}
        return [loaded[p.name].get_description() if p.name in loaded else
                PluginDescription(name=p.name, path=p.folder, base_params=PluginBaseParamsDescription(), running=False)
                for p in self.enabled]

    def is_loaded(self, name: str) -> bool:
        return any(p.name == name for p in self.loaded)

    def _running(self, name: str):
        plugin = next((p for p in self.loaded if p.name == name), None)
        if plugin is None:
            raise NotFoundError('running plugin', [name])
        return plugin

    def load(self, name: str) -> Task | None:
        """Queue the load of a stopped plugin. None when it runs already."""
        plugin = next((p for p in self.enabled if p.name == name), None)
        if plugin is None:
            raise NotFoundError('plugin', [name])
        if self.is_loaded(name):
            return None
        from panoptic.core.plugin.load_plugin_task import LoadPluginTask
        return self._project.task_manager.add_task(LoadPluginTask(self._project, [plugin]), high_priority=True)

    def load_enabled(self) -> None:
        if self.enabled:
            from panoptic.core.plugin.load_plugin_task import LoadPluginTask
            self._project.task_manager.add_task(LoadPluginTask(self._project, self.enabled))

    def unload(self, name: str) -> bool:
        """Stop a plugin, its tasks, its actions and its callbacks. It stays enabled. False when it did not run. A
        task of it that does not stop ends in the background (`TaskManager.stop_task`)."""
        plugin = next((p for p in self.loaded if p.name == name), None)
        self._project.task_manager.stop_owner_tasks(name)
        self._project.actions.remove_owner(name)
        self._callbacks = [c for c in self._callbacks if c[1] != name]
        self.loaded = [p for p in self.loaded if p.name != name]
        if plugin is None:
            return False
        stop_plugin(plugin)
        self.changed()
        return True

    def stop_all(self, progress=None) -> None:
        """At the close of the project; `progress(name, fraction)`."""
        for i, plugin in enumerate(self.loaded):
            if progress:
                progress(plugin.name, i / len(self.loaded))
            stop_plugin(plugin)

    def changed(self) -> None:
        if self.on_changed is not None:
            self.on_changed()

    def set_plugins(self, plugins: list[Plugin]) -> None:
        """Change the enabled plugins: stop those removed, load the new ones."""
        names, before = {p.name for p in plugins}, {p.name for p in self.enabled}
        # first the list: a load still running then drops a plugin that is no longer enabled
        self.enabled = list(plugins)
        for name in before - names:
            self.unload(name)
        for name in names - before:
            self.load(name)
        self.changed()

    def make_interface(self, plugin_name: str):
        from panoptic.core.plugin.plugin_interface import PluginProjectInterface
        return PluginProjectInterface(plugin_name, self._project)

    def set_params(self, plugin_name: str, params: dict) -> None:
        self._running(plugin_name).update_params(params)
        self.changed()

    # --- Events

    def subscribe(self, event: str, plugin_name: str, callback: Callable) -> None:
        if event not in EVENTS:
            raise ValueError(f'unknown event {event!r}')
        self._callbacks.append((event, plugin_name, callback))

    def _wanted(self, event: str) -> bool:
        return any(e == event for e, _name, _cb in self._callbacks)

    def _tell(self, event: str, arg) -> None:
        for e, name, callback in list(self._callbacks):
            if e == event:
                try:
                    callback(arg)
                except Exception:
                    logger.exception('plugin %s: %s failed', name, event)

    def trigger_new_contents(self, after: int) -> None:
        """Tell the ids of the images made after the content `after`."""
        if self._wanted('new_contents'):
            with self._project.data.reader() as reader:
                ids = data_queries.root_contents(reader.conn, after)
            if ids:
                self._tell('new_contents', ids)

    def trigger_import_complete(self, root_folder_id: int | None) -> None:
        self._tell('import_complete', root_folder_id)

    def trigger_folder_delete(self, folder_ids: list[int]) -> None:
        """Tell the folders a user deleted. In a task: the delete does not wait for the plugins, and what they write is
        not part of its undo."""
        if folder_ids and self._wanted('folder_delete'):
            self._project.task_manager.add_task(_TellTask(self, 'folder_delete', folder_ids))

    def trigger_vector_type_delete(self, type_id: int) -> None:
        self._tell('vector_type_delete', type_id)


class _TellTask(Task):
    def __init__(self, host: PluginHost, event: str, arg):
        super().__init__()
        self.name = 'Folder delete: plugins'
        self._tell = lambda: host._tell(event, arg)

    def start(self) -> None:
        self._tell()


def stop_plugin(plugin) -> None:
    try:
        plugin.stop()
    except Exception:
        logger.exception(f'Plugin {plugin.name!r} stop() failed')
