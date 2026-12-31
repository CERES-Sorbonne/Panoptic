"""The rest of a project over HTTP — prefixed /projects/{project_id}: its images, vectors, maps,
plugins and what the users keep of their interface. The data is in `data_routes`, everything long
in `job_routes`. A change of a store sends the event `changed` (`PanopticServer`)."""
import logging
import sys
from array import array
from typing import Annotated, Literal

from fastapi import APIRouter, Body, HTTPException, Query, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError
from starlette.responses import Response

from panoptic.core.dendro.cache import score_response
from panoptic.core.errors import NotFoundError
from panoptic.core.file_source.processing import BROWSER_IMAGE_EXTENSIONS
from panoptic.core.project.project import Project
from panoptic.core.project.project_erasure import SYSTEM
from panoptic.routes.deps import Int, OpenProject, UserId, get_server, json_response

project_router = APIRouter(prefix='/projects/{project_id}')

logger = logging.getLogger(__name__)


# --- Images

# The browser may reuse a stored image for an hour without asking again.
IMAGE_HEADERS = {'Cache-Control': 'private, max-age=3600'}


def _stored(data: bytes) -> Response:
    # whatever its format: browsers look at the bytes
    return Response(data, media_type='image/jpeg', headers=IMAGE_HEADERS)


@project_router.get('/images/{content_id}')
def get_image(content_id: Int, project: OpenProject, size: Annotated[Int | None, Query(ge=1)] = None):
    """The stored image of a content that fits `size` px best, the largest without it. When none is big enough, the
    original file, if it is on this computer and a browser can show it."""
    data, covers = project.media.image(content_id, size)
    if data and covers:
        return _stored(data)
    original = project.original(content_id)
    if original and original['kind'] == 'local' and _shown_by_browser(original['path']) and not _is_zone(project, content_id):
        return FileResponse(original['path'])
    if data:
        return _stored(data)
    raise NotFoundError('image of content', [content_id])


@project_router.get('/images/{content_id}/original')
def get_original(content_id: Int, project: OpenProject):
    """The original file of a content (of its image, for a subcontent), else its largest stored image."""
    original = project.original(content_id)
    if original and original['kind'] == 'local':
        return FileResponse(original['path'])
    if original:
        try:
            data = project.source_reader(original['source_id']).fetch_bytes(original['url'])
            return Response(data, media_type='image/jpeg')
        except Exception:
            logger.exception('%s could not be read', original['url'])
    data, _covers = project.media.image(content_id, None)
    if data:
        return _stored(data)
    raise NotFoundError('image of content', [content_id])


def _shown_by_browser(path: str) -> bool:
    return path.lower().endswith(BROWSER_IMAGE_EXTENSIONS)


def _is_zone(project: Project, content_id: int) -> bool:
    with project.data.reader() as reader:
        return bool(reader.subcontents(ids=[content_id]))


class _SmallImages(BaseModel):
    ids: list[Int]


@project_router.post('/small_images/{size}')
def get_small_images(size: Int, req: _SmallImages, project: OpenProject):
    """The small images of many contents in one answer, for the map: the number n of images, their n ids, the n lengths of
    their bytes, all int32 little-endian, then the bytes. At 16 px, raw RGB pixels; WebP at 64, JPEG at 256."""
    if size not in (16, 64, 256):
        raise HTTPException(400, 'The small images are of 16, 64 and 256 px')
    with project.media.images() as reader:
        found = reader.small_images(size, req.ids)
    head = array('i', [len(found), *found, *map(len, found.values())])
    if sys.byteorder == 'big':
        head.byteswap()
    return Response(b''.join((head.tobytes(), *found.values())), media_type='application/octet-stream')


@project_router.get('/colors')
def get_colors(project: OpenProject):
    """`{ids, colors}`: the mean colour of every content, as 0xRRGGBB."""
    colors = project.media.colors()
    return json_response({'ids': list(colors), 'colors': list(colors.values())})


class _NewImageType(BaseModel):
    name: str
    format: Literal['jpeg', 'png', 'webp']
    max_width: int | None = Field(None, ge=1, le=16_383)    # the largest side of a webp
    max_height: int | None = Field(None, ge=1, le=16_383)
    at_import: bool = True


class _ImageTypeChange(BaseModel):
    name: str
    at_import: bool


@project_router.get('/image_types')
def get_image_types(project: OpenProject):
    """The large images kept, with the number stored. The small ones, 16, 64 and 256 px, are always there."""
    with project.media.images() as reader:
        return json_response(list(reader.types().values()))


@project_router.post('/image_types')
def add_image_type(req: _NewImageType, project: OpenProject):
    """`thumbnails.generate` makes its images."""
    return json_response(project.media.add_type(**req.model_dump()))


@project_router.put('/image_types/{type_id}')
def update_image_type(type_id: Int, req: _ImageTypeChange, project: OpenProject):
    return json_response(project.media.update_type(type_id, req.name, req.at_import))


@project_router.delete('/image_types/{type_id}')
def delete_image_type(type_id: Int, project: OpenProject):
    project.media.delete_type(type_id)
    return {'ok': True}


# --- Vectors, maps and trees

DEFAULT_VECTOR_KEY = 'default_vector_id'   # a setting of the project, not of a user


@project_router.get('/vector_types')
def get_vector_types(project: OpenProject):
    """`{vector_types, default_vector_id}`, the default null when there is none (any more)."""
    with project.media.vectors() as reader:
        types = reader.types()
    default = project.interface.settings(SYSTEM).get(DEFAULT_VECTOR_KEY)
    return json_response({'vector_types': list(types.values()),
                          'default_vector_id': default if default in types else None})


