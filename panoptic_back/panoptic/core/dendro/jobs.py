"""Progress and cancel of dendro tree builds, by the job id the client picks.

The client sends `job` with `/dendro/tree`, then polls `/dendro/progress?job=` and may call
`/dendro/cancel`. The build is the `dendro.tree` action, the client's id the `origin` of its job.
The job stays known a while after it ends, so the last poll still sees its steps.
"""
from __future__ import annotations

from typing import TYPE_CHECKING

from panoptic.core.project.load_progress import progress_snapshot

if TYPE_CHECKING:
    from panoptic.core.project.project import Project
    from panoptic.core.task.task import Task

ACTION = 'dendro.tree'


def find(project: Project, job_id: str) -> Task | None:
    """The last build started under `job_id`."""
    return next((t for t in reversed(project.actions.jobs())
                 if t.job.action == ACTION and t.job.origin == job_id), None)


def snapshot(project: Project, job_id: str) -> dict | None:
    job = find(project, job_id)
    return progress_snapshot(job.job.progress, job_id, 'dendro') if job else None


def cancel(project: Project, job_id: str) -> bool:
    job = find(project, job_id)
    return job is not None and project.stop_task(job.id)
