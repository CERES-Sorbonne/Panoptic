"""PluginHost: the plugins of one project.

Which plugins are enabled (their keys), which are loaded, loading and stopping them, the
interface each gets (`PluginProjectInterface`) and the events they subscribe to (import
complete, new files, folder delete, vector type delete).
"""
from __future__ import annotations

import logging
from typing import TYPE_CHECKING, Callable, Optional

from panoptic.core.databases.panoptic.models import PluginKey
from panoptic.core.task.task import Task

if TYPE_CHECKING:
    from panoptic.core.project.project import Project

logger = logging.getLogger(__name__)


class PluginHost:
    def __init__(self, project: Project, plugin_keys: list[PluginKey] | None = None):
        self._project = project
        self.plugins: list = []   # list[APlugin], typed loosely to avoid a circular import
        self.plugin_keys: list[PluginKey] = list(plugin_keys or [])
        # Event callbacks, each with the plugin that registered it (None for core)
        self._on_import_complete_callbacks: list[tuple[str | None, Callable]] = []
        self._on_new_files_callbacks: list[tuple[str | None, Callable]] = []
        self._on_folder_delete_callbacks: list[tuple[str | None, Callable]] = []
        self._on_vector_type_delete_callbacks: list[tuple[str | None, Callable]] = []
        # Called after a plugin is stopped, so clients refetch plugins and actions
        self.on_plugins_changed: Optional[Callable[[], None]] = None

    # ------------------------------------------------------------------
    # Plugins
    # ------------------------------------------------------------------

    def add_plugin(self, plugin) -> None:
        self.plugins.append(plugin)

    def get_plugin_descriptions(self) -> list:
        """Descriptions of the enabled plugins, stopped ones included with running=False."""
        from panoptic.models.action_models import PluginBaseParamsDescription, PluginDescription
        loaded = {p.name: p for p in self.plugins}
        result = []
        for key in self.plugin_keys:
            plugin = loaded.pop(key.id, None)
            if plugin is not None:
                result.append(plugin.get_description())
            else:
                result.append(PluginDescription(
                    name=key.id, path=key.install_path,
                    base_params=PluginBaseParamsDescription(), running=False,
                ))
        # Plugins loaded without a key (none in practice) still show
        result.extend(p.get_description() for p in loaded.values())
        return result

    def is_plugin_loaded(self, name: str) -> bool:
        return any(p.name == name for p in self.plugins)

    def load_plugin(self, name: str) -> Task | None:
        """Queue the load of a stopped plugin. Returns None if it is already loaded."""
        key = next((k for k in self.plugin_keys if k.id == name), None)
        if key is None:
            raise KeyError(f'Plugin {name!r} is not enabled for this project')
        if self.is_plugin_loaded(name):
            return None
        from panoptic.core.plugin.load_plugin_task import LoadPluginTask
        return self._project.task_manager.add_task(LoadPluginTask(self._project, [key]),
                                                   high_priority=True)

    def load_enabled(self) -> None:
        """Queue the load of every enabled plugin (project open)."""
        if self.plugin_keys:
            from panoptic.core.plugin.load_plugin_task import LoadPluginTask
            self._project.task_manager.add_task(LoadPluginTask(self._project, self.plugin_keys))

    def unload_plugin(self, name: str) -> bool:
        """Stop a plugin: stop its tasks, remove its actions and callbacks, call its stop().

        Its running task, if any, keeps finishing in the background (see TaskManager.stop_task).
        The plugin stays enabled and can be loaded again with load_plugin().
        Returns False if the plugin was not loaded.
        """
        plugin = next((p for p in self.plugins if p.name == name), None)
        self._project.task_manager.stop_owner_tasks(name)
        self._project.actions.remove_owner(name)
        self._on_import_complete_callbacks = [c for c in self._on_import_complete_callbacks if c[0] != name]
        self._on_new_files_callbacks = [c for c in self._on_new_files_callbacks if c[0] != name]
        self._on_folder_delete_callbacks = [c for c in self._on_folder_delete_callbacks if c[0] != name]
        self._on_vector_type_delete_callbacks = [
            c for c in self._on_vector_type_delete_callbacks if c[0] != name]
        self.plugins = [p for p in self.plugins if p.name != name]
        if plugin is None:
            return False
        stop_plugin(plugin)
        self.fire_plugins_changed()
        return True

    def stop_all(self, progress=None) -> None:
        """Call stop() on every loaded plugin (project close); `progress(name, fraction)`."""
        for i, plugin in enumerate(self.plugins):
            if progress:
                progress(getattr(plugin, 'name', None), i / len(self.plugins))
            stop_plugin(plugin)

    def fire_plugins_changed(self) -> None:
        if self.on_plugins_changed:
            try:
                self.on_plugins_changed()
            except Exception:
                logger.exception('on_plugins_changed callback failed')

    def set_plugin_keys(self, keys: list[PluginKey]) -> None:
        """Change the plugins enabled for this project: stop the removed ones, load the new ones."""
        names = {k.id for k in keys}
        removed = [k for k in self.plugin_keys if k.id not in names]
        added = [k for k in keys if k.id not in {old.id for old in self.plugin_keys}]
        # first the keys: a load still running then drops a plugin that is no longer enabled
        self.plugin_keys = list(keys)
        for key in removed:
            self.unload_plugin(key.id)
        for key in added:
            self.load_plugin(key.id)
        if removed:
            # A removed plugin that was already stopped fired nothing yet
            self.fire_plugins_changed()

    def make_plugin_interface(self, plugin_name: str):
        from panoptic.core.plugin.plugin_interface import PluginProjectInterface
        project = self._project
        return PluginProjectInterface(
            plugin_name=plugin_name,
            base_path=project.folder,
            data_db_path=project.data_db_path,
            media_db_path=project.media_db_path,
            vector_db_path=project.vector_db_path,
            project_db_path=project.project_db_path,
            task_manager=project.task_manager,
            action_registry=project.actions,
            register_import_complete=lambda cb: self.on_import_complete(cb, owner=plugin_name),
            register_folder_delete=lambda cb: self.on_folder_delete(cb, owner=plugin_name),
            register_vector_type_delete=lambda cb: self.on_vector_type_delete(cb, owner=plugin_name),
            register_new_files=lambda cb: self.on_new_files(cb, owner=plugin_name),
            conns=project.conns,
        )

    def update_plugin_params(self, plugin_name: str, params: dict) -> None:
        plugin = next((p for p in self.plugins if p.name == plugin_name), None)
        if plugin is None:
            raise KeyError(f'Plugin {plugin_name!r} is not loaded')
        plugin.update_params(params)

    # ------------------------------------------------------------------
    # Events
    # ------------------------------------------------------------------

    def on_import_complete(self, callback: Callable, owner: str | None = None) -> None:
        self._on_import_complete_callbacks.append((owner, callback))

    def on_new_files(self, callback: Callable, owner: str | None = None) -> None:
        self._on_new_files_callbacks.append((owner, callback))

    def on_folder_delete(self, callback: Callable, owner: str | None = None) -> None:
        self._on_folder_delete_callbacks.append((owner, callback))

    def on_vector_type_delete(self, callback: Callable, owner: str | None = None) -> None:
        self._on_vector_type_delete_callbacks.append((owner, callback))

    def trigger_new_files(self, after_content_id: int) -> None:
        """Tell plugins the ids of the contents (the plugin API's files) made after
        `after_content_id` (none: no call)."""
        if not self._on_new_files_callbacks:
            return
        ids = self._project.data.contents_after(after_content_id)
        if ids:
            _call_all(self._on_new_files_callbacks, 'on_new_files', ids)

    def trigger_import_complete(self, root_folder_id: int | None = None) -> None:
        _call_all(self._on_import_complete_callbacks, 'on_import_complete', root_folder_id)

    def trigger_folder_delete(self, folders: list) -> None:
        """Tell plugins the folders a committed delete removed. In a queued task: the delete does
        not wait for the plugins (one may rebuild a whole index), and what they write is not
        part of its undo step. An undo or a redo of the delete tells nothing, as for imports."""
        if self._on_folder_delete_callbacks:
            self._project.task_manager.add_task(_FolderDeleteTask(self, folders))

    def trigger_vector_type_delete(self, vector_type_id: int) -> None:
        _call_all(self._on_vector_type_delete_callbacks, 'on_vector_type_delete', vector_type_id)


class _FolderDeleteTask(Task):
    """Calls the plugins' `on_folder_delete` with the deleted folders."""

    def __init__(self, host: PluginHost, folders: list):
        super().__init__()
        self.name = 'Folder delete: plugins'
        self._host = host
        self._folders = folders

    def start(self) -> None:
        _call_all(self._host._on_folder_delete_callbacks, 'on_folder_delete', self._folders)


def _call_all(callbacks: list[tuple[str | None, Callable]], name: str, arg) -> None:
    for _, cb in list(callbacks):
        try:
            cb(arg)
        except Exception:
            logger.exception('%s callback failed', name)


def stop_plugin(plugin) -> None:
    try:
        plugin.stop()
    except Exception:
        logger.exception(f'Plugin {plugin.name!r} stop() failed')