@project_router.delete('/vector_types/{type_id}')
def delete_vector_type(type_id: Int, project: OpenProject):
    project.media.delete_vector_type(type_id)
    return {'ok': True}


class _IdRequest(BaseModel):
    id: Int


@project_router.post('/default_vectors')
def set_default_vectors(req: _IdRequest, project_id: str, project: OpenProject):
    project.media.require_vector_type(req.id)
    project.interface.set_settings(SYSTEM, {DEFAULT_VECTOR_KEY: req.id})
    get_server().changed_soon('settings', project_id)
    return {'ok': True}


class _DendroScoreRequest(BaseModel):
    key: Int   # the map that holds the tree
    pos: list[tuple[Int, Int]]
    neg: list[tuple[Int, Int]] = []


@project_router.post('/dendro/score')
def dendro_score(req: _DendroScoreRequest, project: OpenProject):
    """Concept score of every image of a tree (`dendro.tree`): pos and neg are [start, end) runs
    of its order."""
    return Response(score_response(project, req.key, req.pos, req.neg), media_type='application/octet-stream')


@project_router.get('/maps')
def get_maps(project: OpenProject):
    """The maps of points, without their points."""
    with project.media.vectors() as reader:
        return json_response([_map_view(m) for m in reader.maps().values() if m.kind == 'points'])


def _map_view(m) -> dict:
    return {'id': m.id, 'name': m.name, 'info': m.info, 'type_id': m.type_id, 'out_of_date': m.out_of_date,
            'count': m.arrays['ids'][1]}


@project_router.get('/maps/{map_id}/points')
def get_map_points(map_id: Int, project: OpenProject):
    """The ids (int32), then x and y (float32) of its points: three arrays of `count` numbers, little-endian. An id can
    be that of an erased content."""
    with project.media.vectors() as reader:
        found = reader.maps().get(map_id)
        if found is None or found.kind != 'points':
            raise NotFoundError('map', [map_id])
        data = b''.join(reader.map_array(map_id, name) for name in ('ids', 'x', 'y'))
    return Response(data, media_type='application/octet-stream')


@project_router.delete('/maps/{map_id}')
def delete_map(map_id: Int, project: OpenProject):
    project.media.delete_map(map_id)
    return {'ok': True}


# --- CSV files, for the jobs `import.check`, `import.csv` and `import.tags`

@project_router.post('/uploads')
def upload(file: UploadFile, project: OpenProject, user_id: UserId):
    """Save a CSV on the server. `{upload_id, key, columns, errors, ignored}`: its columns
    as an import of values reads them. An upload is seen by the user who sent it only."""
    return project.uploads.add(user_id, file.filename or 'import.csv', file.file.read())


# --- Plugins

@project_router.get('/plugins_info')
def get_plugins_info(project: OpenProject):
    return project.plugin_host.descriptions()


class PluginNameRequest(BaseModel):
    name: str


@project_router.post('/plugin/stop')
def stop_plugin(req: PluginNameRequest, project: OpenProject):
    """Stop a plugin until it is started again or the project is reopened."""
    if not project.plugin_host.unload(req.name):
        raise NotFoundError('running plugin', [req.name])
    return project.plugin_host.descriptions()


@project_router.post('/plugin/start')
def start_plugin(req: PluginNameRequest, project: OpenProject):
    """Queue the load of a stopped plugin. The `plugins` store changes once it is loaded."""
    project.plugin_host.load(req.name)
    return project.plugin_host.descriptions()


class PluginParamsRequest(BaseModel):
    plugin: str
    params: dict


@project_router.post('/plugin_params')
def update_plugin_params(req: PluginParamsRequest, project: OpenProject):
    try:
        project.plugin_host.set_params(req.plugin, req.params)
    except ValidationError as e:
        raise HTTPException(422, str(e))
    return project.plugin_host.descriptions()


# --- What a user keeps of the interface: by key, and their tabs

@project_router.get('/ui_data')
def get_ui_data(project: OpenProject, user_id: UserId):
    return project.interface.settings(user_id)


@project_router.post('/ui_data')
def set_ui_data(data: dict[str, object], project: OpenProject, user_id: UserId):
    """Store `{key: value}`; null forgets the key, the others stay."""
    project.interface.set_settings(user_id, data)
    return {'ok': True}


@project_router.get('/tabs')
def get_tabs(project: OpenProject, user_id: UserId):
    """`[{id, state, selection}]`, those of the user."""
    return json_response(project.interface.tabs(user_id))


@project_router.put('/tabs/{tab_id}')
def set_tab(tab_id: str, state: dict, project: OpenProject, user_id: UserId):
    """Create or replace the state of a tab. Its selection stays."""
    project.interface.put_tab(tab_id, user_id, state)
    return {'ok': True}


@project_router.put('/tabs/{tab_id}/selection')
def set_tab_selection(tab_id: str, selection: Annotated[list | None, Body()], project: OpenProject, user_id: UserId):
    """Can be large: to send only when it changes. Null for none."""
    project.interface.set_selection(tab_id, user_id, selection)
    return {'ok': True}


@project_router.delete('/tabs/{tab_id}')
def delete_tab(tab_id: str, project: OpenProject, user_id: UserId):
    project.interface.delete_tab(tab_id, user_id)
    return {'ok': True}
