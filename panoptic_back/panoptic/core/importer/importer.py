"""CSV importer for Panoptic V2.

Stateful: call parse_headers → verify_mapping → start_import (or import_data_and_commit)
in order.
"""
from __future__ import annotations

import csv
import io
import json
import logging
import os
import re
import threading
import uuid
from array import array
from contextlib import closing
from itertools import islice
from dataclasses import dataclass
from pathlib import Path
from random import randint
from typing import Any, Iterator, TYPE_CHECKING

import polars as pl

if TYPE_CHECKING:
    from panoptic.core.project.project import Project
    from panoptic.core.task.task import Task

from panoptic.core.databases.datadb.models import (
    Property, Tag, InstanceValue, Sha1Value, UpsertCommit,
)
from panoptic.core.databases.datadb.models import Instance
from panoptic.core.databases.entity_schema import OP_CREATE, OP_UPDATE
from panoptic_datadb import codec
from panoptic_datadb.errors import NotFoundError
from panoptic_datadb.table_ids import INSTANCES, RESERVED_MAX_ID
from panoptic.core.actions.results import ActionError
from panoptic.core.importer.tag_cells import single_tag, split_tags
from panoptic.core.project.write_group import WriteGroup, held_open

logger = logging.getLogger(__name__)


class CsvImportError(ActionError, ValueError):
    """An import step that cannot run: nothing uploaded, not a valid CSV, not checked yet."""


# ---------------------------------------------------------------------------
# Internal property descriptor used during an import session
# ---------------------------------------------------------------------------

@dataclass
class ImportProp:
    id: int       # negative = new; positive = existing DB id
    name: str
    dtype: str    # 'text', 'number', 'tag', 'multi_tags', etc.
    mode: str     # 'sha1' | 'id'
    error: bool = False   # column refused by parse_headers, never imported
    readonly: bool = False   # system or read-only property: the column is ignored


# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_VALID_TYPES = {'text', 'number', 'tag', 'multi_tags', 'url', 'date', 'path', 'color', 'checkbox'}
_VALID_KEYS  = {'id', 'path', 'file_id'}
# Keys whose rows are files: file properties only, nothing created
_FILE_KEYS   = {'path', 'file_id'}
_TAG_TYPES   = {'tag', 'multi_tags'}

# Values written per commit. Rows are read from the CSV one commit at a time, so this
# also bounds the memory the import uses.
_COMMIT_VALUES = 25_000

# Row with no instance (key id) or file (key path, file_id) to write to, in Importer._row_ids
_NO_INSTANCE = -1

# Why a row has nothing to write to (verify_mapping's missing_rows, translated by the front)
_MISSING_PATH_NOT_FOUND = 'path_not_found'   # no file at this path (key path, or creation)
_MISSING_INVALID_ID     = 'invalid_id'       # the id is not a whole number >= 1
_MISSING_DELETED        = 'deleted'          # the instance existed and was deleted
_MISSING_NO_PATH        = 'no_path'          # new id, but no path to create the instance from
_MISSING_DUPLICATE      = 'duplicate'        # the same new id on an earlier row, with no file
_MISSING_FILE_TWICE     = 'file_twice'       # this file is already an image of the new instance
_MISSING_KEY_TAKEN      = 'key_taken'        # another instance uses this id as its key
_MISSING_FILE_NOT_FOUND = 'file_not_found'   # no file with this id (key file_id, or creation)

# Columns of a key id CSV giving the file of an instance to create: a path, or a file id
# (storage file, as /files/base); the file id wins when a row has both
_PATH_COLUMN = 'path'
_FILE_ID_COLUMN = 'file_id'

# Long text cells must not abort the import (the csv module refuses cells over 128 KB)
csv.field_size_limit(2**31 - 1)

# A number as spreadsheets write it: 12, -1.5, 1e5, 12,5
_NUMBER = re.compile(r'[+-]?(\d+([.,]\d*)?|[.,]\d+)([eE][+-]?\d+)?')
# 1,234 is one thousand in some languages, one and a bit in others
_THOUSANDS = re.compile(r'[+-]?[1-9]\d{0,2},\d{3}')


def _parse_number(v: str) -> int | float | None:
    """The number of a cell, None when it is empty. A decimal comma is read when it can be
    nothing else; `1,234` and `1.234,5` are refused rather than guessed."""
    v = v.strip()
    if not v:
        return None
    if not _NUMBER.fullmatch(v) or _THOUSANDS.fullmatch(v):
        raise ValueError(f'not a number: {v!r}')
    try:
        return int(v)
    except ValueError:
        return float(v.replace(',', '.'))


_PARSERS: dict[str, Any] = {
    'text':       lambda v: str(v) if v else None,
    'number':     lambda v: _parse_number(v) if v else None,
    'tag':        lambda v: [name] if v and (name := single_tag(v)) else None,
    'multi_tags': lambda v: split_tags(v) if v else None,
    'date':       lambda v: str(v) if v else None,
    'color':      lambda v: int(v) if v else None,
    'url':        lambda v: str(v) if v else None,
    'checkbox':   lambda v: (v.strip().lower() not in ('false', '0')) if v else None,
    'path':       lambda v: str(v) if v else None,
}


# ---------------------------------------------------------------------------
# CSV helpers
# ---------------------------------------------------------------------------

def _read_csv(file_path: str, columns: list[str] | None = None,
              n_rows: int | None = None) -> pl.DataFrame | None:
    try:
        return pl.read_csv(
            file_path,
            separator=';',
            encoding='utf-8',
            null_values=[],
            infer_schema=False,
            n_rows=n_rows,
            columns=columns,
        )
    except Exception:
        return None


def _iter_rows(file_path: str) -> Iterator[list[str]]:
    """Stream the CSV's data rows (header skipped), one list of cells per row.

    Both verify_mapping and the import read rows with this, so row numbers always agree.
    """
    with open(file_path, newline='', encoding='utf-8-sig') as f:
        reader = csv.reader(f, delimiter=';')
        next(reader, None)
        yield from reader


