"""What the routes are given: the project of the URL, the client that asks."""
from __future__ import annotations

from typing import Annotated, Any

import msgspec
import orjson
from fastapi import Depends, HTTPException
from pydantic import Field
from starlette.responses import Response

from panoptic.core.panoptic.panoptic import Panoptic
from panoptic.core.project.project import Project
from panoptic.core.server.panoptic_server import PanopticServer
from panoptic.core.server.sessions import Session

MAX_INT = 2**63 - 1

#: an integer SQLite can hold: a bigger one in a request is a 422
Int = Annotated[int, Field(ge=-MAX_INT - 1, le=MAX_INT)]

_panoptic: Panoptic | None = None
_server:   PanopticServer | None = None


def set_dependencies(panoptic: Panoptic, server: PanopticServer) -> None:
    global _panoptic, _server
    _panoptic = panoptic
    _server   = server


def get_panoptic() -> Panoptic:
    return _panoptic


def get_server() -> PanopticServer:
    return _server


async def _project(project_id: str) -> Project:
    project = _panoptic.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail=f'Project {project_id!r} is not loaded')
    return project


async def _session(connection_id: str | None = None) -> Session | None:
    """The session of the client (`connection_id`, the one its socket has), None for a script,
    which sends none. An unknown one is refused, not taken for someone else: its client must open
    its socket first."""
    if connection_id is None:
        return None
    session = _server.sessions.get(connection_id)
    if session is None:
        raise HTTPException(401, 'Unknown connection_id: open the socket first')
    return session


async def _client(session: ClientSession) -> Session:
    if session is None:
        raise HTTPException(400, 'connection_id is required')
    return session


async def _user_id(session: ClientSession) -> str:
    return (session.user if session else _server.default_user()).id


#: the project of the URL
OpenProject = Annotated[Project, Depends(_project)]
#: the session of the client, None for a script
ClientSession = Annotated[Session | None, Depends(_session)]
#: the session of the client, for what only a client can ask
Client = Annotated[Session, Depends(_client)]
#: the id of the user who asks: the one of the session, the default user for a script
UserId = Annotated[str, Depends(_user_id)]


def json_response(value: Any) -> Response:
    data = orjson.dumps(value, default=msgspec.to_builtins,
                        option=orjson.OPT_SERIALIZE_NUMPY | orjson.OPT_NON_STR_KEYS)
    return Response(data, media_type='application/json')


def as_dict(obj: msgspec.Struct) -> dict:
    """A row of one of the files of a project, by field name (the structs are arrays in JSON)."""
    return {name: getattr(obj, name) for name in obj.__struct_fields__}
