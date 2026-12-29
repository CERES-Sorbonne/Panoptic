"""The rest of a project over HTTP — prefixed /projects/{project_id}: its images, vectors, maps,
plugins and what the users keep of their interface. The data is in `data_routes`, everything long
in `job_routes`. A change of a store sends the event `changed` (`PanopticServer`)."""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Literal

from fastapi import APIRouter, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.responses import Response

from panoptic.core.databases.media.models import ImageType
from panoptic.core.databases.project.models import TabData, UserDefaults
from panoptic.core.project.project import Project
from panoptic.routes.deps import Int, OpenProject, UserId, as_dict, get_server, json_response

project_router = APIRouter(prefix='/projects/{project_id}')

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------

# Stored thumbnails: the browser may reuse them for an hour without asking again (the front
# keeps a set of loaded URLs and shows them at once, which assumes they are in its cache).
# A thumbnail regenerated for the same content shows up after that hour at most.
THUMB_HEADERS = {'Cache-Control': 'private, max-age=3600'}


@project_router.get('/image/by_size/{content_id}')
async def get_image_by_size(content_id: Int, project: OpenProject, size: Int | None = None):
    """Serve a stored thumbnail of a content (by content id). size=N picks the best fit; omit
    for the largest available.

    When no stored thumbnail is N big, the original file is served instead if it is
    local and a browser can show it, so large views are not an upscaled thumbnail.
    """
    # Sync DB reads: off the event loop, so a screenful of thumbnails is served in parallel.
    data, covers = await run_in_threadpool(project.get_image_for_size, content_id, size)
    if data and covers:
        return Response(data, media_type='image/jpeg', headers=THUMB_HEADERS)
    if data:
        path = await run_in_threadpool(project.get_local_original_path, content_id)
        if path:
            return FileResponse(path)
        return Response(data, media_type='image/jpeg', headers=THUMB_HEADERS)
    return await get_image_raw(content_id, project)


@project_router.get('/image/raw/{content_id}')
async def get_image_raw(content_id: Int, project: OpenProject):
    """Serve the original file of a content, else its largest stored thumbnail."""
    ref = await run_in_threadpool(project.resolve_image_ref, content_id)
    if ref and ref['kind'] == 'local':
        if Path(ref['path']).exists():
            return FileResponse(ref['path'])
    elif ref and ref['kind'] == 'iiif':
        try:
            # Same retry/rate-limit/auth-header treatment as import (the reader is
            # shared), so authenticated or strict-host sources don't 403 here even
            # though they imported fine.
            reader = project.get_file_source_reader(ref['source_id'])
            data = await run_in_threadpool(reader.fetch_bytes, ref['url'])
            return Response(data, media_type='image/jpeg')
        except Exception:
            logger.exception('IIIF proxy failed for %s', ref['url'])

    # Fall back to the largest cached thumbnail (also covers IIIF when the remote is down).
    data = await run_in_threadpool(project.get_best_image_bytes, content_id, None)
    if data:
        return Response(data, media_type='image/jpeg')
    raise HTTPException(404, f'Image {content_id} not found')


class _ImageTypeRequest(BaseModel):
    id: Int = -1
    name: str
    # what an import can write: another format would make every image of an import fail
    format: Literal['jpeg', 'jpg', 'png', 'webp']
    width: int | None = Field(None, ge=1, le=16_383)    # the largest side of a webp
    height: int | None = Field(None, ge=1, le=16_383)
    auto_gen: bool = True


@project_router.get('/image_types')
def get_image_types(project: OpenProject):
    return json_response([as_dict(t) for t in project.get_image_types()])


@project_router.post('/image_types')
def set_image_type(req: _ImageTypeRequest, project: OpenProject):
    """A new image type (a negative id), or another name or `auto_gen` for one that exists: its
    size and format are set once. `thumbnails.generate` makes the images of a new one."""
    image_type = ImageType(**req.model_dump())
    if req.id < 0:
        image_type = project.add_image_type(image_type)
    else:
        project.update_image_type(image_type)
    return json_response(as_dict(image_type))


@project_router.delete('/image_types/{type_id}')
def delete_image_type(type_id: Int, project: OpenProject):
    project.delete_image_type(type_id)
    return {'ok': True}


