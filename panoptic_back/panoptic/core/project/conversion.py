"""Check a project folder before it opens, and bring its data DB to the current layout (5).

The app runs data.db layout 5 only (module names say layout 3). An older data.db (v2, v1 or the
per-entity-log layout) is migrated, and a layout 3 one upgraded in place, by
`layout3.migrate.migrate_project`, which keeps the old file as ``data.db.backup-<timestamp>``
and writes a report next to it. `Project.start` runs it when the project opens, so such a
folder is listed as openable: its status is ``ok`` with the reason "migrated when opened".
`convert_project` runs the same migration on demand.

Statuses:

* ``ok``: the current layout, a new project (no or empty data.db), or a file the migration handles;
* ``incompatible``: a data.db this Panoptic does not know (newer or foreign);
* ``missing``: the folder or its project.db is gone.

``outdated`` is no longer returned (the migration runs at open); the constant stays for the
front's contract.

Step 7 (reserved system ids): a v2, v1 or old data.db is migrated with its property and tag
list ids moved off the reserved ids 1-1000 (`migrate_build.user_id`; project.db and plugin
properties.json follow, `migrate.move_project_ids`). A layout 3 data.db is still refused
(``incompatible``, `MIGRATION_DEFERRED`): its upgrade does not move ids yet.
"""
from __future__ import annotations

import logging
import sqlite3
from pathlib import Path

import msgspec

from panoptic.core.databases.layout3.migrate import DATA_DB, MigrationError, migrate_project
from panoptic.core.databases.layout3.migrate_source import (
    KIND_EMPTY, KIND_LAYOUT3, KIND_LAYOUT3_V3, MIGRATABLE, detect,
)

logger = logging.getLogger(__name__)

STATUS_OK = 'ok'
STATUS_OUTDATED = 'outdated'          # kept for the front; the migration now runs at open
STATUS_INCOMPATIBLE = 'incompatible'  # unknown / newer layout: cannot be opened
STATUS_MISSING = 'missing'            # folder or project.db is gone

MIGRATION_DEFERRED = "migration to layout 5 not available yet"


def assert_migration_available(folder) -> None:
    """Refuse a layout 3 data.db: its upgrade does not move ids off the reserved ones yet
   . A v2, v1 or older file is migrated (its ids are moved, `migrate_build.user_id`)."""
    data = Path(folder) / DATA_DB
    if data.is_file() and detect(data)[0] == KIND_LAYOUT3_V3:
        raise MigrationError(f"{folder}: this project's data.db is layout 3; {MIGRATION_DEFERRED}")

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
    if kind in (KIND_LAYOUT3, KIND_EMPTY):
        return ProjectCompatibility(STATUS_OK)
    if kind == KIND_LAYOUT3_V3:
        return ProjectCompatibility(STATUS_INCOMPATIBLE,
                                    f"data DB is layout 3: {MIGRATION_DEFERRED}")
    if kind in MIGRATABLE:
        return ProjectCompatibility(STATUS_OK, MIGRATED_WHEN_OPENED)
    suffix = f" (version {version})" if version is not None else ""
    return ProjectCompatibility(STATUS_INCOMPATIBLE,
                                f"data DB layout is not known to this Panoptic{suffix}")


def convert_project(folder: str | Path) -> Path:
    """Migrate ``data.db`` to layout 3 now. Returns the backup path. Raises `ValueError` when
    the folder needs no migration, `MigrationError` when it fails (the old file is untouched).

    The caller must make sure the project is not loaded.
    """
    folder = Path(folder)
    if Path(folder, DATA_DB).is_file() and detect(Path(folder, DATA_DB))[0] in MIGRATABLE:
        assert_migration_available(folder)
    status = check_project(folder)
    if status.status != STATUS_OK or status.reason != MIGRATED_WHEN_OPENED:
        raise ValueError(f"{folder} does not need a conversion ({status.status})")
    report = migrate_project(folder)
    return folder / report.backup
