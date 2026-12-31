"""The import of a CSV file of values: `;` between the cells, one header `name[type]` per column.

The first column says what a row is: `id`, an instance; `path` or `content_id`, a content. A file with ids can also
have a column `path` or `content_id`: a row with an unknown id then creates its instance, with this content. Several rows with
the same new id give it several contents.

A client sends the file (`Uploads.add`), checks it (`Upload.check`), then imports it (`Upload.import_task`). Both go
through `_Plan`, so that an import writes what its check announced, unless the project changed in between."""
from __future__ import annotations

import csv
import re
import threading
import uuid
from contextlib import closing
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path
from random import randint
from typing import TYPE_CHECKING, Any, Iterator

from panoptic.core.actions.results import ActionError
from panoptic.core.errors import NotFoundError
from panoptic.core.importer.tag_cells import single_tag, split_tags
from panoptic.core.project import data_queries
from panoptic.core.project.project_data import IMPORT
from panoptic.core.project.write_group import write_group
from panoptic.panoptic_databases.data import codec
from panoptic.panoptic_databases.data.table_ids import INSTANCES, PROPERTIES, TAG_LISTS, TAGS
from panoptic.panoptic_databases.data.writer import Create, Value

if TYPE_CHECKING:
    from panoptic.core.project.project import Project
    from panoptic.core.task.import_csv_task import ImportCsvTask

KEYS = ('id', 'path', 'content_id')
TYPES = ('text', 'number', 'tag', 'multi_tags', 'url', 'date', 'path', 'color', 'checkbox')
TAG_TYPES = ('tag', 'multi_tags')

#: cells read, compared and written at once: the memory an import uses does not grow with its number of columns
BATCH_CELLS = 25_000

# Why a row has nothing to write to
PATH_NOT_FOUND = 'path_not_found'         # no file has this path
CONTENT_NOT_FOUND = 'content_not_found'   # no content has this id
INVALID_ID = 'invalid_id'                 # not a whole number from 1
DELETED = 'deleted'                       # the instance is deleted
NO_CONTENT = 'no_content'                 # a new id, and nothing says of which content
DUPLICATE = 'duplicate'                   # a new id seen before, without another content
CONTENT_TWICE = 'content_twice'           # the new instance has this content already

csv.field_size_limit(2**31 - 1)   # the default refuses the cells over 128 KB

# A number as spreadsheets write it: 12, -1.5, 1e5, 12,5
_NUMBER = re.compile(r'[+-]?(\d+([.,]\d*)?|[.,]\d+)([eE][+-]?\d+)?')
# 1,234 is one thousand in some languages, one and a bit in others
_THOUSANDS = re.compile(r'[+-]?[1-9]\d{0,2},\d{3}')


class CsvImportError(ActionError, ValueError):
    """The file cannot be read, or not imported as asked. Nothing was written."""


# --- Cells

def _number(text: str) -> int | float:
    """A decimal comma is read when it can be nothing else; `1,234` and `1.234,5` are refused, not guessed."""
    text = text.strip()
    if not _NUMBER.fullmatch(text) or _THOUSANDS.fullmatch(text):
        raise ValueError(f'not a number: {text!r}')
    try:
        return int(text)
    except ValueError:
        return float(text.replace(',', '.'))


_PARSERS = {
    'number': _number,
    'color': int,
    'checkbox': lambda text: text.strip().lower() not in ('false', '0'),
    'date': str.strip,
    'tag': lambda text: [name] if (name := single_tag(text)) else None,
    'multi_tags': split_tags,
}


def _parse(dtype: str, text: str) -> tuple[Any, Any]:
    """`(the value as the project stores it, to compare; the value to write)`, None for an empty cell. Raises
    ValueError for a text the type refuses."""
    if not text.strip():
        return None, None
    value = _PARSERS.get(dtype, str)(text)
    if dtype in TAG_TYPES:
        return frozenset(value or ()) or None, value or None
    return codec.encode_value(dtype, value), value


def _rows(path: str) -> Iterator[list[str]]:
    with open(path, newline='', encoding='utf-8-sig') as f:
        reader = csv.reader(f, delimiter=';')
        next(reader, None)
        yield from reader


def _header(path: str) -> list[str]:
    try:
        with open(path, newline='', encoding='utf-8-sig') as f:
            return next(csv.reader(f, delimiter=';'), [])
    except (UnicodeDecodeError, csv.Error) as e:
        raise CsvImportError(f'Not a CSV file in UTF-8: {e}') from e


