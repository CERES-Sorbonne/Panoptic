"""The action panel of a project over HTTP — prefixed /projects/{project_id}.

- `GET /panel`: every action a client may start, and its jobs under way;
- `POST /jobs`: start an action;
- `GET /jobs`, `GET /jobs/{id}`: the jobs, running or ended. After a reload the client finds its
  own by their `origin` and `user_id`;
- `GET /jobs/{id}/result`: the result, kept until `DELETE /jobs/{id}`.

The `jobs` event sends the same list as `GET /jobs` whenever one moves. A job id holds a `#`:
encode it in a URL.
"""
from __future__ import annotations

from typing import Any

import msgspec
import orjson
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel
from starlette.requests import Request
from starlette.responses import Response

from panoptic.core.actions.action_job import ActionJob
from panoptic.core.actions.job import job_view
from panoptic.core.actions.panel import ActionBusy
from panoptic.core.actions.results import ActionError
from panoptic.core.project.project import Project
from panoptic.core.task.task import Task
from panoptic.routes.project_routes import ActionContextRequest, _dep, action_context, client_left

action_router = APIRouter(prefix='/projects/{project_id}')

#: longest time a request may wait for its result, in ms
MAX_WAIT = 30_000


def _json(value: Any) -> Response:
    data = orjson.dumps(value, default=msgspec.to_builtins,
                        option=orjson.OPT_SERIALIZE_NUMPY | orjson.OPT_NON_STR_KEYS)
    return Response(data, media_type='application/json')


def _job(project: Project, job_id: str) -> Task:
    task = project.actions.job(job_id)
    if task is None:
        raise HTTPException(404, f'Job {job_id!r} not found')
    return task


@action_router.get('/panel')
def get_panel(project: Project = Depends(_dep)):
    return project.actions.describe()


class StartJobRequest(BaseModel):
    action: str
    context: ActionContextRequest = ActionContextRequest()
    origin: Any = None      # given back with the job: where the client puts the result
    wait_ms: int = 0        # wait this long for the result, to get it in the same answer


@action_router.post('/jobs')
def start_job(req: StartJobRequest, request: Request, project: Project = Depends(_dep),
              user_id: str = None):
    """Start an action, or join the job already doing the same work. Answers
    `{'job', 'result'}`; `result` is null when the job is not done after `wait_ms`, or gives
    none. 409 when another action of its group is running."""
    action = project.actions.actions.get(req.action)
    if action is None or not getattr(action, 'public', True):
        raise HTTPException(404, f'Action {req.action!r} not found')
    try:
        job = project.actions.start(req.action, action_context(project, req.context),
                                    user_id=user_id, origin=req.origin)
    except ActionBusy as e:
        raise HTTPException(409, str(e)) from e
    except ActionError as e:   # refused before there was a job
        raise HTTPException(400, str(e)) from e
    done = job.wait(max(0, min(req.wait_ms, MAX_WAIT)) / 1000)
    if not done or client_left(request):
        # followed through the list from now on
        if isinstance(job, ActionJob):
            job.show()
        return _json({'job': job_view(job), 'result': None})
    view, result = job_view(job), job.job.result
    project.actions.taken(job)
    return _json({'job': view, 'result': result.payload() if result is not None else None})


@action_router.get('/jobs')
def get_jobs(project: Project = Depends(_dep)):
    return _json([job_view(t) for t in project.actions.jobs() if t.job.listed])


@action_router.get('/jobs/{job_id}')
def get_job(job_id: str, project: Project = Depends(_dep)):
    return _json(job_view(_job(project, job_id)))


@action_router.get('/jobs/{job_id}/result')
def get_job_result(job_id: str, project: Project = Depends(_dep)):
    """The result of a finished job, null when it gives none. 409 while it runs."""
    job = _job(project, job_id)
    if not job.state.finished:
        raise HTTPException(409, f'Job {job_id!r} is not finished')
    result = job.job.result
    return _json(result.payload() if result is not None else None)


@action_router.post('/jobs/{job_id}/stop')
def stop_job(job_id: str, project: Project = Depends(_dep)):
    job = _job(project, job_id)
    if not project.stop_task(job_id):
        what = 'is not queued or running' if job.state.finished else 'cannot be stopped'
        raise HTTPException(409, f'{job.state.name} {what}')
    return {'ok': True}


@action_router.delete('/jobs/{job_id}')
def delete_job(job_id: str, project: Project = Depends(_dep)):
    """Take a finished job off the list, its result with it."""
    job = _job(project, job_id)
    if not job.state.finished:
        raise HTTPException(409, f'Job {job_id!r} is not finished')
    project.actions.taken(job)
    return {'ok': True}
