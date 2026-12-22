"""Typed results of actions, and the bridge with the older `ActionResult`.

Each type has a `kind`, which tells the client what to do with it whichever button started the
action. An action declares its result as its return annotation:

    def compute_clusters(self, ctx: ActionContext, k: int = 10) -> Clusters:

An action that cannot do its work raises `ActionError`, shown to the user as an error.

`level` says what the ids of a result are: 'file' (content ids), 'instance' or 'subimage' ids.
"""
from __future__ import annotations

import inspect
import types
import typing
from dataclasses import dataclass, field, is_dataclass
from typing import TYPE_CHECKING, Any, Callable

import msgspec

from panoptic.models.action_models import ActionResult, Group, Notif, NotifType, ScoreList

if TYPE_CHECKING:
    from panoptic.core.project.project import Project


class ActionError(Exception):
    """The action cannot do what was asked. The user sees `message`; `name` identifies the error."""

    def __init__(self, message: str, name: str = 'ActionError'):
        super().__init__(message)
        self.action_error_name = name


class Result:
    kind: typing.ClassVar[str] = ''

    def payload(self) -> dict:
        """The JSON of the result (orjson writes the dataclasses it holds)."""
        return {'kind': self.kind, **{k: getattr(self, k) for k in self.__dataclass_fields__}}


@dataclass
class Clusters(Result):
    """Groups of images. A group holds `content_ids` at the file level, `ids` at the others."""
    kind: typing.ClassVar[str] = 'clusters'
    groups: list[Group]
    level: str = 'file'


@dataclass
class Ranking(Result):
    """Images found by a search, best first, with their scores in the same order."""
    kind: typing.ClassVar[str] = 'ranking'
    ids: list[int]
    scores: ScoreList | None = None
    level: str = 'file'
    name: str | None = None


@dataclass
class MapCreated(Result):
    """A new map, stored in vectors.db."""
    kind: typing.ClassVar[str] = 'map_created'
    map_id: int


@dataclass
class VectorTypeCreated(Result):
    kind: typing.ClassVar[str] = 'vector_type_created'
    vector_type_id: int


@dataclass
class Exported(Result):
    """Files written on the server."""
    kind: typing.ClassVar[str] = 'exported'
    path: str
    missing_images: int = 0   # images that could not be copied


@dataclass
class Counts(Result):
    kind: typing.ClassVar[str] = 'counts'
    values: Any


@dataclass
class Maintenance(Result):
    """A Settings › Data action: the number of objects it touched, whether clients must reload."""
    kind: typing.ClassVar[str] = 'maintenance'
    count: int = 0
    reload: bool = False
    details: dict = field(default_factory=dict)


@dataclass
class Started(Result):
    """The action queued a task that goes on after it."""
    kind: typing.ClassVar[str] = 'started'
    job_id: str


@dataclass
class Done(Result):
    """Nothing to give back but an optional message."""
    kind: typing.ClassVar[str] = 'done'
    message: str | None = None
    name: str | None = None


@dataclass
class Value(Result):
    """Data of no known type, passed through."""
    kind: typing.ClassVar[str] = 'value'
    value: Any = None


#: what the UI can use from an action started from each hook. A hook not listed takes any result.
HOOK_RESULTS: dict[str, tuple[type, ...]] = {
    'group': (Clusters,),
    'similar': (Ranking,),
    'text_search': (Ranking,),
    'map': (MapCreated,),
    'vector_type': (VectorTypeCreated,),
    'vector': (Done, Started),
}


def declared_results(fn: Callable, hooks: list[str] | None) -> list[str]:
    """Kinds of the `Result` types in the return annotation of `fn`, empty when it names none.
    Raises ValueError when a hook cannot use one of them."""
    try:
        annotation = inspect.signature(fn, eval_str=True).return_annotation
    except Exception:   # an annotation that does not resolve says nothing
        return []
    if typing.get_origin(annotation) in (typing.Union, types.UnionType):
        declared = typing.get_args(annotation)
    else:
        declared = (annotation,)
    declared = [t for t in declared if inspect.isclass(t) and issubclass(t, Result)]
    for hook in hooks or []:
        allowed = HOOK_RESULTS.get(hook)
        wrong = [t.__name__ for t in declared if allowed and t not in allowed]
        if wrong:
            raise ValueError(f'{fn.__name__}: hook {hook!r} takes {[t.__name__ for t in allowed]}, not {wrong}')
    return [t.kind for t in declared]


# ---------------------------------------------------------------------------
# ActionResult -> typed result
# ---------------------------------------------------------------------------