def _parse_header(index: int, name: str, errors: dict[int, str]):
    if '[' not in name:
        if name in _VALID_KEYS:
            errors[index] = 'Key column found in wrong position; it must be first'
        else:
            errors[index] = 'Missing type bracket — columns must be "Name[type]"'
        dtype = 'text'
    else:
        name, remain = name.split('[', 1)
        raw_type = remain.split(']')[0]
        if raw_type not in _VALID_TYPES:
            errors[index] = f'Invalid type "{raw_type}"'
            dtype = 'text'
        else:
            dtype = raw_type
    return index, name.strip(), dtype


# ---------------------------------------------------------------------------
# Path index: flat dict instead of a character trie
#
# The character trie stored one Python dict node per character across all
# paths — ~30 M nodes for 512 K paths, costing 10–20 GB of RAM.
# This flat dict stores one entry per path-component suffix, which is
# O(depth × n_paths) — typically 1.5 M entries for the same dataset (~400 MB).
# Component-level suffix matching is also more correct: a query "sub/file.jpg"
# matches "root/sub/file.jpg" but NOT "nosub/file.jpg" (no false char-level hits).
# ---------------------------------------------------------------------------

def _norm_path(p: str) -> str:
    return p.replace('\\', '/').strip('/')


class _PathIndex:
    def __init__(self, relative: bool):
        self._relative = relative
        # full normalised path → [sha1 indexes]
        self._exact: dict[str, list[int]] = {}
        # each component suffix → [sha1 indexes]  (only built when relative=True)
        self._suffix: dict[str, list[int]] | None = {} if relative else None

    def insert(self, path: str, value: int):
        key = _norm_path(path)
        self._exact.setdefault(key, []).append(value)
        if self._relative:
            parts = key.split('/')
            # start from 1 so the full path is only stored in _exact
            for i in range(1, len(parts)):
                self._suffix.setdefault('/'.join(parts[i:]), []).append(value)

    def search(self, path: str) -> list[int]:
        key = _norm_path(path)
        if self._relative:
            return self._suffix.get(key) or self._exact.get(key) or []
        return self._exact.get(key) or []


# ---------------------------------------------------------------------------
# Importer
# ---------------------------------------------------------------------------

def _path_index(reader, relative: bool) -> tuple[_PathIndex, list[tuple[str, int]]]:
    """Index of the project's file paths → index in the returned list of (sha1, file id)."""
    folders = {f.id: f.path for f in reader.get_folders()}
    idx = _PathIndex(relative)
    files: list[tuple[str, int]] = []
    for f in reader.get_files():
        if not f.name or not f.sha1:
            continue
        fpath = folders.get(f.folder_id) if f.folder_id is not None else None
        idx.insert(os.path.join(fpath, f.name) if fpath else f.name, len(files))
        files.append((f.sha1, f.id))
    logger.info('path index built: %d files', len(files))
    return idx, files


def _allocate(allocate, n: int) -> range:
    """Allocate n ids with one of Project's allocate_* methods, as a range."""
    ids = allocate(n)
    return ids if isinstance(ids, range) else range(ids, ids + 1)


