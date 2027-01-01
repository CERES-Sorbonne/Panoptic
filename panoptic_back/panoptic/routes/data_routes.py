"""The data of a project over HTTP, prefixed /projects/{project_id}.

Read: `GET /state`, then the rows and the columns, streamed, then `GET /delta` at each `changed` event of the
`data` store. Write: `POST /commit`. `/undo`, `/redo` and `/commits/active` switch commits off and on.
The shapes are in `core/project/views.py`, the payload of a commit in `core/project/user_commit.py`."""
from typing import Annotated, Any, Iterator, Literal

import orjson
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, ConfigDict
from starlette.responses import StreamingResponse

from panoptic.core.project import views
from panoptic.core.project.project import Project
from panoptic.core.project.user_commit import TABLE_OF
from panoptic.panoptic_databases.data.reader import Reader
from panoptic.routes.deps import Int, OpenProject, UserId, json_response

data_router = APIRouter(prefix='/projects/{project_id}')

Kind = Literal['instance', 'content', 'subcontent', 'file']
Part = Literal['instances', 'contents', 'properties', 'property_groups', 'tags', 'tag_lists', 'files', 'folders',
               'sources']


# --- Reads

@data_router.get('/state')
def get_state(project: OpenProject):
    with project.data.reader() as reader:
        return json_response(views.state(reader))


@data_router.get('/delta')
def get_delta(project: OpenProject, since: Annotated[Int, Query(ge=0)]):
    """What a client at the sequence `since` must change. `reset`: it must load everything again."""
    with project.data.reader() as reader:
        return json_response(views.delta(reader, since))


def _stream(project: Project, lines) -> StreamingResponse:
    """`lines(reader)` as NDJSON, on a connection of its own: the answer can go on in another thread. The first line
    is read before the answer starts, for its errors."""
    def generate() -> Iterator[bytes]:
        with project.conns.readonly_data() as conn:
            for line in lines(Reader(conn)):
                yield orjson.dumps(line) + b'\n'

    chunks = generate()
    first = next(chunks)

    def every():
        try:
            yield first
            yield from chunks
        finally:
            chunks.close()
    return StreamingResponse(every(), media_type='application/x-ndjson')


@data_router.get('/rows/{kind}')
def stream_rows(kind: Kind, project: OpenProject):
    return _stream(project, lambda reader: views.row_lines(reader, kind))


class IdsIn(BaseModel):
    ids: list[Int]


@data_router.post('/rows/{kind}')
def read_rows(kind: Kind, req: IdsIn, project: OpenProject):
    """Some rows. An unknown id is left out."""
    with project.data.reader() as reader:
        return json_response(views.rows(reader, kind, req.ids))


@data_router.get('/columns/{property_id}')
def stream_column(property_id: Int, project: OpenProject):
    return _stream(project, lambda reader: views.column_lines(reader, property_id))


class CellsIn(BaseModel):
    ids: list[Int]
    property_ids: list[Int]


@data_router.post('/values')
def read_values(req: CellsIn, project: OpenProject):
    """The cells of some rows, for a project too large to load whole columns."""
    with project.data.reader() as reader:
        return json_response(views.values(reader, req.property_ids, req.ids))


@data_router.get('/deleted/{part}')
def get_deleted(part: Part, project: OpenProject, before: Int | None = None,
                limit: Annotated[int, Query(ge=1, le=1000)] = 100):
    """What a `restore` can bring back, the highest ids first."""
    with project.data.reader() as reader:
        return json_response(reader.deleted(TABLE_OF[part], before, limit))


@data_router.get('/sources/{source_id}')
def get_source(source_id: Int, project: OpenProject):
    """How a source is reached, without its secrets, its missing files and its last scan."""
    return json_response(project.interface.source_status(source_id))


# --- Writes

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
    tag_list_id: Int | None = None


class TagIn(_Part):
    id: Int
    property_id: Int | None = None
    value: str | None = None
    parents: list[Int] | None = None
    color: Int | None = None


class InstanceIn(_Part):
    id: Int
    contents: list[Int]


class SourceIn(_Part):
    id: Int
    name: str | None = None
    root_url: str | None = None


class ValuesIn(_Part):
    property_id: Int
    ids: list[Int]
    values: list[Any]


class CellTagsIn(_Part):
    property_id: Int
    ids: list[Int]
    tags: list[Any]


class CommitIn(_Part):
    property_groups: list[PropertyGroupIn] = []
    properties: list[PropertyIn] = []
    tags: list[TagIn] = []
    instances: list[InstanceIn] = []
    sources: list[SourceIn] = []
    values: list[ValuesIn] = []
    add_tags: list[CellTagsIn] = []
    remove_tags: list[CellTagsIn] = []
    merge_tags: list[Int] = []
    delete: dict[Part, list[Int] | Literal['all']] = {}
    restore: dict[Part, list[Int]] = {}


@data_router.post('/commit')
def commit(req: CommitIn, project: OpenProject, user_id: UserId):
    """The change of a user, undone in one step, all or nothing. `{commit_id, sequence, ids}`.

    Deleting sources also deletes the contents that have files only in them, not in another alive source.
    Missing files from a scan are not deleted, so their contents stay. A delete through this route is
    soft and undoable; the `source.delete` action additionally purges a source for good (and
    `source.purge` retries it)."""
    return json_response(project.user_commit(req.model_dump(exclude_unset=True), user_id))


@data_router.post('/undo')
def undo(project: OpenProject, user_id: UserId):
    """Undo the last change of the user, never that of someone else."""
    done = project.data.undo(user_id)
    if done is None:
        raise HTTPException(400, 'Nothing to undo')
    return done


@data_router.post('/redo')
def redo(project: OpenProject, user_id: UserId):
    done = project.data.redo(user_id)
    if done is None:
        raise HTTPException(400, 'Nothing to redo')
    return done


@data_router.get('/history')
def get_history(project: OpenProject, user_id: UserId):
    """`{undo, redo}`: what the user can undo and redo, the next one to switch last."""
    return project.data.undo_lists.view(user_id)


@data_router.get('/commits')
def get_commits(project: OpenProject, before: Int | None = None,
                limit: Annotated[int, Query(ge=1, le=10_000)] = 500):
    """The commits of everyone, newest first."""
    with project.data.reader() as reader:
        return json_response(reader.commits(before, limit))


class CommitActive(BaseModel):
    id: Int
    active: bool


@data_router.post('/commits/active')
def set_commit_active(req: CommitActive, project: OpenProject):
    """Switch a commit of the history off or on, with its group. `{switched: [commit id]}`."""
    return {'switched': project.data.set_commit_active(req.id, req.active)}
