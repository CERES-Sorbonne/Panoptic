"""Panoptic entry point — FastAPI + Socket.IO backed by Panoptic."""
from __future__ import annotations

if __name__ == '__main__':
    from panoptic.console_encoding import force_utf8_output
    force_utf8_output()
    from panoptic.macos_openmp import ensure_single_openmp
    ensure_single_openmp()

import logging
import os
import signal
import threading
import time
import traceback
import webbrowser
from contextlib import asynccontextmanager

import msgspec
import msgspec.structs
import socketio
import uvicorn
from fastapi import FastAPI
import fastapi.encoders as _fe
from fastapi.exceptions import HTTPException, RequestValidationError

def _encode_msgspec_struct(s: msgspec.Struct) -> dict:
    return {f: getattr(s, f) for f in s.__struct_fields__}

_fe.ENCODERS_BY_TYPE[msgspec.Struct] = _encode_msgspec_struct
_fe.encoders_by_class_tuples[_encode_msgspec_struct] = (msgspec.Struct,)

from starlette.middleware.cors import CORSMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from panoptic.config import PanopticConfig, get_config
from panoptic.core.panoptic.panoptic import Panoptic
from panoptic.core.server.panoptic_server import PanopticServer
from panoptic.core.server.security import APP_ORIGINS, OriginGuard, is_loopback
from panoptic.routes.deps import set_dependencies
from panoptic.routes.panoptic_routes import panoptic_router
from panoptic.routes.action_routes import action_router
from panoptic.routes.project_routes import project_router

logger = logging.getLogger(__name__)


def get_db_path() -> str:
    return get_config().db


def _watch_parent():
    """Stop when the launcher that spawned us dies without stopping us (Ctrl+C, crash).

    The desktop app passes its pid in PANOPTIC_PARENT_PID. Linux kills us through
    PDEATHSIG already; macOS has no equivalent, so we poll: an orphan gets a new parent.
    Windows keeps the old ppid, so this does nothing there.
    """
    parent = os.getenv('PANOPTIC_PARENT_PID')
    if not parent or os.name == 'nt':
        return

    def loop():
        while os.getppid() == int(parent):
            time.sleep(1)
        logger.warning('launcher is gone, shutting down')
        # uvicorn handles SIGTERM as a graceful shutdown (lifespan closes the DBs)
        os.kill(os.getpid(), signal.SIGTERM)

    threading.Thread(target=loop, daemon=True, name='parent-watch').start()


def configure_logging() -> None:
    """Messages of the app go to stderr, with their time. uvicorn keeps its own format."""
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(name)s: %(message)s')
    for name in ('httpx', 'httpcore'):   # one line per request
        logging.getLogger(name).setLevel(logging.WARNING)


def create_app(panoptic: Panoptic, config: PanopticConfig) -> FastAPI:
    allowed_origins = [*APP_ORIGINS, *config.allowed_origins]
    dev = os.getenv('PANOPTIC_ENV', 'PROD') == 'DEV'

    # no origin check of its own ([]): OriginGuard covers the mounted app too
    sio    = socketio.AsyncServer(async_mode='asgi', cors_allowed_origins=[])
    server = PanopticServer(panoptic, sio)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        server.on_startup()
        yield
        await server.shutdown()
        panoptic.close()

    app = FastAPI(lifespan=lifespan, title='Panoptic')

    app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_credentials=False,
        allow_methods=['*'],
        allow_headers=['*'],
        expose_headers=['X-Dendro-Key'],
    )

    if config.gzip:
        from starlette.middleware.gzip import GZipMiddleware
        app.add_middleware(GZipMiddleware, minimum_size=1_000_000, compresslevel=4)

    # last added, so it runs first
    app.add_middleware(OriginGuard, allowed_origins=allowed_origins, loopback_only=is_loopback(config.host))

    app.mount('/socket.io', socketio.ASGIApp(sio))

    set_dependencies(panoptic, server)
    app.include_router(panoptic_router)
    app.include_router(project_router)
    app.include_router(action_router)

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException):
        return JSONResponse(
            status_code=exc.status_code,
            content={'name': 'HTTPException', 'message': str(exc.detail)},
        )

    @app.exception_handler(RequestValidationError)
    async def validation_exception_handler(request: Request, exc: RequestValidationError):
        return JSONResponse(
            status_code=422,
            content={'name': 'ValidationError', 'message': str(exc)},
        )

    @app.exception_handler(Exception)
    async def global_exception_handler(request: Request, exc: BaseException):
        # the exception is raised again after this answer: uvicorn logs its traceback
        logger.error('%s %s failed: %s: %s', request.method, request.url.path, type(exc).__name__, exc)
        content = {'name': type(exc).__name__, 'message': str(exc)}
        if dev:
            content['traceback'] = traceback.format_exception(type(exc), exc, exc.__traceback__)
        # this answer does not pass through CORSMiddleware
        origin = request.headers.get('origin')
        headers = {'Access-Control-Allow-Origin': origin, 'Vary': 'Origin'} if origin in allowed_origins else None
        return JSONResponse(status_code=500, headers=headers, content=content)

    html_dir = os.path.join(os.path.dirname(__file__), 'html')
    if os.path.isdir(html_dir):
        from starlette.staticfiles import StaticFiles
        app.mount('/', StaticFiles(directory=html_dir, html=True), name='static')

    return app


def front_url(config: PanopticConfig) -> str:
    """The address to open in the browser of this machine."""
    if os.getenv('PANOPTIC_ENV', 'PROD') == 'DEV':
        return 'http://localhost:5173/'
    host = config.host
    if not host or host in ('0.0.0.0', '::') or is_loopback(host):
        host = 'localhost'
    elif ':' in host:
        host = f'[{host}]'
    return f'http://{host}:{config.port}/'


def start():
    configure_logging()
    config = get_config()

    panoptic = Panoptic(config.db)
    panoptic.start()
    app = create_app(panoptic, config)

    if not is_loopback(config.host):
        logger.warning('Panoptic accepts connections from the network (host %r) and has no login: anyone who '
                       'can reach port %s can read and change the projects, read files and install plugins.',
                       config.host, config.port)

    if not os.environ.get('PANOPTIC_REMOTE'):
        webbrowser.open(front_url(config))

    _watch_parent()
    uvicorn.run(app, host=config.host, port=config.port)


if __name__ == '__main__':
    start()
