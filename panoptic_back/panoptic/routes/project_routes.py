"""Project-level routes — prefixed /projects/{project_id}."""
from __future__ import annotations

import logging
import os
from contextlib import contextmanager
import orjson
from sys import platform
from typing import Annotated, Any, Iterable, Literal, Optional

import msgspec
from anyio import from_thread

from panoptic.core.databases.datadb.api import Adapter
from fastapi import APIRouter, Body, Depends, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field, ValidationError
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse

from panoptic.core.databases.data.models import (
    Commit, DataCommit, DeleteCommit, FileValue, Folder, Instance, Property, PropertyGroup, Sha1Value,
    Tag, InstanceValue, UpsertCommit, File, FileSource,
)
from panoptic.models.models import ProjectSettings
from panoptic.core.project.project import Project
from panoptic.core.actions.panel import JobCancelled
from panoptic.core.actions.results import ActionError, action_result
from panoptic.core.importer.importer import CsvImportError
from panoptic.core.exporter import ExportError
from panoptic.models.action_models import ActionContext, ActionResult
from panoptic.models.stream_models import (
    FullInstance, ImageValuesColumn, InstanceValuesColumn,
    LoadState, StreamChunk, StreamResult, TagCount,
)
from panoptic.core.databases.data.system_properties import is_readonly, is_system
from panoptic.core.databases.entity_schema import OP_CREATE, OP_UPDATE
from panoptic.core.project.write_group import write_group
from panoptic.routes.deps import MAX_INT, Int, get_project
from panoptic.routes.errors import refusals
from panoptic.routes.panoptic_routes import require_allowed_path

project_router = APIRouter(prefix='/projects/{project_id}')

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _json(obj) -> Response:
    return Response(msgspec.json.encode(obj), media_type='application/json')


def _dumps(v) -> str:
    """JSON-encode a single column value to a string. Uses orjson so datetimes (e.g. the
    created_at system column) serialize to ISO strings instead of raising."""
    return orjson.dumps(v, option=orjson.OPT_SERIALIZE_NUMPY).decode()


def _dep(project_id: str) -> Project:
    return get_project(project_id)


def _run_action(project: Project, action_id: str, user_id: str | None = None,
                origin: Any = None, **inputs):
    """Run an action of the backend to its end and return its result (`results.py`)."""
    with refusals():
        return project.actions.run(action_id, ActionContext(ui_inputs=inputs), user_id=user_id,
                                   origin=origin).result


def _start_action(project: Project, action_id: str, user_id: str | None = None, **inputs):
    """Start an action of the backend and return its job (a `Task`)."""
    with refusals():
        return project.actions.start(action_id, ActionContext(ui_inputs=inputs), user_id=user_id)


_TRACKING_FIELDS = frozenset({'commit_id', 'operation'})

def _db_to_dict(obj: msgspec.Struct) -> dict:
    """Convert a DB model (array_like Struct) to a plain dict, dropping tracking fields."""
    return {
        f.name: getattr(obj, f.name)
        for f in msgspec.structs.fields(obj)
        if f.name not in _TRACKING_FIELDS
    }


# ---------------------------------------------------------------------------
# State — initial full load (ndjson stream)
# ---------------------------------------------------------------------------

_STREAM_BATCH = 10_000


def _structural_chunks(reader):
    """Yield NDJSON bytes for properties, tags, and instances (no values), read through
    `reader` (an `Adapter`, inside the caller's snapshot).

    Shared by both db_state_stream and db_state_slim.
    The caller receives the instance count via the StopIteration return value:
        n_inst = yield from _structural_chunks(reader)
    """
    properties = reader.get_properties()
    property_groups = reader.get_property_groups()
    yield msgspec.json.encode(StreamResult(
        chunk=StreamChunk(
            properties=[_db_to_dict(p) for p in properties],
            property_groups=[_db_to_dict(g) for g in property_groups],
        ),
        state=LoadState(finished_property=True, finished_property_groups=True),
    )) + b'\n'

    tags = reader.get_tags()
    yield msgspec.json.encode(StreamResult(
        chunk=StreamChunk(tags=[_db_to_dict(t) for t in tags]),
        state=LoadState(finished_property=True, finished_property_groups=True, finished_tags=True),
    )) + b'\n'

    files     = reader.get_files()
    instances = reader.get_instances()
    n_inst    = len(instances)
    file_map  = {f.id: f for f in files}
    counter   = 0
    for batch_start in range(0, max(n_inst, 1), _STREAM_BATCH):
        batch = instances[batch_start:batch_start + _STREAM_BATCH]
        stream_instances = []
        for inst in batch:
            f         = file_map.get(inst.file_id)
            full_name = (f.name or '') if f else ''
            basename  = os.path.basename(full_name)
            extension = os.path.splitext(basename)[1].lstrip('.')
            stream_instances.append(FullInstance(
                id=inst.id,
                content_id=inst.content_id,
                sha1=inst.sha1,
                name=basename,
                ahash='',
                width=f.width or 0 if f else 0,
                height=f.height or 0 if f else 0,
                url=full_name,
                folder_id=f.folder_id if f else None,
                file_id=inst.file_id,
                extension=extension,
                properties={},
            ))
        counter += len(batch)
        yield msgspec.json.encode(StreamResult(
            chunk=StreamChunk(instances=stream_instances),
            state=LoadState(
                max_instance=n_inst,
                finished_property=True,
                finished_property_groups=True,
                finished_tags=True,
                finished_instance=counter >= n_inst,
                counter_instance=counter,
            ),
        )) + b'\n'

    return n_inst


@contextmanager
def _stream_snapshot(project: Project):
    """`with _stream_snapshot(project) as (reader, sequence)`: an `Adapter` on a connection of
    its own, inside one read snapshot at `sequence`, for a whole streamed response. Everything
    the stream reads is data.db exactly at `sequence`, so the `max_sequence` it ends with is the
    state it sent and the client's first delta starts right after it.

    The connection is not a pooled per-thread one: a StreamingResponse generator may resume on
    another thread between chunks. A long WAL read snapshot does not block writers (they append
    to the WAL); it only keeps checkpoints from moving the pages after it into the file until
    the stream ends."""
    with project.conns.data_readonly() as conn:
        reader = Adapter(conn)
        with reader.snapshot() as sequence:
            yield reader, sequence


@project_router.get('/db_state_slim')
def stream_db_state_slim(project: Project = Depends(_dep), connection_id: str | None = None):
    """Stream structural project state (properties + instances, no values) as NDJSON.

    Used by dataStore2 to build the slot map. Completes in one pass without
    touching value tables, so it finishes much faster on large projects.
    """
    def _generate():
        with _stream_snapshot(project) as (reader, start_sequence):
            project.client_caught_up(connection_id, start_sequence)
            n_inst = yield from _structural_chunks(reader)

        yield msgspec.json.encode(StreamResult(
            state=LoadState(
                max_instance=n_inst,
                finished_property=True, finished_property_groups=True,
                finished_tags=True, finished_instance=True,
                finished_instance_values=True, finished_image_values=True,
                counter_instance=n_inst,
                max_sequence=start_sequence,
            ),
        )) + b'\n'

    return StreamingResponse(_generate(), media_type='application/x-ndjson')


def db_state_lines(project: Project, connection_id: str | None = None):
    """The NDJSON lines of /db_state_stream: the full project state, read in one snapshot."""
    with _stream_snapshot(project) as (reader, start_sequence):
        project.client_caught_up(connection_id, start_sequence)
        n_inst = yield from _structural_chunks(reader)

        # ---- Values: streamed in batches via fetchmany (single scan per table) ----
        # Each value is re-encoded as a JSON string because the frontend
        # calls JSON.parse() on every entry (matching the v1 wire format).
        n_iv = reader.count_instance_values()
        n_sv = reader.count_sha1_values()

        iv_counter = 0
        for batch in reader.iter_instance_values(_STREAM_BATCH):
            iv_cols: dict[int, InstanceValuesColumn] = {}
            for iv in batch:
                col = iv_cols.setdefault(iv.property_id, InstanceValuesColumn(iv.property_id, [], []))
                col.ids.append(iv.instance_id)
                col.values.append(_dumps(iv.value))
            iv_counter += len(batch)
            yield msgspec.json.encode(StreamResult(
                instance_values=list(iv_cols.values()),
                state=LoadState(
                    max_instance=n_inst, max_instance_value=n_iv,
                    max_image_value=n_sv,
                    finished_property=True, finished_property_groups=True,
                    finished_tags=True, finished_instance=True,
                    finished_instance_values=iv_counter >= n_iv,
                    counter_instance=n_inst, counter_instance_value=iv_counter,
                ),
            )) + b'\n'

        sv_counter = 0
        for batch in reader.iter_sha1_values(_STREAM_BATCH):
            sv_cols: dict[int, ImageValuesColumn] = {}
            for sv in batch:
                col = sv_cols.setdefault(sv.property_id, ImageValuesColumn(sv.property_id, [], []))
                col.content_ids.append(sv.content_id)
                col.values.append(_dumps(sv.value))
            sv_counter += len(batch)
            yield msgspec.json.encode(StreamResult(
                image_values=list(sv_cols.values()),
                state=LoadState(
                    max_instance=n_inst, max_instance_value=n_iv,
                    max_image_value=n_sv,
                    finished_property=True, finished_property_groups=True,
                    finished_tags=True, finished_instance=True,
                    finished_instance_values=True,
                    finished_image_values=sv_counter >= n_sv,
                    counter_instance=n_inst, counter_instance_value=n_iv,
                    counter_image_value=sv_counter,
                ),
            )) + b'\n'

    # Always emit a final chunk so the frontend unblocks even when all value
    # tables are empty and none of the iter_* loops above executed.
    yield msgspec.json.encode(StreamResult(
        state=LoadState(
            max_instance=n_inst, max_instance_value=n_iv,
            max_image_value=n_sv,
            finished_property=True, finished_property_groups=True,
            finished_tags=True, finished_instance=True,
            finished_instance_values=True, finished_image_values=True,
            counter_instance=n_inst, counter_instance_value=n_iv,
            counter_image_value=n_sv,
            max_sequence=start_sequence,
        ),
    )) + b'\n'


