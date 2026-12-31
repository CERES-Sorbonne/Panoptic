"""The export of a project: a CSV file of values and copies of the images, which `core/importer` reads back."""
from __future__ import annotations

import csv
import datetime
import json
import os
import re
import shutil
import unicodedata
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Callable

from panoptic.core.actions.progress import ProgressReporter
from panoptic.core.actions.results import ActionError
from panoptic.core.importer.tag_cells import join_tags
from panoptic.panoptic_databases.data import codec

if TYPE_CHECKING:
    from panoptic.core.project.project import Project

LEVELS = ('instance', 'content')
KEYS = ('id', 'path', 'local_path')
#: rows read and written at once
PART = 100_000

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
    def __init__(self, project: Project):
        self.project = project

    def export(self, name: str | None = None, level: str = 'instance', ids: list[int] | None = None,
               properties: list[int] | None = None, copy_images: bool = False, key: str = 'id',
               content_id_column: bool = False, progress: ProgressReporter | None = None) -> ExportResult:
        """Write `data.csv`, the values of `properties`, and with `copy_images` the images in `images/`, whose
        `images.csv` gives the name of each copy, or why there is none.

        A row is an instance or a content, all of them or those of `ids`. The value of a property of the contents is, for
        an instance, that of its first content. For an instance, `key` is its id, or the full path or the `folder/name` of its first
        content, and `content_id_column` adds the id of this content. The key of a content is its id; the properties of
        the instances are then left out.

        The export is a new folder `exports/<name>` of the project, the date without a name. When it exists, the new one is
        `<name>_2`: a folder is never replaced. An export that stops or fails leaves no folder."""
        if level not in LEVELS:
            raise ExportError(f'Unknown export level {level!r}')
        if key not in KEYS:
            raise ExportError(f'Unknown export key {key!r}')
        folder = _new_folder(os.path.join(self.project.folder, 'exports'), _export_name(name))
        progress = progress or ProgressReporter()
        try:
            if properties:
                progress.plan('export_csv')
            if copy_images:
                progress.plan('export_images')
            id_name = 'id' if level == 'instance' else 'content_id'
            with self.project.data.reader() as reader:
                rows = _rows(reader, level, ids)
                if properties:
                    self._write_csv(reader, os.path.join(folder, 'data.csv'), level, rows, properties,
                                    key if level == 'instance' else id_name, content_id_column, progress)
                paths = _paths(reader, [c for _i, c in rows]) if copy_images else {}
            missing = 0
            if copy_images:
                missing = _ImageCopier(folder).run(id_name, [(i, paths.get(c)) for i, c in rows], progress)
        except BaseException:   # a stop raises outside Exception (`TaskCancelled`)
            shutil.rmtree(folder, ignore_errors=True)
            raise
        return ExportResult(folder, missing)

    @staticmethod
    def _write_csv(reader, path: str, level: str, rows: list[tuple[int, int | None]], property_ids: list[int],
                   key: str, content_id_column: bool, progress: ProgressReporter) -> None:
        known = reader.properties()
        columns = [known[p] for p in property_ids
                   if p in known and (level == 'instance' or known[p]['mode'] == 'content')]
        tags = {i: t['value'] for i, t in reader.tags().items()}
        with_content = content_id_column and level == 'instance'
        step = progress.step('export_csv', total=len(rows))
        with open(path, 'w', encoding='utf-8', newline='') as f:
            out = csv.writer(f, delimiter=';', lineterminator='\n')
            out.writerow([key, *(['content_id'] if with_content else []),
                          *(f"{p['name']}[{p['dtype']}]" for p in columns)])
            for start in range(0, len(rows), PART):
                part = rows[start:start + PART]
                contents = [c for _i, c in part]
                keys = [i for i, _c in part]
                if key in ('path', 'local_path'):
                    names = _paths(reader, contents, local=key == 'local_path')
                    keys = [names.get(c, '') for c in contents]
                cells: list[list] = [keys]
                if with_content:
                    cells.append(contents)
                for prop in columns:
                    targets = contents if prop['mode'] == 'content' else [i for i, _c in part]
                    column = reader.load_column(prop['id'], rows=list({t for t in targets if t is not None}))
                    text = _text_of(prop['dtype'], tags)
                    values = {i: text(v) for i, v in zip(column.ids, column.values) if v is not None}
                    cells.append([values.get(t, '') for t in targets])
                    progress.check()
                out.writerows(zip(*cells))
                step.advance(len(part))


def _rows(reader, level: str, ids: list[int] | None) -> list[tuple[int, int | None]]:
    """`(row, its first content)`, in the order of `ids`; an unknown id is left out."""
    if level == 'instance':
        found = {i['id']: i['contents'][0] if i['contents'] else None for i in reader.instances(ids=ids)}
    else:
        zones = {r['id'] for r in reader.subcontents(ids=ids)}
        found = {i: i for i in reader.content_hashes(ids) if i not in zones}
    return [(i, found[i]) for i in (found if ids is None else dict.fromkeys(ids)) if i in found]


def _paths(reader, content_ids: list[int | None], local: bool = False) -> dict[int, str]:
    """Content → the path of one of its files, one that is on this computer if there is one; with `local`,
    `folder/name`. For a subcontent, that of its image."""
    ids = list({c for c in content_ids if c is not None})
    parents = {r['id']: r['parent_id'] for r in reader.subcontents(ids=ids)}
    files = reader.files(content_ids=list({parents.get(c, c) for c in ids}))
    folders, paths = reader.folders(), reader.file_paths(files)
    out: dict[int, str] = {}
    chosen_exists: dict[int, bool] = {}
    for f in files:
        path, content = paths[f['id']], f['content_id']
        if path is None or chosen_exists.get(content):
            continue
        exists = os.path.isfile(path)
        if exists or content not in out:
            chosen_exists[content] = exists
            out[content] = f"{folders[f['folder_id']]['name']}/{os.path.basename(f['name'])}" if local else path
    return {c: out[parents.get(c, c)] for c in ids if parents.get(c, c) in out}


def _text_of(dtype: str, tags: dict[int, str]) -> Callable[[Any], str]:
    """How a stored value of this type is written in a cell."""
    if dtype == codec.TAG:
        return lambda v: join_tags([tags[v]] if v in tags else [])
    if dtype == codec.MULTI_TAGS:
        return lambda v: join_tags(tags[t] for t in v if t in tags)
    if dtype == codec.CHECKBOX:
        return lambda v: 'true' if v else 'false'
    if dtype == codec.DATE:
        return lambda v: codec.format_date(v) or ''
    if dtype in (codec.WEIGHTED_MULTI_TAGS, codec.ZONES):
        return lambda v: json.dumps(v, ensure_ascii=False)
    return str


# --- Export folder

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


# --- Image files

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
