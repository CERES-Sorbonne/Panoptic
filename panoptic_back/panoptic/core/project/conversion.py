"""Check a project folder before it opens, and bring its data DB to the current layout.

An older data.db (v2, v1 or the per-entity-log layout) is migrated by
`datadb.migrate.migrate_project`, which keeps the old file as ``data.db.backup-<timestamp>``
and writes a report next to it. `Project.start` runs it when the project opens, so such a
folder is listed as openable: its status is ``ok`` with the reason "migrated when opened".
`convert_project` runs the same migration on demand.

Statuses:

* ``ok``: the current layout, a new project (no or empty data.db), or a file the migration handles;
* ``incompatible``: a data.db this Panoptic does not know (an older layout, newer or foreign);
* ``missing``: the folder or its project.db is gone.

``outdated`` is not returned (the migration runs at open); the constant stays for the
front's contract.

A migrated data.db has its property and tag list ids moved off the reserved ids 1-1000
(`migrate_build.user_id`; project.db and plugin properties.json follow,
`migrate.move_project_ids`).
"""
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

import msgspec

from panoptic.core.databases.datadb.migrate import DATA_DB, MigrationError, migrate_project
from panoptic.core.databases.datadb.migrate_source import (
    KIND_CURRENT, KIND_EMPTY, MIGRATABLE, detect,
)

logger = logging.getLogger(__name__)

STATUS_OK = 'ok'
STATUS_OUTDATED = 'outdated'          # kept for the front; the migration now runs at open
STATUS_INCOMPATIBLE = 'incompatible'  # unknown / newer layout: cannot be opened
STATUS_MISSING = 'missing'            # folder or project.db is gone

MIGRATED_WHEN_OPENED = "data DB is migrated to the new layout when the project opens"

__all__ = ['STATUS_OK', 'STATUS_OUTDATED', 'STATUS_INCOMPATIBLE', 'STATUS_MISSING',
           'ProjectCompatibility', 'check_project', 'convert_project', 'MigrationError']


class ProjectCompatibility(msgspec.Struct):
    status: str
    reason: str | None = None


def check_project(folder: str | Path) -> ProjectCompatibility:
    """Classify a project folder without writing to it. Never raises."""
    folder = Path(folder)
    try:
        if not (folder / 'project.db').is_file():
            return ProjectCompatibility(STATUS_MISSING, f"{folder} has no project.db")
        data_path = folder / DATA_DB
        if not data_path.is_file():
            return ProjectCompatibility(STATUS_OK)
        kind, version = detect(data_path)
    except (OSError, sqlite3.Error) as exc:
        return ProjectCompatibility(STATUS_INCOMPATIBLE, f"cannot read the project: {exc}")
    if kind in (KIND_CURRENT, KIND_EMPTY):
        return ProjectCompatibility(STATUS_OK)
    if kind in MIGRATABLE:
        return ProjectCompatibility(STATUS_OK, MIGRATED_WHEN_OPENED)
    suffix = f" (version {version})" if version is not None else ""
    return ProjectCompatibility(STATUS_INCOMPATIBLE,
                                f"data DB layout is not known to this Panoptic{suffix}")


def convert_project(folder: str | Path) -> Path:
    """Migrate ``data.db`` to the current layout now. Returns the backup path. Raises `ValueError` when
    the folder needs no migration, `MigrationError` when it fails (the old file is untouched).

    The caller must make sure the project is not loaded.
    """
    folder = Path(folder)
    status = check_project(folder)
    if status.status != STATUS_OK or status.reason != MIGRATED_WHEN_OPENED:
        raise ValueError(f"{folder} does not need a conversion ({status.status})")
    report = migrate_project(folder)
    return folder / report.backup
