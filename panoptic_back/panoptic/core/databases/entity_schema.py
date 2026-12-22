"""
entity_schema.py
~~~~~~~~~~~~~~~~
Automatic SQL schema management derived from msgspec.Struct definitions, for media.db,
project.db and panoptic.db (data.db has its own layout: `panoptic_datadb.schema`).

Usage
-----
    class VectorType(msgspec.Struct, array_like=True):
        id:     Annotated[int, PrimaryKey]
        source: str

    schema = EntitySchema(VectorType, table="vector_types")
    schema.upsert(tx, objs)

Filter API  (get / delete)
--------------------------
**filters accepts any mix of scalar and list values.

    scalar  →  col = ?
    list    →  col IN (...)

Multiple list filters are AND-ed. The largest list is chunked (iterated in
slices ≤ chunk_size vars). All smaller lists are emitted as a single IN
clause repeated per chunk iteration. Scalar filters are appended once per
chunk.
"""


from __future__ import annotations

import datetime
import json
from dataclasses import dataclass, field
from sqlite3 import Cursor
from typing import Any, Iterable, Optional, get_args, get_origin, get_type_hints
import types as _types
import typing as _typing

import msgspec
import msgspec.structs
import msgspec.json as msgjson

import numpy as np

# ---------------------------------------------------------------------------
# Public sentinel
# ---------------------------------------------------------------------------

class PrimaryKey:
    """Marker placed inside Annotated[T, PrimaryKey] to designate PK columns."""


@dataclass
class Index:
    """Marker placed inside Annotated[T, Index] to create a DB index on a column.

    Examples
    --------
        sha1:   Annotated[str, Index]            # simple lookup index
        email:  Annotated[str, Index(unique=True)]  # unique constraint
    """
    unique: bool = False


# ---------------------------------------------------------------------------
# Operation constants (v2 API shapes: `operation` of the models, `ChangeOp.op`)
# ---------------------------------------------------------------------------

OP_CREATE = 1
OP_UPDATE = 0
OP_DELETE = -1

# ---------------------------------------------------------------------------
# Limits
# ---------------------------------------------------------------------------

_SQLITE_MAX_VARS = 900


# ---------------------------------------------------------------------------
# Type mapping
# ---------------------------------------------------------------------------

_PY_TO_SQL: dict[Any, str] = {
    int:               "INTEGER",
    str:               "TEXT",
    float:             "REAL",
    bool:              "INTEGER",
    bytes:             "BLOB",
    datetime.datetime: "TIMESTAMP",
    np.ndarray:        "ARRAY",
}

_UNION_ORIGINS = {
    _typing.Union,
    getattr(_types, "UnionType", None),
}


def _unwrap_optional(py_type: Any) -> Any:
    origin = get_origin(py_type)
    if origin in _UNION_ORIGINS:
        non_none = [a for a in get_args(py_type) if a is not type(None)]
        return non_none[0] if non_none else py_type
    return py_type


def _is_optional(py_type: Any) -> bool:
    origin = get_origin(py_type)
    return origin in _UNION_ORIGINS and type(None) in get_args(py_type)


def _sql_type(py_type: Any) -> str:
    unwrapped = _unwrap_optional(py_type)
    origin    = get_origin(unwrapped)

    if unwrapped is Any:
        return "JSON"
    if unwrapped in (list, dict):
        return "JSON"
    if origin in (list, dict):
        return "JSON"
    if origin is not None:
        return "JSON"
    if unwrapped in _PY_TO_SQL:
        return _PY_TO_SQL[unwrapped]

    raise TypeError(f"Cannot map Python type {py_type!r} to an SQL type")


# ---------------------------------------------------------------------------
# Column descriptor
# ---------------------------------------------------------------------------

@dataclass
class Col:
    name:         str
    sql_type:     str
    primary_key:  bool = False
    nullable:     bool = True
    indexed:      bool = False
    unique_index: bool = False


# ---------------------------------------------------------------------------
# Introspection
# ---------------------------------------------------------------------------

