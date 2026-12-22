"""APlugin — abstract base class for all Panoptic plugins."""
from __future__ import annotations

import logging
from abc import ABC
from pathlib import Path
from typing import Any, Callable

from pydantic import BaseModel, ValidationError

from panoptic.core.plugin.plugin_interface import PluginProjectInterface
from panoptic.models.action_models import (
    FunctionDescription, PluginBaseParamsDescription, PluginDescription,
)

logger = logging.getLogger(__name__)


class APlugin(ABC):
    def __init__(self, name: str, project: PluginProjectInterface, plugin_path: str):
        self.name        = name
        self.project     = project          # the interface — only project access for plugins
        self.plugin_path = plugin_path
        self.params: Any = None
        self.vector_types: list = []        # populated in start() from media.db

        slug = '_'.join(name.split()).lower()
        self.data_path = project.base_path / 'plugin_data' / slug
        self.data_path.mkdir(parents=True, exist_ok=True)

        self.registered_functions: list[FunctionDescription] = []

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        self._load_params()
        self.vector_types = self.project.get_vector_types(source=self.name)
        self._start()

    def _start(self) -> None:
        """Override in subclass for plugin-specific initialisation."""

    def stop(self) -> None:
        """Called when the plugin is stopped or the project closes.

        By then its tasks were asked to stop, and its actions and event callbacks were removed.
        """
        self._stop()

    def _stop(self) -> None:
        """Override in subclass to release resources: threads, models, open files."""

    # ------------------------------------------------------------------
    # Params
    # ------------------------------------------------------------------

    def _load_params(self) -> None:
        if self.params is None:
            return
        stored = self.project.load_params()
        if not stored:
            return
        try:
            self.params = self._with_params(stored)
        except ValidationError as e:
            # a value this version of the plugin refuses gets its default, the others stay
            refused = {err['loc'][0] for err in e.errors() if err['loc']}
            logger.warning('plugin %r: stored params %s refused, set to their default',
                           self.name, sorted(map(str, refused)))
            try:
                self.params = self._with_params({k: v for k, v in stored.items() if k not in refused})
            except Exception:
                logger.exception('plugin %r: stored params ignored', self.name)
        except Exception:
            logger.exception('plugin %r: stored params ignored', self.name)

    def _with_params(self, values: dict) -> Any:
        return self.params.__class__(**{**self.params.dict(), **values})

    def update_params(self, params: Any) -> Any:
        if isinstance(self.params, BaseModel):
            update = params if isinstance(params, dict) else params.dict()
            # Validated so the raw UI values get their declared types back (Enum, numbers)
            self.params = self._with_params(update)
            self.project.save_params(self.params.model_dump(mode='json'))
        else:
            self.project.save_params(self.params.dict() if self.params else {})
        return self.params

    # ------------------------------------------------------------------
    # Action registration
    # ------------------------------------------------------------------

    def add_action_easy(self, fn: Callable, hooks: list[str] = None,
                        visible_if: dict[str, dict[str, list]] = None,
                        **options) -> FunctionDescription:
        """Add `fn(ctx, ...)` as an action. Its return annotation (`Clusters`, `Ranking`...)
        declares its result.

        visible_if: {param: {other_param: [values]}}, the UI shows `param` only when
        `other_param` has one of these values; otherwise the action gets its default.

        options, how the action runs:
        - run: 'now' (default), or 'queued' to wait behind the imports and other queued work
        - unique: started again with the same inputs while it runs, the same run is shared
        - exclusive: a name; one running action of this plugin at a time with this name
        - makes_task: fn returns the Task that does the work (None: nothing to do)
        """
        if visible_if:
            options['visible_if'] = visible_if
        desc = self.project.register_action(fn, hooks, **options)
        self.registered_functions.append(desc)
        return desc

    def add_action(self, fn: Callable, description: FunctionDescription) -> FunctionDescription:
        self.project.register_action_with_desc(fn, description)
        self.registered_functions.append(description)
        return description

    # ------------------------------------------------------------------
    # Description  (for /plugins_info route)
    # ------------------------------------------------------------------

    def get_description(self) -> PluginDescription:
        return PluginDescription(
            name=self.name,
            description=self.__doc__,
            path=self.plugin_path,
            base_params=self._get_base_params_description(),
            registered_functions=self.registered_functions,
        )

    def _get_base_params_description(self) -> PluginBaseParamsDescription:
        if not self.params:
            return PluginBaseParamsDescription()
        doc = self.params.__doc__ or ''
        description = doc[:doc.index('@')].strip() if '@' in doc else doc.strip() or None
        from panoptic.core.plugin.action_registry import _build_param_descriptions
        params = _build_param_descriptions(self.params.__class__)
        for p in params:
            p.id = p.name
            p.default_value = getattr(self.params, p.name, None)
        return PluginBaseParamsDescription(description=description, params=params)
