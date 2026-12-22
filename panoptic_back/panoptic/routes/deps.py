"""Shared dependency holders for panoptic2 routes."""
from __future__ import annotations

from typing import Annotated

from fastapi import HTTPException
from pydantic import Field

from panoptic.core.panoptic.panoptic import Panoptic
from panoptic.core.project.project import Project
from panoptic.core.server.panoptic_server import PanopticServer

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


def get_project(project_id: str) -> Project:
    project = _panoptic.get_project(project_id)
    if project is None:
        raise HTTPException(status_code=404, detail=f'Project {project_id!r} is not loaded')
    return project
