"""The HTTP error of what the project refuses, for every route (`install`).

- 404: a write or a read that names what does not exist;
- 403: a write on a read-only property, a path outside the allowed ones;
- 409: a write that would break the structure, an action whose group is busy, a stopped one;
- 400: any other refused write (layout §7 rule 9), an action that cannot do its work,
  what is not a path;
- 503: another write held data.db too long.

Nothing was written in each case. An error that is not here stays a 500: a bug of the backend.
"""
from __future__ import annotations

import sqlite3

from fastapi import FastAPI
from fastapi.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from panoptic.config import BadPath, ForbiddenPath
from panoptic.core.actions.panel import ActionBusy, JobCancelled
from panoptic.core.actions.results import ActionError
from panoptic_datadb.adapter import FileModeError
from panoptic_datadb.codec import ValueTypeError
from panoptic_datadb.errors import ConflictError, NotFoundError, ReadOnlyError, WriteError


def http_error(exc: BaseException) -> HTTPException | None:
    """The HTTP error a client gets for `exc`, None when it is not a refusal."""
    if isinstance(exc, HTTPException):
        return exc
    if isinstance(exc, ForbiddenPath):
        return HTTPException(403, str(exc))
    if isinstance(exc, NotFoundError):
        return HTTPException(404, str(exc))
    if isinstance(exc, ReadOnlyError):
        return HTTPException(403, f'Refused: {exc}')
    if isinstance(exc, ConflictError):
        return HTTPException(409, f'Refused: {exc}')
    if isinstance(exc, (WriteError, ValueTypeError, FileModeError)):
        return HTTPException(400, f'Refused: {exc}')
    if isinstance(exc, ActionBusy):
        return HTTPException(409, str(exc))
    if isinstance(exc, JobCancelled):
        return HTTPException(409, 'cancelled')
    if isinstance(exc, (ActionError, BadPath)):
        return HTTPException(400, str(exc))
    if isinstance(exc, sqlite3.OperationalError) and _is_lock_error(exc):
        return HTTPException(503, 'The project is busy with another write, try again',
                             headers={'Retry-After': '2'})
    return None


def _is_lock_error(exc: sqlite3.OperationalError) -> bool:
    msg = str(exc)
    return 'database is locked' in msg or 'database is busy' in msg


class bad_request:
    """`with bad_request():` a ValueError raised inside, how the application refuses an input, is a
    400 (one that has its own error keeps it)."""

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if isinstance(exc, ValueError) and http_error(exc) is None:
            raise HTTPException(400, str(exc)) from exc
        return False


def install(app: FastAPI) -> None:
    """Answer every refusal with its HTTP error, `{name, message}`."""
    async def answer(request: Request, exc: Exception) -> JSONResponse:
        error = http_error(exc)
        if error is None:   # an sqlite error that is not a lock
            raise exc
        return JSONResponse(status_code=error.status_code, headers=error.headers,
                            content={'name': 'HTTPException', 'message': str(error.detail)})

    for refused in (HTTPException, WriteError, ValueTypeError, FileModeError, ActionBusy, JobCancelled,
                    ActionError, BadPath, ForbiddenPath, sqlite3.OperationalError):
        app.add_exception_handler(refused, answer)
