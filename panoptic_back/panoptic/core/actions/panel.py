"""ActionPanel: everything a project can be asked to do, one button per action.

`start` runs an action and always returns a job (a `Task`): its progress, how it ended and its
result stay on the server, so a client can leave, reload and find them again. How an action runs is
declared once, when it is added:

- `run`: 'now', in a thread of its own, or 'queued', behind the other queued work;
- `unique`: asked again with the same inputs while it runs, the same job is returned. With
  `version`, its result is also reused until `version(project)` changes;
- `exclusive`: one running action at a time in the group. Another one is refused (`ActionBusy`).

Actions call the project; the project never calls actions. What keeps the data safe is in the
project and its databases, not here: plugins and tasks also write without going through an action.

The project owns the panel (`project.actions`) and its `TaskManager` runs the jobs.
"""
from __future__ import annotations

import hashlib
import inspect
import logging
import threading
import time
from collections import defaultdict
from typing import TYPE_CHECKING, Any, Callable, NamedTuple

import orjson
from pydantic import ConfigDict, ValidationError, create_model

from panoptic.core.actions.action_job import ActionJob
from panoptic.core.actions.job import FAILED, DONE, job_status
from panoptic.core.actions.results import ActionError, Done, Result, declared_results, typed_result
from panoptic.core.plugin.action_registry import Action, ActionRegistry
from panoptic.core.project.write_group import write_group
from panoptic.core.task.task import Task
from panoptic.models.action_models import ActionContext, FunctionDescription

if TYPE_CHECKING:
    from panoptic.core.project.project import Project

logger = logging.getLogger(__name__)

#: finished jobs whose result is kept for a client that has not taken it yet
KEEP_RESULTS = 20
#: seconds a finished job that never showed in the task list is kept
KEEP_QUICK = 60.0


class ActionBusy(RuntimeError):
    """An action of the same `exclusive` group is running: `job`."""

    def __init__(self, action_id: str, job: Task):
        super().__init__(f'{action_id} cannot start: {job.state.name} is running')
        self.job = job


class JobCancelled(Exception):
    """The job a caller waited for was stopped."""


class Outcome(NamedTuple):
    """What a caller of `ActionPanel.run` gets: `returned` is what the action returned, as is."""
    job: Task
    returned: Any
    result: Result
    notifs: list


class CoreAction(Action):
    """An action of the backend: `fn(ctx, **inputs)`. Its signature says the inputs it takes:
    `check` refuses others, or of another type, before the action starts."""

    def __init__(self, fn: Callable, description: FunctionDescription, *, makes_task: bool,
                 version: Callable[[Project], Any] | None):
        super().__init__(fn, description, makes_task=makes_task)
        self.version = version
        params = list(inspect.signature(fn, eval_str=True).parameters.values())[1:]   # after ctx
        self._inputs = create_model(description.id, __config__=ConfigDict(extra='forbid'), **{
            p.name: (p.annotation, ... if p.default is p.empty else p.default) for p in params})

    def check(self, ctx: ActionContext) -> None:
        try:
            inputs = self._inputs.model_validate(ctx.ui_inputs)
        except ValidationError as e:
            first = e.errors()[0]
            raise ActionError(f"{self.id}: {'.'.join(map(str, first['loc']))}: {first['msg']}") from None
        ctx.ui_inputs = {name: getattr(inputs, name) for name in inputs.model_fields_set}

    def call(self, ctx: ActionContext) -> Any:
        return self._fn(ctx, **ctx.ui_inputs)