@project_router.get('/db_state_stream')
def stream_db_state(project: Project = Depends(_dep), connection_id: str | None = None):
    """Stream full project state as newline-delimited JSON LoadResult chunks."""
    return StreamingResponse(db_state_lines(project, connection_id), media_type='application/x-ndjson')


def _id_list(name: str, value: str | None) -> list[int] | None:
    """The ids of a comma-separated query parameter, None when it is absent."""
    if not value:
        return None
    try:
        ids = [int(x) for x in value.split(',') if x]
    except ValueError:
        ids = [MAX_INT + 1]
    if any(abs(i) > MAX_INT for i in ids):
        raise HTTPException(422, f'{name}: expected ids separated by commas')
    return ids


@project_router.get('/delta')
def get_delta(
    since: Int,
    full_prop_ids: str | None = None,
    point_prop_ids: str | None = None,
    instance_ids: str | None = None,
    connection_id: str | None = None,
    files: bool = False,
    levels: str | None = None,
    project: Project = Depends(_dep),
):
    """Return all rows changed since `since` as a single StreamResult JSON response.

    Optional filter params (comma-separated integers):
    - full_prop_ids:  return value changes for ALL instances for these property IDs
    - point_prop_ids: return value changes only for the supplied instance_ids
    - instance_ids:   instance IDs used as the filter for point_prop_ids

    `files=true` adds `file_delta` (models.stream_models.FileDelta): the files and file values
    changed since, keyed by storage file id; the other fields are unchanged.
    `levels=instance,file,subimage` adds `level_deltas`: `{level: {<base fields of
    /rows/{level}/base>, removed, values, empty_values}}` (file_reads.level_delta).

    Asking `since=S` tells that the client applied everything up to S: the dead cells it has
    seen may be erased (layout §7 readers rule 4, `Project.client_caught_up`). When `since` is
    older than the erased dead cells, the answer is `{"reset": true}`: the client reloads.
    """
    full_props = _id_list('full_prop_ids', full_prop_ids)
    point_props = _id_list('point_prop_ids', point_prop_ids)
    instances = _id_list('instance_ids', instance_ids)
    with project._data_reader() as reader, reader.snapshot():
        if reader.reader.stale(since):
            # deletes after `since` may have no dead row left (erased at project open or below
            # the clients' floor): the client cannot catch up by delta and reloads
            return _json({'reset': True})
        result = reader.delta_result(
            since,
            full_prop_ids=full_props,
            point_prop_ids=point_props,
            instance_ids=instances,
        )
        if files:
            from panoptic.core.databases.datadb import file_reads
            # same snapshot: the raw delta again (delta_result does not hand it out)
            raw = reader.get_delta(since, full_props, point_props, instances)
            result.file_delta = file_reads.file_delta(reader, raw, since)
        if levels:
            from panoptic.core.databases.datadb import file_reads
            try:
                result.level_deltas = file_reads.levels_delta(
                    reader, [x for x in levels.split(',') if x], since)
            except file_reads.LevelError as e:
                raise HTTPException(400, str(e))
    project.client_caught_up(connection_id, since)
    return Response(content=msgspec.json.encode(result), media_type='application/json')


@project_router.get('/init_state')
def get_init_state(project: Project = Depends(_dep), connection_id: str | None = None):
    """Lightweight init payload: file sources, folders, tags, properties + current sequence,
    read in one snapshot."""
    with project._data_reader() as reader:
        state = reader.init_state()
    project.client_caught_up(connection_id, state['sequence'])
    return _json(state)


@project_router.get('/db_state')
def get_db_state(project: Project = Depends(_dep)):
    return _json({
        'properties':      project.get_properties(),
        'tags':            project.get_tags(),
        'folders':         project.get_folders(),
        'files':           project.get_files(),
        'instances':       project.get_instances(),
        'instance_values': project.get_instance_values(),
        'sha1_values':     project.get_sha1_values(),
    })


@project_router.get('/project_state')
def get_project_state(project: Project = Depends(_dep)):
    plugins = [p.get_description().model_dump(by_alias=True) for p in project.plugins]
    tasks = [t.model_dump(mode='json') for t in project.get_task_states()]
    settings = ProjectSettings().model_dump(by_alias=True)
    return {
        'id': project.config.id,
        'name': project.config.name,
        'path': str(project.folder),
        'tasks': tasks,
        'plugins': plugins,
        'settings': settings,
    }


# ---------------------------------------------------------------------------
# Reads
# ---------------------------------------------------------------------------

@project_router.get('/property')
def get_properties(project: Project = Depends(_dep)):
    return _json(project.get_properties())


@project_router.get('/tags')
def get_tags(project: Project = Depends(_dep)):
    return _json(project.get_tags())


@project_router.get('/tags/counts')
def get_tag_counts(property_id: Int | None = None, level: str = 'instance',
                   project: Project = Depends(_dep)):
    """instance (default): `[{tag_id, instance_count, sha1_count}]`; `level=file|subimage`:
    `[{tag_id, count}]`, rows of that level holding each tag."""
    from panoptic.core.databases.datadb import file_reads
    if level != 'instance':
        level = file_reads.http_level(level)
        if level not in file_reads.LEVELS:
            raise HTTPException(400, f'Unknown level {level!r}')
    return _run_action(project, 'count.tags', property_id=property_id, level=level).values


@project_router.get('/allocate/tags')
def allocate_tags(n: Int = 1, project: Project = Depends(_dep)):
    ids = _to_ids(project.allocate_tags(n), n)
    return list(ids)


@project_router.get('/allocate/property_groups')
def allocate_property_groups(n: Int = 1, project: Project = Depends(_dep)):
    ids = _to_ids(project.allocate_property_groups(n), n)
    return list(ids)


@project_router.get('/folders')
def get_folders(project: Project = Depends(_dep)):
    return _json([_db_to_dict(f) for f in project.get_folders()])


def _public_sources(project: Project) -> list[FileSource]:
    """The file sources without their secrets (tokens, passwords, header values)."""
    from panoptic.core.file_source.iiif_config import masked_metadata
    return [msgspec.structs.replace(fs, metadata=masked_metadata(fs.metadata))
            for fs in project.get_file_sources()]


@project_router.get('/file_sources')
def get_file_sources(project: Project = Depends(_dep)):
    return _json([_db_to_dict(fs) for fs in _public_sources(project)])


@project_router.get('/folders/counts')
def get_folder_counts(level: str = 'instance', project: Project = Depends(_dep)):
    """`{folder_id: rows under it}` of the level (instance by default), parents included."""
    from panoptic.core.databases.datadb import file_reads
    if level != 'instance':
        level = file_reads.http_level(level)
        if level not in file_reads.LEVELS:
            raise HTTPException(400, f'Unknown level {level!r}')
    return _run_action(project, 'count.folders', level=level).values


class _PathRequest(BaseModel):
    path: str


class _IdRequest(BaseModel):
    id: Int


@project_router.post('/folders')
def add_folder(req: _PathRequest, project: Project = Depends(_dep)):
    require_allowed_path(req.path)
    if not os.path.isdir(req.path):
        raise HTTPException(400, f'{req.path!r} is not a folder')
    _start_action(project, 'import.folder', path=req.path)
    return _json(project.get_folders())


class _UrlRequest(BaseModel):
    url: str


class _IIIFImportRequest(BaseModel):
    url: str
    auth: Optional[dict] = None
    headers: Optional[dict[str, str]] = None
    auth_hosts: Optional[list[str]] = None # other hosts that get the credentials (see IIIFSourceConfig)
    ssl_verify: Optional[bool] = None
    custom_ca_path: Optional[str] = None   # certificate authority of the host, a PEM file
    proxy_url: Optional[str] = None
    rate_limit_ms: Optional[int] = Field(None, ge=0, le=60_000)    # least time between two requests to the host


def _iiif_config(req: _IIIFImportRequest):
    from panoptic.core.file_source.iiif_config import IIIFSourceConfig
    if req.custom_ca_path:
        require_allowed_path(req.custom_ca_path)
    return IIIFSourceConfig.from_dict(req.model_dump(exclude={'url'}, exclude_none=True))


@project_router.post('/import/iiif')
def import_iiif(req: _IIIFImportRequest, project: Project = Depends(_dep)):
    """Import a IIIF Collection/Manifest URL as a new (or refreshed) file source.

    Optionally include auth credentials and custom headers:
    {
        "url": "https://example.org/manifest.json",
        "auth": {
            "type": "bearer",
            "token": "api-key"
        },
        "headers": {
            "X-Custom": "value"
        }
    }
    A known source keeps the options the request leaves out; `"auth": {"type": "none"}` removes
    its credentials.
    """
    _start_action(project, 'import.iiif', url=req.url, config=_iiif_config(req))
    return _json(_public_sources(project))


@project_router.post('/iiif/test')
def test_iiif_connection(req: _IIIFImportRequest, project: Project = Depends(_dep)):
    """Test IIIF manifest/collection URL and return metadata.

    Optionally include auth credentials:
    {
        "url": "https://example.org/manifest.json",
        "auth": {
            "type": "bearer",
            "token": "api-key"
        },
        "headers": {
            "X-Custom": "value"
        }
    }
    """
    from panoptic.core.file_source.iiif_reader import IIIFFileSourceReader

    if not req.url.strip():
        return _json({'success': False, 'error': 'URL is required'})
    reader = IIIFFileSourceReader(project, req.url, config=_iiif_config(req), image_types=[])
    return _json(reader.probe())


@project_router.post('/reimport_folder')
def reimport_folder(req: _IdRequest, project: Project = Depends(_dep)):
    folders = project.get_folders()
    folder = next((f for f in folders if f.id == req.id), None)
    if not folder:
        raise HTTPException(404, f'Folder {req.id} not found')
    if not folder.path:
        raise HTTPException(400, f'Folder {req.id} has no path')
    _start_action(project, 'import.folder', path=folder.path)
    return _json([_db_to_dict(f) for f in folders])


