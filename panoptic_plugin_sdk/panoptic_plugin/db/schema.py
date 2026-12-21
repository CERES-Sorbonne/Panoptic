"""Minimal schema knowledge of media.db and project.db (see the python reference
`panoptic/core/databases/{media,project}`). data.db (layout 3) is described by `layout3.schema`.

Every query names its columns explicitly: column order can differ in migrated databases
(e.g. `commits.redoable` was appended by ALTER TABLE), so `SELECT *` is never used.
"""
from __future__ import annotations

import datetime
import json
from array import array
from dataclasses import dataclass

from .. import models as m

try:
    import numpy as _np
except ImportError:  # pragma: no cover
    _np = None

OP_CREATE = 1
OP_UPDATE = 0
OP_DELETE = -1

# SQLite variable budget per statement used by the reference (entity_schema._SQLITE_MAX_VARS)
MAX_VARS = 900



@dataclass(frozen=True)
class Table:
    name: str
    model: type
    columns: tuple[str, ...]          # data columns, struct field order (no commit_id/operation)
    pk: tuple[str, ...]
    logged: bool = False              # has commit_id + operation columns (result tables)
    json_cols: frozenset = frozenset()
    array_cols: frozenset = frozenset()
    bool_cols: frozenset = frozenset()
    ts_cols: frozenset = frozenset()

    @property
    def row_columns(self) -> tuple[str, ...]:
        """Columns a full row upsert writes (the struct fields)."""
        return self.columns + (('commit_id', 'operation') if self.logged else ())

    @property
    def model_columns(self) -> tuple[str, ...]:
        """Columns that map to the model fields (what reads select)."""
        return self.columns + (('commit_id', 'operation') if self.logged else ())

    def select_sql(self) -> str:
        return f"SELECT {', '.join(self.model_columns)} FROM {self.name}"

    # -- decoding -------------------------------------------------------------------------
    def decode(self, row: tuple):
        data = dict(zip(self.model_columns, row))
        for c in self.json_cols:
            data[c] = json_load(data.get(c))
        for c in self.array_cols:
            if data.get(c) is not None:
                data[c] = decode_vector(data[c])
        for c in self.bool_cols:
            if data.get(c) is not None:
                data[c] = bool(data[c])
        for c in self.ts_cols:
            if isinstance(data.get(c), (str, bytes)):
                data[c] = parse_timestamp(data[c])
        return self.model(**data)

    # -- encoding -------------------------------------------------------------------------
    def encode(self, obj) -> list:
        """Row values in `row_columns` order (json.dumps for JSON columns, like the reference)."""
        row = []
        for c in self.model_columns:
            v = getattr(obj, c)
            if v is not None:
                if c in self.json_cols:
                    v = json.dumps(v)
                elif c in self.array_cols:
                    v = encode_vector(v)
                elif c in self.ts_cols and isinstance(v, datetime.datetime):
                    v = v.isoformat(' ')
                elif c in self.bool_cols:
                    v = int(bool(v))
            row.append(v)
        return row

    def upsert_sql(self, n: int) -> str:
        cols = self.row_columns
        ph = '(' + ', '.join(['?'] * len(cols)) + ')'
        return f"INSERT OR REPLACE INTO {self.name} ({', '.join(cols)}) VALUES {', '.join([ph] * n)}"


def json_load(v):
    """Decode a JSON-declared column. Such columns have NUMERIC affinity in SQLite, so a
    json.dumps'd number comes back as an int/float, not as text."""
    if isinstance(v, (str, bytes)):
        return json.loads(v)
    return v


def parse_timestamp(val) -> datetime.datetime:
    """Same parsing as the reference sqlite3 converter (sqlite_types.py)."""
    if isinstance(val, str):
        val = val.encode()
    datepart, timepart = val.split(b" ")
    year, month, day = map(int, datepart.split(b"-"))
    timepart_full = timepart.split(b".")
    hours, minutes, seconds = map(int, timepart_full[0].split(b":"))
    microseconds = int('{:0<6.6}'.format(timepart_full[1].decode())) if len(timepart_full) == 2 else 0
    return datetime.datetime(year, month, day, hours, minutes, seconds, microseconds)


def decode_vector(blob: bytes):
    """Vectors are raw little-endian float32 (numpy `tobytes()` of a float32 array)."""
    if _np is not None:
        return _np.frombuffer(blob, dtype=_np.float32)
    a = array('f')
    a.frombytes(blob)
    return a


def encode_vector(data) -> bytes:
    if _np is not None and isinstance(data, _np.ndarray):
        return data.astype(_np.float32, copy=False).tobytes()
    if isinstance(data, array) and data.typecode == 'f':
        return data.tobytes()
    return array('f', data).tobytes()


# ---------------------------------------------------------------------------
# media.db
# ---------------------------------------------------------------------------

VECTOR_TYPES = Table('vector_types', m.VectorType, ('id', 'source', 'params'), ('id',),
                     json_cols=frozenset({'params'}))
VECTORS = Table('vectors', m.Vector, ('type_id', 'content_id', 'sha1', 'data'), ('type_id', 'content_id'),
                array_cols=frozenset({'data'}))
IMAGE_TYPES = Table('image_types', m.ImageType, ('id', 'name', 'format', 'width', 'height', 'auto_gen'),
                    ('id',), bool_cols=frozenset({'auto_gen'}))
MAPS = Table('maps', m.Map, ('id', 'source', 'name', 'key', 'count', 'data'), ('id',),
             json_cols=frozenset({'data'}))

# ---------------------------------------------------------------------------
# project.db
# ---------------------------------------------------------------------------

# Keys of the id_registry key-value table (project/models.py IdRegistry)
ID_REGISTRY_KEYS = ('file_sources', 'folders', 'files', 'instances', 'properties', 'tags',
                    'property_groups', 'vector_types', 'image_types', 'image_atlas', 'maps')
# Kinds a plugin may allocate
PLUGIN_ID_KINDS = ('properties', 'tags', 'property_groups', 'vector_types', 'maps')


def plugin_params_user_id(plugin_name: str) -> str:
    """user_defaults.user_id under which a plugin's params are stored (key = 'params')."""
    return f'plugin.{plugin_name}'


def where_in(col: str, n: int) -> str:
    return f"{col} IN ({', '.join(['?'] * n)})"


def chunks(seq: list, size: int = MAX_VARS):
    for i in range(0, len(seq), size):
        yield seq[i:i + size]

