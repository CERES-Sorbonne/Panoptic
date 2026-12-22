"""Panoptic-level routes — project/plugin registry and filesystem helpers."""
from __future__ import annotations

import os
import pathlib
import sys
from importlib import metadata
from sys import platform

import anyio
import msgspec
import psutil
from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import BaseModel
from starlette.requests import Request
from starlette.responses import FileResponse, Response

from panoptic import __version__ as panoptic_version
from panoptic.config import get_config, is_allowed_path
from panoptic.core.file_source.processing import IMAGE_EXTENSIONS
from panoptic.core.plugin.plugin_installer import CudaTorchUpgradeError
from panoptic.core.project.conversion import STATUS_OK, check_project
from panoptic.routes.deps import get_panoptic, get_server, set_dependencies   # re-export

panoptic_router = APIRouter()

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _json(obj) -> Response:
    return Response(msgspec.json.encode(obj), media_type='application/json')


def require_allowed_path(path: str) -> None:
    if '\0' in path:
        raise HTTPException(400, 'Not a path')
    if not is_allowed_path(path):
        raise HTTPException(403, f'{path} is outside the allowed data paths')


# ---------------------------------------------------------------------------
# Panoptic state — split into focused endpoints
# ---------------------------------------------------------------------------

@panoptic_router.get('/projects')
def get_projects_route():
    return _json(get_panoptic().get_projects_state())


@panoptic_router.get('/plugins')
def get_plugins_state_route():
    return _json(get_panoptic().get_plugins())


@panoptic_router.get('/users')
def get_users_route():
    return _json([msgspec.structs.asdict(u) for u in get_panoptic().get_users()])


class UserCreateRequest(BaseModel):
    name: str

class UserConnectRequest(BaseModel):
    user_id: str


@panoptic_router.post('/users')
async def create_user_route(req: UserCreateRequest):
    try:
        user = get_panoptic().create_user(req.name)
    except ValueError as e:
        raise HTTPException(400, str(e))
    await get_server()._emit_update_users()
    return _json(msgspec.structs.asdict(user))


@panoptic_router.delete('/users/{user_id}')
async def delete_user_route(user_id: str):
    from panoptic.core.databases.panoptic.panoptic_db import DEFAULT_USER_ID
    if user_id == DEFAULT_USER_ID:
        raise HTTPException(400, "Cannot delete the default user")
    get_panoptic().delete_user(user_id)
    await get_server()._emit_update_users()
    return {}


@panoptic_router.post('/connect_user')
async def connect_user_route(req: UserConnectRequest, request: Request):
    connection_id = request.query_params.get('connection_id')
    server = get_server()
    user = next((u for u in get_panoptic().get_users() if u.id == req.user_id), None)
    if not user:
        raise HTTPException(404, "User not found")
    state = server._connection_states.get(connection_id)
    if state:
        state.user = user
    last_project = server._user_last_project.get(user.id)
    known_ids = {p.id for p in get_panoptic().db.get_projects()}
    if last_project and last_project in known_ids and (
            state is None or last_project not in (state.connected_project, state.loading_project)):
        await server._load_project(last_project, connection_id)
    else:
        await server._emit_connection_state(connection_id)
    return {}


@panoptic_router.post('/disconnect_user')
async def disconnect_user_route(request: Request):
    connection_id = request.query_params.get('connection_id')
    server = get_server()
    from panoptic.core.databases.panoptic.panoptic_db import DEFAULT_USER_ID
    default_user = next((u for u in get_panoptic().get_users() if u.id == DEFAULT_USER_ID), None)
    state = server._connection_states.get(connection_id)
    if state and default_user:
        state.user = default_user
    await server._emit_connection_state(connection_id)
    return {}


# ---------------------------------------------------------------------------
# User data  (per-user key/value store, shared by all projects)
# ---------------------------------------------------------------------------

class UserDataRequest(BaseModel):
    key: str
    data: object


def _request_user_id(request: Request) -> str:
    """Id of the user behind the request's connection, the default user otherwise."""
    from panoptic.core.databases.panoptic.panoptic_db import DEFAULT_USER_ID
    state = get_server()._connection_states.get(request.query_params.get('connection_id'))
    return state.user.id if state and state.user else DEFAULT_USER_ID


@panoptic_router.get('/user_data/{key:path}')
def get_user_data_route(key: str, request: Request):
    row = get_panoptic().db.get_user_data(_request_user_id(request), key)
    return _json(row.data if row else None)