def _cell(row: list[str], column: int | None) -> str:
    return row[column] if column is not None and column < len(row) else ''


def _whole(text: str) -> int | None:
    text = text.strip()
    return int(text) if text.isascii() and text.isdigit() and 1 <= int(text) <= codec.INT64_MAX else None


# --- Rows

@dataclass
class _Paths:
    """The contents of the project by path; with `relative`, by any end of a path too, cut at a `/`."""
    exact: dict[str, int] = field(default_factory=dict)
    ends: dict[str, int] = field(default_factory=dict)

    @classmethod
    def read(cls, reader, relative: bool) -> _Paths:
        out = cls()
        files = reader.files()
        paths = reader.file_paths(files)
        for f in files:
            if not (path := paths[f['id']]):
                continue
            path = cls._plain(path)
            out.exact.setdefault(path, f['content_id'])
            if relative:
                parts = path.split('/')
                for i in range(1, len(parts)):
                    out.ends.setdefault('/'.join(parts[i:]), f['content_id'])
        return out

    @staticmethod
    def _plain(path: str) -> str:
        return path.replace('\\', '/').strip('/')

    def find(self, path: str) -> int | None:
        path = self._plain(path)
        return self.exact.get(path) or self.ends.get(path)


@dataclass
class _Rows:
    """What each row of the file writes to. 0: nothing."""
    instances: list[int]
    contents: list[int]
    created: dict[int, list[int]]     # new instance → its contents
    missing: list[list]               # [row, its key, the reason]


def _map_rows(reader, upload: Upload, relative: bool) -> _Rows:
    alive = set(reader.content_hashes())
    paths = _Paths.read(reader, relative) if 'path' in upload.places else None
    path_at, content_at = upload.places.get('path'), upload.places.get('content_id')
    first: dict[int, int] = {}
    if upload.key == 'id':
        first = {i: contents[0] if contents else 0 for i, contents in reader.instance_contents().lists().items()}
        first = {i['id']: first.get(i['id'], 0) for i in reader.instances()}
        used = data_queries.known(reader.conn, 'instances')
    out = _Rows([], [], {}, [])

    def content(row: list[str]) -> int | str:
        """The content a row names, or why it names none. Its id counts before its path."""
        if _cell(row, content_at).strip():
            found = _whole(_cell(row, content_at))
            return found if found in alive else CONTENT_NOT_FOUND
        if _cell(row, path_at).strip():
            return paths.find(_cell(row, path_at)) or PATH_NOT_FOUND
        return NO_CONTENT

    def target(row: list[str]) -> tuple[int, int] | str:
        """`(instance, content)`, or why there is none."""
        if upload.key == 'path':
            found = paths.find(row[0]) if row and row[0].strip() else None
            return (0, found) if found else PATH_NOT_FOUND
        n = _whole(_cell(row, 0))
        if n is None:
            return INVALID_ID
        if upload.key == 'content_id':
            return (0, n) if n in alive else CONTENT_NOT_FOUND
        if n in first:
            return n, first[n]
        if n in used:
            return DELETED
        found = content(row)
        if isinstance(found, str):
            return DUPLICATE if found == NO_CONTENT and n in out.created else found
        if found in out.created.get(n, ()):
            return CONTENT_TWICE
        out.created.setdefault(n, []).append(found)
        return n, found

    with closing(_rows(upload.path)) as rows:
        for k, row in enumerate(rows):
            found = target(row)
            if isinstance(found, str):
                out.missing.append([k, _cell(row, 0), found])
                found = (0, 0)
            out.instances.append(found[0])
            out.contents.append(found[1])
    return out


# --- Columns

@dataclass
class Column:
    id: int           # of the property, negative for a new one
    name: str
    dtype: str
    mode: str         # 'instance' or 'content'
    tag_list_id: int | None = None

    def view(self) -> dict:
        return {'id': self.id, 'name': self.name, 'dtype': self.dtype, 'mode': self.mode}


@dataclass
class _Seen:
    """What the rows already read say of a cell."""
    value: Any        # of the first of them
    stored: Any       # what the project has
    written: bool


