"""What the copied backend modules import from outside layout 3, given by the SDK.

- the v2 structs (`core/databases/data/models.py`): the SDK models, same names and fields;
- `SYSTEM_PROPERTY_MAP` (`core/databases/data/system_properties.py`), copied below;
- `orjson.dumps`, through the standard `json`;
- the stream models of the backend routes: not used by plugins (the route payload builders of
  `adapter` are not called by the SDK), so they refuse to be built.
"""
from __future__ import annotations

import json as _json
from dataclasses import dataclass, field
from typing import NamedTuple

from ...models import (  # noqa: F401  (re-exported for the copies)
    Commit, DataCommit, File, FileSource, Folder, Instance, InstanceTagValue, InstanceValue,
    Property, PropertyGroup, Sha1TagValue, Sha1Value, Tag, to_jsonable,
)


class SystemProperty(NamedTuple):
    key: str
    dtype: str
    mode: str
    source: str
    col: str


SYSTEM_PROPERTIES = [
    SystemProperty('id',         'id',     'id',   'instance', 'id'),
    SystemProperty('sha1',       'sha1',   'sha1', 'instance', 'sha1'),
    SystemProperty('file_id',    'number', 'id',   'instance', 'file_id'),
    SystemProperty('folder',     'folder', 'sha1', 'file',     'folder_id'),
    SystemProperty('name',       'text',   'file', 'file',     'name'),
    SystemProperty('path',       'path',   'file', 'file',     'path'),
    SystemProperty('format',     'text',   'sha1', 'file',     'format'),
    SystemProperty('width',      'number', 'sha1', 'file',     'width'),
    SystemProperty('height',     'number', 'sha1', 'file',     'height'),
    SystemProperty('created_at', 'date',   'file', 'file',     'created_at'),
]
SYSTEM_PROPERTY_MAP = {p.key: p for p in SYSTEM_PROPERTIES}


@dataclass
class UpsertCommit:
    """v2 `UpsertCommit` (structure + data in one commit); plugins do not write structure,
    only `testing.add_images` builds one."""
    file_sources: dict = field(default_factory=dict)
    folders: dict = field(default_factory=dict)
    files: dict = field(default_factory=dict)
    instances: dict = field(default_factory=dict)
    properties: dict = field(default_factory=dict)
    property_groups: dict = field(default_factory=dict)
    tags: dict = field(default_factory=dict)
    instance_values: dict = field(default_factory=dict)
    sha1_values: dict = field(default_factory=dict)
    file_values: dict = field(default_factory=dict)
    # instance id -> its images in order, each (sha1, path id or None) (layout 5)
    instance_images: dict = field(default_factory=dict)


@dataclass
class DeleteCommit:
    instances: list = field(default_factory=list)
    files: list = field(default_factory=list)
    folders: list = field(default_factory=list)
    file_sources: list = field(default_factory=list)
    properties: list = field(default_factory=list)
    tags: list = field(default_factory=list)
    property_groups: list = field(default_factory=list)


class orjson:  # noqa: N801  (stands for the module)
    OPT_SERIALIZE_NUMPY = 0

    @staticmethod
    def dumps(value, option=0) -> bytes:
        return _json.dumps(to_jsonable(value), separators=(',', ':')).encode()


class _RouteModel:
    def __init__(self, *args, **kwargs):
        raise NotImplementedError("backend route payloads are not built by the plugin SDK")


FullInstance = ImageValuesColumn = InstanceValuesColumn = LoadState = StreamChunk = StreamResult = _RouteModel