class ActionPanel(ActionRegistry):
    def __init__(self, project: Project):
        super().__init__()
        self._project = project
        # Finding the running job of an action and starting it is one step: one lock per
        # exclusive group or action
        self._locks: defaultdict[str, threading.Lock] = defaultdict(threading.Lock)
        self._locks_guard = threading.Lock()

    @property
    def _tasks(self):
        return self._project.task_manager

    # ------------------------------------------------------------------
    # The buttons
    # ------------------------------------------------------------------

    def add_core(self, action_id: str, fn: Callable, *, label: str | None = None, run: str = 'now',
                 unique: bool = False, version: Callable[[Project], Any] | None = None,
                 exclusive: str | None = None, stoppable: bool = True, makes_task: bool = False) -> None:
        """Add an action of the backend (see `core_actions.py`)."""
        doc = (fn.__doc__ or '').strip()
        self.actions[action_id] = CoreAction(fn, FunctionDescription(
            id=action_id, name=action_id, label=label, description=doc or None, run=run, unique=unique,
            exclusive=exclusive, stoppable=stoppable, results=declared_results(fn, None),
        ), makes_task=makes_task, version=version)

    def describe(self) -> list[dict]:
        """Every action, with the ids of its jobs under way. `owner`: its plugin, null for one of
        the backend."""
        running = defaultdict(list)
        for task in self._active():
            running[task.job.action].append(task.id)
        return [{**a.description.model_dump(mode='json'), 'owner': a.owner, 'jobs': running[i]}
                for i, a in list(self.actions.items())]

    # ------------------------------------------------------------------
    # Jobs
    # ------------------------------------------------------------------

    def start(self, action_id: str, ctx: ActionContext | None = None, *, user_id: str | None = None,
              origin: Any = None) -> Task:
        """Start an action, or return the job already doing the same work. Raises KeyError for an
        unknown action, `ActionError` for inputs it does not take, `ActionBusy` when its exclusive
        group is taken."""
        action = self.actions.get(action_id)
        if action is None:
            raise KeyError(f'Action {action_id!r} not found')
        ctx = ctx or ActionContext()
        ctx.user_id = ctx.user_id or user_id
        if isinstance(action, CoreAction):
            action.check(ctx)
        self._prune()
        desc = action.description
        if not desc.unique and not desc.exclusive:
            return self._launch(action, ctx, origin, None)
        key = self._unique_key(action, ctx) if desc.unique else None
        with self._lock_of(desc.exclusive or action_id):
            if key is not None:
                same = self._same_work(key)
                if same is not None:
                    return same
            if desc.exclusive:
                other = next((t for t in self._active() if t.job.exclusive == desc.exclusive), None)
                if other is not None:
                    raise ActionBusy(action_id, other)
            return self._launch(action, ctx, origin, key)

    def run(self, action_id: str, ctx: ActionContext | None = None, *, user_id: str | None = None,
            origin: Any = None) -> Outcome:
        """Start an action and wait for its end. Raises what the action raised, `JobCancelled`
        when it was stopped. The caller has the result: the server does not keep it."""
        return self.wait(self.start(action_id, ctx, user_id=user_id, origin=origin))

    def wait(self, job: Task) -> Outcome:
        """Wait for the end of a job and take its result, see `run`."""
        job.wait()
        outcome = Outcome(job, getattr(job, 'returned', None), job.job.result, job.job.notifs)
        self.taken(job)
        status = job_status(job)
        if status == FAILED:
            raise job.job.exception
        if status != DONE:
            raise JobCancelled(f'{job.state.name} was stopped')
        return outcome

    def jobs(self) -> list[Task]:
        """Every job of the project, oldest first: actions, imports, plugin tasks..."""
        return self._tasks.get_tasks()

    def job(self, job_id: str) -> Task | None:
        return self._tasks.get_task(job_id)

    def taken(self, job: Task) -> None:
        """A client has the result of `job`: the server forgets the job. The result of a unique
        action stays a while, others may want it."""
        if not job.state.finished:
            return
        job.job.dismissed = False
        self._tasks.unlist(job)
        if job.job.unique_key is None or job.job.result is None:
            self._tasks.forget(job.id)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _launch(self, action: Action, ctx: ActionContext, origin: Any, key: str | None) -> Task:
        desc = action.description
        # the client gives the id of a vector type, the action takes the type as it is now
        for param in desc.params:
            type_id = ctx.ui_inputs.get(param.name)
            if param.type in ('own_vector_type', 'vector_type') and type_id is not None:
                ctx.ui_inputs[param.name] = self._project.media.require_vector_type(type_id)
        queued = desc.run == 'queued'
        if action.makes_task:
            task = action.call(ctx)
            if task is None:   # nothing to do, said at once
                queued = False
                task = self._action_job(action, ctx, lambda: Done(), queued)
            elif action.owner is not None:
                _one_unit(task, ctx.user_id)
        else:
            task = self._action_job(action, ctx, lambda: action.call(ctx), queued)
        # the project's plugins stop with their tasks: `stop_owner_tasks`
        task.owner = task.owner or action.owner
        job = task.job
        job.action, job.user_id, job.origin = desc.id, ctx.user_id, origin
        job.unique_key, job.exclusive, job.stoppable = key, desc.exclusive, desc.stoppable
        job.reusable = getattr(action, 'version', None) is not None
        job.queued = queued
        if queued:
            return self._tasks.add_task(task)
        return self._tasks.start_now(task)

    def _action_job(self, action: Action, ctx: ActionContext, call: Callable[[], Any],
                    listed: bool) -> ActionJob:
        desc = action.description

        def fn():
            # every data.db write of one action (and of the tasks it queues, see
            # PluginProjectInterface.add_task) is one undoable group
            with write_group(author=ctx.user_id):
                return call()

        job = ActionJob(desc.id, desc.label or desc.name.replace('_', ' ').capitalize(), fn,
                        lambda returned: typed_result(returned, desc.hooks),
                        listed=listed)
        ctx.progress = job.job.progress
        return job

    def _active(self) -> list[Task]:
        return [t for t in self._tasks.get_tasks() if not t.state.finished]

    def _same_work(self, key: str) -> Task | None:
        """The job with this key that is under way, or done with a result still valid."""
        for task in reversed(self._tasks.get_tasks()):
            if task.job.unique_key != key or task.state.cancelled:
                continue
            if not task.state.finished or (task.job.reusable and task.job.result is not None):
                return task
        return None

    def _unique_key(self, action: Action, ctx: ActionContext) -> str:
        version = getattr(action, 'version', None)
        work = [action.id, ctx.ui_inputs, ctx.instance_ids, ctx.content_ids, ctx.subcontent_ids,
                version(self._project) if version else None]
        return hashlib.sha1(orjson.dumps(work, default=str, option=orjson.OPT_SORT_KEYS
                                         | orjson.OPT_NON_STR_KEYS
                                         | orjson.OPT_SERIALIZE_NUMPY)).hexdigest()

    def _lock_of(self, name: str) -> threading.Lock:
        with self._locks_guard:
            return self._locks[name]

    def _prune(self) -> None:
        """Forget old finished jobs: results hold ids of a whole corpus."""
        now = time.time()
        finished = [t for t in self._tasks.get_tasks() if t.state.finished and t.job.action]
        kept = 0
        for task in reversed(finished):
            job = task.job
            if job.result is not None:
                kept += 1
            if kept > KEEP_RESULTS:
                _drop_result(task)
            old = now - (job.ended_at or now) > KEEP_QUICK
            wanted = job.result is not None and (job.dismissed or job.reusable)
            if old and not job.listed and not wanted:
                self._tasks.forget(task.id)


def _drop_result(job: Task) -> None:
    job.job.result = None
    if isinstance(job, ActionJob):
        job.returned = None


def _one_unit(task: Task, author: str | None) -> None:
    """The data.db writes of a plugin's task are one undoable group."""
    start = task.start

    def start_in_group():
        with write_group(author):
            return start()
    task.start = start_in_group
