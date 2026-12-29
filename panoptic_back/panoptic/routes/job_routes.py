"""Everything long of a project over HTTP — prefixed /projects/{project_id}.

Imports, exports, counts, trees, upkeep of the files, the actions of the plugins: one way to start,
follow and stop them. What the actions of the backend take is in `core_actions`.

- `GET /panel`: every action, and its jobs under way;
- `POST /jobs`: start an action;
- `GET /jobs`, `GET /jobs/{id}`: the jobs, running or ended. After a reload the client finds its
  own by their `origin` and `user_id`;
- `GET /jobs/{id}/result`: the result, kept until `DELETE /jobs/{id}`;
- `POST /jobs/{id}/stop`; `DELETE /jobs`: take the finished ones off the list.

The `jobs` event sends the same list as `GET /jobs` whenever one moves. A job id holds a `#`:
encode it in a URL.
"""
from __future__ import annotations

from typing import Any

from anyio import from_thread
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from starlette.requests import Request
from starlette.responses import Response

from panoptic.core.actions.action_job import ActionJob
from panoptic.core.actions.job import job_view
from panoptic.core.actions.results import Binary
from panoptic.core.project.project import Project
from panoptic.core.task.task import Task
from panoptic.models.action_models import ActionContext
from panoptic.routes.deps import Int, OpenProject, UserId, json_response

job_router = APIRouter(prefix='/projects/{project_id}')

#: longest time a request may wait for its result, in ms
MAX_WAIT = 30_000


def _job(project: Project, job_id: str) -> Task:
    task = project.actions.job(job_id)
    if task is None:
        raise HTTPException(404, f'Job {job_id!r} not found')
    return task


class ContextIn(BaseModel):
    """What an action was started on, and the inputs the user gave it."""
    instance_ids: list[Int] | None = None
    file_ids: list[Int] | None = None   # contents, selected at the file level
    subimage_ids: list[Int] | None = None   # subimages selected at the subimage level
    group_name: str | None = None
    ui_inputs: dict = {}


def _context(project: Project, req: ContextIn) -> ActionContext:
    """The context of the action. Its `file_ids`, when not sent: the parent files of the selected
    subimages, else the cover files of the selected instances; its `sha1s`: their hex sha1, same
    order, files of another hash left out."""
    from panoptic.core.databases.datadb.levels import subimage_files
    from panoptic_datadb import plugin_api
    ctx = ActionContext(**req.model_dump())
    if not ctx.file_ids and not ctx.instance_ids and not ctx.subimage_ids:
        return ctx
    with project._data_reader() as a:
        if not ctx.file_ids and ctx.subimage_ids:
            ctx.file_ids = subimage_files(a, ctx.subimage_ids)
        elif not ctx.file_ids:
            ctx.file_ids = plugin_api.cover_contents(a.reader, list(dict.fromkeys(ctx.instance_ids)))
        hashes = a.reader.content_hashes(ctx.file_ids)
    ctx.sha1s = [hashes[f] for f in ctx.file_ids if f in hashes]
    return ctx


@job_router.get('/panel')
def get_panel(project: OpenProject):
    """Every action, of the backend (`owner` null) and of the plugins, with its inputs."""
    return project.actions.describe()


class StartJobRequest(BaseModel):
    action: str
    context: ContextIn = ContextIn()
    origin: Any = None      # given back with the job: where the client puts the result
    wait_ms: Int = 0        # wait this long for the result, to get it in the same answer


@job_router.post('/jobs')
def start_job(req: StartJobRequest, request: Request, project: OpenProject, user_id: UserId):
    """Start an action, or join the job already doing the same work. Answers `{'job', 'result'}`;
    `result` is null when the job is not done after `wait_ms`, gives none, or gives bytes (`binary`:
    see `/result`). An action refused at once is an HTTP error (400 for its inputs, 409 when
    another action of its group is running); one that fails later is a job with an `error`."""
    if req.action not in project.actions.actions:
        raise HTTPException(404, f'Action {req.action!r} not found')
    job = project.actions.start(req.action, _context(project, req.context),
                                user_id=user_id, origin=req.origin)
    done = job.wait(max(0, min(req.wait_ms, MAX_WAIT)) / 1000)
    result = job.job.result
    if not done or isinstance(result, Binary) or from_thread.run(request.is_disconnected):
        # followed through the list from now on
        if isinstance(job, ActionJob) and not done:
            job.show()
        return json_response({'job': job_view(job), 'result': None})
    view = job_view(job)
    project.actions.taken(job)
    return json_response({'job': view, 'result': result.payload() if result is not None else None})


@job_router.get('/jobs')
def get_jobs(project: OpenProject):
    return json_response([job_view(t) for t in project.actions.jobs() if t.job.listed])


@job_router.get('/jobs/{job_id}')
def get_job(job_id: str, project: OpenProject):
    return json_response(job_view(_job(project, job_id)))


@job_router.get('/jobs/{job_id}/result')
def get_job_result(job_id: str, project: OpenProject):
    """The result of a finished job, null when it gives none, its bytes for a `binary` one. 409
    while it runs."""
    job = _job(project, job_id)
    if not job.state.finished:
        raise HTTPException(409, f'Job {job_id!r} is not finished')
    result = job.job.result
    if isinstance(result, Binary):
        return Response(result.data, media_type='application/octet-stream', headers=result.headers)
    return json_response(result.payload() if result is not None else None)


@job_router.post('/jobs/{job_id}/stop')
def stop_job(job_id: str, project: OpenProject):
    job = _job(project, job_id)
    if not project.stop_task(job_id):
        what = 'is not queued or running' if job.state.finished else 'cannot be stopped'
        raise HTTPException(409, f'{job.state.name} {what}')
    return {'ok': True}


@job_router.delete('/jobs')
def delete_finished_jobs(project: OpenProject):
    """Take every finished job off the list. A result no client took stays, for the one that
    asks for it by its job."""
    project.dismiss_finished_tasks()
    return {'ok': True}


@job_router.delete('/jobs/{job_id}')
def delete_job(job_id: str, project: OpenProject):
    """Take a finished job off the list, its result with it."""
    job = _job(project, job_id)
    if not job.state.finished:
        raise HTTPException(409, f'Job {job_id!r} is not finished')
    project.actions.taken(job)
    return {'ok': True}
