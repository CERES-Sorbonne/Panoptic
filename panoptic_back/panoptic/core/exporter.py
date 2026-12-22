"""CSV and image exporter for Panoptic V2."""
from __future__ import annotations

import csv
import datetime
import os
import re
import shutil
import unicodedata
from dataclasses import dataclass
from typing import Any, TYPE_CHECKING

import polars as pl

from panoptic.core.actions.progress import ProgressReporter
from panoptic.core.actions.results import ActionError
from panoptic.core.databases.data.system_properties import SYSTEM_PROPERTY_MAP
from panoptic.core.importer.tag_cells import join_tags

if TYPE_CHECKING:
    from panoptic.core.project.project import Project
    from panoptic.core.databases.datadb.api import Adapter

_TAG_DTYPES = {'tag', 'multi_tags'}

# Above this many properties, build the DataFrame in horizontal slices to cap
# peak memory usage (each slice is written as a CSV chunk).
_PROP_CHUNK = 200

# Above this many instances, iterate rows in batches rather than loading all
# property columns into one wide frame at once.
_ROW_CHUNK = 500_000

EXPORT_KEYS = ('id', 'path', 'local_path', 'global_path')

# What no file name may hold on at least one system (Windows is the strictest)
_BAD_NAME_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED_NAMES = {'con', 'prn', 'aux', 'nul', *(f'{d}{n}' for d in ('com', 'lpt') for n in range(1, 10))}
_MAX_NAME_BYTES = 200


class ExportError(ActionError, ValueError):
    """The export cannot be done as asked. Nothing was written."""


