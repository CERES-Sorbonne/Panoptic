"""CSV and image exporter for Panoptic V2."""
from __future__ import annotations

import datetime
import os
import shutil
from typing import Any, TYPE_CHECKING

import polars as pl

from panoptic.core.databases.data.system_properties import SYSTEM_PROPERTY_MAP

if TYPE_CHECKING:
    from panoptic.core.project.project import Project
    from panoptic.core.databases.layout3.adapter import Adapter

_TAG_DTYPES = {'tag', 'multi_tags'}

# Above this many properties, build the DataFrame in horizontal slices to cap
# peak memory usage (each slice is written as a CSV chunk).
_PROP_CHUNK = 200

# Above this many instances, iterate rows in batches rather than loading all
# property columns into one wide frame at once.
_ROW_CHUNK = 500_000


class Exporter:
    def __init__(self, project: 'Project'):
        self.project = project

    def export_data(self, path: str, name: str | None = None,
                    instance_ids: list[int] | None = None,
                    properties: list[int] | None = None,
                    copy_images: bool = False,
                    key: str = 'id',
                    level: str = 'instance',
                    content_ids: list[int] | None = None,
                    file_id_column: bool = False) -> str:
        """Export a CSV (``data.csv``) and/or the image files.

        ``level='instance'``: one row per instance (``instance_ids``, None = all), keyed by
        ``key`` (id, path, local_path, global_path); ``file_id_column`` adds a ``file_id``
        column after the key: the instance's cover file (its content id, as /files/base).
        ``level='file'``: one row per file (``content_ids``, None = all, files without instance
        included), key ``file_id``, file properties only (instance ones are left out); it
        re-imports with key ``file_id``.
        """
        if level not in ('instance', 'file'):
            raise ValueError(f"unknown export level {level!r}")
        if not name:
            name = datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")

        export_dir = os.path.join(path, 'exports', name)
        if os.path.exists(export_dir):
            shutil.rmtree(export_dir)
        os.makedirs(export_dir, exist_ok=True)

        with self.project._data_reader() as reader:
            if level == 'file':
                if properties is not None:
                    self._write_file_csv(reader, os.path.join(export_dir, 'data.csv'),
                                         content_ids, properties)
            elif properties:
                csv_path = os.path.join(export_dir, 'data.csv')
                self._write_csv(reader, csv_path, instance_ids, properties, key, file_id_column)

            if copy_images:
                img_dir = os.path.join(export_dir, 'images')
                os.makedirs(img_dir, exist_ok=True)
                if level == 'file':
                    self._copy_content_images(reader, content_ids, img_dir)
                else:
                    self._copy_images(reader, instance_ids, img_dir)

        return export_dir

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _write_csv(self, reader: 'Adapter', csv_path: str,
                   instance_ids: list[int] | None,
                   property_ids: list[int],
                   key: str, file_id_column: bool = False) -> None:
        # --- metadata (small, always fits in memory) ---
        prop_map = {p.id: p for p in reader.get_properties()}
        tag_map  = {t.id: t.value for t in reader.get_tags()}

        # --- base instance list ---
        if instance_ids is not None:
            rows = reader.get_instances(id=instance_ids)
        else:
            rows = reader.get_instances()

        all_ids     = [i.id      for i in rows]
        all_sha1s   = [i.sha1    for i in rows]
        all_file_ids = [i.file_id for i in rows]

        if not all_ids:
            return

        # --- key column ---
        key_col = self._build_key_column(reader, key, all_ids, all_file_ids)

        # --- column headers ---
        valid_prop_ids = [p for p in property_ids if p in prop_map]
        col_names = [
            f"{prop_map[p].name}[{prop_map[p].dtype}]"
            for p in valid_prop_ids
        ]

        base = pl.DataFrame({key: key_col})
        # the cover file of each instance (storage file id), by its sha1
        cover_ids = None
        if file_id_column:
            by_hash = reader.reader.content_ids([h for h in set(all_sha1s) if h])
            cover_ids = [by_hash.get(h) if h else None for h in all_sha1s]
            base = base.with_columns(pl.Series('file_id', cover_ids, dtype=pl.Int64))

        # Choose strategy based on dataset size
        if len(all_ids) <= _ROW_CHUNK:
            df = self._build_wide_frame(
                reader, base, key, all_ids, all_sha1s, all_file_ids,
                valid_prop_ids, col_names, prop_map, tag_map,
            )
            df.write_csv(csv_path, separator=';')
        else:
            self._write_chunked(
                reader, csv_path, key, all_ids, all_sha1s, all_file_ids,
                valid_prop_ids, col_names, prop_map, tag_map, cover_ids,
            )

    # ------------------------------------------------------------------

    def _build_key_column(self, reader, key: str, all_ids, all_file_ids) -> list[str]:
        if key == 'id':
            return [str(i) for i in all_ids]

        wanted = [i for i in set(all_file_ids) if i is not None]
        file_map   = {f.id: f for f in reader.get_files(id=wanted)} if wanted else {}
        folder_map = {f.id: f for f in reader.get_folders()}
        # the full path: the folder's path (from its source's root_url) + the name
        paths = reader.file_system_values('path', wanted) if wanted else {}

        result = []
        for file_id in all_file_ids:
            f = file_map.get(file_id)
            if not f:
                result.append('')
                continue
            if key == 'local_path':
                folder = folder_map.get(f.folder_id)
                base   = os.path.basename(f.name or '')
                result.append(f"{folder.name if folder else ''}/{base}")
            else:  # global_path / path
                result.append(paths.get(file_id) or f.name or '')
        return result

    # ------------------------------------------------------------------

    def _build_wide_frame(self, reader, base: pl.DataFrame, key: str,
                          all_ids, all_sha1s, all_file_ids,
                          valid_prop_ids, col_names,
                          prop_map, tag_map) -> pl.DataFrame:
        """Assemble the full DataFrame in one pass (fits in memory)."""
        id_series = pl.Series('__id__', all_ids)

        for prop_id, col_name in zip(valid_prop_ids, col_names):
            prop = prop_map[prop_id]
            inst_ids, values = reader.get_full_column(
                prop_id, prop.mode, prop.system_key
            )
            if not inst_ids:
                base = base.with_columns(pl.lit(None).cast(pl.String).alias(col_name))
                continue

            is_tag = prop.dtype in _TAG_DTYPES
            if not is_tag:
                # stringify up front, like _write_chunked: a number column mixing ints and
                # floats (1 and 1.1) can't be built as a single typed Series
                values = pl.Series([str(v) if v is not None else None for v in values],
                                   dtype=pl.String)

            sparse = pl.DataFrame({
                '__id__': pl.Series(inst_ids, dtype=pl.Int64),
                col_name: pl.Series(values),
            })
            joined = id_series.to_frame().join(sparse, on='__id__', how='left')

            if is_tag:
                # map_elements skips nulls and hands each list cell over as a pl.Series,
                # whose truth value is ambiguous: iterate it directly
                col_series = joined[col_name].map_elements(
                    lambda ids: ','.join(tag_map[i] for i in ids if i in tag_map),
                    return_dtype=pl.String,
                )
            else:
                col_series = joined[col_name].cast(pl.String)

            base = base.with_columns(col_series)

        return base

    # ------------------------------------------------------------------

    def _write_chunked(self, reader, csv_path: str, key: str,
                       all_ids, all_sha1s, all_file_ids,
                       valid_prop_ids, col_names,
                       prop_map, tag_map, cover_ids=None) -> None:
        """Row-chunked path for very large instance counts.

        Loads values for one chunk of instances at a time to keep memory
        proportional to chunk_size × n_properties rather than n_instances ×
        n_properties.
        """
        header_written = False

        for chunk_start in range(0, len(all_ids), _ROW_CHUNK):
            chunk_ids      = all_ids     [chunk_start: chunk_start + _ROW_CHUNK]
            chunk_file_ids = all_file_ids[chunk_start: chunk_start + _ROW_CHUNK]

            key_col = self._build_key_column(reader, key, chunk_ids, chunk_file_ids)
            chunk_df = pl.DataFrame({key: key_col})
            if cover_ids is not None:
                chunk_df = chunk_df.with_columns(pl.Series(
                    'file_id', cover_ids[chunk_start: chunk_start + _ROW_CHUNK], dtype=pl.Int64))
            id_series = pl.Series('__id__', chunk_ids)

            for prop_id, col_name in zip(valid_prop_ids, col_names):
                prop = prop_map[prop_id]
                val_map: dict[int, Any] = reader.get_values_for_instances(
                    chunk_ids, prop_id, prop.mode, prop.system_key
                )
                values = [val_map.get(i) for i in chunk_ids]

                is_tag = prop.dtype in _TAG_DTYPES
                if is_tag:
                    str_values = [
                        ','.join(tag_map[t] for t in (v or []) if t in tag_map)
                        if v is not None else None
                        for v in values
                    ]
                    chunk_df = chunk_df.with_columns(
                        pl.Series(col_name, str_values, dtype=pl.String)
                    )
                else:
                    chunk_df = chunk_df.with_columns(
                        pl.Series(col_name, [str(v) if v is not None else None for v in values],
                                  dtype=pl.String)
                    )

            if not header_written:
                chunk_df.write_csv(csv_path, separator=';')
                header_written = True
            else:
                with open(csv_path, 'a', encoding='utf-8') as f:
                    f.write(chunk_df.write_csv(separator=';', include_header=False))

    # ------------------------------------------------------------------

    def _copy_images(self, reader: 'Adapter',
                     instance_ids: list[int] | None, dest: str) -> None:
        if instance_ids is not None:
            insts = reader.get_instances(id=instance_ids)
        else:
            insts = reader.get_instances()

        file_ids = [i.file_id for i in insts if i.file_id is not None]
        if not file_ids:
            return

        # the file's full path on disk (folder path from the source's root_url + name)
        paths = reader.file_system_values('path', file_ids)
        for file_id in file_ids:
            path = paths.get(file_id)
            if path and os.path.exists(path):
                try:
                    shutil.copy(path, dest)
                except Exception:
                    pass

    # ------------------------------------------------------------------
    # File level
    # ------------------------------------------------------------------

    def _write_file_csv(self, reader: 'Adapter', csv_path: str,
                        content_ids: list[int] | None, property_ids: list[int]) -> None:
        """One row per file, key ``file_id``, the file properties of ``property_ids``."""
        from panoptic.core.databases.layout3 import file_reads

        prop_map = {p.id: p for p in reader.get_properties()}
        tag_map = {t.id: t.value for t in reader.get_tags()}
        ids = file_reads.file_rows(reader, content_ids)['ids']
        if not ids:
            return
        position = {cid: k for k, cid in enumerate(ids)}
        columns: dict[str, Any] = {'file_id': pl.Series('file_id', ids, dtype=pl.Int64)}
        for pid in property_ids:
            prop = prop_map.get(pid)
            if prop is None:
                continue
            try:
                found_ids, values = file_reads.file_column(reader, pid, ids)
            except (KeyError, file_reads.FileLevelError):
                continue   # an instance property: no value at the file level
            cells: list[str | None] = [None] * len(ids)
            is_tag = prop.dtype in _TAG_DTYPES
            for cid, v in zip(found_ids, values):
                if v is None or cid not in position:
                    continue
                if is_tag:
                    v = ','.join(tag_map[t] for t in (v if isinstance(v, list) else [v]) if t in tag_map)
                cells[position[cid]] = str(v)
            name = f"{prop.name}[{prop.dtype}]"
            columns[name] = pl.Series(name, cells, dtype=pl.String)
        pl.DataFrame(list(columns.values())).write_csv(csv_path, separator=';')

    def _copy_content_images(self, reader: 'Adapter', content_ids: list[int] | None, dest: str) -> None:
        """Copy the first present local path of each file."""
        from panoptic.core.databases.layout3 import file_reads

        rows = file_reads.file_rows(reader, content_ids)
        for paths in rows['paths']:
            for path in paths:
                if path and os.path.exists(path):
                    try:
                        shutil.copy(path, dest)
                    except Exception:
                        pass
                    break