@project_router.post('/file_source/resync')
def resync_file_source(req: _IdRequest, project: Project = Depends(_dep), user_id: str = None):
    if not any(s.id == req.id for s in project.get_file_sources()):
        raise HTTPException(404, f'File source {req.id} not found')
    _start_action(project, 'import.resync', user_id=user_id, source_id=req.id)
    return {'ok': True}


@project_router.delete('/folder')
def delete_folder(folder_id: Int, project: Project = Depends(_dep), user_id: str = None):
    # the folders, their files and the contents they leave unused leave in one undoable
    # commit of the user (media kept until erase_deleted); instances stay. The frontend
    # full-reloads.
    with refusals():
        project.delete_folders([folder_id], author=user_id)
    return {'ok': True, 'reload': True}


@project_router.delete('/file_source')
def delete_file_source(source_id: Int, project: Project = Depends(_dep), user_id: str = None):
    # one undoable commit, as a folder delete
    with refusals():
        project.delete_file_sources([source_id], author=user_id)
    return {'ok': True, 'reload': True}


@project_router.get('/instances')
def get_instances(project: Project = Depends(_dep)):
    return _json(project.get_instances())


class InstanceValuesRequest(BaseModel):
    ids: list[Int]
    prop_ids: list[Int]


@project_router.post('/instances/values')
def get_instance_values_batch(
    body: InstanceValuesRequest,
    project: Project = Depends(_dep),
):
    """Batch-fetch values for a subset of instances × properties (lazy ColumnStore load)."""
    instance_ids = body.ids
    pid_list     = body.prop_ids
    if not instance_ids or not pid_list:
        return Response(b'{}', media_type='application/json')

    with project._data_reader() as reader:
        result = reader.instance_values(instance_ids, pid_list)

    return Response(content=orjson.dumps(result, option=orjson.OPT_NON_STR_KEYS), media_type='application/json')


@project_router.get('/instances/column/{prop_id}')
def get_property_column(
    prop_id: Int,
    project: Project = Depends(_dep),
):
    """Stream all values for a single property column as batched NDJSON.

    Each line: {"ids": [...], "values": [...], "state": {counter_instance_value, max_instance_value}}
    """
    if not any(p.id == prop_id for p in project.get_properties()):
        raise HTTPException(404, f'Property {prop_id} not found')

    def _generate():
        with project._data_reader() as reader:
            sent = False
            for line in reader.column_lines(prop_id, _STREAM_BATCH):
                sent = True
                yield msgspec.json.encode(line) + b'\n'
        if not sent:
            # no data for this property: one empty line, as before
            yield msgspec.json.encode(StreamResult(
                instance_values=[InstanceValuesColumn(prop_id, [], [])],
                state=LoadState(counter_instance_value=0, max_instance_value=0),
            )) + b'\n'

    return StreamingResponse(_generate(), media_type='application/x-ndjson')


@project_router.get('/instances/base')
def stream_instances_base(project: Project = Depends(_dep)):
    """Stream instance base columns as batched NDJSON for ColumnStore initialisation.

    Each line: {"ids": [...], "content_ids": [...], "sha1s": [...], "file_ids": [...]}
    All four arrays are the same length; content_ids[i] (the cover content), sha1s[i] (its
    hash) and file_ids[i] correspond to ids[i]. IDs are sent once per batch — not repeated across chunks.
    """
    def _generate():
        with project._data_reader() as reader:
            for line in reader.instances_base_lines(_STREAM_BATCH):
                yield msgspec.json.encode(line) + b'\n'

    return StreamingResponse(_generate(), media_type='application/x-ndjson')


# ---------------------------------------------------------------------------
# Files by id. Here `file_id` is a content (one per
# hash, `contents.id`), not a file (path) as in the instance routes; a file property has API mode 'sha1'.
# ---------------------------------------------------------------------------

@project_router.get('/files/base')
def stream_files_base(project: Project = Depends(_dep)):
    """Every file (with or without an instance) as batched NDJSON.

    Each line: {"ids", "hashes", "sizes", "kinds", "path_ids", "paths"}, same length;
    path_ids[i] / paths[i] are lists (present paths first). `total` on the first line.
    """
    from panoptic.core.databases.datadb import file_reads

    def _generate():
        with project._data_reader() as reader:
            for line in file_reads.files_base_lines(reader, _STREAM_BATCH):
                yield msgspec.json.encode(line) + b'\n'

    return StreamingResponse(_generate(), media_type='application/x-ndjson')


@project_router.get('/files/column/{prop_id}')
def get_file_column(prop_id: Int, project: Project = Depends(_dep)):
    """Values of a file property keyed by file id, as batched NDJSON.

    Each line: {"file_columns": [{"property_id", "ids", "values"}], "state":
    {counter_file_value, max_file_value}}; values are JSON strings. 404 for an unknown
    property, 400 for an instance property.
    """
    from panoptic.core.databases.datadb import file_reads

    with project._data_reader() as reader:
        try:
            lines = [msgspec.json.encode(line) + b'\n'
                     for line in file_reads.file_column_lines(reader, prop_id, _STREAM_BATCH)]
        except KeyError:
            raise HTTPException(404, f'Property {prop_id} not found')
        except file_reads.FileLevelError as e:
            raise HTTPException(400, str(e))
    return StreamingResponse(iter(lines), media_type='application/x-ndjson')


class FileValuesRequest(BaseModel):
    ids: list[Int]
    prop_ids: list[Int]


@project_router.post('/files/values')
def get_file_values_batch(body: FileValuesRequest, project: Project = Depends(_dep)):
    """{file_id: {prop_id: value}} for some files and file properties (instance ones skipped)."""
    from panoptic.core.databases.datadb import file_reads

    with project._data_reader() as reader:
        result = file_reads.file_values(reader, body.ids, body.prop_ids)
    return Response(content=orjson.dumps(result, option=orjson.OPT_NON_STR_KEYS),
                    media_type='application/json')


class _FileValueIn(BaseModel):
    property_id: Int
    file_id: Int
    value: Any = None


class FileValuesWriteRequest(BaseModel):
    values: list[_FileValueIn]


@project_router.post('/commit/file_values')
def write_file_values(req: FileValuesWriteRequest, project: Project = Depends(_dep), user_id: str = None):
    """Set values of file properties on file ids, in one undoable commit (as /commit/upsert's
    image_values). `value` null clears the cell; a tag value is a list of tag ids. 400 for an
    unknown file or an instance property, 403 for a read-only property."""
    if not req.values:
        return {'ok': True, 'written': 0}
    existing = _readonly_guard(project, {v.property_id for v in req.values})
    for pid in {v.property_id for v in req.values}:
        p = existing.get(pid)
        if p is None:
            raise HTTPException(404, f'Property {pid} not found')
        if p.mode != 'sha1':
            raise HTTPException(400, f'Property {pid} is not a file property')
    with project._data_reader() as reader:
        hashes = reader.reader.content_hashes({v.file_id for v in req.values})
    unknown = sorted({v.file_id for v in req.values} - set(hashes))
    if unknown:
        raise HTTPException(400, f'Unknown files: {unknown[:20]}')
    upsert = UpsertCommit()
    for v in req.values:
        upsert.sha1_values.setdefault(v.property_id, []).append(
            Sha1Value(property_id=v.property_id, sha1=hashes[v.file_id], value=v.value,
                      commit_id=0, operation=OP_UPDATE))
    with refusals():
        project.apply_upsert_commit('ui', upsert, author=user_id)
    return {'ok': True, 'written': len(req.values)}


class CreateInstancesRequest(BaseModel):
    file_ids: list[Int]


@project_router.post('/instances/create')
def create_instances_from_files(req: CreateInstancesRequest, project: Project = Depends(_dep),
                                user_id: str = None):
    """One new instance per file id (in the given order, duplicates once), cover = that file,
    with its first path (present first; none when the file has no path). One undoable commit.
    Returns `{ids}`, the new instance ids in the same order. 400 for an unknown file."""
    content_ids = list(dict.fromkeys(req.file_ids))
    if not content_ids:
        return {'ids': []}
    with project._data_reader() as reader:
        hashes = reader.reader.content_hashes(set(content_ids))
        first: dict[int, int] = {}
        for file_id, cid in reader.conn.execute(
                "SELECT id, content_id FROM files WHERE deleted = 0 AND content_id IN "
                "(SELECT value FROM json_each(?)) ORDER BY status, id", (orjson.dumps(content_ids).decode(),)):
            first.setdefault(cid, file_id)
    unknown = [f for f in content_ids if f not in hashes]
    if unknown:
        raise HTTPException(400, f'Unknown files: {unknown[:20]}')
    ids = project.allocate_instances(len(content_ids))
    if isinstance(ids, int):
        ids = range(ids, ids + 1)
    ids = list(ids)
    commit = UpsertCommit()
    for iid, cid in zip(ids, content_ids):
        commit.instances[iid] = Instance(id=iid, file_id=first.get(cid), sha1=hashes[cid])
    with refusals():
        project.apply_upsert_commit('ui', commit, author=user_id)
    return {'ids': ids}


# ---------------------------------------------------------------------------
# Rows by level: one set of routes for instance, file and
# subimage rows. Shapes in datadb/file_reads.py (`rows_base_lines`, `rows_column_lines`).
# ---------------------------------------------------------------------------

def _level(level: str) -> str:
    from panoptic.core.databases.datadb import file_reads
    level = file_reads.http_level(level)
    if level not in file_reads.LEVELS:
        raise HTTPException(404, f'Unknown level {level!r}')
    return level


@project_router.get('/rows/{level}/base')
def stream_rows_base(level: str, project: Project = Depends(_dep)):
    """Rows of a level as batched NDJSON: `ids`, `parents` (instance: cover storage file id;
    subimage: file id; none for files) and the level's extras; `total` and `level` on the
    first line."""
    from panoptic.core.databases.datadb import file_reads
    level = _level(level)

    def _generate():
        with project._data_reader() as reader:
            for line in file_reads.rows_base_lines(reader, level, _STREAM_BATCH):
                yield orjson.dumps(line) + b'\n'

    return StreamingResponse(_generate(), media_type='application/x-ndjson')


