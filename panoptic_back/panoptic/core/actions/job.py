"""What a job is: any `Task` of the TaskManager, seen from the action panel.

`JobInfo` holds what a task has beyond its `TaskState`: who started it, where its result goes, how
it ended. `job_view` is the JSON the clients get for it, whatever kind of task it is.
"""
from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from panoptic.core.actions.progress import ProgressReporter
    from panoptic.core.task.task import Task

QUEUED, RUNNING, STOPPING = 'queued', 'running', 'stopping'
DONE, FAILED, CANCELLED = 'done', 'failed', 'cancelled'
ENDED = (DONE, FAILED, CANCELLED)


@dataclass
class JobError:
    name: str
    message: str

    @classmethod
    def of(cls, exc: BaseException) -> JobError:
        """`ActionError` carries its own name; any other exception goes by its type."""
        name = getattr(exc, 'action_error_name', None) or type(exc).__name__
        return cls(name=name, message=str(exc) or name)


@dataclass
class JobInfo:
    action: str | None = None        # id of the action that started it, None for other tasks
    user_id: str | None = None
    # Where the client puts the result (tab, group...). The server only keeps it.
    origin: Any = None
    created_at: float = field(default_factory=time.time)
    started_at: float | None = None
    ended_at: float | None = None

    unique_key: str | None = None    # same key: same work, shared
    reusable: bool = False           # its result stays valid for this key once done
    exclusive: str | None = None
    queued: bool = False             # it waits its turn: a caller should not wait for it
    stoppable: bool = True
    # False hides it from the task list: work too short to be worth showing
    listed: bool = True
    # Taken off the task list by a user before its result was read
    dismissed: bool = False

    progress: ProgressReporter | None = None   # None: the task only has its TaskState
    result: Any = None               # one of results.py
    notifs: list = field(default_factory=list)
    error: JobError | None = None
    exception: BaseException | None = None


def job_status(task: Task) -> str:
    state, job = task.state, task.job
    # `_released`: an abandoned thread may still change the live state
    if state.finished or task._released.is_set():
        if state.cancelled:
            return CANCELLED
        return FAILED if job.error is not None else DONE
    if state.running:
        return STOPPING if state.cancelled else RUNNING
    return QUEUED


def job_view(task: Task) -> dict:
    """The job as JSON, without its result (which can hold a whole corpus of ids)."""
    state, job = task.state, task.job
    status = job_status(task)
    if job.progress is not None:
        steps = job.progress.steps()
    elif state.step:
        steps = [_task_step(task, status)]
    else:
        steps = []
    end = job.ended_at or time.time()
    return {
        'id': task.id,
        'action': job.action,
        'key': task.key,
        'name': state.name,
        'owner': task.owner,
        'user_id': job.user_id,
        'origin': job.origin,
        'status': status,
        'stoppable': job.stoppable,
        'listed': job.listed,
        'step': state.step,
        'detail': state.detail,
        'done': state.done,
        'failed': state.failed,
        'total': state.total,
        'workers': state.workers,
        'vector_type_id': state.vector_type_id,
        'source': task.source,
        'eta_seconds': state.eta_seconds if status == RUNNING and state.total else None,
        'steps': steps,
        'created_at': job.created_at,
        'started_at': job.started_at,
        'ended_at': job.ended_at,
        'elapsed': None if job.started_at is None else round(end - job.started_at, 3),
        'error': None if job.error is None else {'name': job.error.name, 'message': job.error.message},
        'notifs': [{'type': n.type.value, 'name': n.name, 'message': n.message, 'data': n.data}
                   for n in job.notifs],
        # The kind of result waiting for the client, None when there is none (or no longer)
        'result_kind': getattr(job.result, 'kind', None),
    }


def _task_step(task: Task, status: str) -> dict:
    """The current step of a plain task, in the shape of `ProgressReporter.steps()`."""
    state = task.state
    seen = state.done + state.failed
    running = status in (RUNNING, STOPPING)
    return {
        'key': state.step, 'status': RUNNING if running else status, 'detail': state.detail,
        'fraction': seen / state.total if state.total and running else None,
        'ms': None if state.elapsed is None else round(state.elapsed * 1000),
        'done': state.done, 'failed': state.failed, 'total': state.total or None,
    }