@project_router.get('/atlas/{atlas_id}')
def get_atlas(atlas_id: Int, project: OpenProject):
    atlases = project.get_image_atlases(id=atlas_id)
    if not atlases:
        return None
    atlas = atlases[0]
    # Sheets are rewritten in place by every rebuild, so their mtimes tell builds apart. The
    # client puts this in the sheet URLs, which lets the browser cache them.
    sheet_paths = (project.folder / 'atlas' / f'{atlas.id}_{i}.png' for i in range(atlas.atlas_nb))
    version = max((p.stat().st_mtime_ns // 1_000_000 for p in sheet_paths if p.exists()), default=0)
    return json_response({**as_dict(atlas), 'version': version})


@project_router.get('/atlas_sheet/{atlas_id}/{sheet_nb}')
def get_atlas_sheet(atlas_id: Int, sheet_nb: Int, project: OpenProject, v: Int | None = None):
    path = project.folder / 'atlas' / f'{atlas_id}_{sheet_nb}.png'
    if not path.exists():
        raise HTTPException(404, f'Atlas sheet {atlas_id}/{sheet_nb} not found')
    # A versioned URL always names the same file content (a rebuild changes the version)
    headers = {'Cache-Control': 'private, max-age=31536000, immutable'} if v is not None else None
    return FileResponse(str(path), media_type='image/png', headers=headers)


# ---------------------------------------------------------------------------
# Vectors and maps
# ---------------------------------------------------------------------------

DEFAULT_VECTOR_KEY = 'default_vector_id'   # kept for the project, not for one of its users


@project_router.get('/vector_types')
def get_vector_types(project: OpenProject):
    """`{vector_types, default_vector_id}`, the default null when there is none (any more)."""
    vector_types = project.get_vector_types()
    row = project.get_user_defaults(user_id='system', key=DEFAULT_VECTOR_KEY)
    default_id = next((t.id for t in vector_types if row and t.id == row.data), None)
    return json_response({'vector_types': [as_dict(t) for t in vector_types], 'default_vector_id': default_id})


@project_router.delete('/vector_types/{type_id}')
def delete_vector_type(type_id: Int, project: OpenProject):
    project.delete_vector_type(type_id)
    return {'ok': True}


class _IdRequest(BaseModel):
    id: Int


@project_router.post('/default_vectors')
def set_default_vectors(req: _IdRequest, project: OpenProject):
    if not project.get_vector_types(id=req.id):
        raise HTTPException(404, f'vector type {req.id} not found')
    project.set_user_defaults(UserDefaults(user_id='system', key=DEFAULT_VECTOR_KEY, data=req.id))
    get_server().changed_soon('settings', project.config.id)
    return {'ok': True}


class _DendroScoreRequest(BaseModel):
    key: str
    pos: list[tuple[Int, Int]]
    neg: list[tuple[Int, Int]] = []


@project_router.post('/dendro/score')
def dendro_score(req: _DendroScoreRequest, project: OpenProject):
    """Concept score of every image of a tree (`dendro.tree`): pos and neg are [start, end) runs
    of its order."""
    from panoptic.core.dendro.cache import score_response
    return Response(score_response(project, req.key, req.pos, req.neg), media_type='application/octet-stream')


def _map_dicts(project: Project, maps) -> list[dict]:
    """Maps as the UI reads them. A map keyed by image is stored as [sha1, x, y, ...]; the UI
    gets [content_id, x, y, ...], points of a hash with no alive content left out."""
    out = [as_dict(m) for m in maps]
    by_image = [d for d in out if d.get('key') != 'instance' and d.get('data')]
    if by_image:
        with project._data_reader() as r:
            ids = r.reader.content_ids(list({k for d in by_image for k in d['data'][0::3]
                                             if isinstance(k, str)}))
        for d in by_image:
            data, flat = d['data'], []
            for i in range(0, len(data) - 2, 3):
                cid = ids.get(data[i]) if isinstance(data[i], str) else data[i]
                if cid is not None:
                    flat += (cid, data[i + 1], data[i + 2])
            d['data'] = flat
    return out


@project_router.get('/maps')
def get_maps(project: OpenProject):
    return json_response(_map_dicts(project, project.get_maps()))


@project_router.get('/maps/{map_id}')
def get_map(map_id: Int, project: OpenProject):
    maps = project.get_maps(id=map_id)
    if not maps:
        raise HTTPException(404, f'map {map_id} not found')
    return json_response(_map_dicts(project, maps[:1])[0])


@project_router.delete('/maps/{map_id}')
def delete_map(map_id: Int, project: OpenProject):
    project.delete_map(map_id)
    return {'ok': True}


# ---------------------------------------------------------------------------
# CSV files, for the jobs `import.check`, `import.csv` and `import.tags`
# ---------------------------------------------------------------------------

@project_router.post('/uploads')
def upload(file: UploadFile, project: OpenProject, user_id: UserId):
    """Save a CSV on the server. `{upload_id, key, col_to_property, errors, ignored}`: its columns
    as an import of values reads them. An upload is seen by the user who sent it only."""
    return project.uploads.add(user_id, file.filename or 'import.csv', file.file.read())


# ---------------------------------------------------------------------------
# Plugins
# ---------------------------------------------------------------------------

@project_router.get('/plugins_info')
def get_plugins_info(project: OpenProject):
    return project.get_plugin_descriptions()


class PluginNameRequest(BaseModel):
    name: str


@project_router.post('/plugin/stop')
def stop_plugin(req: PluginNameRequest, project: OpenProject):
    """Stop a plugin until it is started again or the project is reopened."""
    if not project.unload_plugin(req.name):
        raise HTTPException(404, f'Plugin {req.name!r} is not running')
    return project.get_plugin_descriptions()


@project_router.post('/plugin/start')
def start_plugin(req: PluginNameRequest, project: OpenProject):
    """Queue the load of a stopped plugin. The `plugins` store changes once it is loaded."""
    try:
        project.load_plugin(req.name)
    except KeyError as e:
        raise HTTPException(404, str(e))
    return project.get_plugin_descriptions()


class PluginParamsRequest(BaseModel):
    plugin: str
    params: dict


@project_router.post('/plugin_params')
def update_plugin_params(req: PluginParamsRequest, project: OpenProject):
    try:
        project.update_plugin_params(req.plugin, req.params)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValidationError as e:
        raise HTTPException(422, str(e))
    project.plugin_host.fire_plugins_changed()
    return project.get_plugin_descriptions()


# ---------------------------------------------------------------------------
# What a user keeps of the interface: by key, and their tabs
# ---------------------------------------------------------------------------

@project_router.get('/ui_data')
def get_ui_data(project: OpenProject, user_id: UserId):
    return {row.key: row.data for row in project.get_all_user_defaults(user_id=user_id)}


@project_router.post('/ui_data')
def set_ui_data(data: dict[str, object], project: OpenProject, user_id: UserId):
    """Store `{key: value}`; null forgets the key, the others stay."""
    project.set_user_defaults_bulk([UserDefaults(user_id=user_id, key=k, data=v) for k, v in data.items()])
    return {'ok': True}


class _TabRequest(BaseModel):
    state: dict
    selection: list | None = None


def _own_tab(project: Project, tab_id: str, user_id: str) -> TabData | None:
    """The tab, None when it does not exist. 404 when it is another user's: a user sees and
    writes their own tabs only."""
    tab = project.get_tab_data(tab_id)
    if tab is not None and tab.user_id != user_id:
        raise HTTPException(404, f'Tab {tab_id!r} not found')
    return tab


@project_router.get('/tabs')
def get_tabs(project: OpenProject, user_id: UserId):
    return json_response([as_dict(t) for t in project.get_user_tabs(user_id=user_id)])


@project_router.put('/tabs/{tab_id}')
def set_tab(tab_id: str, req: _TabRequest, project: OpenProject, user_id: UserId):
    """Create or replace a tab. One that exists keeps a `selection` left out."""
    tab = _own_tab(project, tab_id, user_id)
    kept = tab is not None and 'selection' not in req.model_fields_set
    project.set_tab_data(TabData(id=tab_id, user_id=user_id, state=req.state,
                                 selection=tab.selection if kept else req.selection))
    return {'ok': True}


@project_router.delete('/tabs/{tab_id}')
def delete_tab(tab_id: str, project: OpenProject, user_id: UserId):
    if _own_tab(project, tab_id, user_id) is None:
        raise HTTPException(404, f'Tab {tab_id!r} not found')
    project.delete_tab_data(tab_id)
    return {'ok': True}