class Importer:
    """Stateful CSV importer for Project.

    Usage::

        importer = Importer(project)   # a client's: `project.uploads`
        confirm  = importer.parse_headers('/path/to/file.csv')
        verify   = importer.verify_mapping(relative=False)
        task     = importer.start_import()   # or importer.import_data_and_commit()
    """

    def __init__(self, project: 'Project', author: str | None = None):
        self.project = project
        self.author = author   # the user who can undo what this session imports
        self.file_path: str = ''
        self.columns:   list[str] = []
        self.file_key:  str | None = None
        self.col_to_prop: dict[int, ImportProp] = {}
        # key id: index of the path / file_id column giving the file of the instances to create
        self.path_col: int | None = None
        self.file_id_col: int | None = None
        # Per CSV row: key id → instance id, key path / file_id → index in _sha1s; _NO_INSTANCE when none
        self._row_ids: array = array('q')
        # Per CSV row: index in _sha1s of the row's image (-1 when none)
        self._row_sha1: array = array('q')
        self._sha1s:   list[str] = []
        # key id: row → instance to create
        self._creates: dict[int, Instance] = {}
        # verify_mapping filled the rows above
        self._verified = False
        # CSV saved by upload() that no import has taken over yet
        self._upload_path: str | None = None

    # ------------------------------------------------------------------
    # Step 0 (optional): save an uploaded CSV
    # ------------------------------------------------------------------

    def upload(self, file_name: str, content: bytes) -> dict:
        """Save an uploaded CSV in the project folder, then parse its headers.

        Each upload gets its own folder and is deleted once imported, so an import still
        reading its CSV is not affected by a later upload of a file with the same name.
        """
        self.discard()
        path = self.project.folder / 'imports' / uuid.uuid4().hex / (Path(file_name).name or 'import.csv')
        path.parent.mkdir(parents=True)
        path.write_bytes(content)
        self._upload_path = str(path)
        return self.parse_headers(self._upload_path)

    # ------------------------------------------------------------------
    # Step 1: parse CSV headers
    # ------------------------------------------------------------------

    def parse_headers(self, file_path: str) -> dict:
        self._clear()
        self.file_path = file_path
        errors: dict[int, str] = {}

        df = _read_csv(file_path, n_rows=0)
        if df is None:
            errors[0] = 'Invalid CSV — use ";" as separator'
            return {'key': '', 'col_to_property': {}, 'errors': errors}

        self.columns  = df.columns
        first         = self.columns[0] if self.columns else ''
        self.file_key = first if first in _VALID_KEYS else None

        if self.file_key is None:
            errors[0] = 'No valid key column (must be "id", "path" or "file_id" in first column)'

        # key id: a "path" or "file_id" column gives the file of the instances to create
        self.path_col = self.file_id_col = None
        if self.file_key == 'id' and _PATH_COLUMN in self.columns[1:]:
            self.path_col = self.columns.index(_PATH_COLUMN, 1)
        if self.file_key == 'id' and _FILE_ID_COLUMN in self.columns[1:]:
            self.file_id_col = self.columns.index(_FILE_ID_COLUMN, 1)

        file_props: list[tuple[int, str, str]] = [
            _parse_header(i, col, errors)
            for i, col in enumerate(self.columns[1:], start=1)
            if col and i != self.path_col and i != self.file_id_col
        ]

        db_props    = self.project.get_properties()
        prop_lookup = {(p.name, p.dtype): p for p in db_props}
        # system and read-only properties, by name: their columns (sha1, width, ...) are ignored
        readonly = {p.name: p for p in db_props
                    if p.system_key or p.access == 'read' or p.id <= RESERVED_MAX_ID}

        col_to_prop: dict[int, ImportProp] = {}
        ignored: dict[int, str] = {}
        for i, name, dtype in file_props:
            existing = prop_lookup.get((name, dtype))
            if name in readonly and (existing is None or existing.id == readonly[name].id):
                errors.pop(i, None)
                ignored[i] = name
                continue
            if existing:
                prop = ImportProp(id=existing.id, name=name, dtype=dtype,
                                  mode=existing.mode or 'sha1')
                # A path / file_id row is a file: it cannot hold per-instance values
                if self.file_key in _FILE_KEYS and prop.mode != 'sha1':
                    errors[i] = f'Instance property: cannot be imported with a "{self.file_key}" key'
                    prop.error = True
                col_to_prop[i] = prop
            else:
                # New property: an id key CSV holds per-instance values, so default to instance mode
                mode = 'id' if self.file_key == 'id' else 'sha1'
                col_to_prop[i] = ImportProp(id=-i, name=name, dtype=dtype, mode=mode)

        self.col_to_prop = col_to_prop
        return {
            'key': self.file_key or '',
            'col_to_property': {
                str(i): {'id': p.id, 'name': p.name, 'type': p.dtype, 'mode': p.mode}
                for i, p in col_to_prop.items()
            },
            'errors': errors,
            'ignored': ignored,
        }

    # ------------------------------------------------------------------
    # Step 2: map CSV rows → instance IDs
    # ------------------------------------------------------------------

    def verify_mapping(self, relative: bool = False, ignore_empty: bool = False,
                       exclude: list[int] | None = None,
                       properties: dict[str, dict] | None = None) -> dict:
        """Map each CSV row to an instance (key id) or a file sha1 (keys path, file_id).

        Key id: a row whose id is not in the project creates that instance when the CSV has
        a path or file_id column naming a known file, and the id was never used (see
        _map_ids). Keys id and file_id: the answer also has a ``preview`` of what the import
        would change (see _plan_id_import), for the columns ``exclude`` / ``properties``
        leave, as start_import takes them.
        """
        if not self.file_key or not self.columns:
            raise CsvImportError('No CSV to check: upload one with a valid key column first')

        key_col = self.path_col if self.file_key == 'id' else 0
        fid_col = self.file_id_col if self.file_key == 'id' else None
        key_data: list[str] = []
        path_data: list[str] = []
        file_id_data: list[str] = []
        for row in _iter_rows(self.file_path):
            key_data.append(row[0] if row else '')
            if self.file_key == 'id' and key_col is not None:
                path_data.append(row[key_col] if key_col < len(row) else '')
            if fid_col is not None:
                file_id_data.append(row[fid_col] if fid_col < len(row) else '')

        row_ids = array('q', [_NO_INSTANCE]) * len(key_data)
        reasons: dict[int, str] = {}
        sha1s: list[str] = []
        row_sha1 = array('q', [-1]) * len(key_data)
        creates: dict[int, Instance] = {}

        with self.project._data_reader() as reader, reader.snapshot():
            if self.file_key == 'id':
                self._map_ids(reader, key_data, path_data, file_id_data, relative, row_ids,
                              row_sha1, sha1s, creates, reasons)
            elif self.file_key == 'file_id':   # content id → sha1
                wanted = {int(v) for v in key_data if v.strip().isdigit()}
                hashes = reader.reader.content_hashes(wanted) if wanted else {}
                sha1_index: dict[int, int] = {}
                for row, val in enumerate(key_data):
                    val = val.strip()
                    if not val.isdigit():
                        reasons[row] = _MISSING_INVALID_ID
                        continue
                    cid = int(val)
                    if cid not in hashes:
                        reasons[row] = _MISSING_FILE_NOT_FOUND
                        continue
                    i = sha1_index.setdefault(cid, len(sha1s))
                    if i == len(sha1s):
                        sha1s.append(hashes[cid])
                    row_ids[row] = i
                row_sha1 = row_ids
            else:  # 'path': file path → sha1
                idx, files = _path_index(reader, relative)
                sha1_index: dict[str, int] = {}
                for sha1, _file_id in files:
                    i = sha1_index.setdefault(sha1, len(sha1s))
                    if i == len(sha1s):
                        sha1s.append(sha1)
                for row, val in enumerate(key_data):
                    matches = idx.search(val) if val else []
                    if matches:
                        row_ids[row] = sha1_index[files[matches[0]][0]]
                    else:
                        reasons[row] = _MISSING_PATH_NOT_FOUND
                row_sha1 = row_ids

        self._row_ids  = row_ids
        self._row_sha1 = row_sha1
        self._sha1s    = sha1s
        self._creates  = creates
        self._verified = True

        missing = [[i, key_data[i], reasons.get(i, _MISSING_PATH_NOT_FOUND)]
                   for i, v in enumerate(row_ids) if v == _NO_INSTANCE]
        logger.info('checked %s (key %s, relative %s): %d rows, %d without a target', self.file_path,
                    self.file_key, relative, len(row_ids), len(missing))
        result: dict[str, Any] = {'missing_rows': missing}
        if self.file_key in ('id', 'file_id'):
            props = self._working_props(exclude, properties)
            plan = _plan_id_import(self.project, self.file_path, props, row_ids, row_sha1,
                                   sha1s, set(creates), ignore_empty)
            result['preview'] = plan.preview(*_created_counts(creates))
        return result

    def _map_ids(self, reader, key_data: list[str], path_data: list[str],
                 file_id_data: list[str], relative: bool,
                 row_ids: array, row_sha1: array, sha1s: list[str],
                 creates: dict[int, Instance], reasons: dict[int, str]) -> None:
        """Key id: row → instance id. A row with an id the project does not have creates it
        (``creates``: row → Instance) when:

        - the id is a whole number >= 1 (instance ids are not reserved for the system: only
          property and tag list ids are, see table_ids.RESERVED_MAX_ID);
        - the id is not in use: no row in ``instances`` (any row: a deleted or undone instance
          keeps its dead row) and no entity_log row for it (the writer refuses to create it
          again), else ``deleted``. An erased instance is forgotten (no row, no log row): its
          id is like one never used;
        - no instance holds it as its key: alive ``key_taken``, dead ``deleted`` (a dead row
          keeps its key; an erased row is gone, its key free);
        - the row's file_id cell names a known file (the instance gets it, with its first
          path), or else its path cell names a known path (the instance gets that path's
          file and the path).

        Several rows with the same new id give that instance several images, one per row in
        CSV order: the first row's file is its cover. Each of these rows is in
        ``creates``, with the instance id and its own file, and its image values go to its
        own file. A repeated row with no file of its own (``duplicate``), or naming a file the
        instance already has (``file_twice``), maps to nothing.
        """
        sha1_index: dict[str, int] = {}

        def sha1_at(sha1: str) -> int:
            i = sha1_index.setdefault(sha1, len(sha1s))
            if i == len(sha1s):
                sha1s.append(sha1)
            return i

        inst_sha1: dict[int, str | None] = {}
        for ids, _c, hashes, _f in reader.iter_instance_base(1 << 30):
            inst_sha1.update(zip(ids, hashes))

        idx = files = None
        by_file_id: dict[int, tuple[str, int | None]] | None = None   # file → (sha1, first path)

        def row_file(row: int) -> tuple[str, int | None] | str:
            """The (sha1, path id) the row names, or the reason it names none."""
            nonlocal idx, files, by_file_id
            fid_cell = file_id_data[row].strip() if row < len(file_id_data) else ''
            if fid_cell:
                if by_file_id is None:
                    by_file_id = self._files_by_id(reader, file_id_data)
                found = by_file_id.get(int(fid_cell)) if fid_cell.isdigit() else None
                return found if found is not None else _MISSING_FILE_NOT_FOUND
            path = path_data[row].strip() if row < len(path_data) else ''
            if not path:
                return _MISSING_NO_PATH
            if idx is None:
                idx, files = _path_index(reader, relative)
            matches = idx.search(path)
            if not matches:
                return _MISSING_PATH_NOT_FOUND
            sha1, file_id = files[matches[0]]
            return sha1, file_id

        created: dict[int, set[str]] = {}   # new instance id → sha1s of its images so far
        for row, val in enumerate(key_data):
            try:
                n = int(val)
            except (ValueError, TypeError):
                reasons[row] = _MISSING_INVALID_ID
                continue
            if n in inst_sha1:
                row_ids[row] = n
                if inst_sha1[n]:
                    row_sha1[row] = sha1_at(inst_sha1[n])
                continue
            if n < 1:
                reasons[row] = _MISSING_INVALID_ID
                continue
            if n not in created:
                why = _id_refused(reader.conn, n)
                if why is not None:
                    reasons[row] = why
                    continue
            found = row_file(row)
            if isinstance(found, str):
                # a later row of a new instance with no file: it adds no image
                reasons[row] = _MISSING_DUPLICATE if n in created and found == _MISSING_NO_PATH else found
                continue
            sha1, file_id = found
            if sha1 in created.get(n, ()):
                reasons[row] = _MISSING_FILE_TWICE
                continue
            created.setdefault(n, set()).add(sha1)
            creates[row] = Instance(id=n, file_id=file_id, sha1=sha1)
            row_ids[row] = n
            row_sha1[row] = sha1_at(sha1)

    @staticmethod
    def _files_by_id(reader, cells: list[str]) -> dict[int, tuple[str, int | None]]:
        """Content id → (sha1, its first file id; None without a path)
        for the file ids of ``cells`` that exist."""
        wanted = sorted({int(c.strip()) for c in cells if c.strip().isdigit()})
        if not wanted:
            return {}
        hashes = reader.reader.content_hashes(wanted)
        first: dict[int, int] = {}
        for file_id, cid in reader.conn.execute(
                "SELECT id, content_id FROM files WHERE deleted = 0 AND content_id IN "
                "(SELECT value FROM json_each(?)) ORDER BY id", (str(list(hashes)),)):
            first.setdefault(cid, file_id)
        return {cid: (h, first.get(cid)) for cid, h in hashes.items()}

    # ------------------------------------------------------------------
    # Step 3: read CSV data and commit to DB
    # ------------------------------------------------------------------

    def start_import(self, exclude: list[int] | None = None,
                     properties: dict[str, dict] | None = None,
                     ignore_empty: bool = False) -> 'Task':
        """Queue the import of the verified CSV as a background task and return the task."""
        return self.project.add_task(self.import_task(exclude, properties, ignore_empty))

    def import_task(self, exclude: list[int] | None = None,
                    properties: dict[str, dict] | None = None,
                    ignore_empty: bool = False) -> 'Task':
        """The task that imports the verified CSV, not queued yet."""
        from panoptic.core.task.import_csv_task import ImportCsvTask
        return ImportCsvTask(self._take_import(exclude, properties, ignore_empty))

    def import_data_and_commit(self, exclude: list[int] | None = None,
                                properties: dict[str, dict] | None = None,
                                ignore_empty: bool = False):
        """Import the verified CSV in the calling thread."""
        for _ in self._take_import(exclude, properties, ignore_empty).run():
            pass

    def _working_props(self, exclude: list[int] | None,
                       properties: dict[str, dict] | None) -> dict[int, ImportProp]:
        """The columns to import: those parse_headers took, less ``exclude``, with the
        changes of ``properties`` (column index → {id, name, dtype, mode})."""
        exclude_set = set(exclude or [])
        working: dict[int, ImportProp] = {}
        for i, prop in self.col_to_prop.items():
            if i in exclude_set or prop.error:
                continue
            override = (properties or {}).get(str(i))
            if override:
                working[i] = ImportProp(
                    id=int(override.get('id', prop.id)),
                    name=override.get('name', prop.name),
                    dtype=override.get('dtype', prop.dtype),
                    mode=override.get('mode', prop.mode),
                )
            else:
                working[i] = ImportProp(id=prop.id, name=prop.name,
                                         dtype=prop.dtype, mode=prop.mode)
            # A path / file_id import writes file values only
            if self.file_key in _FILE_KEYS:
                if working[i].id < 0:
                    working[i].mode = 'sha1'
                elif working[i].mode != 'sha1':
                    del working[i]
        return working

    def _take_import(self, exclude: list[int] | None,
                     properties: dict[str, dict] | None,
                     ignore_empty: bool = False) -> 'CsvImport':
        """Hand the session over to a CsvImport, and clear it so another import can start."""
        # key id with only `path` / `file_id` columns: an import that only creates instances
        if not self.columns or not (self.col_to_prop or self._creates):
            raise CsvImportError('No CSV to import: upload one with columns to import first')
        if not self._verified:
            raise CsvImportError('The CSV was not checked against the project yet')

        working = self._working_props(exclude, properties)
        owns_file = self.file_path == self._upload_path
        job = CsvImport(self.project, self.file_path, working, self._row_ids,
                        self._row_sha1, self._sha1s, key=self.file_key,
                        creates=self._creates, ignore_empty=ignore_empty,
                        delete_file=owns_file, author=self.author)
        if owns_file:
            self._upload_path = None
        self._clear()
        return job

    # ------------------------------------------------------------------
    # Tag CSV import  (separate from the main CSV flow)
    # ------------------------------------------------------------------

    def import_tags(self, property_id: int) -> dict:
        """Add the tags of the CSV (name; color; parents, no header) to a property, and set the
        parents of those it has already. One commit of the session's author, with the rules of any
        user's commit (`user_commit`), whose answer it returns."""
        try:
            df = pl.read_csv(self._upload_path, separator=';', encoding='utf-8', has_header=False,
                             infer_schema=False)
        except Exception as e:
            raise CsvImportError(f"Failed to parse tags CSV: {e}")
        rows: dict[str, tuple[str, str]] = {}   # name -> (color, parents)
        for name, color, parents, *_ in ((*row, None, None) for row in df.iter_rows()):
            name = (name or '').strip()
            if name:
                rows[name] = ((color or '').strip(), (parents or '').strip())
        if not rows:
            raise CsvImportError('No tag in this CSV')

        ids = {t.value: t.id for t in self.project.get_tags() if t.list_id == property_id}
        new = [name for name in rows if name not in ids]
        ids.update({name: -i for i, name in enumerate(new, start=1)})
        tags = []
        for name, (color, parents) in rows.items():
            tag = {'id': ids[name], 'parents': [ids[p] for p in split_tags(parents) if p in ids]}
            if tag['id'] < 0:
                try:
                    color = max(0, min(11, int(color)))
                except ValueError:
                    color = randint(0, 11)
                tag |= {'property_id': property_id, 'value': name, 'color': color}
            tags.append(tag)
        return self.project.data.commit({'tags': tags}, author=self.author, source='import')

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _clear(self):
        self.file_path    = ''
        self.columns      = []
        self.file_key     = None
        self.col_to_prop  = {}
        self.path_col     = None
        self.file_id_col  = None
        self._row_ids     = array('q')
        self._row_sha1    = array('q')
        self._sha1s       = []
        self._creates     = {}
        self._verified    = False

    def discard(self):
        """Delete the uploaded CSV no import has taken over."""
        if self._upload_path:
            _delete_upload(self._upload_path)
            self._upload_path = None