@dataclass
class ExportResult:
    path: str                 # the folder of the export
    missing_images: int = 0   # images that could not be copied, listed in images.csv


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
                    file_id_column: bool = False,
                    progress: ProgressReporter | None = None) -> str:
        """Export a CSV (``data.csv``) and/or the image files.

        ``level='instance'``: one row per instance (``instance_ids``, None = all), keyed by
        ``key`` (id, path, local_path, global_path); ``file_id_column`` adds a ``file_id``
        column after the key: the instance's cover file (its content id, as /files/base).
        ``level='file'``: one row per file (``content_ids``, None = all, files without instance
        included), key ``file_id``, file properties only (instance ones are left out); it
        re-imports with key ``file_id``.
        ``copy_images`` copies the files in ``images/`` and writes ``images.csv``: the copied
        name of each row (see `_ImageCopier`) or why it has none.

        The export is a new folder ``<path>/exports/<name>`` (the date without a name). When it
        exists the new one is ``<name>_2``, ``<name>_3``...: a folder is never replaced.
        ``progress`` is told the steps `export_csv` and `export_images`; an export that stops or
        fails leaves no folder. Raises `ExportError` for a name, key or level it refuses.
        """
        return self.export(path, name, instance_ids, properties, copy_images, key, level,
                           content_ids, file_id_column, progress).path

    def export(self, path: str, name: str | None = None,
               instance_ids: list[int] | None = None,
               properties: list[int] | None = None,
               copy_images: bool = False,
               key: str = 'id',
               level: str = 'instance',
               content_ids: list[int] | None = None,
               file_id_column: bool = False,
               progress: ProgressReporter | None = None) -> ExportResult:
        """`export_data`, with the number of images that could not be copied."""
        if level not in ('instance', 'file'):
            raise ExportError(f"Unknown export level {level!r}")
        if level == 'instance' and key not in EXPORT_KEYS:
            raise ExportError(f"Unknown export key {key!r}")
        export_dir = _new_folder(os.path.join(path, 'exports'), _export_name(name))

        try:
            missing = self._export(export_dir, instance_ids, properties, copy_images, key, level,
                                   content_ids, file_id_column, progress or ProgressReporter())
        except BaseException:   # a stop raises outside Exception (`TaskCancelled`)
            shutil.rmtree(export_dir, ignore_errors=True)
            raise
        return ExportResult(export_dir, missing)

    # ------------------------------------------------------------------
    # Internals
    # ------------------------------------------------------------------

    def _export(self, export_dir: str, instance_ids, properties, copy_images: bool, key: str,
                level: str, content_ids, file_id_column: bool, progress: ProgressReporter) -> int:
        """Write the export, returns the number of images that could not be copied."""
        if properties:
            progress.plan('export_csv')
        if copy_images:
            progress.plan('export_images')
        with self.project._data_reader() as reader:
            if level == 'file':
                if properties is not None:
                    self._write_file_csv(reader, os.path.join(export_dir, 'data.csv'),
                                         content_ids, properties, progress)
            elif properties:
                csv_path = os.path.join(export_dir, 'data.csv')
                self._write_csv(reader, csv_path, instance_ids, properties, key, file_id_column,
                                progress)

            if not copy_images:
                return 0
            progress.step('export_images')
            if level == 'file':
                id_column, rows = 'file_id', self._content_images(reader, content_ids)
            else:
                id_column, rows = 'id', self._instance_images(reader, instance_ids)
        return _ImageCopier(export_dir).run(id_column, rows, progress)

    def _write_csv(self, reader: 'Adapter', csv_path: str,
                   instance_ids: list[int] | None,
                   property_ids: list[int],
                   key: str, file_id_column: bool, progress: ProgressReporter) -> None:
        progress.step('export_csv')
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

        # Counted in columns, of every chunk of rows
        n_chunks = -(-len(all_ids) // _ROW_CHUNK)
        step = progress.step('export_csv', total=n_chunks * len(valid_prop_ids))

        # Choose strategy based on dataset size
        if len(all_ids) <= _ROW_CHUNK:
            df = self._build_wide_frame(
                reader, base, key, all_ids, all_sha1s, all_file_ids,
                valid_prop_ids, col_names, prop_map, tag_map, step,
            )
            df.write_csv(csv_path, separator=';')
        else:
            self._write_chunked(
                reader, csv_path, key, all_ids, all_sha1s, all_file_ids,
                valid_prop_ids, col_names, prop_map, tag_map, cover_ids, step,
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
                          prop_map, tag_map, step) -> pl.DataFrame:
        """Assemble the full DataFrame in one pass (fits in memory)."""
        id_series = pl.Series('__id__', all_ids)

        for prop_id, col_name in zip(valid_prop_ids, col_names):
            prop = prop_map[prop_id]
            inst_ids, values = reader.get_full_column(
                prop_id, prop.mode, prop.system_key
            )
            if not inst_ids:
                base = base.with_columns(pl.lit(None).cast(pl.String).alias(col_name))
                step.advance()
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
                    lambda ids: join_tags(tag_map[i] for i in ids if i in tag_map),
                    return_dtype=pl.String,
                )
            else:
                col_series = joined[col_name].cast(pl.String)

            base = base.with_columns(col_series)
            step.advance()

        return base

    # ------------------------------------------------------------------

    def _write_chunked(self, reader, csv_path: str, key: str,
                       all_ids, all_sha1s, all_file_ids,
                       valid_prop_ids, col_names,
                       prop_map, tag_map, cover_ids, step) -> None:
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
                        join_tags(tag_map[t] for t in (v or []) if t in tag_map)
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
                step.advance()

            if not header_written:
                chunk_df.write_csv(csv_path, separator=';')
                header_written = True
            else:
                with open(csv_path, 'a', encoding='utf-8') as f:
                    f.write(chunk_df.write_csv(separator=';', include_header=False))

    # ------------------------------------------------------------------

    def _instance_images(self, reader: 'Adapter',
                         instance_ids: list[int] | None) -> list[tuple[int, str | None]]:
        """`(instance id, full path of its cover file)`, None without a file."""
        if instance_ids is not None:
            insts = reader.get_instances(id=instance_ids)
        else:
            insts = reader.get_instances()

        file_ids = [i.file_id for i in insts if i.file_id is not None]
        # the file's full path on disk (folder path from the source's root_url + name)
        paths = reader.file_system_values('path', file_ids) if file_ids else {}
        return [(i.id, paths.get(i.file_id)) for i in insts]

    # ------------------------------------------------------------------
    # File level
    # ------------------------------------------------------------------

    def _write_file_csv(self, reader: 'Adapter', csv_path: str,
                        content_ids: list[int] | None, property_ids: list[int],
                        progress: ProgressReporter) -> None:
        """One row per file, key ``file_id``, the file properties of ``property_ids``."""
        from panoptic.core.databases.datadb import file_reads

        step = progress.step('export_csv', total=len(property_ids))
        prop_map = {p.id: p for p in reader.get_properties()}
        tag_map = {t.id: t.value for t in reader.get_tags()}
        ids = file_reads.file_rows(reader, content_ids)['ids']
        if not ids:
            return
        position = {cid: k for k, cid in enumerate(ids)}
        columns: dict[str, Any] = {'file_id': pl.Series('file_id', ids, dtype=pl.Int64)}
        for n, pid in enumerate(property_ids):
            step.update(done=n)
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
                    v = join_tags(tag_map[t] for t in (v if isinstance(v, list) else [v]) if t in tag_map)
                cells[position[cid]] = str(v)
            name = f"{prop.name}[{prop.dtype}]"
            columns[name] = pl.Series(name, cells, dtype=pl.String)
        pl.DataFrame(list(columns.values())).write_csv(csv_path, separator=';')

    def _content_images(self, reader: 'Adapter',
                        content_ids: list[int] | None) -> list[tuple[int, str | None]]:
        """`(file id, path)`: the first path that is on this computer, else the first one."""
        from panoptic.core.databases.datadb import file_reads

        rows = file_reads.file_rows(reader, content_ids)
        return [(cid, next((p for p in paths if p and os.path.isfile(p)), paths[0] if paths else None))
                for cid, paths in zip(rows['ids'], rows['paths'])]


