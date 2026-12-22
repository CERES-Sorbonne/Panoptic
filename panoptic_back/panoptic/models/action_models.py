"""Action-related models for the plugin system."""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from pydantic_core import core_schema

from panoptic.core.actions.progress import ProgressReporter


# ---------------------------------------------------------------------------
# Sentinel types used as function parameter type annotations
# ---------------------------------------------------------------------------

class PropertyId(int):
    """Marks a parameter as a property selector in the UI."""

class OwnVectorType(str):
    """Marks a parameter as a vector-type selector limited to this plugin's types."""

class InputFile(str):
    """Marks a parameter as a file upload input in the UI."""

class _ServerPath(str):
    """A path string that can also be used as a field of a plugin params model."""

    @classmethod
    def __get_pydantic_core_schema__(cls, source, handler):
        return core_schema.no_info_after_validator_function(cls, core_schema.str_schema())

class FolderPath(_ServerPath):
    """Marks a parameter as a server folder path, picked with the file explorer."""

class FilePath(_ServerPath):
    """Marks a parameter as a server file path, picked with the file explorer."""


# ---------------------------------------------------------------------------
# Parameter / function descriptions  (sent to the UI)
# ---------------------------------------------------------------------------

class ParamCondition(BaseModel):
    """The parameter is shown (and passed to the action) only if `param` has one of `values`."""
    param: str
    values: list[Any]


class ParamDescription(BaseModel):
    id: str | None = None
    name: str
    label: str | None = None
    description: str | None = None
    type: str
    default_value: Any = None
    possible_values: Any | None = None
    visible_if: list[ParamCondition] | None = None


class FunctionDescription(BaseModel):
    id: str
    name: str
    label: str | None = None
    description: str | None = None
    params: list[ParamDescription] = []
    hooks: list[str] = []
    # How the action runs (`ActionPanel`)
    run: str = 'now'               # 'now', or 'queued' behind the other queued work
    unique: bool = False           # started twice with the same inputs: one run, shared
    exclusive: str | None = None   # one running action at a time in this group
    stoppable: bool = True
    # Kinds of result the action returns (`core/actions/results.py`), empty when not declared
    results: list[str] = []


# ---------------------------------------------------------------------------
# Action invocation context
# ---------------------------------------------------------------------------

@dataclass(slots=True)
class ActionContext:
    instance_ids: list[int] | None = None
    # Files (content ids, `files.id`) the action was called on: the ones selected at the
    # file level, else the cover files of `instance_ids`. None: no selection.
    file_ids: list[int] | None = None
    sha1s: list[str] | None = None   # hex sha1 of `file_ids`, same order
    # Subimages the action was called on (subimage level); `file_ids` are then their files.
    subimage_ids: list[int] | None = None
    group_name: str | None = None
    ui_inputs: dict[str, Any] = field(default_factory=dict)
    user_id: str | None = None
    # Where the action reports what it does: `with ctx.progress.step('Clustering') as step:`
    progress: ProgressReporter = field(default_factory=ProgressReporter)


# ---------------------------------------------------------------------------
# Action result
# ---------------------------------------------------------------------------

@dataclass
class ScoreList:
    values: list[float]
    min: float
    max: float
    description: str = ''
    max_is_best: bool = True


@dataclass
class Score:
    value: float
    min: float
    max: float
    description: str = ''
    max_is_best: bool = True


@dataclass
class Group:
    ids: list[int] | None = None
    sha1s: list[str] | None = None
    # contents (`contents.id`): what the UI receives; a plugin may give sha1s instead
    content_ids: list[int] | None = None
    scores: ScoreList | None = None
    score: Score | None = None
    name: str | None = None


class NotifType(Enum):
    DEBUG   = 'debug'
    INFO    = 'info'
    WARNING = 'warning'
    ERROR   = 'error'


@dataclass
class Notif:
    type: NotifType
    name: str | None = None
    message: str | None = None
    data: Any = None


@dataclass
class ActionResult:
    groups: list[Group] | None = None
    datas:  list[dict]  | None = None
    urls:   list[str]   | None = None
    notifs: list[Notif] | None = None
    value:  Any         = None
    # Id of a task queued by the action, so the UI can follow its progress
    task_id: str | None = None

    @classmethod
    def error(cls, name: str, message: str) -> ActionResult:
        """A result that only shows an error notification."""
        return cls(notifs=[Notif(NotifType.ERROR, name=name, message=message)])

    @classmethod
    def info(cls, message: str, name: str | None = None) -> ActionResult:
        """A result that only shows an info notification."""
        return cls(notifs=[Notif(NotifType.INFO, name=name, message=message)])


# ---------------------------------------------------------------------------
# Plugin description  (sent to the UI via /plugins_info)
# ---------------------------------------------------------------------------

class PluginBaseParamsDescription(BaseModel):
    description: str | None = None
    params: list[ParamDescription] = []


class PluginDescription(BaseModel):
    name: str
    description: str | None = None
    path: str
    base_params: PluginBaseParamsDescription
    registered_functions: list[FunctionDescription] = []
    # False when the plugin is enabled for the project but stopped (or failed to load)
    running: bool = True
