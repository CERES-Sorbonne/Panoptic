"""The data of a project over HTTP — prefixed /projects/{project_id}.

Read: `GET /state` (the structure), `/rows/{level}` and `/rows/{level}/column/{property}` (the rows
and values of a level, streamed), then `GET /delta` at each `changed` event of the `data` store.
Write: `POST /commit`, and nothing else. `POST /undo`, `/redo` and `/set_commit_active` switch
commits off and on; `/history` and `/commits` list them.

A level is `instance`, `file` (a picture, one per hash) or `subimage`.
"""
from __future__ import annotations

from typing import Annotated, Any, Iterator, Literal

import orjson
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from starlette.responses import Response, StreamingResponse

from panoptic.core.databases.datadb import levels, state
from panoptic.core.databases.datadb.api import Adapter
from panoptic.core.project.project import Project
from panoptic.routes.deps import MAX_INT, ClientSession, Int, OpenProject, UserId, json_response

data_router = APIRouter(prefix='/projects/{project_id}')

Level = Literal['instance', 'file', 'subimage']


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------

@data_router.get('/state')
def get_state(project: OpenProject, session: ClientSession):
    """The structure of the project and its sequence (`state.project_state`)."""
    with project._data_reader() as reader:
        answer = state.project_state(reader)
    if session:
        project.client_caught_up(session.id, answer['sequence'])
    return json_response(answer)


@data_router.get('/delta')
def get_delta(project: OpenProject, session: ClientSession, since: Int,
              level: Annotated[list[Level], Query()] = [],
              property_id: Annotated[list[Int] | None, Query()] = None):
    """What a client at sequence `since` must change (`state.delta`): the structure, and the rows
    and values of each `level`. `property_id`: the only properties whose values are sent.

    Asking `since=S` tells that the client applied everything up to S: the dead cells it has seen
    may be erased (layout §7 readers rule 4). Behind an erase, the answer is `{"reset": true}`:
    the client loads again."""
    with project._data_reader() as reader:
        answer = state.delta(reader, since, dict.fromkeys(level), property_id)
    if session:
        project.client_caught_up(session.id, since)
    return json_response(answer)


def _stream(project: Project, lines) -> StreamingResponse:
    """`lines(reader)` as NDJSON. On a connection of its own: a streamed response may go on in
    another thread. The first line is read before the answer starts, for its errors."""
    def generate() -> Iterator[bytes]:
        with project.conns.data_readonly() as conn:
            for line in lines(Adapter(conn)):
                yield orjson.dumps(line, option=orjson.OPT_SERIALIZE_NUMPY) + b'\n'

    chunks = generate()
    first = next(chunks)

    def all_chunks():
        try:
            yield first
            yield from chunks
        finally:
            chunks.close()
    return StreamingResponse(all_chunks(), media_type='application/x-ndjson')


@data_router.get('/rows/{level}')
def stream_rows(level: Level, project: OpenProject):
    """Every row of a level (`levels.rows_base_lines`)."""
    return _stream(project, lambda reader: levels.rows_base_lines(reader, level))


class RowIds(BaseModel):
    ids: list[Int]


@data_router.post('/rows/{level}')
def read_rows(level: Level, req: RowIds, project: OpenProject):
    """Some rows of a level, as one line of `GET /rows/{level}`. Unknown ids are left out."""
    with project._data_reader() as reader:
        return json_response(levels.level_rows(reader, level, set(req.ids)))


@data_router.get('/rows/{level}/column/{property_id}')
def stream_column(level: Level, property_id: Int, project: OpenProject):
    """The values of a property at a level, every row that has one (`levels.rows_column_lines`).
    400: the property has no values at this level."""
    try:
        return _stream(project, lambda reader: levels.rows_column_lines(reader, level, property_id))
    except KeyError:
        raise HTTPException(404, f'property {property_id} not found')
    except levels.LevelError as e:
        raise HTTPException(400, str(e))


