"""The routes of the application: users and their sessions, projects, plugins, the file explorer."""
from __future__ import annotations

import os
import pathlib
import sys
from importlib import metadata
from sys import platform

import anyio
import psutil
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from starlette.responses import FileResponse, Response

from panoptic import __version__ as panoptic_version
from panoptic.config import get_config, require_allowed_path
from panoptic.core.databases.panoptic.models import UserData
from panoptic.core.databases.panoptic.panoptic_db import DEFAULT_USER_ID
from panoptic.core.file_source.processing import IMAGE_EXTENSIONS
from panoptic.core.plugin.plugin_installer import CudaTorchUpgradeError
from panoptic.core.project.conversion import STATUS_OK, check_project
from panoptic.routes.deps import (
    Client, ClientSession, UserId, as_dict, get_panoptic, get_server, json_response,
)
from panoptic.routes.errors import bad_request

panoptic_router = APIRouter()

# ---------------------------------------------------------------------------
# Users. Who a request comes from is the session of its `connection_id` (`deps.UserId`)
# ---------------------------------------------------------------------------

@panoptic_router.get('/users')
def get_users_route():
    return json_response([as_dict(u) for u in get_panoptic().get_users()])


class UserCreateRequest(BaseModel):
    name: str

class UserConnectRequest(BaseModel):
    user_id: str


def _user(user_id: str):
    user = next((u for u in get_panoptic().get_users() if u.id == user_id), None)
    if user is None:
        raise HTTPException(404, f'User {user_id!r} not found')
    return user


@panoptic_router.post('/users')
async def create_user_route(req: UserCreateRequest):
    with bad_request():
        user = get_panoptic().create_user(req.name)
    await get_server().changed('users')
    return json_response(as_dict(user))


@panoptic_router.delete('/users/{user_id}')
async def delete_user_route(user_id: str):
    if user_id == DEFAULT_USER_ID:
        raise HTTPException(400, 'Cannot delete the default user')
    _user(user_id)
    get_panoptic().delete_user(user_id)
    await get_server().user_deleted(user_id)
    return {'ok': True}


@panoptic_router.post('/connect_user')
async def connect_user_route(req: UserConnectRequest, session: Client):
    """The client is this user from now on, on the project they had open last."""
    await get_server().set_user(session, _user(req.user_id))
    return {'ok': True}


@panoptic_router.post('/disconnect_user')
async def disconnect_user_route(session: Client):
    """The client is the default user again, where it is."""
    await get_server().set_user(session, get_server().default_user(), follow=False)
    return {'ok': True}


# ---------------------------------------------------------------------------
# User data  (per-user key/value store, shared by all projects)
# ---------------------------------------------------------------------------

class UserDataRequest(BaseModel):
    key: str
    data: object


@panoptic_router.get('/user_data/{key:path}')
def get_user_data_route(key: str, user_id: UserId):
    row = get_panoptic().db.get_user_data(user_id, key)
    return json_response(row.data if row else None)


@panoptic_router.post('/user_data')
def set_user_data_route(req: UserDataRequest, user_id: UserId):
    """Store a value under a key; null forgets the key."""
    get_panoptic().db.set_user_data(UserData(user_id=user_id, key=req.key, data=req.data))
    return {'ok': True}


# ---------------------------------------------------------------------------
# Projects. Each write tells everyone: `changed`, store `projects`
# ---------------------------------------------------------------------------

@panoptic_router.get('/projects')
def get_projects_route():
    return json_response(get_panoptic().get_projects_state())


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

class ProjectIdRequest(BaseModel):
    id: str


@panoptic_router.post('/create_project')
async def create_project_route(req: ProjectCreateRequest, session: ClientSession):
    """Create a project and open it for the client. `{id}`."""
    require_allowed_path(req.path)
    with bad_request():
        key = await anyio.to_thread.run_sync(
            lambda: get_panoptic().create_project(req.name, req.path))
        await get_server().load_project(key.id, session)
    return {'id': key.id}


@panoptic_router.post('/import_project')
async def import_project_route(req: ProjectImportRequest, session: ClientSession):
    """Register the project of a folder and open it for the client, unless it is an outdated one:
    it stays registered, to convert. `{id}`."""
    require_allowed_path(req.path)
    with bad_request():
        key = await anyio.to_thread.run_sync(lambda: get_panoptic().import_project(req.path))
        if check_project(key.path).status == STATUS_OK:
            await get_server().load_project(key.id, session)
        else:
            await get_server().changed('projects')
    return {'id': key.id}


@panoptic_router.post('/convert_project')
async def convert_project_route(req: ProjectIdRequest):
    with bad_request():
        await anyio.to_thread.run_sync(lambda: get_panoptic().convert_project(req.id))
    await get_server().changed('projects')
    return {'ok': True}


@panoptic_router.post('/load')
async def load_project_route(req: ProjectIdRequest, session: ClientSession):
    """Open a project for the client, once it is open. Its steps are `project_progress` events."""
    with bad_request():
        await get_server().load_project(req.id, session)
    return {'ok': True}


@panoptic_router.post('/close')
async def close_project_route(req: ProjectIdRequest, session: Client):
    """Take the client off a project. It closes when nobody else is on it."""
    await get_server().close_project(req.id, session)
    return {'ok': True}


@panoptic_router.post('/update_project')
async def update_project_route(req: ProjectUpdateRequest):
    with bad_request():
        await anyio.to_thread.run_sync(lambda: get_panoptic().update_project(
            req.id, name=req.name, excluded_plugins=req.excluded_plugins))
    await get_server().changed('projects')
    return {'ok': True}


@panoptic_router.post('/delete_project')
async def delete_project_route(req: ProjectDeleteRequest):
    with bad_request():
        await get_server().delete_project(req.id, delete_files=req.delete_files)
    return {'ok': True}


# ---------------------------------------------------------------------------
# Plugin management
# ---------------------------------------------------------------------------

class AddPluginRequest(BaseModel):
    name: str
    source: str
    source_type: str  # 'pip' | 'git' | 'path'

class PluginIdRequest(BaseModel):
    plugin_id: str


@panoptic_router.get('/plugins')
def get_plugins_route():
    return json_response([as_dict(p) for p in get_panoptic().get_plugins()])


@panoptic_router.post('/plugins')
def add_plugin_route(req: AddPluginRequest):
    with bad_request():
        key = get_panoptic().add_plugin(req.name, req.source, req.source_type)
    get_server().changed_soon('plugins')
    return json_response(as_dict(key))


@panoptic_router.post('/plugin/update')
def update_plugin_route(req: PluginIdRequest):
    restart_required, cuda_torch_blocked = False, None
    try:
        with bad_request():
            restart_required = get_panoptic().reinstall_plugin(req.plugin_id)
    except CudaTorchUpgradeError as e:
        # an expected outcome the UI explains (translated), not a backend error
        cuda_torch_blocked = e.torch
    get_server().changed_soon('plugins')
    return {'restart_required': restart_required, 'cuda_torch_blocked': cuda_torch_blocked}


@panoptic_router.delete('/plugins/{plugin_id}')
def del_plugin_route(plugin_id: str):
    get_panoptic().delete_plugin(plugin_id)
    get_server().changed_soon('plugins')
    return {'ok': True}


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