class _Plan:
    """Compares the file with the project, part by part. For a cell that several rows give, the first value that is not
    the one of the project is written; a row that gives another value than the first is a conflict."""

    def __init__(self, columns: dict[int, Column], rows: _Rows, ignore_empty: bool):
        self.columns = columns
        self.rows = rows
        self.ignore_empty = ignore_empty
        self.written = self.cleared = self.failed = 0
        self.conflicts: list[list] = []   # [row, name of the column]
        self.updated: set[int] = set()    # the rows of the project that get a value, new ones left out
        self._seen: dict[int, dict[int, _Seen]] = {at: {} for at in columns}

    def parts(self, path: str) -> Iterator[tuple[int, list[list[str]]]]:
        """`(number of the first row, rows)`."""
        size, start = max(1, BATCH_CELLS // max(1, len(self.columns))), 0
        with closing(_rows(path)) as rows:
            while part := list(islice(rows, size)):
                yield start, part
                start += len(part)

    def compare(self, reader, tag_names: dict[int, str], start: int, part: list[list[str]]) -> list[tuple]:
        """The `(column, row of the project, value)` this part writes, None to clear."""
        out = []
        for at, column in self.columns.items():
            targets = self.rows.instances if column.mode == 'instance' else self.rows.contents
            cells = []
            for k, row in enumerate(part, start):
                if not targets[k]:
                    continue
                try:
                    value, given = _parse(column.dtype, _cell(row, at))
                except ValueError:
                    self.failed += 1
                    continue
                if value is not None or not self.ignore_empty:
                    cells.append((k, targets[k], value, given))
            seen = self._seen[at]
            stored = _stored(reader, column, tag_names, {t for _k, t, _v, _g in cells if t not in seen})
            for k, target, value, given in cells:
                cell = seen.get(target)
                if cell is None:
                    cell = seen[target] = _Seen(value, stored.get(target), False)
                elif value != cell.value:
                    self.conflicts.append([k, column.name])
                if cell.written or value == cell.stored:
                    continue
                cell.written = True
                self.written += value is not None
                self.cleared += value is None
                if self.rows.instances[k] not in self.rows.created:
                    self.updated.add(self.rows.instances[k] or target)
                out.append((column, target, given))
        return out

    def preview(self) -> dict:
        created = self.rows.created
        return {'updated': len(self.updated), 'created': len(created),
                'attached': sum(len(c) - 1 for c in created.values()),   # contents after the first of a new instance
                'written': self.written, 'cleared': self.cleared, 'failed': self.failed, 'conflicts': self.conflicts}


def _stored(reader, column: Column, tag_names: dict[int, str], ids: set[int]) -> dict[int, Any]:
    """The cells of the project, in the form of `_parse`."""
    if column.id < 0 or not ids:
        return {}
    cells = reader.load_column(column.id, rows=sorted(ids))
    values = cells.values
    if column.dtype in TAG_TYPES:
        values = [frozenset(tag_names.get(t) for t in (v if isinstance(v, (list, tuple)) else [v])) for v in values]
    return {i: v for i, v in zip(cells.ids, values) if v != ''}


# --- A file

class Upload:
    """A CSV file a user sent."""

    def __init__(self, project: Project, author: str | None, path: Path):
        self.project = project
        self.author = author
        self.path = str(path)
        self.name = path.name
        self.key: str | None = None
        self.places: dict[str, int] = {}        # the columns that name a content, the key included
        self.columns: dict[int, Column] = {}    # by place in the file

    def read_header(self) -> dict:
        """`{key, columns: {place: {id, name, dtype, mode}}, errors: {place: text}, ignored: {place: name}}`. The id
        of a new property is negative. A column of a property that only Panoptic or a plugin writes is ignored."""
        header = [name.strip() for name in _header(self.path)]
        self.key = header[0] if header and header[0] in KEYS else None
        errors: dict[int, str] = {}
        ignored: dict[int, str] = {}
        if self.key is None:
            errors[0] = f'The first column must be one of {", ".join(KEYS)}, and ";" separate the columns'
        else:
            self.places = {name: header.index(name) for name in ('path', 'content_id')
                           if name in header and (self.key in ('id', name))}
        with self.project.data.reader() as reader:
            known = list(reader.properties().values())
        for at, text in enumerate(header):
            if not at or not text or at in self.places.values():
                continue
            name, bracket, rest = text.partition('[')
            name, dtype = name.strip(), rest.split(']')[0]
            if any(p['name'] == name and p['writer'] and (not bracket or p['dtype'] == dtype) for p in known):
                ignored[at] = name
            elif not bracket:
                errors[at] = 'No type: a column is named "name[type]"'
            elif dtype not in TYPES:
                errors[at] = f'The type "{dtype}" cannot be imported'
            else:
                found = next((p for p in known if (p['name'], p['dtype']) == (name, dtype) and not p['writer']), None)
                if found and found['mode'] == 'instance' and self.key != 'id':
                    errors[at] = f'A property of the instances cannot be imported by {self.key}'
                elif found:
                    self.columns[at] = _column_of(found)
                else:
                    self.columns[at] = Column(-at, name, dtype, 'instance' if self.key == 'id' else 'content')
        return {'key': self.key or '', 'columns': {str(at): c.view() for at, c in self.columns.items()},
                'errors': errors, 'ignored': ignored}

    def chosen(self, exclude: list[int] | None, properties: dict[str, dict] | None) -> dict[int, Column]:
        """The columns to import, by place: not those of `exclude`, and where `properties` says, `{place: {id, name, dtype,
        mode}}`. For a property that exists, only the id counts."""
        if self.key is None:
            raise CsvImportError('This file has no valid key column')
        with self.project.data.reader() as reader:
            known = reader.properties()
        out = {}
        for at, column in self.columns.items():
            if at in (exclude or ()):
                continue
            column = Column(**{**column.view(), **((properties or {}).get(str(at)) or {}), 'tag_list_id': None})
            if column.id >= 0:
                if column.id not in known:
                    raise NotFoundError('property', [column.id])
                column = _column_of(known[column.id])
            if column.dtype not in TYPES or column.mode not in ('instance', 'content'):
                raise CsvImportError(f'{column.name}: a column cannot be imported as {column.dtype}, {column.mode}')
            if column.mode == 'instance' and self.key != 'id':
                raise CsvImportError(f'{column.name}: a property of the instances needs a file with ids')
            out[at] = column
        return out

    def check(self, relative: bool = False, ignore_empty: bool = False, exclude: list[int] | None = None,
              properties: dict[str, dict] | None = None) -> dict:
        """What an import would do: `{missing_rows: [[row, key, reason]], preview}` (`_Plan.preview`)."""
        columns = self.chosen(exclude, properties)
        with self.project.data.reader() as reader:
            rows = _map_rows(reader, self, relative)
            plan = _Plan(columns, rows, ignore_empty)
            names = {i: t['value'] for i, t in reader.tags().items()}
            for start, part in plan.parts(self.path):
                plan.compare(reader, names, start, part)
        return {'missing_rows': rows.missing, 'preview': plan.preview()}

    def import_task(self, relative: bool = False, ignore_empty: bool = False, exclude: list[int] | None = None,
                    properties: dict[str, dict] | None = None) -> ImportCsvTask:
        from panoptic.core.task.import_csv_task import ImportCsvTask
        return ImportCsvTask(self, self.chosen(exclude, properties), relative, ignore_empty)

    def write(self, columns: dict[int, Column], relative: bool, ignore_empty: bool) -> Iterator[tuple[int, int, int]]:
        """Import the file, all undone at once; gives `(rows done, all rows, cells refused)` after each part. An import
        stopped on the way keeps what it wrote."""
        data = self.project.data
        with write_group(self.author):
            with data.reader() as reader:
                rows = _map_rows(reader, self, relative)
                tags = {(t['list_id'], t['value']): i for i, t in reader.tags().items()}
            plan = _Plan(columns, rows, ignore_empty)
            created = [Create(INSTANCES, i, {'contents': contents}) for i, contents in rows.created.items()]
            for start in range(0, len(created), BATCH_CELLS):
                data.commit(IMPORT, created[start:start + BATCH_CELLS])
            # after the rows are mapped: a new property has nothing to compare with
            made = {at: c for at, c in columns.items() if c.id < 0}
            changes = [change for c in made.values() for change in self._new_property(c)]
            if changes:
                data.commit(IMPORT, changes)
            for start, part in plan.parts(self.path):
                with data.reader() as reader:
                    names = {i: name for (_list, name), i in tags.items()}
                    cells = plan.compare(reader, names, start, part)
                if cells:
                    data.commit(IMPORT, [*self._new_tags(cells, tags), *_values(cells, tags)])
                yield start + len(part), len(rows.contents), plan.failed

    def _new_property(self, column: Column) -> list:
        column.id, = self.project.data.reserve('properties')
        fields = {'name': column.name, 'dtype': column.dtype, 'mode': column.mode}
        if column.dtype not in TAG_TYPES:
            return [Create(PROPERTIES, column.id, fields)]
        column.tag_list_id, = self.project.data.reserve('tag_lists')
        return [Create(TAG_LISTS, column.tag_list_id, {'name': column.name}),
                Create(PROPERTIES, column.id, {**fields, 'tag_list_id': column.tag_list_id})]

    def _new_tags(self, cells: list[tuple], tags: dict[tuple[int, str], int]) -> list[Create]:
        """Those these cells name and their list does not have; `tags` gets their ids."""
        new = list(dict.fromkeys((c.tag_list_id, name) for c, _t, value in cells if c.dtype in TAG_TYPES
                                 for name in value or () if (c.tag_list_id, name) not in tags))
        if new:
            tags.update(zip(new, self.project.data.reserve('tags', len(new))))
        return [Create(TAGS, tags[key], {'list_id': key[0], 'value': key[1], 'color': randint(0, 11), 'parents': []})
                for key in new]

    def import_tags(self, property_id: int) -> dict:
        """Add the tags of the file (name; color; parents, no header) to a property, and set the parents of those it
        has already. The answer is that of any change of a user."""
        given: dict[str, tuple[str, str]] = {}
        try:
            with open(self.path, newline='', encoding='utf-8-sig') as f:
                for row in csv.reader(f, delimiter=';'):
                    if name := _cell(row, 0).strip():
                        given[name] = _cell(row, 1).strip(), _cell(row, 2)
        except (UnicodeDecodeError, csv.Error) as e:
            raise CsvImportError(f'Not a CSV file in UTF-8: {e}') from e
        if not given:
            raise CsvImportError('No tag in this file')
        with self.project.data.reader() as reader:
            prop = reader.property(property_id)
            if prop is None:
                raise NotFoundError('property', [property_id])
            ids = {t['value']: i for i, t in reader.tags().items() if t['list_id'] == prop['tag_list_id']}
        ids |= {name: -n for n, name in enumerate((n for n in given if n not in ids), start=1)}
        tags = []
        for name, (color, parents) in given.items():
            tag = {'id': ids[name], 'parents': [ids[p] for p in split_tags(parents) if p in ids]}
            if tag['id'] < 0:
                color = max(0, min(11, int(color))) if color.isascii() and color.isdigit() else randint(0, 11)
                tag |= {'property_id': property_id, 'value': name, 'color': color}
            tags.append(tag)
        return self.project.data.user_commit({'tags': tags}, self.author, source=IMPORT)

    def delete_file(self) -> None:
        """With the folder made for it."""
        path = Path(self.path)
        path.unlink(missing_ok=True)
        try:
            path.parent.rmdir()
        except OSError:
            pass


def _column_of(prop: dict) -> Column:
    return Column(prop['id'], prop['name'], prop['dtype'], prop['mode'], prop['tag_list_id'])


def _values(cells: list[tuple], tags: dict[tuple[int, str], int]) -> Iterator[Value]:
    for column, target, value in cells:
        if value is not None and column.dtype in TAG_TYPES:
            ids = list(dict.fromkeys(tags[column.tag_list_id, name] for name in value))
            value = ids[0] if column.dtype == 'tag' else ids
        yield Value(column.id, target, value)


class Uploads:
    """The CSV files the users sent, by upload id. A user can have several, from several tabs. A file goes with its
    import, or once `KEEP` newer ones came."""

    KEEP = 20

    def __init__(self, project: Project):
        self._project = project
        self._uploads: dict[str, Upload] = {}
        self._lock = threading.Lock()

    def add(self, user_id: str | None, file_name: str, content: bytes) -> dict:
        """Keep a file and read its header: `Upload.read_header` and its `upload_id`."""
        upload_id = uuid.uuid4().hex
        path = self._project.folder / 'imports' / upload_id / (Path(file_name).name or 'import.csv')
        path.parent.mkdir(parents=True)
        path.write_bytes(content)
        upload = Upload(self._project, user_id, path)
        try:
            header = upload.read_header()
        except BaseException:
            upload.delete_file()
            raise
        with self._lock:
            self._uploads[upload_id] = upload
            old = [self._uploads.pop(i) for i in list(self._uploads)[:-self.KEEP]]
        for u in old:
            u.delete_file()
        return {'upload_id': upload_id, **header}

    def get(self, upload_id: str, user_id: str | None) -> Upload:
        with self._lock:
            upload = self._uploads.get(upload_id)
        if upload is None or upload.author != user_id:
            raise NotFoundError('uploaded CSV', [upload_id])
        return upload

    def take(self, upload_id: str) -> None:
        """Forget an upload; what took it deletes its file."""
        with self._lock:
            self._uploads.pop(upload_id, None)