class Uploads:
    """The CSV files clients sent, each with the `Importer` that reads it, by upload id. An upload
    is its user's: they can have several, from several tabs. It goes with its import, or once
    `KEEP` newer ones came."""

    KEEP = 20

    def __init__(self, project: 'Project'):
        self._project = project
        self._uploads: dict[str, Importer] = {}
        self._lock = threading.Lock()

    def add(self, user_id: str | None, file_name: str, content: bytes) -> dict:
        """Save a CSV and read its headers: `Importer.parse_headers` and its `upload_id`."""
        importer = Importer(self._project, author=user_id)
        headers = importer.upload(file_name, content)
        upload_id = uuid.uuid4().hex
        with self._lock:
            self._uploads[upload_id] = importer
            old = [self._uploads.pop(i) for i in list(self._uploads)[:-self.KEEP]]
        for importer in old:
            importer.discard()
        return {'upload_id': upload_id, **headers}

    def get(self, upload_id: str, user_id: str | None) -> Importer:
        with self._lock:
            importer = self._uploads.get(upload_id)
        if importer is None or importer.author != user_id:
            raise NotFoundError('uploaded CSV', [upload_id])
        return importer

    def drop(self, upload_id: str) -> None:
        """Forget an upload once imported. Its file is deleted, unless an import still reads it."""
        with self._lock:
            importer = self._uploads.pop(upload_id, None)
        if importer is not None:
            importer.discard()


