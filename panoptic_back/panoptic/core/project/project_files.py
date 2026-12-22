"""The files Panoptic writes in a project folder, and their deletion.

A project folder can also hold files of the user (its images, CSVs...): only names Panoptic gives
are deleted, and a folder only when nothing else is in it.
"""
from __future__ import annotations

import logging
import re
import shutil
from pathlib import Path

logger = logging.getLogger(__name__)

DATABASES = ('project.db', 'data.db', 'media.db', 'vectors.db')

# a database, its SQLite side files, its check stamp, and what a migration leaves next to it
_DB_FILE = re.compile(r'(project|data|media|vectors)\.db'
                      r'(-wal|-shm|-journal|\.sound'
                      r'|\.backup-[\d-]+(-wal|-shm|-journal)?'
                      r'|\.migrating(-wal|-shm|-journal)?'
                      r'|\.migration-[\d-]+\.json|\.migration\.lock)?')
_ATLAS_SHEET = re.compile(r'\d+_\d+\.png')
_UPLOAD_DIR = re.compile(r'[0-9a-f]{32}')       # one folder per uploaded CSV
_EXPORT_ENTRIES = {'data.csv', 'images.csv', 'images'}

# written by the file managers of the systems: they do not make a folder used
_SYSTEM_FILES = {'.ds_store', 'thumbs.db', 'desktop.ini'}


def held_databases(folder: str | Path) -> list[str]:
    """The project databases that are in the folder."""
    return [name for name in DATABASES if (Path(folder) / name).exists()]


def delete_project_files(folder: str | Path) -> bool:
    """Delete what Panoptic wrote in the folder of a closed project: databases, atlas sheets,
    uploads, exports, plugin data. Then the folder when it is empty. A file that cannot be deleted
    is logged and stays. Returns whether the folder is gone."""
    folder = Path(folder)
    if not folder.is_dir():
        return not folder.exists()
    delete_databases(folder)
    _delete_matching(folder / 'atlas', lambda p: _ATLAS_SHEET.fullmatch(p.name) and _is_file(p))
    _delete_matching(folder / 'dendro', lambda p: p.suffix == '.npz' and _is_file(p))
    _delete_matching(folder / 'imports', lambda p: _UPLOAD_DIR.fullmatch(p.name) and _is_dir(p))
    _delete_matching(folder / 'exports', _is_export)
    if _is_dir(folder / 'plugin_data'):
        _delete_tree(folder / 'plugin_data')
    return _delete_if_empty(folder)


def delete_databases(folder: str | Path) -> None:
    """Delete the project databases of the folder and the files that go with them."""
    for path in _entries(Path(folder)):
        if _DB_FILE.fullmatch(path.name) and _is_file(path):
            _delete_file(path)


def _is_export(path: Path) -> bool:
    """A folder with only what the exporter writes."""
    if not _is_dir(path):
        return False
    names = {p.name for p in _entries(path)}
    return {n for n in names if n.lower() not in _SYSTEM_FILES} <= _EXPORT_ENTRIES


def _delete_matching(folder: Path, owned) -> None:
    """Delete the entries of the folder that are `owned(path)`, then the folder when it is empty."""
    if not _is_dir(folder):
        return
    for path in _entries(folder):
        if owned(path):
            _delete_tree(path) if path.is_dir() else _delete_file(path)
    _delete_if_empty(folder)


def _delete_if_empty(folder: Path) -> bool:
    entries = _entries(folder)
    if any(p.name.lower() not in _SYSTEM_FILES for p in entries):
        return False
    for path in entries:
        _delete_file(path)
    try:
        folder.rmdir()
    except OSError as exc:
        logger.warning('%s could not be deleted: %s', folder, exc)
        return False
    return True


def _delete_file(path: Path) -> None:
    try:
        path.unlink()
    except OSError as exc:
        logger.warning('%s could not be deleted: %s', path, exc)


def _delete_tree(path: Path) -> None:
    try:
        shutil.rmtree(path)
    except OSError as exc:
        logger.warning('%s could not be deleted: %s', path, exc)


def _entries(folder: Path) -> list[Path]:
    try:
        return list(folder.iterdir())
    except OSError as exc:
        logger.warning('%s could not be read: %s', folder, exc)
        return []


# A link is never followed: what it points to is not Panoptic's.
def _is_file(path: Path) -> bool:
    return path.is_file() and not path.is_symlink()


def _is_dir(path: Path) -> bool:
    return path.is_dir() and not path.is_symlink()