@project_router.get('/rows/{level}/column/{prop_id}')
def get_rows_column(level: str, prop_id: Int, project: Project = Depends(_dep)):
    """Values of one property keyed by row id of the level, batched NDJSON lines
    `{property_id, ids, values, total}` (values as JSON strings). 404 unknown property, 400 a
    property with no cells at that level."""
    from panoptic.core.databases.datadb import file_reads
    level = _level(level)
    with project._data_reader() as reader:
        try:
            lines = [orjson.dumps(line) + b'\n'
                     for line in file_reads.rows_column_lines(reader, level, prop_id, _STREAM_BATCH)]
        except KeyError:
            raise HTTPException(404, f'Property {prop_id} not found')
        except file_reads.LevelError as e:
            raise HTTPException(400, str(e))
    return StreamingResponse(iter(lines), media_type='application/x-ndjson')


class _RowValueIn(BaseModel):
    property_id: Int
    id: Int
    value: Any = None


class RowValuesWriteRequest(BaseModel):
    values: list[_RowValueIn]


class RowValuesReadRequest(BaseModel):
    ids: list[Int]
    prop_ids: list[Int]


@project_router.post('/rows/{level}/values')
def read_row_values(level: str, req: RowValuesReadRequest, project: Project = Depends(_dep)):
    """`{row_id: {prop_id: value}}` of some rows of a level (the visible ones), so a large
    level is not loaded whole column by column. Properties without cells at the level are
    skipped; rows without a value are left out."""
    from panoptic.core.databases.datadb import file_reads
    level = _level(level)
    with project._data_reader() as reader:
        return file_reads.level_values(reader, level, req.ids, req.prop_ids)


class RowIdsRequest(BaseModel):
    ids: list[Int]


@project_router.post('/rows/{level}/rows')
def read_rows(level: str, req: RowIdsRequest, project: Project = Depends(_dep)):
    """Some rows of a level in the `/rows/{level}/base` shape (one object, no `total`): a file's
    paths, a subimage's file and rectangle, an instance's cover. Unknown ids are left out."""
    from panoptic.core.databases.datadb import file_reads
    level = _level(level)
    with project._data_reader() as reader:
        return file_reads.level_rows(reader, level, sorted({int(i) for i in req.ids}))


@project_router.post('/commit/rows/{level}/values')
def write_row_values(level: str, req: RowValuesWriteRequest, project: Project = Depends(_dep),
                     user_id: str = None):
    """Set values on rows of a level in one undoable commit. `value` null clears the cell; a
    tag value is a list of tag ids. 400 unknown row or a property with no cells at that level
    (computed system properties included), 403 read-only, 404 unknown property."""
    from panoptic_datadb import plugin_api
    from panoptic.core.databases.datadb import file_reads
    level = _level(level)
    if not req.values:
        return {'ok': True, 'written': 0}
    pids = {v.property_id for v in req.values}
    existing = _readonly_guard(project, pids)
    with project._data_reader() as reader:
        for pid in sorted(pids):
            if pid not in existing:
                raise HTTPException(404, f'Property {pid} not found')
            prop = reader._property(pid)
            if prop is None or prop['system_key'] is not None or \
                    not file_reads.property_applies(prop, level):
                raise HTTPException(400, f'Property {pid} has no writable {level} cells')
        ids = {v.id for v in req.values}
        unknown = sorted(ids - file_reads.level_exists(reader, level, ids))
    if unknown:
        raise HTTPException(400, f'Unknown {level} rows: {unknown[:20]}')
    cells: dict[int, dict] = {}
    for v in req.values:
        cells.setdefault(v.property_id, {})[v.id] = v.value

    def build(r):
        out = []
        for pid, by_row in cells.items():
            out += plugin_api.value_changes(r, pid, by_row, level)
        return out
    with refusals():
        project.commit_changes(build, 'ui', author=user_id)
    return {'ok': True, 'written': len(req.values)}


@project_router.get('/counts')
def get_level_counts(project: Project = Depends(_dep)):
    """{instances, files, paths, files_with_instance, subimages}."""
    return _run_action(project, 'count.levels').values


# ---------------------------------------------------------------------------
# Commits  (write / undo / redo)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Commit input models (frontend-friendly: arrays, id<0 = new)
# ---------------------------------------------------------------------------

class _PropIn(BaseModel):
    id: Int = -1
    name: Optional[str] = None
    type: Optional[str] = None     # frontend field → DB dtype
    dtype: Optional[str] = None    # also accepted
    mode: Optional[str] = None
    property_group_id: Optional[Int] = None

class _TagIn(BaseModel):
    id: Int = -1
    property_id: Optional[Int] = None  # maps to Tag.list_id
    parents: list[Int] = []
    value: Optional[str] = None
    color: Int = -1

class _IVIn(BaseModel):
    property_id: Int
    instance_id: Int
    value: Any = None

class _SVIn(BaseModel):
    property_id: Int
    content_id: Int
    value: Any = None

class _FVIn(BaseModel):
    property_id: Int
    file_id: Int
    value: Any = None

class _PGIn(BaseModel):
    id: Int = -1
    name: Optional[str] = None

class UpsertRequest(BaseModel):
    properties: list[_PropIn] = []
    tags: list[_TagIn] = []
    instance_values: list[_IVIn] = []
    image_values: list[_SVIn] = []
    file_values: list[_FVIn] = []
    property_groups: list[_PGIn] = []
    instances: list[Any] = []  # passthrough — not yet supported

class DeleteRequest(BaseModel):
    empty_instances: list[Int] = []
    empty_properties: list[Int] = []
    empty_tags: list[Int] = []
    empty_property_groups: list[Int] = []
    empty_instance_values: list[_IVIn] = []
    empty_image_values: list[_SVIn] = []


def _to_ids(val: Any, n: int) -> range:
    """Normalise allocate_* return to always be iterable."""
    if isinstance(val, int):
        return range(val, val + n)
    return val


def _readonly_guard(project: Project, ids: Iterable[int],
                    existing: dict[int, Property] = None) -> dict[int, Property]:
    """Load the existing properties once and refuse the commit if any targeted one
    is read-only (see is_readonly). Returns the id -> Property map so callers can
    merge updates onto the stored row instead of rebuilding it from scratch."""
    if existing is None:
        existing = {p.id: p for p in project.get_properties()}
    for pid in ids:
        prop = existing.get(pid)
        if prop is not None and is_readonly(prop):
            raise HTTPException(403, f'Property {prop.id} ({prop.name}) is read-only')
    return existing


def _system_guard(project: Project, ids: Iterable[int],
                  existing: dict[int, Property] = None) -> dict[int, Property]:
    """Same as _readonly_guard but only refuses system / metadata properties.
    Used for property deletion: a read-only property (plugin or import owned) may
    be deleted, a computed one may not."""
    if existing is None:
        existing = {p.id: p for p in project.get_properties()}
    for pid in ids:
        prop = existing.get(pid)
        if prop is not None and is_system(prop):
            raise HTTPException(403, f'Property {prop.id} ({prop.name}) is a system property')
    return existing


def _content_hashes(project: Project, values: list[_SVIn]) -> dict[int, str]:
    """The hash of each content `values` name. 400 for an unknown content."""
    wanted = {v.content_id for v in values}
    if not wanted:
        return {}
    with project._data_reader() as reader:
        hashes = reader.reader.content_hashes(wanted)
    unknown = sorted(wanted - set(hashes))
    if unknown:
        raise HTTPException(400, f'Unknown contents: {unknown[:20]}')
    return hashes


