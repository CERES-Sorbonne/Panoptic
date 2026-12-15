"""Migration of a project's data.db to the current layout, 5 (layout3_plan.md step 6, D12;
opti/sql-changes.md step 4).

Entry points (called by `Project.start`, `conversion.py` and the legacy flow):

- `needs_migration(folder) -> bool`: the folder's data.db is a v2, v1 or old per-entity file.
- `migrate_project(folder) -> MigrationReport`: migrate it in place, safely.
- `migrate_file(src, dst) -> MigrationReport`: the migration itself, from one file to a new
  one, with its checks (tests and tools).

`migrate_project` keeps the original as `data.db.backup-<ts>` (SQLite backup API, WAL
included, the convention of `conversion.py`), builds the new file as `data.db.migrating`,
checks it, writes the report `data.db.migration-<ts>.json`, then swaps it in with one
`os.replace`. A crash leaves either the old file or the finished new one: the old file is
not touched before the swap (only its WAL is folded into it and it leaves WAL mode, which
does not change its content, so that no stale `-wal` lies next to the new file; this also
refuses a file another process still has open). project.db and media.db are not
changed (D3); project.db's id registry is read, read-only, to set `sqlite_sequence` (D14).

How older projects reach layout 3, end to end:

1. A 0.x project goes through the vendored legacy migrator (`panoptic/migration`, driven by
   `core/panoptic/legacy_migration.py`), which writes a new project folder with a v2 data.db
   (genesis rows under commit 0, no commits). The migrator is not changed.
2. A per-entity-log data.db (`conversion.py`'s "outdated" case) is read here directly: its
   alive result rows become genesis rows, as `conversion.py` read them. The old rebuild
   through the v2 writer is gone.
3. A layout 3 file (`user_version` 3, the first Python port) is upgraded in place to layout 5
   by `upgrade.upgrade_project`, which `migrate_project` calls for it (same backup and report).
4. Any v2 or v1 file, including the output of 1, goes through `migrate_project`. Step 7 calls
   `needs_migration` / `migrate_project` where the project is checked before it loads (and
   after `run_pipeline` in the legacy flow), so a project is migrated once, before the first
   open by the layout 3 app.
"""
import json
import logging
import os
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from panoptic.core.databases.layout3.migrate_build import Builder, MigrationError, MigrationReport
from panoptic.core.databases.layout3.migrate_check import check_replay, check_state
from panoptic.core.databases.layout3.migrate_source import (
    KIND_LAYOUT3, KIND_LAYOUT3_V3, MIGRATABLE, detect, open_readonly, read_source,
)
from panoptic.core.databases.layout3.schema import LAYOUT_VERSION, open_data_db

__all__ = ['needs_migration', 'migrate_project', 'migrate_file', 'MigrationError',
           'MigrationReport', 'DATA_DB']

logger = logging.getLogger(__name__)

DATA_DB = 'data.db'
_COUNTED_V2 = ('commits', 'entity_log', 'file_sources', 'folders', 'files', 'instances',
               'properties', 'property_groups', 'tags', 'instance_values', 'sha1_values',
               'file_values', 'instance_tag_values', 'sha1_tag_values')
_COUNTED_L3 = ('commits', 'entity_log', 'file_sources', 'folders', 'file_paths', 'instances', 'files',
               'properties', 'property_groups', 'tags', 'tag_lists', 'instance_values',
               'file_values', 'instance_tag_values', 'file_tag_values')


def needs_migration(folder) -> bool:
    """True when the folder's data.db is a file this module migrates (v2, v1, old layout) or
    upgrades (layout 3). A missing data.db (a new project) or a current one needs nothing."""
    path = Path(folder) / DATA_DB
    if not path.is_file():
        return False
    kind, _version = detect(path)
    return kind in MIGRATABLE


def read_registry(project_db) -> dict:
    """project.db's id registry, read-only: table → the last id it handed out (its stored value
    is the next one). Empty when there is no readable project.db."""
    path = Path(project_db) if project_db is not None else None
    if path is None or not path.is_file() or path.stat().st_size == 0:
        return {}
    try:
        conn = open_readonly(path)
    except sqlite3.Error:
        return {}
    try:
        out = {}
        for key, value in conn.execute("SELECT key, value FROM id_registry"):
            try:
                out[key] = int(json.loads(value) if isinstance(value, str) else value) - 1
            except (TypeError, ValueError):
                continue
        return out
    except sqlite3.Error:
        return {}
    finally:
        conn.close()


def _counts(conn, tables) -> dict:
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    return {t: conn.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tables if t in have}


def _file_size(path: Path) -> int:
    return sum(p.stat().st_size for p in (path, Path(f"{path}-wal")) if p.exists())