def _delete_upload(path: str):
    """Delete a CSV saved by Importer.upload, with the folder made for it."""
    p = Path(path)
    p.unlink(missing_ok=True)
    try:
        p.parent.rmdir()
    except OSError:
        pass


# ---------------------------------------------------------------------------
# Key id: what the import changes
# ---------------------------------------------------------------------------

def _canon(prop: ImportProp, value):
    """A parsed cell as compared with the DB: tags as a set of names; None when empty."""
    if value is None:
        return None
    if prop.dtype in _TAG_TYPES:
        return frozenset(value) or None
    return value


def _db_canon(prop: ImportProp, value, parse, tag_names: dict[int, str]):
    """A DB value as compared with a parsed cell: read back the way the exporter writes it."""
    if value is None or value == '':
        return None
    if prop.dtype in _TAG_TYPES:
        ids = value if isinstance(value, (list, tuple, set, frozenset)) else [value]
        return frozenset(tag_names.get(t, f'#{t}') for t in ids) or None
    try:
        return parse(str(value))
    except ValueError:
        return value


class _IdPlan:
    """What a key id import writes: per column, the target (instance id, or index in sha1s
    for an image column) → the row whose value is written.

    For each target the first row giving a value different from the DB wins; a target whose
    rows all agree with the DB is not written. Rows of one target giving different values are
    conflicts (an image shared by several instances, or an id on several rows).
    """

    def __init__(self, props: dict[int, ImportProp]):
        self.props = props
        self.writes: dict[int, dict[int, int]] = {col: {} for col in props}
        self.clears = 0
        self.failed = 0
        self.conflicts: list[list] = []   # [row, column name]
        self.updated: set[int] = set()    # existing instances getting a value

    def preview(self, n_created: int, n_attached: int = 0) -> dict:
        written = sum(len(w) for w in self.writes.values())
        return {
            'updated': len(self.updated),
            'created': n_created,
            # images of the new instances after their first
            'attached': n_attached,
            'written': written - self.clears,
            'cleared': self.clears,
            'failed': self.failed,
            'conflicts': self.conflicts,
        }


