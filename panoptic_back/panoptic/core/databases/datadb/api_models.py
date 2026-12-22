"""The backend's API structs, as `Adapter.models` (`panoptic_datadb.adapter`) wants them."""
import orjson

from panoptic.core.databases.data.models import (  # noqa: F401
    Commit, DataCommit, DeleteCommit, File, FileSource, Folder, Instance, InstanceTagValue,
    InstanceValue, Property, PropertyGroup, Sha1TagValue, Sha1Value, Tag, UpsertCommit,
)
from panoptic.core.databases.data.system_properties import SYSTEM_PROPERTY_MAP  # noqa: F401
from panoptic.models.stream_models import (  # noqa: F401
    FullInstance, ImageValuesColumn, InstanceValuesColumn, LoadState, StreamChunk, StreamResult,
)


def dumps(value) -> str:
    """One value as a JSON string (the routes send column values as strings the front
    `JSON.parse`s); datetimes as orjson writes them (the API's `created_at` format)."""
    return orjson.dumps(value, option=orjson.OPT_SERIALIZE_NUMPY).decode()