def migrate_file(src, dst, *, project_db=None, stat_files: bool = True,
                 report: MigrationReport | None = None) -> MigrationReport:
    """Migrate the data.db `src` (read-only) into the new file `dst` (must not exist), then
    check it. Raises `MigrationError` (or `SourceError`); `dst` is then left as it is, for the
    caller to remove."""
    src, dst = Path(src), Path(dst)
    if dst.exists():
        raise MigrationError(f"{dst} already exists")
    report = report or MigrationReport()
    started = time.perf_counter()
    report.source = str(src)
    report.started_at = datetime.now().astimezone().isoformat(timespec='seconds')
    report.size_before = _file_size(src)
    source = read_source(src)
    try:
        report.source_kind, report.source_version = source.kind, source.version
        report.notes.extend(source.notes)
        report.counts_before = _counts(source.conn, _COUNTED_V2)
        conn = open_data_db(dst, sets=False)   # the builder creates them last
        try:
            builder = Builder(source, conn, report,
                              registry=read_registry(project_db), stat_files=stat_files)
            builder.run()
            report.verification['replay'] = check_replay(conn)
            report.verification['state'] = check_state(builder)
            report.counts_after = _counts(conn, _COUNTED_L3)
            conn.execute("PRAGMA optimize")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()
    finally:
        source.close()
    report.size_after = _file_size(dst)
    report.seconds = time.perf_counter() - started
    return report


def _remove_db(path: Path) -> None:
    for suffix in ('', '-wal', '-shm', '-journal'):
        p = Path(f"{path}{suffix}")
        if p.exists():
            p.unlink()


def _backup(src: Path, dst: Path) -> None:
    """A complete, self-contained copy (WAL content included) in rollback-journal mode."""
    s = open_readonly(src)
    try:
        d = sqlite3.connect(str(dst))
        try:
            s.backup(d)
            d.execute("PRAGMA journal_mode = DELETE")
        finally:
            d.close()
    finally:
        s.close()


def _checkpoint_away(path: Path) -> None:
    """Fold the old file's WAL into it and leave WAL mode, so that no stale `-wal` is applied
    to the new file after the swap. The content does not change. Leaving WAL mode needs the
    only connection to the file, so this also refuses a file another process has open."""
    conn = sqlite3.connect(str(path), timeout=1)
    try:
        mode = conn.execute("PRAGMA journal_mode = DELETE").fetchone()[0]
    except sqlite3.OperationalError as exc:
        raise MigrationError(f"{path} is in use by another process ({exc})") from exc
    finally:
        conn.close()
    if str(mode).lower() != 'delete':
        raise MigrationError(f"{path} could not leave journal mode {mode}")
    for suffix in ('-wal', '-shm'):
        p = Path(f"{path}{suffix}")
        if p.exists():
            if suffix == '-wal' and p.stat().st_size > 0:
                raise MigrationError(f"{path} is in use by another process (its WAL is not empty)")
            p.unlink()


def backup_paths(folder: Path) -> tuple[Path, Path]:
    """A free `data.db.backup-<ts>` name in the folder and its report's path."""
    stamp = datetime.now().strftime('%Y%m%d-%H%M%S')
    backup = folder / f"{DATA_DB}.backup-{stamp}"
    n = 2
    while backup.exists():
        backup = folder / f"{DATA_DB}.backup-{stamp}-{n}"
        n += 1
    return backup, folder / f"{backup.name.replace('.backup-', '.migration-')}.json"


def write_report(path: Path, report: MigrationReport) -> None:
    path.write_text(json.dumps(report.to_json(), indent=1, ensure_ascii=False, default=str) + '\n')


def migrate_project(folder, *, stat_files: bool = True) -> MigrationReport:
    """Migrate the folder's data.db to layout 3, in place. The caller makes sure the project is
    not loaded. Returns the report (also written next to the backup). Raises `MigrationError`
    with the old data.db untouched."""
    folder = Path(folder)
    data = folder / DATA_DB
    if not data.is_file():
        raise MigrationError(f"{folder} has no {DATA_DB}")
    kind, version = detect(data)
    if kind == KIND_LAYOUT3:
        raise MigrationError(f"{data} is already layout {LAYOUT_VERSION}")
    if kind not in MIGRATABLE:
        raise MigrationError(f"{data} cannot be migrated ({kind}, version {version})")
    if kind == KIND_LAYOUT3_V3:
        # a layout 3 file is upgraded in place, in one transaction
        from panoptic.core.databases.layout3.upgrade import upgrade_project
        return upgrade_project(folder)

    backup, report_path = backup_paths(folder)
    tmp = folder / f"{DATA_DB}.migrating"
    _remove_db(tmp)

    report = MigrationReport(backup=backup.name)
    _backup(data, backup)
    try:
        # read from the backup: the migrated data is exactly what the backup holds
        migrate_file(backup, tmp, project_db=folder / 'project.db', stat_files=stat_files,
                     report=report)
        report.source = str(data)
        report.size_before = _file_size(data)
        write_report(report_path, report)
        _checkpoint_away(data)
        os.replace(tmp, data)
    except BaseException:
        # the old data.db is untouched: drop what this attempt made
        _remove_db(tmp)
        _remove_db(backup)
        report_path.unlink(missing_ok=True)
        raise
    logger.info("migrated %s to layout 3 in %.1f s (backup %s)", data, report.seconds, backup.name)
    return report