@project_router.post('/commit/upsert')
def upsert_commit_route(req: UpsertRequest, project: Project = Depends(_dep), user_id: str = None):
    upsert = UpsertCommit()
    prop_id_map: dict[int, int] = {}

    # Properties — allocate IDs for id < 0
    new_props = [p for p in req.properties if p.id < 0]
    upd_props  = [p for p in req.properties if p.id >= 0]

    # Read-only guard — every existing property this commit touches, whether through a
    # property update, a tag, or a value. Ids < 0 are new properties allocated below and
    # can never be read-only. Runs before allocating so a refused commit consumes no ids.
    touched = {p.id for p in upd_props}
    touched.update(t.property_id for t in req.tags)
    touched.update(v.property_id for v in req.instance_values)
    touched.update(v.property_id for v in req.image_values)
    touched.update(v.property_id for v in req.file_values)
    existing_props = _readonly_guard(project, (i for i in touched if i is not None and i >= 0))

    unknown = sorted(p.id for p in upd_props if p.id not in existing_props)
    if unknown:   # new properties come with a negative id
        raise HTTPException(404, f'Property {unknown[0]} not found')

    # The front shows ungrouped properties under display groups with negative ids (DEFAULT -1,
    # METADATA -2) and sends them back: a negative group not created by this request is no group.
    req_groups = {g.id for g in req.property_groups}

    def _group(gid):
        return None if gid is not None and gid < 0 and gid not in req_groups else gid

    if new_props:
        ids = _to_ids(project.allocate_properties(len(new_props)), len(new_props))
        for p, pid in zip(new_props, ids):
            prop_id_map[p.id] = pid
            upsert.properties[pid] = Property(
                id=pid, dtype=p.type or p.dtype or 'text',
                mode=p.mode or 'sha1', name=p.name or '',
                access='write', tag_list_id=pid,
                property_group_id=_group(p.property_group_id),
                commit_id=0, operation=OP_CREATE,
            )

    for p in upd_props:
        # Merge onto the stored row: a partial update must not wipe fields the client
        # did not send (notably access / system_key / tag_list_id).
        old = existing_props[p.id]
        upsert.properties[p.id] = Property(
            id=p.id,
            dtype=p.type or p.dtype or old.dtype or 'text',
            mode=p.mode or old.mode or 'sha1',
            name=p.name if p.name is not None else old.name,
            access=old.access or 'write',
            tag_list_id=old.tag_list_id,
            system_key=old.system_key,
            property_group_id=(_group(p.property_group_id) if p.property_group_id is not None
                               else old.property_group_id),
            commit_id=0, operation=OP_UPDATE,
        )

    # Tags — allocate IDs for id < 0
    new_tags = [t for t in req.tags if t.id < 0]
    upd_tags  = [t for t in req.tags if t.id >= 0]

    new_tag_ids = list(_to_ids(project.allocate_tags(len(new_tags)), len(new_tags))) if new_tags else []
    tag_id_map = {t.id: tid for t, tid in zip(new_tags, new_tag_ids)}

    # A parent may be a tag created by this same commit, referenced by its temporary id.
    def _parents(t):
        return [tag_id_map.get(p, p) for p in t.parents] if t.parents else t.parents

    for t, tid in zip(new_tags, new_tag_ids):
        list_id = prop_id_map.get(t.property_id, t.property_id)
        upsert.tags[tid] = Tag(
            id=tid, list_id=list_id, parents=_parents(t),
            value=t.value or '', color=t.color,
            commit_id=0, operation=OP_CREATE,
        )
    # An id >= 0 is an existing tag, or a new one at an id of /allocate/tags. The fields left
    # out of an update keep their value.
    partial = {t.id for t in upd_tags if t.value is None
               or not {'property_id', 'parents', 'color'} <= t.model_fields_set}
    stored = {t.id: t for t in project.get_tags() if t.id in partial} if partial else {}
    for t in upd_tags:
        old, given = stored.get(t.id), t.model_fields_set
        list_id = prop_id_map.get(t.property_id, t.property_id)
        upsert.tags[t.id] = Tag(
            id=t.id,
            list_id=old.list_id if old and list_id is None else list_id,
            parents=old.parents if old and 'parents' not in given else _parents(t),
            value=old.value if old and t.value is None else t.value or '',
            color=old.color if old and 'color' not in given else t.color,
            commit_id=0, operation=OP_UPDATE,
        )

    # Instance values (grouped by property_id for UpsertCommit)
    for iv in req.instance_values:
        pid = prop_id_map.get(iv.property_id, iv.property_id)
        upsert.instance_values.setdefault(pid, []).append(
            InstanceValue(property_id=pid, instance_id=iv.instance_id,
                          value=iv.value, commit_id=0, operation=OP_UPDATE)
        )

    # Content values, by content id (grouped by property_id for UpsertCommit)
    hashes = _content_hashes(project, req.image_values)
    for sv in req.image_values:
        pid = prop_id_map.get(sv.property_id, sv.property_id)
        upsert.sha1_values.setdefault(pid, []).append(
            Sha1Value(property_id=pid, sha1=hashes[sv.content_id],
                      value=sv.value, commit_id=0, operation=OP_UPDATE)
        )

    # File values (grouped by property_id for UpsertCommit)
    for fv in req.file_values:
        pid = prop_id_map.get(fv.property_id, fv.property_id)
        upsert.file_values.setdefault(pid, []).append(
            FileValue(property_id=pid, file_id=fv.file_id,
                      value=fv.value, commit_id=0, operation=OP_UPDATE)
        )

    # Property groups (IDs are already real — allocated by the frontend)
    for g in req.property_groups:
        upsert.property_groups[g.id] = PropertyGroup(
            id=g.id, name=g.name or '',
            commit_id=0, operation=OP_CREATE,
        )

    if (upsert.properties or upsert.tags or upsert.instance_values
            or upsert.sha1_values or upsert.file_values or upsert.property_groups):
        with refusals():
            project.apply_upsert_commit('ui', upsert, author=user_id)

    return {
        'properties': [
            {'id': p.id, 'dtype': p.dtype, 'mode': p.mode, 'name': p.name}
            for p in upsert.properties.values()
        ],
        'tags': [
            {'id': t.id, 'list_id': t.list_id, 'value': t.value,
             'parents': t.parents, 'color': t.color}
            for t in upsert.tags.values()
        ],
        'property_groups': [
            {'id': g.id, 'name': g.name}
            for g in upsert.property_groups.values()
        ],
    }


@project_router.post('/commit/delete')
def delete_commit_route(req: DeleteRequest, project: Project = Depends(_dep), user_id: str = None):
    # Deleting a system property orphans its system_key resolution → refused.
    # A plain read-only property (plugin / import owned) can be deleted outright,
    # but its values cannot be cleared piecemeal.
    existing = _system_guard(project, (i for i in req.empty_properties if i is not None))

    touched = set()
    touched.update(v.property_id for v in req.empty_instance_values)
    touched.update(v.property_id for v in req.empty_image_values)
    _readonly_guard(project, (i for i in touched if i is not None), existing)

    # A cleared cell is a null value
    cleared = UpsertCommit()
    for iv in req.empty_instance_values:
        cleared.instance_values.setdefault(iv.property_id, []).append(
            InstanceValue(property_id=iv.property_id, instance_id=iv.instance_id, value=None,
                          commit_id=0, operation=OP_UPDATE))
    hashes = _content_hashes(project, req.empty_image_values)
    for sv in req.empty_image_values:
        cleared.sha1_values.setdefault(sv.property_id, []).append(
            Sha1Value(property_id=sv.property_id, sha1=hashes[sv.content_id], value=None,
                      commit_id=0, operation=OP_UPDATE))

    # One user action, one undo unit: the cleared cells, then the instances (with the images left
    # unused) and the properties, tags and groups. The frontend full-reloads after an instance
    # delete: it cannot drop instances from a delta.
    commit = DeleteCommit(instances=set(req.empty_instances), properties=set(req.empty_properties),
                          tags=set(req.empty_tags), property_groups=set(req.empty_property_groups))
    with refusals(), write_group() as group:
        if cleared.instance_values or cleared.sha1_values:
            project.apply_upsert_commit('ui', cleared, author=user_id, group=group)
        project.apply_delete_commit('ui', commit, author=user_id, group=group)
    return {'ok': True, 'reload': bool(req.empty_instances)}


def _commit_info(c) -> dict:
    """Commit is an ``array_like`` msgspec struct — serialize by name or the frontend gets a
    positional array it can't read by key (same reason /commits builds dicts by hand)."""
    return {'id': c.id, 'group_id': c.group_id, 'source': c.source,
            'timestamp': c.timestamp, 'active': c.active, 'author': c.author}


@project_router.post('/undo')
def undo_route(project: Project = Depends(_dep), user_id: str = None):
    """Undo the caller's own most recent still-active commit. Commits authored by other users
    are never touched: selective undo is per-author (layout §7 rule 6). A deleted row keeps its
    unique key while undo can bring it back, so an undo does not break one; a result the
    writer still refuses answers 409 (ConflictError), nothing written."""
    with refusals():
        commit = project.undo(author=user_id)
    if commit is None:
        raise HTTPException(400, 'Nothing to undo')
    return _json(_commit_info(commit))


@project_router.post('/redo')
def redo_route(project: Project = Depends(_dep), user_id: str = None):
    """Redo the caller's own oldest undone commit (LIFO against undo). Per-author, as above.

    A commit the caller superseded with a later edit is no longer on the redo stack — that
    branch ended when they edited again (layout §7 rule 6). A conflicting redo is refused with
    409, as undo."""
    with refusals():
        commit = project.redo(author=user_id)
    if commit is None:
        raise HTTPException(400, 'Nothing to redo')
    return _json(_commit_info(commit))


@project_router.get('/history')
def get_history(project: Project = Depends(_dep), user_id: str = None, scope: str = 'own'):
    """Undo/redo stacks (ascending by commit id), each entry {id, timestamp, author, own, tags, values}.

    ``scope='own'`` (the default) keeps only the caller's commits — this is what gates Ctrl+Z,
    since undo/redo may only ever touch your own commits. ``scope='all'`` returns every author's
    commits so the history dropdown can show what the whole project did; entries with own=False
    are display-only.

    The frontend history panel renders these lists and undo/redo gate on their length, so this
    must return arrays (not counts) for Ctrl+Z / the HistoryDropdown to work.
    """
    undo, redo = project.get_undo_redo(author=user_id, all_authors=(scope == 'all'))
    stats = project.get_commit_stats([c.id for c in undo + redo])

    def stat(c):
        s = stats.get(c.id, {'tags': 0, 'values': 0})
        # `source` labels the authorless commits — imports, plugins, file sources, system —
        # which never carry an author because they aren't written by a user through the UI.
        return {'id': c.id, 'timestamp': c.timestamp, 'author': c.author, 'source': c.source,
                'own': c.author == user_id, 'tags': s['tags'], 'values': s['values']}

    return _json({'undo': [stat(c) for c in undo], 'redo': [stat(c) for c in redo]})


# ---------------------------------------------------------------------------
# Commit timeline — full history, per-commit toggle, compaction (Data settings)
# ---------------------------------------------------------------------------

class _CommitActiveRequest(BaseModel):
    id: Int
    active: bool


@project_router.get('/commits')
def get_commits_route(project: Project = Depends(_dep), limit: Int = 500):
    """Full commit timeline (newest first), each carrying id/source/timestamp/active/author.

    Commit is an ``array_like`` msgspec struct, so it must be serialized as named fields here
    (not via _json, which would emit a positional array the frontend can't read by key).
    """
    return _json([
        {'id': c.id, 'group_id': c.group_id, 'source': c.source,
         'timestamp': c.timestamp, 'active': c.active, 'author': c.author}
        for c in project.get_commits(limit=limit)
    ])


@project_router.post('/set_commit_active')
def set_commit_active_route(req: _CommitActiveRequest, project: Project = Depends(_dep)):
    """Toggle a single commit on/off (non-sequential undo). Grid refreshes via db_update.
    A conflicting toggle is refused with 409, as undo."""
    with refusals():
        project.set_commit_active(req.id, req.active)
    return {'ok': True}