class CellIds(BaseModel):
    ids: list[Int]
    property_ids: list[Int]


@data_router.post('/rows/{level}/values')
def read_values(level: Level, req: CellIds, project: OpenProject):
    """`{row_id: {property_id: value}}` of some rows, for a level too large to load by columns. A
    property without values at the level is skipped, a row without a value left out."""
    with project._data_reader() as reader:
        return json_response(levels.level_values(reader, level, req.ids, req.property_ids))


# ---------------------------------------------------------------------------
# The write
# ---------------------------------------------------------------------------

class _Part(BaseModel):
    model_config = ConfigDict(extra='forbid')


class PropertyGroupIn(_Part):
    id: Int
    name: str | None = None


class PropertyIn(_Part):
    id: Int
    name: str | None = None
    dtype: str | None = None
    mode: str | None = None
    property_group_id: Int | None = None


class TagIn(_Part):
    id: Int
    property_id: Int | None = None
    value: str | None = None
    parents: list[Int] | None = None
    color: Int | None = None


class InstanceIn(_Part):
    id: Int
    file_ids: list[Int]


class ValuesIn(_Part):
    property_id: Int
    level: Level
    ids: list[Int]
    values: list[Any]


class DeleteIn(_Part):
    instances: list[Int] | Literal['all'] = []
    properties: list[Int] = []
    tags: list[Int] = []
    property_groups: list[Int] = []
    folders: list[Int] = []
    file_sources: list[Int] = []


class CommitIn(_Part):
    property_groups: list[PropertyGroupIn] = []
    properties: list[PropertyIn] = []
    tags: list[TagIn] = []
    instances: list[InstanceIn] = []
    values: list[ValuesIn] = []
    merge_tags: list[Int] = []
    delete: DeleteIn = DeleteIn()


@data_router.post('/commit')
def commit(req: CommitIn, project: OpenProject, user_id: UserId):
    """The write of a user: one undoable commit, all of it or nothing. The payload, its rules and
    its answer `{commit_id, sequence, ids}`: `panoptic_datadb.user_commit`."""
    return json_response(project.commit(req.model_dump(exclude_unset=True), author=user_id))


# ---------------------------------------------------------------------------
# Commits
# ---------------------------------------------------------------------------

@data_router.post('/undo')
def undo(project: OpenProject, user_id: UserId):
    """Undo the caller's last change, never someone else's (layout §7 rule 6). 409 when the
    result would break the structure, or while that change is still being written."""
    done = project.undo(author=user_id)
    if done is None:
        raise HTTPException(400, 'Nothing to undo')
    return _commit_info(project, done)


@data_router.post('/redo')
def redo(project: OpenProject, user_id: UserId):
    """Redo the caller's last undone change. A new change ends what could be redone."""
    done = project.redo(author=user_id)
    if done is None:
        raise HTTPException(400, 'Nothing to redo')
    return _commit_info(project, done)


def _commit_info(project: Project, done) -> Response:
    with project._data_reader() as reader:
        return json_response(reader.commit_info(done))


@data_router.get('/history')
def get_history(project: OpenProject, user_id: UserId, scope: Literal['own', 'all'] = 'own'):
    """`{undo, redo}`, each `[{id, timestamp, author, source, own, tags, values}]`, oldest first:
    the caller's stacks, or everyone's to show them (only `own` ones can be undone)."""
    return json_response(project.data.history(user_id, scope))


@data_router.get('/commits')
def get_commits(project: OpenProject, limit: Annotated[int, Query(ge=1, le=MAX_INT)] = 500):
    """The commits, newest first."""
    with project._data_reader() as reader:
        return json_response(reader.commits(limit))


class CommitActive(BaseModel):
    id: Int
    active: bool


@data_router.post('/set_commit_active')
def set_commit_active(req: CommitActive, project: OpenProject):
    """Switch any commit off or on. 409 when the result would break the structure."""
    project.set_commit_active(req.id, req.active)
    return {'ok': True}
