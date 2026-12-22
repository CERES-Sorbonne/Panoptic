"""ActionJob: the task that runs the function of an action."""
from __future__ import annotations

import logging
import threading
from typing import Any, Callable

from panoptic.core.actions.progress import ProgressReporter
from panoptic.core.task.task import Task, TaskCancelled

logger = logging.getLogger(__name__)

#: seconds an action runs before it shows in the task list: quick ones never flash there
LIST_AFTER = 0.5

_current = threading.local()


def current_job() -> ActionJob | None:
    """The action job running on this thread."""
    return getattr(_current, 'job', None)


class ActionJob(Task):
    """Runs `fn()`. What the action reports to `progress` shows as the state of the task.

    `finish(returned)` turns what `fn` returned into `(result, notifs)`. Both run on the job's
    thread, so an error of either is the job's error."""

    def __init__(self, key: str, name: str, fn: Callable[[], Any],
                 finish: Callable[[Any], tuple[Any, list]], listed: bool = True):
        super().__init__()
        self.key = key
        self.name = name
        self._fn = fn
        self._finish = finish
        self.returned: Any = None   # what the action returned, as is
        self.job.listed = listed
        self.job.progress = ProgressReporter(self._mirror, self._check)
        self._mirrored: dict | None = None
        self._show_timer: threading.Timer | None = None

    # --- the task ------------------------------------------------------------------------------

    def start(self) -> None:
        _current.job = self
        if not self.job.listed:
            self._show_timer = threading.Timer(LIST_AFTER, self.show)
            self._show_timer.daemon = True
            self._show_timer.start()
        progress = self.job.progress
        try:
            returned = self._fn()
            self._check()
            result, notifs = self._finish(returned)
            if self._released.is_set():   # abandoned: nobody waits for it any more
                return
            self.returned, self.job.result, self.job.notifs = returned, result, notifs
            progress.done()
        except TaskCancelled:
            progress.cancel()
            raise
        except Exception as e:
            progress.fail(str(e) or type(e).__name__)
            raise
        finally:
            _current.job = None
            if self._show_timer is not None:
                self._show_timer.cancel()

    def show(self) -> None:
        """Put the job in the task list (once it has lasted, or when a client follows it)."""
        if not self.job.listed and not self._released.is_set():
            self.job.listed = True
            super()._notify()

    def _notify(self) -> None:
        if self.job.listed:
            super()._notify()

    def adopt(self, task: Task) -> Any:
        """Run `task` as this job's own work: one entry in the task list, showing its progress,
        and a stop reaches it."""
        task._cancel_event = self._cancel_event
        self.name = self.state.name = task.name
        self.state.vector_type_id = task.vector_type_id
        task.state.running = True

        def mirror(state) -> None:
            for field in ('step', 'detail', 'total', 'done', 'failed', 'workers', 'started_at'):
                setattr(self.state, field, getattr(state, field))
            self._notify()

        task.state.started_at = self.state.started_at
        task.on_progress(mirror)
        try:
            result = task.start()
            self._check()
            return result
        finally:
            task.state.running, task.state.finished = False, True
            task._finished_event.set()
            task._released.set()

    # --- progress ------------------------------------------------------------------------------

    def _check(self) -> None:
        if self.is_cancelled():
            raise TaskCancelled()

    def _mirror(self) -> None:
        """Copy the running step to the TaskState."""
        progress, state = self.job.progress, self.state
        if progress.title:
            self.name = state.name = progress.title
        step = progress.running_step()
        if step is None:
            self._notify()
            return
        state.step, state.detail = step['key'], step['detail']
        state.total, state.done, state.failed = step['total'] or 0, step['done'], step['failed']
        if self._mirrored != step['key']:
            self._mirrored = step['key']
            self.restart_clock()   # the rate and remaining time are the step's; it notifies
        else:
            self._notify()