@project_router.post('/compact')
def compact_route(req: _IdRequest, project: Project = Depends(_dep)):
    """Fold all commits up to and including req.id into the frozen baseline (irreversible)."""
    with refusals():
        project.compact(req.id)
    return {'ok': True}


class _DataActionRequest(BaseModel):
    kind: Literal['deleteAll', 'eraseDeleted', 'vacuum', 'integrity', 'exportMedia']


@project_router.post('/data/action')
def data_action_route(req: _DataActionRequest, project: Project = Depends(_dep), user_id: str = None):
    """Run one Settings › Data action to its end; `/data/action_progress` shows its steps
    meanwhile. deleteAll is one undoable commit; eraseDeleted is not undoable."""
    with refusals():
        return project.run_data_action(req.kind, author=user_id)


@project_router.get('/data/action_progress')
def data_action_progress_route(project: Project = Depends(_dep)):
    """Steps of the running (or last) data action, null when none ran."""
    return project.data_action.snapshot() if project.data_action else None


# ---------------------------------------------------------------------------
# Images
# ---------------------------------------------------------------------------

def _content_of(project: Project, key: str) -> int:
    """The content id an image URL names. 404 when it is not a content id."""
    if not key.isdecimal() or int(key) > MAX_INT:
        raise HTTPException(404, f'Image {key} not found')
    return int(key)


# Stored thumbnails: the browser may reuse them for an hour without asking again (the front
# keeps a set of loaded URLs and shows them at once, which assumes they are in its cache).
# A thumbnail regenerated for the same content shows up after that hour at most.
THUMB_HEADERS = {'Cache-Control': 'private, max-age=3600'}


@project_router.get('/image/by_size/{key:path}')
async def get_image_by_size(key: str, size: Int | None = None, project: Project = Depends(_dep)):
    """Serve a stored thumbnail of a content (by content id). size=N picks the best fit; omit
    for the largest available.

    When no stored thumbnail is N big, the original file is served instead if it is
    local and a browser can show it, so large views are not an upscaled thumbnail.
    """
    from starlette.concurrency import run_in_threadpool

    # Sync DB reads: off the event loop, so a screenful of thumbnails is served in parallel.
    cid = await run_in_threadpool(_content_of, project, key)
    data, covers = await run_in_threadpool(project.get_image_for_size, cid, size)
    if data and covers:
        return Response(data, media_type='image/jpeg', headers=THUMB_HEADERS)
    if data:
        path = await run_in_threadpool(project.get_local_original_path, cid)
        if path:
            return FileResponse(path)
        return Response(data, media_type='image/jpeg', headers=THUMB_HEADERS)
    return await _image_raw(cid, project)


@project_router.get('/image/small/{key:path}')
def get_image_small(key: str, project: Project = Depends(_dep)):
    data = project.get_best_image_bytes(_content_of(project, key), 256)
    if data:
        return Response(data, media_type='image/jpeg')
    raise HTTPException(404, f'Image {key} not found')


@project_router.get('/image/large/{key:path}')
def get_image_large(key: str, project: Project = Depends(_dep)):
    data = project.get_best_image_bytes(_content_of(project, key), None)
    if data:
        return Response(data, media_type='image/jpeg')
    raise HTTPException(404, f'Image {key} not found')


@project_router.get('/image/raw/{key:path}')
async def get_image_raw(key: str, project: Project = Depends(_dep)):
    from starlette.concurrency import run_in_threadpool
    return await _image_raw(await run_in_threadpool(_content_of, project, key), project)


async def _image_raw(cid: int, project: Project):
    from pathlib import Path
    from starlette.concurrency import run_in_threadpool
    from starlette.responses import FileResponse as FR

    ref = await run_in_threadpool(project.resolve_image_ref, cid)
    if ref and ref['kind'] == 'local':
        if Path(ref['path']).exists():
            return FR(ref['path'])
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
    data = await run_in_threadpool(project.get_best_image_bytes, cid, None)
    if data:
        return Response(data, media_type='image/jpeg')
    raise HTTPException(404, f'Image {cid} not found')


@project_router.get('/image/medium/{key:path}')
def get_image_medium(key: str, project: Project = Depends(_dep)):
    return get_image_large(key, project)


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------

class TaskIdRequest(BaseModel):
    # In the body, not the path: task ids contain '#', e.g. 'ImportSourceTask#3'
    id: str


@project_router.post('/task/stop')
def stop_task(req: TaskIdRequest, project: Project = Depends(_dep)):
    """Stop a queued or running task. Clients follow its state through `tasks` events."""
    if not project.stop_task(req.id):
        task = project.actions.job(req.id)
        if task is not None and task.state.running and not task.job.stoppable:
            raise HTTPException(409, f'{task.state.name} cannot be stopped')
        raise HTTPException(404, f'Task {req.id!r} is not queued or running')
    return True


@project_router.post('/task/dismiss')
def dismiss_task(req: TaskIdRequest, project: Project = Depends(_dep)):
    if not project.dismiss_task(req.id):
        raise HTTPException(404, f'Task {req.id!r} is not finished')
    return True


@project_router.post('/tasks/dismiss_finished')
def dismiss_finished_tasks(project: Project = Depends(_dep)):
    project.dismiss_finished_tasks()
    return True


# ---------------------------------------------------------------------------
# Actions & plugins
# ---------------------------------------------------------------------------

class ActionContextRequest(BaseModel):
    instance_ids: list[Int] | None = None
    file_ids: list[Int] | None = None   # contents (`contents.id`, the API's files) selected at the file level
    subimage_ids: list[Int] | None = None   # subimages selected at the subimage level
    group_name: str | None = None
    ui_inputs: dict = {}


class ExecuteActionRequest(BaseModel):
    function: str
    context: ActionContextRequest = ActionContextRequest()


def _fill_context_files(project: Project, ctx: ActionContext) -> None:
    """Set `ctx.file_ids` (when not sent: the parent files of the selected subimages, else the
    cover files of the selected instances) and
    `ctx.sha1s` (their hex sha1, same order; files of another hash are left out)."""
    from panoptic_datadb import plugin_api
    from panoptic.core.databases.datadb import file_reads
    if not ctx.file_ids and not ctx.instance_ids and not ctx.subimage_ids:
        return
    with project._data_reader() as a:
        if not ctx.file_ids and ctx.subimage_ids:
            ctx.file_ids = file_reads.subimage_files(a, ctx.subimage_ids)
        elif not ctx.file_ids:
            ctx.file_ids = plugin_api.cover_contents(a.reader, list(dict.fromkeys(ctx.instance_ids)))
        hashes = a.reader.content_hashes(ctx.file_ids)
    ctx.sha1s = [hashes[f] for f in ctx.file_ids if f in hashes]


@project_router.post('/action_execute')
def execute_action(req: ExecuteActionRequest, request: Request, project: Project = Depends(_dep),
                   user_id: str = None):
    """Run an action of a plugin to its end and return its `ActionResult`; a queued one gives the
    `task_id` of its job at once. The job goes on when the client leaves, and keeps its result:
    see `/jobs`."""
    if req.function not in project.actions.get_all():
        raise HTTPException(404, f'Action {req.function!r} not found')
    ctx = action_context(project, req.context)
    try:
        with refusals():
            job = project.actions.start(req.function, ctx, user_id=user_id)
        if job.job.queued:
            return ActionResult(task_id=job.id)
        done = project.actions.wait(job, caller_left=lambda: client_left(request))
    except JobCancelled:
        return ActionResult.info('Stopped', name='Stopped')
    except ActionError as e:
        return ActionResult.error(e.action_error_name, str(e))
    if isinstance(done.returned, ActionResult):
        return done.returned
    return action_result(project, done.result, done.notifs)


def action_context(project: Project, req: ActionContextRequest) -> ActionContext:
    ctx = ActionContext(
        instance_ids=req.instance_ids,
        file_ids=req.file_ids,
        subimage_ids=req.subimage_ids,
        group_name=req.group_name,
        ui_inputs=req.ui_inputs,
    )
    _fill_context_files(project, ctx)
    return ctx


def client_left(request: Request) -> bool:
    """Whether the client closed the connection, from the thread of a route."""
    return from_thread.run(request.is_disconnected)


@project_router.get('/actions')
def get_actions(project: Project = Depends(_dep)):
    return project.actions.get_all()


@project_router.get('/plugins_info')
def get_plugins_info(project: Project = Depends(_dep)):
    return project.get_plugin_descriptions()


class PluginNameRequest(BaseModel):
    name: str


@project_router.post('/plugin/stop')
def stop_plugin(req: PluginNameRequest, project: Project = Depends(_dep)):
    """Stop a plugin until it is started again or the project is reopened."""
    if not project.unload_plugin(req.name):
        raise HTTPException(404, f'Plugin {req.name!r} is not running')
    return project.get_plugin_descriptions()


@project_router.post('/plugin/start')
def start_plugin(req: PluginNameRequest, project: Project = Depends(_dep)):
    """Queue the load of a stopped plugin. Clients get `plugins_info` once it is loaded."""
    try:
        project.load_plugin(req.name)
    except KeyError as e:
        raise HTTPException(404, str(e))
    return project.get_plugin_descriptions()


class PluginParamsRequest(BaseModel):
    plugin: str
    params: dict


@project_router.post('/plugin_params')
def update_plugin_params(req: PluginParamsRequest, project: Project = Depends(_dep)):
    try:
        project.update_plugin_params(req.plugin, req.params)
    except KeyError as e:
        raise HTTPException(404, str(e))
    except ValidationError as e:
        raise HTTPException(422, str(e))
    return project.get_plugin_descriptions()


# ---------------------------------------------------------------------------
# UI data  (tab state / user defaults)
# ---------------------------------------------------------------------------

class UiDataRequest(BaseModel):
    key: str
    data: object


@project_router.get('/ui_data')
def get_all_ui_data(project: Project = Depends(_dep), user_id: str = 'default'):
    rows = project.get_all_user_defaults(user_id=user_id)
    return {row.key: row.data for row in rows}


