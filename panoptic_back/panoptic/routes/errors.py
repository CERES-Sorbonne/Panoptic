"""The HTTP error of what is refused, for every route (`install`).

- 404: something named by its id does not exist
- 403: a path outside the allowed ones
- 409: a conflict with the state of the project, an action or a maintenance under way, a stopped job
- 400: any other refusal
- 503: another program held the database too long

Nothing was written in each case. An error that is not here stays a 500: a bug of the backend."""
import sqlite3

from fastapi import FastAPI
from fastapi.exceptions import HTTPException
from starlette.requests import Request
from starlette.responses import JSONResponse

from panoptic.config import BadPath, ForbiddenPath
from panoptic.core.actions.panel import ActionBusy, JobCancelled
from panoptic.core.actions.results import ActionError
from panoptic.core.errors import BusyError, NotFoundError
from panoptic.core.panoptic.panoptic import ProjectKnownError
from panoptic.panoptic_databases.data.codec import ValueTypeError
from panoptic.panoptic_databases.data.errors import ConflictError, ContentHashTaken
from panoptic.panoptic_databases.data.errors import WriteError as DataError
from panoptic.panoptic_databases.data.reader import ReaderError
from panoptic.panoptic_databases.media.errors import WriteError as MediaError
from panoptic.panoptic_databases.panoptic.errors import WriteError as PanopticError
from panoptic.panoptic_databases.project.errors import WriteError as ProjectError
from panoptic.panoptic_databases.vectors.errors import WriteError as VectorsError

#: the first that matches counts
_STATUS = (
    (NotFoundError, 404), (ForbiddenPath, 403),
    ((ConflictError, ContentHashTaken, BusyError, ActionBusy, JobCancelled, ProjectKnownError), 409),
    ((DataError, ValueTypeError, ReaderError, MediaError, PanopticError, ProjectError, VectorsError, ActionError,
      BadPath), 400),
)
_REFUSED = tuple(c for classes, _ in _STATUS for c in (classes if isinstance(classes, tuple) else (classes,)))


def http_error(exc: BaseException) -> HTTPException | None:
    """The HTTP error of `exc`, None when it is not a refusal."""
    if isinstance(exc, HTTPException):
        return exc
    for classes, status in _STATUS:
        if isinstance(exc, classes):
            return HTTPException(status, str(exc) or 'cancelled')
    if isinstance(exc, sqlite3.OperationalError) and ('is locked' in str(exc) or 'is busy' in str(exc)):
        return HTTPException(503, 'Another program is writing to the project, try again',
                             headers={'Retry-After': '2'})
    return None


class bad_request:
    """`with bad_request():` a ValueError raised inside, how the application refuses an input, is a 400
    (one that has its own error keeps it)."""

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
                            content={'name': type(exc).__name__, 'message': str(error.detail)})

    for refused in (HTTPException, sqlite3.OperationalError, *_REFUSED):
        app.add_exception_handler(refused, answer)