def _created_counts(creates: dict[int, Instance]) -> tuple[int, int]:
    """(new instances, their images after the first) of ``creates`` (row → Instance)."""
    n = len({i.id for i in creates.values()})
    return n, len(creates) - n


def _id_refused(conn, n: int) -> str | None:
    """Why a CSV row cannot create the instance `n`, None when it can:
    the id was used (a row, any state, or log rows) → ``deleted``; its key `str(n)` is held by
    an alive instance → ``key_taken``, by a dead one → ``deleted`` (an erased row is gone)."""
    if conn.execute("SELECT 1 FROM instances WHERE id = ?  -- any row", (n,)).fetchone() or \
            conn.execute("SELECT 1 FROM entity_log WHERE table_id = ? AND k1 = ? LIMIT 1",
                         (INSTANCES, n)).fetchone():
        return _MISSING_DELETED
    row = conn.execute("SELECT deleted FROM instances WHERE key = ?  -- any row", (str(n),)).fetchone()
    if row is not None:
        return _MISSING_DELETED if row[0] else _MISSING_KEY_TAKEN
    return None


def _existing(conn, table: str, ids) -> set[int]:
    """The ids of ``ids`` that ``table`` has (alive rows)."""
    return {r[0] for r in conn.execute(
        f"SELECT id FROM {table} WHERE deleted = 0 AND id IN (SELECT value FROM json_each(?))",
        (json.dumps(sorted(ids)),))}


def _new_instances(creates: dict[int, Instance]) -> tuple[dict[int, Instance], dict[int, list]]:
    """The instances to create from ``creates`` (row → Instance, a row per image): each id's
    first row, and the images of the ids with several, in row order ((sha1, path id))."""
    first: dict[int, Instance] = {}
    images: dict[int, list[tuple[str, int | None]]] = {}
    for row in sorted(creates):
        i = creates[row]
        first.setdefault(i.id, i)
        images.setdefault(i.id, []).append((i.sha1, i.file_id))
    return first, {k: v for k, v in images.items() if len(v) > 1}