def typed_result(project: Project, returned: Any, hooks: list[str]) -> tuple[Result, list[Notif]]:
    """The typed result of what an action returned, and the notifications that came with it.
    Raises `ActionError` for an `ActionResult` that holds nothing but an error."""
    if isinstance(returned, Result):
        if isinstance(returned, Clusters):
            groups_by_content(project, returned.groups)
        return returned, []
    if returned is None:
        return Done(), []
    if not isinstance(returned, ActionResult):
        return Value(_plain(returned)), []

    r = returned
    notifs = list(r.notifs or [])
    if r.groups is not None:
        groups_by_content(project, r.groups)
        if _is_ranking(r.groups, hooks):
            return _ranking(r.groups[0]), notifs
        return Clusters(r.groups, level=_level(r.groups[0]) if r.groups else 'file'), notifs
    if r.value is not None:
        value = _plain(r.value)
        if isinstance(value, dict) and isinstance(value.get('id'), int):
            if 'map' in hooks:
                return MapCreated(value['id']), notifs
            if 'vector_type' in hooks:
                return VectorTypeCreated(value['id']), notifs
        return Value(value), notifs
    if r.datas is not None or r.urls is not None:
        return Value({'datas': r.datas, 'urls': r.urls}), notifs
    if r.task_id is not None:
        return Started(r.task_id), notifs
    error = next((n for n in notifs if n.type is NotifType.ERROR), None)
    if error is not None:
        raise ActionError(error.message or error.name or 'Error', error.name or 'ActionError')
    if len(notifs) == 1 and notifs[0].type is NotifType.INFO:
        return Done(notifs[0].message, notifs[0].name), []
    return Done(), notifs


def groups_by_content(project: Project, groups: list[Group]) -> None:
    """The UI reads result groups by content id: a group a plugin gave by sha1 gets
    `content_ids` (same order, hashes with no alive content left out) in place of `sha1s`."""
    by_hash = [g for g in groups if g.sha1s and g.content_ids is None]
    if not by_hash:
        return
    ids = project.content_ids(list({h for g in by_hash for h in g.sha1s}))
    for g in by_hash:
        keep = [i for i, h in enumerate(g.sha1s) if h in ids]
        g.content_ids = [ids[g.sha1s[i]] for i in keep]
        if g.scores is not None and len(keep) != len(g.sha1s):
            g.scores.values = [g.scores.values[i] for i in keep]
        g.sha1s = None


def _is_ranking(groups: list[Group], hooks: list[str]) -> bool:
    """`ActionResult.groups` held clusters or one ranked list, told apart by the hook. An action
    of no such hook returns a ranking when its only group has a score per image and none of its own."""
    if len(groups) != 1:
        return False
    if 'group' in hooks:
        return False
    if 'similar' in hooks or 'text_search' in hooks:
        return True
    return groups[0].scores is not None and groups[0].score is None


def _level(group: Group) -> str:
    return 'instance' if group.ids is not None else 'file'


def _ranking(group: Group) -> Ranking:
    level = _level(group)
    ids = group.ids if level == 'instance' else group.content_ids
    return Ranking(ids=ids or [], scores=group.scores, level=level, name=group.name)


def _plain(value: Any) -> Any:
    """A msgspec struct as a dict: orjson does not write them."""
    return msgspec.structs.asdict(value) if isinstance(value, msgspec.Struct) else value


# ---------------------------------------------------------------------------
# typed result -> ActionResult
# ---------------------------------------------------------------------------

def action_result(project: Project, result: Result, notifs: list[Notif]) -> ActionResult:
    """The `ActionResult` of a typed one, for clients of `/action_execute`."""
    r = ActionResult(notifs=list(notifs) or None)
    if isinstance(result, Clusters):
        r.groups = result.groups
    elif isinstance(result, Ranking):
        ids = {'content_ids' if result.level == 'file' else 'ids': result.ids}
        r.groups = [Group(**ids, scores=result.scores, name=result.name)]
    elif isinstance(result, MapCreated):
        r.value = {'id': result.map_id}
    elif isinstance(result, VectorTypeCreated):
        found = project.get_vector_types(id=result.vector_type_id)
        r.value = _plain(found[0]) if found else {'id': result.vector_type_id}
    elif isinstance(result, Started):
        r.task_id = result.job_id
    elif isinstance(result, Done):
        if result.message:
            r.notifs = [*(r.notifs or []), Notif(NotifType.INFO, name=result.name, message=result.message)]
    elif isinstance(result, Value):
        r.value = result.value
    elif is_dataclass(result):
        r.value = result.payload()
    return r