def _introspect(struct_cls: type) -> list[Col]:
    hints = get_type_hints(struct_cls, include_extras=True)
    cols: list[Col] = []
    for f in msgspec.structs.fields(struct_cls):
        hint  = hints[f.name]
        is_pk = False

        is_indexed      = False
        is_unique_index = False

        if get_origin(hint) is _typing.Annotated:
            base, *metadata = get_args(hint)
            is_pk = any(
                m is PrimaryKey or (isinstance(m, type) and issubclass(m, PrimaryKey))
                for m in metadata
            )
            for m in metadata:
                if isinstance(m, Index):
                    is_indexed      = True
                    is_unique_index = m.unique
                elif m is Index:
                    is_indexed = True
            hint = base

        cols.append(Col(
            name         = f.name,
            sql_type     = _sql_type(hint),
            primary_key  = is_pk,
            nullable     = _is_optional(hint),
            indexed      = is_indexed,
            unique_index = is_unique_index,
        ))

    return cols



# ---------------------------------------------------------------------------
# Filter helpers
# ---------------------------------------------------------------------------

@dataclass
class _ParsedFilters:
    big_col:     str  | None
    big_vals:    list | None
    small_lists: dict[str, list]
    scalars:     dict[str, Any]


def _parse_filters(filters: dict[str, Any]) -> _ParsedFilters:
    lists:   dict[str, list] = {}
    scalars: dict[str, Any]  = {}

    for col, val in filters.items():
        if isinstance(val, (list, tuple)):
            lists[col] = list(val)
        else:
            scalars[col] = val

    if not lists:
        return _ParsedFilters(None, None, {}, scalars)

    big_col  = max(lists, key=lambda k: len(lists[k]))
    big_vals = lists.pop(big_col)
    return _ParsedFilters(big_col, big_vals, lists, scalars)


def _fixed_clause(small_lists: dict[str, list], scalars: dict[str, Any]) -> tuple[str, list]:
    parts:  list[str] = []
    params: list      = []

    for col, vals in small_lists.items():
        ph = ", ".join(["?"] * len(vals))
        parts.append(f"{col} IN ({ph})")
        params.extend(vals)

    for col, val in scalars.items():
        parts.append(f"{col} = ?")
        params.append(val)

    return " AND ".join(parts), params



# ---------------------------------------------------------------------------
# EntitySchema
# ---------------------------------------------------------------------------

T = _typing.TypeVar("T", bound=msgspec.Struct)