@project_router.get('/ui_data/{key:path}')
def get_ui_data(key: str, project: Project = Depends(_dep), user_id: str = 'default'):
    result = project.get_user_defaults(user_id=user_id, key=key)
    return result.data if result else None


@project_router.post('/ui_data')
def set_ui_data(req: UiDataRequest, project: Project = Depends(_dep), user_id: str = 'default'):
    """Store a value under a key; null forgets the key."""
    from panoptic.core.databases.project.models import UserDefaults
    project.set_user_defaults(UserDefaults(user_id=user_id, key=req.key, data=req.data))
    return {'ok': True}


@project_router.post('/ui_data_bulk')
def set_ui_data_bulk(data: dict, project: Project = Depends(_dep), user_id: str = 'default'):
    from panoptic.core.databases.project.models import UserDefaults
    items = [UserDefaults(user_id=user_id, key=k, data=v) for k, v in data.items()]
    project.set_user_defaults_bulk(items)
    return {'ok': True}


# ---------------------------------------------------------------------------
# Tabs
# ---------------------------------------------------------------------------

class _CreateTabRequest(BaseModel):
    id: str
    state: dict
    selection: Optional[list] = None


class _UpdateTabStateRequest(BaseModel):
    state: dict


@project_router.get('/tabs')
def get_tabs(project: Project = Depends(_dep), user_id: str = 'default'):
    tabs = project.get_user_tabs(user_id=user_id)
    return _json([_db_to_dict(t) for t in tabs])


@project_router.post('/tabs')
def create_tab(req: _CreateTabRequest, project: Project = Depends(_dep), user_id: str = 'default'):
    from panoptic.core.databases.project.models import TabData
    project.set_tab_data(TabData(id=req.id, user_id=user_id, state=req.state, selection=req.selection))
    return {'ok': True}


@project_router.put('/tabs/{tab_id}')
def update_tab(tab_id: str, req: _UpdateTabStateRequest, project: Project = Depends(_dep), user_id: str = 'default'):
    existing = project.get_tab_data(tab_id)
    selection = existing.selection if existing else None
    from panoptic.core.databases.project.models import TabData
    project.set_tab_data(TabData(id=tab_id, user_id=user_id, state=req.state, selection=selection))
    return {'ok': True}


@project_router.delete('/tabs/{tab_id}')
def delete_tab(tab_id: str, project: Project = Depends(_dep)):
    project.delete_tab_data(tab_id)
    return {'ok': True}


# ---------------------------------------------------------------------------
# Media — maps and atlases
# ---------------------------------------------------------------------------

def _map_dicts(project: Project, maps) -> list[dict]:
    """Maps as the UI reads them. A map keyed by image is stored as [sha1, x, y, ...]; the UI
    gets [content_id, x, y, ...], points of a hash with no alive content left out."""
    out = [_db_to_dict(m) for m in maps]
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


@project_router.get('/list_maps')
def list_maps(project: Project = Depends(_dep)):
    return _map_dicts(project, project.get_maps())


@project_router.get('/map/{map_id}')
def get_map(map_id: Int, project: Project = Depends(_dep)):
    maps = project.get_maps(id=map_id)
    if not maps:
        raise HTTPException(404, f'Map {map_id} not found')
    return _map_dicts(project, maps[:1])[0]


@project_router.delete('/map')
def delete_map(map_id: Int, project: Project = Depends(_dep)):
    project.delete_map(map_id)
    return {'ok': True}