@panoptic_router.post('/user_data')
def set_user_data_route(req: UserDataRequest, request: Request):
    from panoptic.core.databases.panoptic.models import UserData
    # null forgets the key
    get_panoptic().db.set_user_data(UserData(user_id=_request_user_id(request), key=req.key, data=req.data))
    return {'ok': True}


# ---------------------------------------------------------------------------
# Project management
# ---------------------------------------------------------------------------

class ProjectCreateRequest(BaseModel):
    name: str
    path: str

class ProjectImportRequest(BaseModel):
    path: str

class ProjectUpdateRequest(BaseModel):
    id: str
    name: str | None = None
    excluded_plugins: list[str] | None = None

class ProjectDeleteRequest(BaseModel):
    id: str
    delete_files: bool = False

class ProjectLoadRequest(BaseModel):
    id: str

class ProjectCloseRequest(BaseModel):
    id: str


@panoptic_router.post('/create_project')
async def create_project_route(req: ProjectCreateRequest, request: Request):
    require_allowed_path(req.path)
    connection_id = request.query_params.get('connection_id')
    try:
        key = await anyio.to_thread.run_sync(
            lambda: get_panoptic().create_project(req.name, req.path)
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    await get_server()._load_project(key.id, connection_id)
    return _json(get_panoptic().get_projects_state())


@panoptic_router.post('/import_project')
async def import_project_route(req: ProjectImportRequest, request: Request):
    require_allowed_path(req.path)
    connection_id = request.query_params.get('connection_id')
    try:
        key = await anyio.to_thread.run_sync(
            lambda: get_panoptic().import_project(req.path)
        )
    except ValueError as e:
        raise HTTPException(400, str(e))
    # an outdated project stays registered and is offered for conversion on the home page
    if check_project(key.path).status == STATUS_OK:
        await get_server()._load_project(key.id, connection_id)
    else:
        await get_server()._emit_update_projects()
    return _json(get_panoptic().get_projects_state())


@panoptic_router.post('/convert_project')
async def convert_project_route(req: ProjectLoadRequest):
    try:
        await anyio.to_thread.run_sync(lambda: get_panoptic().convert_project(req.id))
    except ValueError as e:
        raise HTTPException(400, str(e))
    await get_server()._emit_update_projects()
    return _json(get_panoptic().get_projects_state())


@panoptic_router.post('/load')
async def load_project_route(req: ProjectLoadRequest, request: Request):
    connection_id = request.query_params.get('connection_id')
    try:
        await get_server()._load_project(req.id, connection_id)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return _json(get_panoptic().get_projects_state())


@panoptic_router.post('/close')
async def close_project_route(req: ProjectCloseRequest, request: Request):
    connection_id = request.query_params.get('connection_id')
    await get_server()._close_project(req.id, connection_id)
    return _json(get_panoptic().get_projects_state())


@panoptic_router.post('/update_project')
def update_project_route(req: ProjectUpdateRequest, background_tasks: BackgroundTasks):
    try:
        get_panoptic().update_project(req.id, name=req.name, excluded_plugins=req.excluded_plugins)
    except ValueError as e:
        raise HTTPException(400, str(e))
    background_tasks.add_task(get_server()._emit_update_projects)
    return _json(get_panoptic().get_projects_state())


@panoptic_router.post('/delete_project')
def delete_project_route(req: ProjectDeleteRequest, background_tasks: BackgroundTasks):
    try:
        get_panoptic().delete_project(req.id, delete_files=req.delete_files)
    except ValueError as e:
        raise HTTPException(404, str(e))
    background_tasks.add_task(get_server()._emit_update_projects)
    return _json(get_panoptic().get_projects_state())


# ---------------------------------------------------------------------------
# Plugin management
# ---------------------------------------------------------------------------

class AddPluginRequest(BaseModel):
    name: str
    source: str
    source_type: str  # 'pip' | 'git' | 'path'

class DeletePluginRequest(BaseModel):
    plugin_id: str


@panoptic_router.post('/plugins')
def add_plugin_route(req: AddPluginRequest):
    try:
        key = get_panoptic().add_plugin(req.name, req.source, req.source_type)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return _json(key)


@panoptic_router.post('/plugin/update')
def update_plugin_route(req: DeletePluginRequest):
    restart_required, cuda_torch_blocked = False, None
    try:
        restart_required = get_panoptic().reinstall_plugin(req.plugin_id)
    except CudaTorchUpgradeError as e:
        # an expected outcome the UI explains (translated), not a backend error
        cuda_torch_blocked = e.torch
    except ValueError as e:
        raise HTTPException(400, str(e))
    return _json({'restart_required': restart_required, 'cuda_torch_blocked': cuda_torch_blocked})


@panoptic_router.delete('/plugins')
def del_plugin_route(plugin_id: str):
    get_panoptic().delete_plugin(plugin_id)
    return _json(get_panoptic().get_plugins())


# ---------------------------------------------------------------------------
# Image file serving  (raw file path, no project context)
# ---------------------------------------------------------------------------

@panoptic_router.get('/images/{file_path:path}')
def get_image_file(file_path: str):
    """An image of the disk, for the previews of the file explorer. Other files are refused."""
    if platform in ('linux', 'linux2', 'darwin') and not file_path.startswith('/'):
        file_path = '/' + file_path
    require_allowed_path(file_path)
    if not file_path.lower().endswith(IMAGE_EXTENSIONS):
        raise HTTPException(400, f'{file_path} is not an image')
    if not os.path.isfile(file_path):
        raise HTTPException(404, f'{file_path} not found')
    return FileResponse(path=file_path)


# ---------------------------------------------------------------------------
# Filesystem browser
# ---------------------------------------------------------------------------

def _images_in_folder(folder_path: str) -> list[str]:
    try:
        names = os.listdir(folder_path)
    except OSError:   # an unplugged or protected folder
        return []
    return [os.path.join(folder_path, n) for n in names if n.lower().endswith(IMAGE_EXTENSIONS)]


def _list_contents(full_path: str = '/') -> dict:
    paths = [os.path.join(full_path, p) for p in os.listdir(full_path)]
    # No per-subfolder image count: it lists every child folder, which can take
    # seconds when one is large or on a slow volume (symlink to a USB/exFAT drive).
    directories = [
        {
            'path': p,
            'name': pathlib.Path(p).name,
            'isProject': os.path.exists(os.path.join(p, 'project.db')),
        }
        for p in paths if os.path.isdir(p)
    ]
    files = [
        {'path': p, 'name': pathlib.Path(p).name}
        for p in paths if os.path.isfile(p)
    ]
    images = [p for p in paths if p.lower().endswith(IMAGE_EXTENSIONS)]
    return {'images': images[:40], 'directories': directories, 'files': files}


@panoptic_router.get('/filesystem/ls/{path:path}')
def filesystem_ls(path: str = ''):
    if platform in ('linux', 'linux2', 'darwin') and not path.startswith('/'):
        path = '/' + path
    require_allowed_path(path)
    try:
        return _list_contents(path)
    except (FileNotFoundError, NotADirectoryError):
        raise HTTPException(404, f'Folder {path} not found')
    except PermissionError:
        raise HTTPException(403, f'No permission to read {path}')
    except OSError as e:
        raise HTTPException(400, f'Cannot read {path}: {e.strerror or e}')


@panoptic_router.get('/filesystem/info')
def filesystem_info():
    data_paths = get_config().data_paths
    if data_paths:
        roots = [
            {'path': d.path, 'name': d.alias, 'images': len(_images_in_folder(d.path))}
            for d in data_paths if os.path.isdir(d.path)
        ]
        return {'partitions': [], 'fast': roots, 'restricted': True}
    partitions = [
        p for p in psutil.disk_partitions()
        if not p.mountpoint.startswith('/System')
    ]
    mounted = [
        {'path': p.mountpoint, 'name': p.mountpoint, 'images': len(_images_in_folder(p.mountpoint))}
        for p in partitions
    ]
    home = str(pathlib.Path.home())
    fast = [{'path': home, 'name': 'Home', 'images': len(_images_in_folder(home))}]
    home_dirs = _list_contents(home)['directories']
    fast.extend(d for d in home_dirs if d['name'] in ('Documents', 'Downloads', 'Desktop', 'Images', 'Pictures'))
    return {'partitions': mounted, 'fast': fast, 'restricted': False}


@panoptic_router.get('/filesystem/count/{path:path}')
def filesystem_count(path: str = ''):
    if platform in ('linux', 'linux2', 'darwin') and not path.startswith('/'):
        path = '/' + path
    require_allowed_path(path)
    folder = os.path.normpath(path)
    count = sum(
        1 for _, _, files in os.walk(folder)
        for f in files if f.lower().endswith(IMAGE_EXTENSIONS)
    )
    return {'count': count, 'path': path}


# ---------------------------------------------------------------------------
# Packages info
# ---------------------------------------------------------------------------

@panoptic_router.get('/version')
def get_version():
    return {'version': panoptic_version}


@panoptic_router.get('/packages')
def get_packages():
    base_packages   = ['numpy', 'polars', 'pydantic']
    plugin_packages = ['torch', 'faiss-cpu', 'scikit-learn', 'transformers', 'panopticml']
    res = {
        'python': sys.version.split(' ')[0],
        'panopticPackages': {},
        'pluginPackages': {},
        'panoptic': panoptic_version,
        'platform': sys.platform,
    }
    for pkg_list, key in [(base_packages, 'panopticPackages'), (plugin_packages, 'pluginPackages')]:
        for pkg in pkg_list:
            try:
                res[key][pkg] = metadata.version(pkg)
            except metadata.PackageNotFoundError:
                pass
    return res


# ---------------------------------------------------------------------------
# Legacy (0.x) project migration
# ---------------------------------------------------------------------------

class LegacyMigrateRequest(BaseModel):
    legacyPath: str
    destPath: str
    name: str | None = None
    load: bool = False

class LegacyDismissRequest(BaseModel):
    path: str | None = None


def _legacy_scan_json(scan) -> dict:
    """camelCase — the frontend consumes these keys verbatim."""
    if scan is None:
        return {'registries': [], 'projects': [], 'skipped': False, 'reason': None, 'scanned': False}
    return {
        'scanned': True,
        'skipped': scan.skipped,
        'reason': scan.reason,
        'registries': [
            {'path': r.path, 'shape': r.shape, 'projects': r.projects,
             'plugins': r.plugins, 'problem': r.problem}
            for r in scan.registries
        ],
        'projects': [
            {'legacyPath': p.legacy_path, 'name': p.name, 'registry': p.registry,
             'shape': p.shape, 'recordedVersion': p.recorded_version,
             'instanceCount': p.instance_count, 'exists': p.exists,
             'status': p.status, 'problem': p.problem,
             'migratedTo': p.migrated_to, 'suggestedPath': p.suggested_path,
             'plugins': p.plugins, 'dbSize': p.db_size}
            for p in scan.projects
        ],
    }


def _legacy_run_json(run) -> dict:
    return {
        'id': run.id, 'legacyPath': run.legacy_path, 'destPath': run.dest_path,
        'name': run.name, 'status': run.status, 'stage': run.stage,
        'stageIndex': run.stage_index, 'stageCount': run.stage_count,
        'detail': run.detail, 'error': run.error, 'warnings': run.warnings,
        'plugins': run.plugins, 'reportPath': run.report_path,
        'projectId': run.project_id,
    }


@panoptic_router.get('/legacy/projects')
async def get_legacy_projects_route(rescan: bool = False):
    service = get_panoptic().legacy
    scan = service.scan
    if scan is None or rescan:
        scan = await anyio.to_thread.run_sync(service.discover)
    return _legacy_scan_json(scan)


@panoptic_router.post('/legacy/migrate', status_code=202)
def migrate_legacy_project_route(req: LegacyMigrateRequest):
    try:
        run = get_panoptic().legacy.migrate(
            req.legacyPath, req.destPath, req.name, load=req.load)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return _legacy_run_json(run)


@panoptic_router.post('/legacy/dismiss')
async def dismiss_legacy_route(req: LegacyDismissRequest):
    scan = await anyio.to_thread.run_sync(
        lambda: get_panoptic().legacy.dismiss(req.path))
    return _legacy_scan_json(scan)


@panoptic_router.get('/legacy/report/{run_id}')
def get_legacy_report_route(run_id: str):
    run = get_panoptic().legacy.get_run(run_id)
    if not run or not run.report_path:
        raise HTTPException(404, "No report for this migration run")
    if not os.path.isfile(run.report_path):
        raise HTTPException(404, f"Report file {run.report_path} is missing")
    with open(run.report_path, encoding='utf-8') as fh:
        return Response(fh.read(), media_type='text/markdown')
