from typing import Any, Annotated, Optional

import msgspec
import numpy

from panoptic.core.databases.entity_schema import PrimaryKey


class VectorType(msgspec.Struct, array_like=True):
    id: Annotated[int, PrimaryKey]
    source: str
    params: dict

    def __str__(self):
        model = str(self.params.get('model', 'default').replace('/', ''))
        return f"{self.source}_{model}_{self.id}"

    def __hash__(self):
        return hash(str(self))


class Vector(msgspec.Struct, array_like=True):
    """The vector of one content (a root content or a subcontent) for one vector type."""
    type_id: Annotated[int, PrimaryKey]
    content_id: Annotated[int, PrimaryKey]
    data: numpy.ndarray


class Map(msgspec.Struct, array_like=True):
    id: Annotated[int, PrimaryKey]
    source: str
    name: str
    key: str
    count: int
    data: Optional[Any]


class Tree(msgspec.Struct, array_like=True):
    """A computed tree over the vectors of one type (a dendro tree: an .npz in `data`).
    A cache: rebuilt when missing, dropped with its vector type."""
    key: Annotated[str, PrimaryKey]
    vector_type_id: int
    created: float      # unix time, the oldest trees are dropped first
    data: bytes