@project_router.get('/atlas/{atlas_id}')
def get_atlas(atlas_id: Int, project: Project = Depends(_dep)):
    atlases = project.get_image_atlases(id=atlas_id)
    if not atlases:
        return Response(b'null', media_type='application/json')
    a = atlases[0]
    # Sheets are rewritten in place by every rebuild, so their mtimes tell builds apart. The
    # client puts this in the sheet URLs, which lets the browser cache them.
    sheet_paths = (project.folder / 'atlas' / f'{a.id}_{i}.png' for i in range(a.atlas_nb))
    version = max((p.stat().st_mtime_ns // 1_000_000 for p in sheet_paths if p.exists()), default=0)
    # ImageAtlas is array_like=True for DB efficiency; serialize as dict for the frontend
    return Response(msgspec.json.encode({
        'id': a.id,
        'version': version,
        'atlas_nb': a.atlas_nb,
        'width': a.width,
        'height': a.height,
        'cell_width': a.cell_width,
        'cell_height': a.cell_height,
        'mapping': a.mapping,
    }), media_type='application/json')


@project_router.post('/atlas/generate')
def generate_atlas(project: Project = Depends(_dep)):
    """(Re)build the thumbnail atlas from every image's small rendition."""
    _start_action(project, 'atlas.generate')
    return {'ok': True}


@project_router.get('/atlas_sheet/{atlas_id}/{sheet_nb}')
def get_atlas_sheet(atlas_id: Int, sheet_nb: Int, v: Optional[Int] = None, project: Project = Depends(_dep)):
    path = project.folder / 'atlas' / f'{atlas_id}_{sheet_nb}.png'
    if not path.exists():
        raise HTTPException(404, f'Atlas sheet {atlas_id}/{sheet_nb} not found')
    # A versioned URL always names the same file content (a rebuild changes the version)
    headers = {'Cache-Control': 'private, max-age=31536000, immutable'} if v is not None else None
    return FileResponse(str(path), media_type='image/png', headers=headers)


@project_router.get('/vector_types')
def get_vector_types(project: Project = Depends(_dep)):
    return _json(project.get_vector_types())


@project_router.post('/dendro/tree')
def dendro_tree(vector_type_id: Int, force: bool = False, job: str | None = None,
                body: bytes = Body(b'', media_type='application/octet-stream'),
                project: Project = Depends(_dep)):
    """Build (or read from the cache) the tree of the content ids in the body (int32
    little-endian, one per slot group). Its steps are polled with `/dendro/progress?job=`
    (`job`: the client's id); `/dendro/cancel` stops it (answered 409)."""
    import numpy as np
    from panoptic.core.dendro.cache import KEY_HEADER
    if len(body) % 4:
        raise HTTPException(400, 'Body must be int32 content ids')
    content_ids = np.frombuffer(body, '<i4')
    data, key = _run_action(project, 'dendro.tree', origin=job, vector_type_id=vector_type_id,
                            content_ids=content_ids, force=force).value
    headers = {KEY_HEADER: key} if key else None
    return Response(content=data, media_type='application/octet-stream', headers=headers)


@project_router.get('/dendro/progress')
def dendro_progress(job: str, project: Project = Depends(_dep)):
    """Steps of the dendro build `job`, null when unknown (not started yet, or long ended)."""
    from panoptic.core.dendro import jobs
    return jobs.snapshot(project, job)


class _DendroCancelRequest(BaseModel):
    job: str


@project_router.post('/dendro/cancel')
def dendro_cancel(req: _DendroCancelRequest, project: Project = Depends(_dep)):
    """Ask the build `job` to stop at its next batch or iteration."""
    from panoptic.core.dendro import jobs
    return {'ok': jobs.cancel(project, req.job)}


class _DendroScoreRequest(BaseModel):
    key: str
    pos: list[tuple[Int, Int]]
    neg: list[tuple[Int, Int]] = []


@project_router.post('/dendro/score')
def dendro_score(req: _DendroScoreRequest, project: Project = Depends(_dep)):
    """Concept score of every image of a tree: pos and neg are [start, end) runs of its order."""
    from panoptic.core.dendro.cache import score_response
    data = score_response(project, req.key, req.pos, req.neg)
    return Response(content=data, media_type='application/octet-stream')


@project_router.get('/vector_stats')
def get_vector_stats(project: Project = Depends(_dep)):
    return _json(_run_action(project, 'count.vectors').values)


@project_router.get('/settings')
def get_settings(project: Project = Depends(_dep)):
    """The default settings: a project stores none."""
    return ProjectSettings()


# ---------------------------------------------------------------------------
# Image types
# ---------------------------------------------------------------------------

class _ImageTypeRequest(BaseModel):
    id: Int = -1
    name: str
    # what an import can write: another format would make every image of an import fail
    format: Literal['jpeg', 'jpg', 'png', 'webp']
    width: Optional[int] = Field(None, ge=1, le=16_383)    # the largest side of a webp
    height: Optional[int] = Field(None, ge=1, le=16_383)
    auto_gen: bool = True


@project_router.get('/image_types')
def get_image_types(project: Project = Depends(_dep)):
    types = project.get_image_types()
    return _json([_db_to_dict(t) for t in types])


@project_router.post('/image_types')
def upsert_image_type(req: _ImageTypeRequest, project: Project = Depends(_dep)):
    from panoptic.core.databases.media.models import ImageType
    image_type = ImageType(
        id=req.id, name=req.name, format=req.format,
        width=req.width, height=req.height, auto_gen=req.auto_gen,
    )
    if req.id < 0:
        image_type = project.add_image_type(image_type)
    elif not any(t.id == req.id for t in project.get_image_types()):
        raise HTTPException(404, f'Image type {req.id} not found')
    else:
        project.upsert_image_type(image_type)
    return _json(_db_to_dict(image_type))


@project_router.delete('/image_types/{type_id}')
def delete_image_type(type_id: Int, project: Project = Depends(_dep)):
    project.delete_image_type(type_id)
    return {'ok': True}


class _GenerateImagesRequest(BaseModel):
    type_ids: Optional[list[Int]] = None


@project_router.post('/image_types/generate')
def generate_images(req: _GenerateImagesRequest, project: Project = Depends(_dep)):
    """(Re)generate missing renditions for the given image types (all of them by default)."""
    _start_action(project, 'thumbnails.generate', type_ids=req.type_ids)
    return {'ok': True}


@project_router.get('/image_stats')
def get_image_stats(project: Project = Depends(_dep)):
    return _run_action(project, 'count.images').values


# ---------------------------------------------------------------------------
# Tags — merge
# ---------------------------------------------------------------------------

class _TagMergeRequest(BaseModel):
    tag_ids: list[Int]


@project_router.post('/tags/merge')
def merge_tags_route(req: _TagMergeRequest, project: Project = Depends(_dep), user_id: str = None):
    tag_ids = list(dict.fromkeys(req.tag_ids))
    if len(tag_ids) < 2:
        raise HTTPException(400, 'Select at least 2 tags to merge')

    all_tags = project.get_tags()
    tag_map  = {t.id: t for t in all_tags}

    main_id     = tag_ids[0]
    removed_ids = set(tag_ids[1:])
    merge_set   = set(tag_ids)

    main_tag = tag_map.get(main_id)
    if not main_tag:
        raise HTTPException(404, f'Tag {main_id} not found')
    list_id = main_tag.list_id
    if not all(tag_map.get(tid) and tag_map[tid].list_id == list_id for tid in tag_ids):
        raise HTTPException(400, 'All tags must belong to the same property')
    existing = {p.id: p for p in project.get_properties()}
    props = [p for p in existing.values() if p.tag_list_id == list_id]
    _readonly_guard(project, [p.id for p in props], existing)

    # Update main tag: union of all merged parents, excluding the removed set
    all_parent_ids = {
        p for tid in tag_ids
        for p in (tag_map[tid].parents or [])
        if p not in removed_ids and p != main_id
    }
    upsert = UpsertCommit()
    upsert.tags[main_id] = Tag(
        id=main_id, list_id=list_id, parents=list(all_parent_ids),
        value=main_tag.value, color=main_tag.color, commit_id=0, operation=OP_UPDATE,
    )

    # Fix tags whose parents reference any removed id
    for t in all_tags:
        if t.id in merge_set:
            continue
        if not any(p in removed_ids for p in (t.parents or [])):
            continue
        new_parents: list[int] = []
        has_main = False
        for p in (t.parents or []):
            if p not in removed_ids and p != main_id:
                new_parents.append(p)
            elif not has_main:
                new_parents.append(main_id)
                has_main = True
        upsert.tags[t.id] = Tag(
            id=t.id, list_id=t.list_id, parents=new_parents,
            value=t.value, color=t.color, commit_id=0, operation=OP_UPDATE,
        )

    # Fix property values that contain any removed tag id.
    # Tag properties store values in the tag-specific tables (one row per tag
    # assignment) rather than the generic value tables, so we must query
    # get_sha1_tag_values / get_instance_tag_values.
    for prop in props:
        if prop.mode == 'sha1':
            sha1_tags: dict[str, set] = {}
            for row in project.get_sha1_tag_values(property_id=prop.id, operation=OP_CREATE):
                sha1_tags.setdefault(row.sha1, set()).add(row.tag_id)
            for sha1, tag_set in sha1_tags.items():
                if not any(tid in removed_ids for tid in tag_set):
                    continue
                new_tag_set = (tag_set - removed_ids) | {main_id}
                upsert.sha1_values.setdefault(prop.id, []).append(
                    Sha1Value(property_id=prop.id, sha1=sha1,
                              value=sorted(new_tag_set), commit_id=0, operation=OP_UPDATE)
                )
        else:
            inst_tags: dict[int, set] = {}
            for row in project.get_instance_tag_values(property_id=prop.id, operation=OP_CREATE):
                inst_tags.setdefault(row.instance_id, set()).add(row.tag_id)
            for inst_id, tag_set in inst_tags.items():
                if not any(tid in removed_ids for tid in tag_set):
                    continue
                new_tag_set = (tag_set - removed_ids) | {main_id}
                upsert.instance_values.setdefault(prop.id, []).append(
                    InstanceValue(property_id=prop.id, instance_id=inst_id,
                                  value=sorted(new_tag_set), commit_id=0, operation=OP_UPDATE)
                )

    # one undo unit: both commits share one group_id
    with refusals(), write_group() as group:
        if upsert.tags or upsert.instance_values or upsert.sha1_values:
            project.apply_upsert_commit('ui', upsert, author=user_id, group=group)
        project.apply_delete_commit('ui', DeleteCommit(tags=removed_ids), author=user_id,
                                    group=group)

    content_ids = project.content_ids(list({v.sha1 for vals in upsert.sha1_values.values() for v in vals}))
    return {
        'empty_tags': list(removed_ids),
        'tags': [
            {'id': t.id, 'list_id': t.list_id, 'value': t.value,
             'parents': t.parents, 'color': t.color}
            for t in upsert.tags.values()
        ],
        'instance_values': [
            {'property_id': v.property_id, 'instance_id': v.instance_id, 'value': v.value}
            for vals in upsert.instance_values.values() for v in vals
        ],
        'image_values': [
            {'property_id': v.property_id, 'content_id': content_ids.get(v.sha1), 'value': v.value}
            for vals in upsert.sha1_values.values() for v in vals
        ],
    }


# ---------------------------------------------------------------------------
# Vectors — info / delete / default
# ---------------------------------------------------------------------------

@project_router.get('/vectors_info') 
def get_vectors_info(project: Project = Depends(_dep)):
    vector_types = project.get_vector_types()
    # Retrieve the stored default vector id (None if never set)
    row = project.get_user_defaults(user_id='system', key='default_vector_id')
    default_id = row.data if row else None
    return _json({'vector_types': vector_types, 'default_vector_id': default_id})


@project_router.post('/delete_vector_type')
def delete_vector_type_route(req: _IdRequest, project: Project = Depends(_dep)):
    project.delete_vector_type(req.id)
    return _json(project.get_vector_types())


@project_router.post('/default_vectors')
def set_default_vectors(req: _IdRequest, project: Project = Depends(_dep)):
    from panoptic.core.databases.project.models import UserDefaults
    vector_types = project.get_vector_types()
    if not any(t.id == req.id for t in vector_types):
        raise HTTPException(404, f'Vector type {req.id} not found')
    project.set_user_defaults(UserDefaults(user_id='system', key='default_vector_id', data=req.id))
    return _json({'vector_types': vector_types, 'default_vector_id': req.id})


# ---------------------------------------------------------------------------
# CSV import
# ---------------------------------------------------------------------------

class _ImportParseRequest(BaseModel):
    relative: bool = False
    properties: dict[str, Any] = {}
    exclude: list[Int] = []
    ignore_empty: bool = False      # key id: an empty cell keeps the value instead of clearing it


class _ImportConfirmRequest(BaseModel):
    exclude: list[Int] = []
    properties: dict[str, Any] = {}   # col_index_str → {id, name, dtype, mode}
    relative: bool = False
    ignore_empty: bool = False


class _import_errors:
    """An import step that cannot run (no upload, not a valid CSV) becomes a 400."""

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is not None and issubclass(exc_type, CsvImportError):
            raise HTTPException(400, str(exc)) from exc
        return False


@project_router.post('/import/upload')
async def import_upload(file: UploadFile, project: Project = Depends(_dep), user_id: str = None):
    """Save the uploaded CSV to the project folder and parse its headers. The upload, its check
    and its import are a session of the user (`ImportSessions`)."""
    content = await file.read()
    return project.import_sessions.of(user_id).upload(file.filename or 'import.csv', content)


@project_router.post('/import/parse')
def import_parse(req: _ImportParseRequest, project: Project = Depends(_dep), user_id: str = None):
    """Map CSV rows to instances; with key id, also preview what the import changes."""
    with _import_errors():
        return project.import_sessions.of(user_id).verify_mapping(
            relative=req.relative, ignore_empty=req.ignore_empty,
            exclude=req.exclude, properties=req.properties)


@project_router.post('/import/confirm')
def import_confirm(req: _ImportConfirmRequest, project: Project = Depends(_dep), user_id: str = None):
    """Queue a background task writing the imported CSV data to the database."""
    with _import_errors():
        task = _start_action(
            project, 'import.csv', user_id=user_id,
            exclude=req.exclude,
            properties=req.properties,
            ignore_empty=req.ignore_empty,
        )
    return {'task_id': task.id}


@project_router.post('/import/tags')
async def import_tags(
    file: UploadFile,
    property_id: Annotated[int, Form(ge=-MAX_INT - 1, le=MAX_INT)],
    project: Project = Depends(_dep),
):
    """Import a tag hierarchy CSV (name; color; parents) into a tag property."""
    if not any(p.id == property_id and p.dtype in ('tag', 'multi_tags')
               for p in project.get_properties()):
        raise HTTPException(400, f'Property {property_id} is not a tag property')
    content = await file.read()
    with _import_errors(), refusals():
        project.importer.import_tags(content, property_id)
    return _json(project.get_tags())


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

class _ExportRequest(BaseModel):
    name: str | None = None
    images: list[Int] | None = None        # instance ids to export; None = all
    properties: list[Int] = []
    export_images: bool = False
    key: str = 'id'
    level: str = 'instance'                # 'file': one row per file, key file_id
    file_ids: list[Int] | None = None      # level file: files to export; None = all
    file_id_column: bool = False           # level instance: add the cover file's id


@project_router.post('/export')
def export_route(req: _ExportRequest, project: Project = Depends(_dep)):
    """`{path}` of the new folder, and with `export_images` the number of `missing_images`
    (images.csv names them). 400 for a refused name, key or level, or a folder that cannot be
    written."""
    import subprocess, sys
    try:
        done = _run_action(
            project, 'export.data',
            name=req.name,
            instance_ids=req.images,
            properties=req.properties,
            copy_images=req.export_images,
            key=req.key,
            level=req.level,
            content_ids=req.file_ids,
            file_id_column=req.file_id_column,
        )
    except ExportError as exc:
        raise HTTPException(400, str(exc)) from exc
    except OSError as exc:   # disk full, no permission...
        raise HTTPException(400, f'The export cannot be written: {exc}') from exc
    export_path = done.path
    # Try to reveal the folder in the file manager (best-effort, non-blocking)
    try:
        if sys.platform == 'darwin':
            subprocess.Popen(['open', export_path])
        elif sys.platform.startswith('linux'):
            subprocess.Popen(['xdg-open', export_path])
    except Exception:
        pass
    if req.export_images:
        return {'path': export_path, 'missing_images': done.missing_images}
    return {'path': export_path}
