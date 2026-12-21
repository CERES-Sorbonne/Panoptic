from typing import Any, Annotated, Optional

import msgspec
import numpy

from panoptic.core.databases.entity_schema import PrimaryKey
# vectors.db models, re-exported: plugins import them from here
from panoptic.core.databases.vectors.models import VectorType, Vector, Map  # noqa: F401


class ImageType(msgspec.Struct, array_like=True):
    id: Annotated[int, PrimaryKey]
    name: str               # purpose label, e.g. 'small', 'large', 'preview'
    format: str             # 'jpeg' | 'webp' | 'png'
    width: Optional[int]    # max width in px; None = no constraint
    height: Optional[int]   # max height in px; None = no constraint
    auto_gen: bool = True   # generate at import time; False = defer to explicit user action

class Image(msgspec.Struct, array_like=True):
    """A stored rendering (thumbnail) of one content for one image type."""
    type_id: Annotated[int, PrimaryKey]
    content_id: Annotated[int, PrimaryKey]
    data: bytes

class ImageAtlas(msgspec.Struct, array_like=True):
    id: Annotated[int, PrimaryKey] # needed if we want to have optimized atlas for big maps where each atlas covers a space region.
    atlas_nb: int # how many atlas files there are
    width: int # in px
    height: int # in px
    cell_width: int # in px
    cell_height: int # in px
    mapping: dict[int, tuple[int, int]]  # content id -> (sheet, cell)
