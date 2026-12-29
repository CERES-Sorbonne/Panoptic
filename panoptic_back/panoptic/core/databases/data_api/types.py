"""The types of data.db: what its reads return and its writes take."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, NamedTuple


@dataclass
class Commit:
    id: int
    group_id: int | None
    source: str
    timestamp: Any
    active: int
    author: str | None = None


@dataclass
class FileSource:
    id: int
    dtype: str
    name: str | None
    root_url: str | None
    metadata: dict | None = None


@dataclass
class Folder:
    id: int
    source_id: int | None
    path: str | None
    name: str | None
    parent: int | None


@dataclass
class File:
    id: int
    name: str | None
    folder_id: int | None
    sha1: str | None
    width: int | None = None
    height: int | None = None
    format: str | None = None
    created_at: Any = None


@dataclass
class Instance:
    id: int
    file_id: int | None
    sha1: str | None
    content_id: int | None = None   # the first content of the instance, set on reads


@dataclass
class Property:
    id: int
    dtype: str | None = None
    mode: str | None = None
    name: str | None = None
    access: str | None = None
    tag_list_id: int | None = None
    system_key: str | None = None
    property_group_id: int | None = None
    commit_id: int | None = None
    operation: int | None = None


@dataclass
class PropertyGroup:
    id: int
    name: str | None = None
    commit_id: int | None = None
    operation: int | None = None


@dataclass
class Tag:
    id: int
    list_id: int | None = None
    parents: list[int] | None = None
    value: str | None = None
    color: int | None = None
    commit_id: int | None = None
    operation: int | None = None


@dataclass
class InstanceValue:
    property_id: int
    instance_id: int
    value: Any = None
    commit_id: int | None = None
    operation: int | None = None


@dataclass
class Sha1Value:
    property_id: int
    sha1: str
    value: Any = None
    commit_id: int | None = None
    operation: int | None = None
    content_id: int | None = None   # the content of `sha1`, set on reads


@dataclass
class FileValue:
    property_id: int
    file_id: int
    value: Any = None
    commit_id: int | None = None
    operation: int | None = None


@dataclass
class InstanceTagValue:
    instance_id: int
    property_id: int
    tag_id: int
    commit_id: int | None = None
    operation: int | None = None


@dataclass
class Sha1TagValue:
    sha1: str
    property_id: int
    tag_id: int
    commit_id: int | None = None
    operation: int | None = None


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