# ---------------------------------------------------------------------------
# Export folder
# ---------------------------------------------------------------------------

def _export_name(name: str | None) -> str:
    """The folder name of the export: `name`, or the date without one. Raises `ExportError` for a
    name that is not a plain folder name on every system."""
    name = (name or '').strip()
    if not name:
        return datetime.datetime.now().strftime("%Y-%m-%d_%H-%M-%S")
    if _BAD_NAME_CHARS.search(name):
        raise ExportError(f'Export name {name!r} is refused: it cannot contain / \\ : * ? " < > |')
    if name.endswith('.'):   # also '.' and '..'
        raise ExportError(f'Export name {name!r} is refused: it cannot end with a dot')
    if name.split('.')[0].rstrip().lower() in _RESERVED_NAMES:
        raise ExportError(f'Export name {name!r} is refused: Windows reserves it')
    if len(name.encode('utf-8', 'replace')) > _MAX_NAME_BYTES:
        raise ExportError('Export name is too long')
    return name


def _new_folder(parent: str, name: str) -> str:
    """Create `<parent>/<name>`, or the first free `<name>_2`, `<name>_3`..., and return its path."""
    try:
        os.makedirs(parent, exist_ok=True)
        n = 1
        while True:
            path = os.path.join(parent, name if n == 1 else f'{name}_{n}')
            try:
                os.mkdir(path)
                return path
            except FileExistsError:
                n += 1
    except OSError as exc:
        raise ExportError(f'Cannot create the export folder: {exc}') from exc


# ---------------------------------------------------------------------------
# Image files
# ---------------------------------------------------------------------------

class _ImageCopier:
    """Copies image files in ``<export>/images`` and writes ``<export>/images.csv``.

    A copy keeps the name of its file. Different files with the same name (upper and lower case
    are the same) become ``a.png``, ``a_2.png``, ``a_3.png``..., in the order of the rows, so two
    exports of the same rows give the same names. A file of several rows is copied once.
    """

    def __init__(self, export_dir: str):
        self._folder = os.path.join(export_dir, 'images')
        self._csv = os.path.join(export_dir, 'images.csv')

    def run(self, id_column: str, rows: list[tuple[int, str | None]],
            progress: ProgressReporter) -> int:
        """Copy the file of each `(id, path)`. Returns the number of files that failed."""
        os.makedirs(self._folder, exist_ok=True)
        names = _copy_names(path for _, path in rows if path)
        step = progress.step('export_images', total=len(names))
        errors: dict[str, str | None] = {}
        for path, name in names.items():
            errors[path] = _copy(path, os.path.join(self._folder, name))
            ok = errors[path] is None
            step.advance(int(ok), failed=int(not ok))
        with open(self._csv, 'w', encoding='utf-8', newline='') as f:
            out = csv.writer(f, delimiter=';', lineterminator='\n')
            out.writerow([id_column, 'image', 'source', 'error'])
            for row_id, path in rows:
                error = errors[path] if path else 'no file'
                out.writerow([row_id, '' if error else names[path], path or '', error or ''])
        return sum(e is not None for e in errors.values())


def _copy_names(paths) -> dict[str, str]:
    """`{path: name of its copy}`, the names all different, see `_ImageCopier`."""
    paths = list(dict.fromkeys(paths))
    wanted = {_name_key(os.path.basename(p)) for p in paths}
    used: set[str] = set()
    counts: dict[str, int] = {}
    out = {}
    for path in paths:
        name = os.path.basename(path)
        first = _name_key(name)
        if first in used:
            stem, ext = os.path.splitext(name)
            n = counts.get(first, 1)
            while True:
                n += 1
                name = f'{stem}_{n}{ext}'
                # a name another file already has stays with that file
                if _name_key(name) not in used and _name_key(name) not in wanted:
                    break
            counts[first] = n
        used.add(_name_key(name))
        out[path] = name
    return out


def _name_key(name: str) -> str:
    """Equal for two names that one folder cannot hold on every system."""
    return unicodedata.normalize('NFC', name).casefold()


def _copy(path: str, dest: str) -> str | None:
    """Copy a file to `dest`. Returns why it could not be, None when it is copied."""
    if not os.path.isfile(path):
        return 'file not found'
    try:
        shutil.copy(path, dest)
    except OSError as exc:
        if os.path.exists(dest):   # no half copy
            os.remove(dest)
        return exc.strerror or str(exc)
    return None
