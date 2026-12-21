"""Migration of an older Panoptic project's data DB to the current layout.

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
changed; project.db's id registry is read, read-only, to set `sqlite_sequence`.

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
_COUNTED_L3 = ('commits', 'entity_log', 'file_sources', 'folders', 'files', 'instances', 'contents',
               'properties', 'property_groups', 'tags', 'tag_lists', 'instance_values',
               'content_values', 'instance_tag_values', 'content_tag_values')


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
    from panoptic.core.databases.layout3.reader import live_count
    have = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type IN ('table', 'view')")}
    fast = {r[0][:-5] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index' AND name LIKE '%\\_dead' ESCAPE '\\'")}
    def count(t):   # a layout 8 table has dead rows; a v2 one has no `deleted`
        if t in fast and t in ('contents', 'files', 'instances', 'tags'):
            return live_count(conn, t)
        live = " WHERE deleted = 0" if any(r[1] == 'deleted' for r in conn.execute(f"PRAGMA table_info({t})")) else ""
        return conn.execute(f"SELECT COUNT(*) FROM {t}{live}").fetchone()[0]
    return {t: count(t) for t in tables if t in have}


def _file_size(path: Path) -> int:
    return sum(p.stat().st_size for p in (path, Path(f"{path}-wal")) if p.exists())


def migrate_file(src, dst, *, project_db=None, stat_files: bool = True,
                 report: MigrationReport | None = None, progress=None) -> MigrationReport:
    """Migrate the data.db `src` (read-only) into the new file `dst` (must not exist), then
    check it. Raises `MigrationError` (or `SourceError`); `dst` is then left as it is, for the
    caller to remove. `progress(detail, fraction)` is told each phase."""
    progress = progress or _no_progress
    src, dst = Path(src), Path(dst)
    if dst.exists():
        raise MigrationError(f"{dst} already exists")
    report = report or MigrationReport()
    started = time.perf_counter()
    report.source = str(src)
    report.started_at = datetime.now().astimezone().isoformat(timespec='seconds')
    report.size_before = _file_size(src)
    progress('read', None)
    source = read_source(src)
    try:
        report.source_kind, report.source_version = source.kind, source.version
        report.notes.extend(source.notes)
        report.counts_before = _counts(source.conn, _COUNTED_V2)
        conn = open_data_db(dst)   # with its system rows: v2 ids move off the reserved ones
        try:
            builder = Builder(source, conn, report,
                              registry=read_registry(project_db), stat_files=stat_files,
                              progress=progress)
            builder.run()
            progress('verify', None)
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


def _no_progress(detail=None, fraction=None) -> None:
    pass


def _backup(src: Path, dst: Path, progress=None) -> None:
    """A complete, self-contained copy (WAL content included) in rollback-journal mode.
    `progress('backup', fraction)` follows the copy."""
    progress = progress or _no_progress
    progress('backup', 0.0)
    s = open_readonly(src)
    try:
        d = sqlite3.connect(str(dst))
        try:
            s.backup(d, pages=4096,
                     progress=lambda _st, remaining, total:
                         progress('backup', 1 - remaining / total if total else None))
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


# Where the project's other files hold property ids (the front's tab state, its saved
# defaults, a plugin's properties.json): fields holding one id, lists of ids, maps keyed by id.
_ID_FIELDS = frozenset({'propertyId', 'timePropertyId', 'paintPropertyId'})
_ID_LISTS = frozenset({'groupBy', 'sortBy'})
_ID_KEYED = frozenset({'visibleProperties', 'propertyOptions', 'properties'})
_ID_KEYED_IN = {'options': frozenset({'sortState', 'groupState'})}


def move_ids_in_json(value, ids: dict, parent: str | None = None):
    """`value` (parsed JSON) with every property id it holds replaced by `ids[old]`. An id
    `ids` does not know is kept."""
    def one(v):
        return ids.get(v, v) if isinstance(v, int) and not isinstance(v, bool) else v

    def key(k):
        return str(ids.get(int(k), int(k))) if isinstance(k, str) and k.isdigit() else k

    if isinstance(value, list):
        return [move_ids_in_json(v, ids, parent) for v in value]
    if not isinstance(value, dict):
        return value
    out = {}
    for k, v in value.items():
        if k in _ID_FIELDS:
            out[k] = one(v)
        elif k in _ID_LISTS and isinstance(v, list):
            out[k] = [one(x) for x in v]
        elif isinstance(v, dict) and (k in _ID_KEYED or parent in _ID_KEYED_IN.get(k, ())):
            out[k] = {key(kk): move_ids_in_json(vv, ids, kk) for kk, vv in v.items()}
        else:
            out[k] = move_ids_in_json(v, ids, k)
    return out


def move_project_ids(folder: Path, ids: dict, stamp: str) -> list[str]:
    """Give project.db (tab states, user defaults) and each `plugin_data/*/properties.json`
    the new property ids of a migrated data.db. Each changed file is first copied to
    `<name>.backup-<stamp>`. Returns the files changed."""
    ids = {int(k): v for k, v in ids.items() if int(k) != v}
    moved = []
    if not ids:
        return moved
    project_db = folder / 'project.db'
    if project_db.is_file():
        conn = sqlite3.connect(str(project_db), isolation_level=None, timeout=5)
        try:
            tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            updates = []
            for table, key_cols, col in (('tab_data', ('id',), 'state'),
                                         ('user_defaults', ('user_id', 'key'), 'data')):
                if table not in tables:
                    continue
                for row in conn.execute(f"SELECT {', '.join(key_cols)}, {col} FROM {table}"):
                    *keys, text = row
                    try:
                        data = json.loads(text)
                    except (TypeError, ValueError):
                        continue
                    new = move_ids_in_json(data, ids)
                    if new != data:
                        where = ' AND '.join(f"{c} = ?" for c in key_cols)
                        updates.append((f"UPDATE {table} SET {col} = ? WHERE {where}",
                                        (json.dumps(new, ensure_ascii=False), *keys)))
            if updates:
                _backup(project_db, folder / f"project.db.backup-{stamp}")
                conn.execute("BEGIN IMMEDIATE")
                for sql, args in updates:
                    conn.execute(sql, args)
                conn.execute("COMMIT")
                moved.append('project.db')
        finally:
            conn.close()
    for path in sorted((folder / 'plugin_data').glob('*/properties.json')):
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(data, dict) or not isinstance(data.get('properties'), dict):
            continue
        # {"properties": {name: id}, ...}: the plugin adopts these ids once
        new = {**data, 'properties': {k: ids.get(v, v) if isinstance(v, int) else v
                                      for k, v in data['properties'].items()}}
        if new != data:
            path.with_name(f"properties.json.backup-{stamp}").write_text(path.read_text())
            path.write_text(json.dumps(new, ensure_ascii=False))
            moved.append(str(path.relative_to(folder)))
    return moved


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


LOCK = f"{DATA_DB}.migration.lock"


def migrate_project(folder, *, stat_files: bool = True, progress=None) -> MigrationReport:
    """Migrate the folder's data.db to layout 3, in place. The caller makes sure the project is
    not loaded. Returns the report (also written next to the backup). Raises `MigrationError`
    with the old data.db untouched, also when another migration of the folder is running (a
    lock on `data.db.migration.lock`: two at once would each copy the file and delete the
    other's work). `progress(detail, fraction)` is told each phase."""
    folder = Path(folder)
    lock = open(folder / LOCK, 'a+b')
    try:
        if not _try_lock(lock):
            raise MigrationError(f"{folder}: a migration of this project is already running")
        return _migrate_project(folder, stat_files, progress or _no_progress)
    finally:
        lock.close()   # releases the lock; the empty file stays (deleting it could race)


def _try_lock(f) -> bool:
    """An exclusive, non-blocking lock on the open file `f`, held until it is closed (also
    when the process dies)."""
    try:
        import fcntl
    except ImportError:   # Windows
        import msvcrt
        try:
            f.seek(0)
            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            return True
        except OSError:
            return False
    try:
        fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def _migrate_project(folder: Path, stat_files: bool, progress) -> MigrationReport:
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
        return upgrade_project(folder, progress=progress)

    backup, report_path = backup_paths(folder)
    tmp = folder / f"{DATA_DB}.migrating"
    _remove_db(tmp)

    report = MigrationReport(backup=backup.name)
    _backup(data, backup, progress)
    try:
        # read from the backup: the migrated data is exactly what the backup holds
        migrate_file(backup, tmp, project_db=folder / 'project.db', stat_files=stat_files,
                     report=report, progress=progress)
        progress('replace', None)
        report.source = str(data)
        report.size_before = _file_size(data)
        _checkpoint_away(data)
        os.replace(tmp, data)
        # data.db is the new one: the project's other files follow its property ids
        report.moved_files = move_project_ids(folder, report.property_ids, backup.name.split('.backup-')[1])
        write_report(report_path, report)
    except BaseException:
        # the old data.db is untouched: drop what this attempt made
        _remove_db(tmp)
        _remove_db(backup)
        report_path.unlink(missing_ok=True)
        raise
    logger.info("migrated %s to layout 3 in %.1f s (backup %s)", data, report.seconds, backup.name)
    return report
