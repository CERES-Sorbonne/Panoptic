"""Progress and cancel of dendro tree builds, by a job id the client picks.

The client sends `job` with `/dendro/tree`, then polls `/dendro/progress?job=` and may call
`/dendro/cancel`. A job keeps its steps (`LoadProgress`) a while after it ends, so the last
poll still sees them.
"""
import threading
import time

from panoptic.core.project.load_progress import LoadProgress

#: seconds an ended job stays readable
KEEP = 60.0

#: the steps of a build, in order (the client translates the keys)
STEPS = ('vectors', 'cache', 'load', 'pca', 'kmeans', 'tree', 'order', 'coords', 'save')


class Cancelled(Exception):
    pass


class Job:
    def __init__(self, job_id: str):
        self.progress = LoadProgress(job_id, kind='dendro')
        self.progress.plan(*STEPS)
        self.cancelled = False
        self.ended_at: float | None = None

    def report(self, key: str | None = None, fraction: float | None = None,
               detail: str | None = None) -> None:
        """Start step `key` (when given), else update the running one. Raises `Cancelled`
        when the client asked to stop: called often, between batches or iterations."""
        if self.cancelled:
            raise Cancelled()
        if key is not None:
            self.progress.step(key, detail)
            if fraction is not None:
                self.progress.update(None, fraction)
        else:
            self.progress.update(detail, fraction)


_jobs: dict[str, Job] = {}
_lock = threading.Lock()


def start(job_id: str | None) -> Job:
    """A new job under `job_id` (an anonymous one when None: nobody polls it)."""
    job = Job(job_id or '')
    with _lock:
        now = time.monotonic()
        for k in [k for k, j in _jobs.items() if j.ended_at and now - j.ended_at > KEEP]:
            del _jobs[k]
        if job_id:
            _jobs[job_id] = job
    return job


def end(job: Job, error: str | None = None) -> None:
    if error is None:
        job.progress.done()
    else:
        job.progress.fail(error)
    job.ended_at = time.monotonic()


def snapshot(job_id: str) -> dict | None:
    with _lock:
        job = _jobs.get(job_id)
    return job.progress.snapshot() if job else None


def cancel(job_id: str) -> bool:
    with _lock:
        job = _jobs.get(job_id)
    if job is None:
        return False
    job.cancelled = True
    return True


def noop_report(key=None, fraction=None, detail=None) -> None:
    pass