@dataclass
class EntitySchema(_typing.Generic[T]):
    """SQL schema manager auto-derived from a msgspec.Struct subclass."""

    struct_cls: type[T]
    table:      str
    chunk_size: int = _SQLITE_MAX_VARS

    columns:   list[Col] = field(init=False, repr=False)
    _pk_names: list[str] = field(init=False, repr=False)
    _json_idx: list[int] = field(init=False, repr=False)
    _array_idx: list[int] = field(init=False, repr=False)

    def __post_init__(self) -> None:
        self.columns    = _introspect(self.struct_cls)
        self._pk_names  = [c.name for c in self.columns if c.primary_key]
        self._json_idx  = [i for i, c in enumerate(self.columns) if c.sql_type == "JSON"]
        self._array_idx = [i for i, c in enumerate(self.columns) if c.sql_type == "ARRAY"]

        if not self._pk_names:
            raise ValueError(
                f"Struct {self.struct_cls.__name__!r} has no PrimaryKey-annotated fields"
            )

        self._build_decoder()

    # ------------------------------------------------------------------
    # DDL
    # ------------------------------------------------------------------

    def create_table_sql(self) -> str:
        definitions: list[str] = []
        composite_pk = len(self._pk_names) > 1

        for c in self.columns:
            null = "" if c.nullable else " NOT NULL"
            pk   = " PRIMARY KEY" if (c.primary_key and not composite_pk) else ""
            definitions.append(f"    {c.name} {c.sql_type}{pk}{null}")

        if composite_pk:
            definitions.append(f"    PRIMARY KEY ({', '.join(self._pk_names)})")

        extra_indexes: list[str] = []
        for c in self.columns:
            if c.indexed:
                unique = "UNIQUE " if c.unique_index else ""
                extra_indexes.append(
                    f"CREATE {unique}INDEX IF NOT EXISTS idx_{self.table}_{c.name}"
                    f" ON {self.table} ({c.name});"
                )

        return (
            f"CREATE TABLE IF NOT EXISTS {self.table} (\n"
            + ",\n".join(definitions)
            + "\n);\n"
            + "\n".join(extra_indexes)
        )

    # ------------------------------------------------------------------
    # Serialization
    # ------------------------------------------------------------------

    def _to_row(self, obj: T) -> list:
        row = list(msgspec.structs.astuple(obj))
        for i in self._json_idx:
            if row[i] is not None:
                row[i] = json.dumps(row[i])
        for i in self._array_idx:
            if row[i] is not None:
                row[i] = row[i].tobytes()
        return row

    def _build_decoder(self):
        json_idx   = self._json_idx
        array_idx  = self._array_idx
        struct_cls = self.struct_cls

        hints    = get_type_hints(struct_cls, include_extras=True)
        bool_idx = []
        json_decoders = {}   # a typed decoder per JSON column: int dict keys come back as ints
        for i, f in enumerate(msgspec.structs.fields(struct_cls)):
            hint = hints[f.name]
            if get_origin(hint) is _typing.Annotated:
                hint = get_args(hint)[0]
            if _unwrap_optional(hint) is bool:
                bool_idx.append(i)
            if i in json_idx:
                json_decoders[i] = msgjson.Decoder(hint).decode

        def _decode(row: tuple) -> T:
            if not json_idx and not array_idx and not bool_idx:
                return msgspec.convert(row, struct_cls)

            data = list(row)
            for i in json_idx:
                val = data[i]
                if val is not None:
                    data[i] = json_decoders[i](val) if isinstance(val, (str, bytes)) else val
            for i in array_idx:
                val = data[i]
                if val is not None:
                    data[i] = np.frombuffer(val, dtype=np.float32)
            for i in bool_idx:
                if data[i] is not None:
                    data[i] = bool(data[i])
            return msgspec.convert(data, struct_cls)

        self._decode_row = _decode

    # ------------------------------------------------------------------
    # Core chunked execution engine
    # ------------------------------------------------------------------

    def _execute_chunked(
        self,
        tx:     Cursor,
        action: str,
        pf:     _ParsedFilters,
    ) -> list[tuple]:
        fixed_clause, fixed_params = _fixed_clause(pf.small_lists, pf.scalars)
        fixed_var_count = len(fixed_params)

        if pf.big_col is None:
            sql  = f"{action} FROM {self.table}"
            if fixed_clause:
                sql += f" WHERE {fixed_clause}"
            return tx.execute(sql, fixed_params).fetchall()

        vars_for_big = self.chunk_size - fixed_var_count
        if vars_for_big < 1:
            raise ValueError(
                f"Fixed filter variables ({fixed_var_count}) leave no room for "
                f"chunked IN on {pf.big_col!r}. Reduce the size of other list filters."
            )

        results: list[tuple] = []
        for i in range(0, len(pf.big_vals), vars_for_big):
            chunk = pf.big_vals[i : i + vars_for_big]
            in_ph = ", ".join(["?"] * len(chunk))
            parts = [f"{pf.big_col} IN ({in_ph})"]
            if fixed_clause:
                parts.append(fixed_clause)
            sql    = f"{action} FROM {self.table} WHERE {' AND '.join(parts)}"
            params = chunk + fixed_params
            results.extend(tx.execute(sql, params).fetchall())
        return results

    # ------------------------------------------------------------------
    # Read
    # ------------------------------------------------------------------

    def get(self, tx: Cursor, **filters) -> list[T]:
        pf   = _parse_filters(filters)
        rows = self._execute_chunked(tx, "SELECT *", pf)
        return [self._decode_row(r) for r in rows]

    # ------------------------------------------------------------------
    # Write
    # ------------------------------------------------------------------

    def upsert(self, tx: Cursor, objs: Iterable[T] | T) -> None:
        data = [objs] if isinstance(objs, msgspec.Struct) else list(objs)
        if not data:
            return

        col_names  = [c.name for c in self.columns]
        chunk_rows = max(1, self.chunk_size // len(col_names))
        ph = "(" + ", ".join(["?"] * len(col_names)) + ")"
        for i in range(0, len(data), chunk_rows):
            chunk  = data[i : i + chunk_rows]
            params = []
            for obj in chunk:
                params.extend(self._to_row(obj))
            tx.execute(
                f"INSERT OR REPLACE INTO {self.table} ({', '.join(col_names)})"
                f" VALUES {', '.join([ph] * len(chunk))}",
                params,
            )

    # ------------------------------------------------------------------
    # Delete
    # ------------------------------------------------------------------

    def delete(self, tx: Cursor, **filters) -> None:
        if not filters:
            raise ValueError("delete() requires at least one filter")
        pf = _parse_filters(filters)
        self._execute_chunked(tx, "DELETE", pf)