def _plan_id_import(project: 'Project', file_path: str, props: dict[int, ImportProp],
                    row_ids: array, row_sha1: array, sha1s: list[str],
                    created_rows: set[int], ignore_empty: bool) -> _IdPlan:
    """Read the CSV once and compare each cell with the DB (see _IdPlan)."""
    plan = _IdPlan(props)
    if not props:
        return plan
    columns = [(col, prop, _PARSERS.get(prop.dtype, _PARSERS['text'])) for col, prop in props.items()]
    # per column: target → [first value, chosen row (-1: none yet), DB value]
    state: dict[int, dict[int, list]] = {col: {} for col in props}
    rows_per_batch = max(1, _COMMIT_VALUES // len(columns))
    n_rows = len(row_ids)

    with project._data_reader() as reader, reader.snapshot():
        tag_names = {t.id: t.value for t in reader.get_tags()}
        with closing(_iter_rows(file_path)) as rows:
            start = 0
            while batch := list(islice(rows, rows_per_batch)):
                for col, prop, parse in columns:
                    cells: list[tuple[int, int, Any]] = []   # (row, target, canonical value)
                    for row, cells_row in enumerate(batch, start):
                        if row >= n_rows or row_ids[row] == _NO_INSTANCE:
                            continue
                        target = row_ids[row] if prop.mode != 'sha1' else row_sha1[row]
                        if target < 0:
                            continue
                        try:
                            value = parse(cells_row[col] if col < len(cells_row) else '')
                            if value is not None and prop.dtype not in _TAG_TYPES:
                                codec.check_value(prop.dtype, value)
                        except ValueError:
                            plan.failed += 1
                            continue
                        if value is None and ignore_empty:
                            continue
                        cells.append((row, target, _canon(prop, value)))
                    if not cells:
                        continue
                    seen = state[col]
                    db = _db_values(reader, prop, parse, tag_names, row_ids, sha1s, created_rows,
                                    {(row, t) for row, t, _v in cells if t not in seen})
                    writes = plan.writes[col]
                    for row, target, value in cells:
                        entry = seen.get(target)
                        if entry is None:
                            entry = seen[target] = [value, -1, db.get(target)]
                        elif value != entry[0]:
                            plan.conflicts.append([row, prop.name])
                        if entry[1] < 0 and value != entry[2]:
                            entry[1] = row
                            writes[target] = row
                            if value is None:
                                plan.clears += 1
                            if row not in created_rows:
                                plan.updated.add(row_ids[row])
                start += len(batch)
    return plan


def _db_values(reader, prop: ImportProp, parse, tag_names: dict[int, str], row_ids: array,
               sha1s: list[str], created_rows: set[int], wanted: set[tuple[int, int]]) -> dict:
    """Canonical DB values of the targets of ``wanted`` (row, target), the targets not seen
    before; a target with no value is absent."""
    out: dict[int, Any] = {}
    if prop.id < 0 or not wanted:
        return out
    if prop.mode != 'sha1':
        ids = [t for row, t in wanted if row not in created_rows]
        found = reader.get_values_for_instances(ids, prop.id, 'id', None) if ids else {}
        values = found.items()
    else:
        hashes = {sha1s[t]: t for _row, t in wanted}
        if prop.dtype in _TAG_TYPES:
            tags: dict[str, list[int]] = {}
            for v in reader.get_sha1_tag_values(property_id=prop.id, sha1=list(hashes)):
                tags.setdefault(v.sha1, []).append(v.tag_id)
            values = ((hashes[h], ids) for h, ids in tags.items() if h in hashes)
        else:
            values = ((hashes[v.sha1], v.value)
                      for v in reader.get_sha1_values(property_id=prop.id, sha1=list(hashes))
                      if v.sha1 in hashes)
    for target, value in values:
        canon = _db_canon(prop, value, parse, tag_names)
        if canon is not None:
            out[target] = canon
    return out


# ---------------------------------------------------------------------------
# Import job
# ---------------------------------------------------------------------------

class CsvImport:
    """Writes one verified CSV into the project. Built by Importer, run by ImportCsvTask.

    Rows are streamed from the CSV and committed every _COMMIT_VALUES values, so memory
    does not grow with the file. Each commit is applied as soon as it is built: an import
    that stops early keeps the rows it already wrote. All commits are one undo group.

    Key path: each image gets the first non-empty value of its rows. Keys id and file_id: the
    CSV is compared with the DB first (_plan_id_import) and only the changes are written; an
    empty cell clears the value unless ``ignore_empty``.

    The rows were mapped by verify_mapping, maybe long before: the rows the project changed
    under since are skipped first (_skip_stale_rows, ``skipped``).
    """

    def __init__(self, project: 'Project', file_path: str, props: dict[int, ImportProp],
                 row_ids: array, row_sha1: array, sha1s: list[str], key: str = 'id',
                 creates: dict[int, Instance] | None = None, ignore_empty: bool = False,
                 delete_file: bool = False, author: str | None = None):
        self.project       = project
        self.file_path     = file_path
        self.name          = Path(file_path).name
        self.props         = props           # CSV column index -> property
        self.row_ids       = row_ids         # instance ids, or indexes in sha1s (key path)
        self.row_sha1      = row_sha1        # per row, index in sha1s of its image (-1: none)
        self.sha1s         = sha1s
        self.key           = key
        self.creates       = creates or {}   # key id: row -> instance to create
        self.ignore_empty  = ignore_empty
        self.delete_file   = delete_file     # the CSV is an upload, delete it once done
        self.author        = author          # of its commits
        self.plan: _IdPlan | None = None     # key id: set by run
        self.skipped: dict[int, str] = {}    # row -> why it was skipped (verify_mapping's reasons)

    @property
    def n_rows(self) -> int:
        return len(self.row_ids)

    def run(self) -> Iterator[tuple[int, int]]:
        """Import the CSV, yielding (rows done, cells that failed to parse) after each commit.

        Stop iterating to stop the import.
        """
        try:
            # the whole CSV import is one undoable group (explicit, not the thread's unit:
            # this generator yields between commits); open until it ends, so no compaction
            # splits it
            group = WriteGroup()
            with held_open(group):
                yield from self._run(group)
        finally:
            if self.delete_file:
                _delete_upload(self.file_path)

    def _run(self, group: WriteGroup) -> Iterator[tuple[int, int]]:
        project = self.project
        props   = self.props
        if not props and not self.creates:
            logger.info('no columns to import')
            return
        self._skip_stale_rows()

        logger.info('importing %d rows, columns: %s', self.n_rows,
                    [f'{p.name}[{p.dtype}]/{p.mode}' for p in props.values()])

        new_props = [p for p in props.values() if p.id < 0]
        if new_props:
            prop_commit = UpsertCommit()
            for p, real_id in zip(new_props, _allocate(project.allocate_properties, len(new_props))):
                p.id = real_id
                prop_commit.properties[real_id] = Property(
                    id=real_id, dtype=p.dtype, mode=p.mode,
                    name=p.name, access='write', tag_list_id=real_id,
                    commit_id=0, operation=OP_CREATE,
                )
            project.apply_upsert_commit('import', prop_commit, author=self.author, group=group)
            logger.info('properties created: %s', [p.name for p in new_props])

        if self.key in ('id', 'file_id'):
            # new properties have no values: compared as empty
            self.plan = _plan_id_import(project, self.file_path, props, self.row_ids,
                                        self.row_sha1, self.sha1s, set(self.creates),
                                        self.ignore_empty)
            if self.creates:
                # the instances take the ids of the CSV (the writer moves the id counter past
                # them, so no allocation hands them out)
                first, images = _new_instances(self.creates)
                instances = list(first.values())
                for start in range(0, len(instances), _COMMIT_VALUES):
                    chunk = instances[start:start + _COMMIT_VALUES]
                    project.apply_upsert_commit('import', UpsertCommit(
                        instances={i.id: i for i in chunk},
                        instance_images={i.id: images[i.id] for i in chunk if i.id in images},
                    ), author=self.author, group=group)
                logger.info('instances created: %d (%d more images)', len(instances),
                            len(self.creates) - len(instances))

        with project._data_reader() as reader:
            # list id -> tag value -> tag id
            tag_cache: dict[int, dict[str, int]] = {}
            for t in reader.get_tags():
                if t.list_id is not None:
                    tag_cache.setdefault(t.list_id, {})[t.value] = t.id

        # key path: per sha1-mode property, the images that already got a value: the first
        # row with a value wins when several rows share an image.
        seen = {p.id: bytearray(len(self.sha1s)) for p in props.values() if p.mode == 'sha1'}
        columns = [(col, prop, _PARSERS.get(prop.dtype, _PARSERS['text']))
                   for col, prop in props.items()]
        if not columns:
            return
        rows_per_commit = max(1, _COMMIT_VALUES // len(columns))

        done = written = 0
        # key id: the plan parsed every cell, the write pass only the cells it writes
        failed = self.plan.failed if self.plan is not None else 0
        # Closed even when the import stops early, so the upload can then be deleted
        with closing(_iter_rows(self.file_path)) as rows:
            while batch := list(islice(rows, rows_per_commit)):
                commit, n_values, n_failed = self._build_commit(
                    done, batch, columns, tag_cache, seen)
                if n_values:
                    project.apply_upsert_commit('import', commit, author=self.author, group=group)
                done    += len(batch)
                failed  += n_failed
                written += n_values
                yield done, failed

        logger.info('import done: %d values written, %d cells failed to parse', written, failed)

    def _skip_stale_rows(self) -> None:
        """Skip the rows the project changed under since verify_mapping, which the writer
        would refuse with the whole commit holding them. A skipped row gets the reason
        verify_mapping would give it now (``skipped``):

        - an instance deleted since: ``deleted``;
        - a new id taken since: ``deleted`` (a row holds the id, alive or dead, or log rows; or
          a dead instance holds it as its key), ``key_taken`` (an alive instance has it as its
          key); an id created since (the same CSV imported meanwhile) is no longer created,
          the row writes to that instance;
        - a content deleted or erased since: ``file_not_found`` (key id: only the row's content values are
          dropped, unless the row creates its instance with that image).

        A file path deleted since is no longer given to the instance the row creates.
        """
        with self.project._data_reader() as reader, reader.snapshot():
            conn = reader.conn
            images = reader.reader.content_ids(self.sha1s)
            gone = {i for i, h in enumerate(self.sha1s) if h not in images}
            alive = logged = keyed = paths = set()
            if self.key == 'id':
                ids = {n for n in self.row_ids if n != _NO_INSTANCE}
                new = {i.id for i in self.creates.values()}
                alive = _existing(conn, 'instances', ids)
                why = {n: _id_refused(conn, n) for n in new - alive}
                logged = {n for n, w in why.items() if w == _MISSING_DELETED}
                keyed = {n for n, w in why.items() if w == _MISSING_KEY_TAKEN}
                paths = _existing(conn, 'files',
                                  {i.file_id for i in self.creates.values() if i.file_id})
        for row, n in enumerate(self.row_ids):
            if n == _NO_INSTANCE:
                continue
            if self.key != 'id':   # n is the row's image
                if n in gone:
                    self._skip(row, _MISSING_FILE_NOT_FOUND)
                continue
            inst = self.creates.get(row)
            if inst is not None and n in alive:
                del self.creates[row]
            elif inst is not None:
                if n in logged:
                    self._skip(row, _MISSING_DELETED)
                elif n in keyed:
                    self._skip(row, _MISSING_KEY_TAKEN)
                elif self.row_sha1[row] in gone:
                    self._skip(row, _MISSING_FILE_NOT_FOUND)
                elif inst.file_id and inst.file_id not in paths:
                    self.creates[row] = Instance(id=n, file_id=None, sha1=inst.sha1)
                continue
            if n not in alive:
                self._skip(row, _MISSING_DELETED)
            elif self.row_sha1[row] in gone:
                self.row_sha1[row] = -1
        if self.skipped:
            logger.warning('%d rows skipped: changed since verify_mapping', len(self.skipped))

    def _skip(self, row: int, reason: str) -> None:
        self.row_ids[row] = _NO_INSTANCE
        self.creates.pop(row, None)
        self.skipped[row] = reason

    def _build_commit(self, start: int, batch: list[list[str]], columns: list[tuple],
                      tag_cache: dict[int, dict[str, int]],
                      seen: dict[int, bytearray]) -> tuple[UpsertCommit, int, int]:
        """Commit of the values in ``batch``, the rows starting at row ``start``.

        Returns (commit, number of values, number of cells that failed to parse).
        """
        # Parse every cell first, so the new tags of the batch get their ids in one allocation
        cells: list[tuple[ImportProp, int, int, Any]] = []   # (prop, instance, sha1 index, value)
        new_tags: dict[tuple[int, str], None] = {}           # (list id, tag value)
        failed = 0
        by_id = self.key in ('id', 'file_id')   # rows chosen by the plan
        for row, cells_row in enumerate(batch, start):
            inst_id = self.row_ids[row] if row < self.n_rows else _NO_INSTANCE
            if inst_id == _NO_INSTANCE:
                continue
            sha1 = self.row_sha1[row]
            for col, prop, parse in columns:
                if by_id:
                    # written only by the row the plan chose for this instance or image
                    target = sha1 if prop.mode == 'sha1' else inst_id
                    if self.plan.writes[col].get(target) != row:
                        continue
                try:
                    value = parse(cells_row[col] if col < len(cells_row) else '')
                    if value is not None and prop.dtype not in _TAG_TYPES:
                        # layout §7 rule 9, checked per cell: one bad cell must not refuse the
                        # whole commit (e.g. a date the writer cannot read)
                        codec.check_value(prop.dtype, value)
                except ValueError:
                    failed += 1
                    continue
                if not by_id:
                    if value is None:
                        continue
                    if prop.mode != 'sha1':
                        continue
                    if sha1 < 0 or seen[prop.id][sha1]:
                        continue
                    seen[prop.id][sha1] = 1
                if value is not None and prop.dtype in _TAG_TYPES:
                    known = tag_cache.get(prop.id, {})
                    for name in value:
                        if name not in known:
                            new_tags[(prop.id, name)] = None
                cells.append((prop, inst_id, sha1, value))

        commit = UpsertCommit()
        if new_tags:
            for (list_id, name), tag_id in zip(new_tags, _allocate(self.project.allocate_tags, len(new_tags))):
                commit.tags[tag_id] = Tag(
                    id=tag_id, list_id=list_id, parents=[],
                    value=name, color=randint(0, 11),
                    commit_id=0, operation=OP_CREATE,
                )
                tag_cache.setdefault(list_id, {})[name] = tag_id

        for prop, inst_id, sha1, value in cells:
            if value is not None and prop.dtype in _TAG_TYPES:
                value = [tag_cache[prop.id][name] for name in value]
            if prop.mode == 'sha1':
                commit.sha1_values.setdefault(prop.id, []).append(
                    Sha1Value(property_id=prop.id, sha1=self.sha1s[sha1],
                              value=value, commit_id=0, operation=OP_UPDATE))
            else:
                commit.instance_values.setdefault(prop.id, []).append(
                    InstanceValue(property_id=prop.id, instance_id=inst_id,
                                  value=value, commit_id=0, operation=OP_UPDATE))
        return commit, len(cells), failed
