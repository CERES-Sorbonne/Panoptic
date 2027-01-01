import logging
import threading
import time
from abc import ABC, abstractmethod
from typing import Callable

from panoptic.core.actions.job import JobInfo
from panoptic.models.models import TaskState


class TaskCancelled(BaseException):
    """Raised inside a task's thread when the task does not stop by itself.

    It extends BaseException so that `except Exception` blocks in task code do not catch it.
    """


class Task(ABC):
    """A unit of background work run by the TaskManager.

    Every task can be stopped. A task that checks `is_cancelled()` between steps stops
    cleanly. A task that does not check is interrupted by the TaskManager (see
    TaskManager.stop_task), so the check is optional.
    """

    def __init__(self):
        self.key:  str      = type(self).__name__
        self.name: str      = self.key
        self.id:   str | None = None
        # Plugin that queued the task. Set by the plugin interface, None for core tasks.
        self.owner: str | None = None
        # Vector type the task computes vectors for, None for other tasks
        self.vector_type_id: int | None = None
        # What an import reads, `{id, dtype, root}`, None for other tasks. `id`: the source `root` is
        # in, None until a new one is made
        self.source: dict | None = None
        self.state = TaskState(id='unregistered', name=self.name, key=self.key)
        # Who started it, how it ended, what it returned (`ActionPanel`)
        self.job = JobInfo()

        self._cancel_event   = threading.Event()
        self._finished_event = threading.Event()
        # Owned by TaskManager: the thread running start(), and the event set once the
        # task no longer holds the queue (it returned, or its thread was abandoned).
        self._thread: threading.Thread | None = None
        self._released = threading.Event()
        self._progress_callbacks: list[Callable[[TaskState], None]] = []
        # Guards the progress counters: advance/add_failed run on several threads
        self._progress_lock = threading.Lock()

    def on_progress(self, callback: Callable[[TaskState], None]):
        self._progress_callbacks.append(callback)
        return self

    def stop(self):
        """Ask the task to stop. Use TaskManager.stop_task to stop a queued or running task."""
        self._cancel_event.set()

    def is_cancelled(self) -> bool:
        """True once a stop was requested. Check it between steps to stop cleanly."""
        return self._cancel_event.is_set()

    def set_step(self, step: str, detail: str | None = None):
        """Update the task's current phase, e.g. 'Scanning folder structure', 'Loading plugin'."""
        self.state.step = step
        self.state.detail = detail
        self._notify()

    def set_workers(self, workers: int):
        self.state.workers = workers
        self._notify()

    # ------------------------------------------------------------------
    # Progress  (each call notifies the UI; safe from any thread)
    #   Finishing needs nothing: TaskManager marks the task finished once start() returns.
    # ------------------------------------------------------------------

    def set_total(self, n: int):
        """Set the number of items the task will process."""
        with self._progress_lock:
            self.state.total = n
        self._notify()

    def advance(self, n: int = 1):
        """Count n more items as done."""
        with self._progress_lock:
            self.state.done += n
        self._notify()

    def add_failed(self, n: int = 1):
        """Count n more items as failed."""
        with self._progress_lock:
            self.state.failed += n
        self._notify()

    def restart_clock(self):
        """Restart the elapsed time, e.g. after loading a model, so the remaining-time
        estimate only counts the work itself."""
        self.state.started_at = time.monotonic()
        self._notify()

    def wait(self, timeout: float | None = None) -> bool:
        """Wait for the end of the task. False when `timeout` (seconds) came first."""
        return self._finished_event.wait(timeout)

    def _notify(self):
        """Internal: push the state to the listeners. Task code uses the methods above."""
        for cb in self._progress_callbacks:
            try:
                cb(self.state)
            except Exception as e:
                logging.error(f"Progress callback failed: {e}")

    def on_last(self) -> None:
        """Called by TaskManager after the last queued/running task of this key finishes.
        Also called when that last task was stopped, so the work done so far is used.
        Override to trigger post-batch work (e.g. rebuilding a Faiss index after all
        vector computation tasks complete).
        """
        pass

    @abstractmethod
    def start(self):
        pass
