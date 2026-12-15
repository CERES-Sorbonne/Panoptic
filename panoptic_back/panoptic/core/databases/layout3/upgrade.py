"""Upgrade of a layout 3 data.db (`user_version` 3) to the current layout (6), in place.

Layout 3 files were written by the first Python port (one image per instance, box tables).
`upgrade_project(folder)` (called by `migrate.migrate_project` for such a file) keeps a backup
`data.db.backup-<ts>` and writes a report `data.db.migration-<ts>.json`, like the v2 migration,
then runs `upgrade_file` on data.db itself. Everything is one transaction, checked before its
COMMIT: on any failure the file is left as it was (and the backup and report are removed).

The steps (opti/sql-changes.md §3 step 4):

1. Refuse a file with any box: a row in `boxes`, `box_values` or `box_tag_values`, a log row of
   their table ids (6, 7, 8 had the box meaning) or a property with dtype or mode 'box'.
2. Drop the box tables (their indexes go with them) and the tombstones of table ids 6, 7, 8.
3. `instances(id, key, image_id, file_id, sequence)` becomes `instances(id, key, sequence)` plus
   one `instance_images` row (position 0) per instance with an image. Ids, sequences and the
   AUTOINCREMENT counter are kept.
4. The instance log rows: `image_id` / `file_id` in `changes` become `images` =
   `[[image_id, file_id]]` (`[]` without an image). A row that set only one of the two (a
   partial update) gets the other from the instance's state before it: the fold of its earlier
   rows of active commits, the state layout 3 applied that row on. A row with neither keeps no
   `images` key.
5. `weight REAL` on the three tag tables; the subimage tables with their indexes.
6. The three set properties and their tag lists, under commit 0 with one new sequence
   (`schema.create_set_properties`), with ids above every property / tag list id ever used.
7. The rename of layout 5 to 6 (`schema._rename_5_to_6`: images → files, files →
   file_paths…): steps 1–6 build layout 5 under its old names, with the layout 5 DDL below.
8. `user_version = 6`, then the checks: the schema equals a new file's (`schema_signature`)
   and the result tables are a replay of the log (`migrate_check.check_replay`).
"""
import json
import logging
import re
import sqlite3
import time
from datetime import datetime
from pathlib import Path

from panoptic.core.databases.layout3.migrate import (
    DATA_DB, _backup, _counts, _file_size, _remove_db, backup_paths, write_report,
)
from panoptic.core.databases.layout3.migrate_build import MigrationError, MigrationReport
from panoptic.core.databases.layout3.migrate_check import check_replay
from panoptic.core.databases.layout3.migrate_source import KIND_LAYOUT3_V3, detect
from panoptic.core.databases.layout3.schema import (
    CONNECTION_PRAGMAS, DDL, LAYOUT_VERSION, _rename_5_to_6, check_sqlite_version, create_set_properties,
    ddl_statements,
)
from panoptic.core.databases.layout3.table_ids import (
    INSTANCES, OP_CREATE, OP_DELETE, PROPERTIES, SUBIMAGE_TAG_VALUES, SUBIMAGE_VALUES, SUBIMAGES,
    TAG_LISTS,
)

__all__ = ['upgrade_project', 'upgrade_file', 'schema_signature', 'SOURCE_VERSION']

logger = logging.getLogger(__name__)

SOURCE_VERSION = 3
BOX_TABLES = ('boxes', 'box_values', 'box_tag_values')
BOX_TABLE_IDS = (SUBIMAGE_VALUES, SUBIMAGE_TAG_VALUES, SUBIMAGES)   # 6, 7, 8 meant boxes in layout 3
TAG_TABLES = ('image_tag_values', 'instance_tag_values')            # subimage_tag_values is new
NEW_TABLES = ('subimages', 'subimage_values', 'subimage_tag_values')
_COUNTED_AFTER = ('commits', 'entity_log', 'instances', 'instance_files', 'files', 'properties',
                  'tag_lists', 'tags', 'tombstones')
_COUNTED = ('commits', 'entity_log', 'instances', 'instance_images', 'images', 'properties',
            'tag_lists', 'tags', 'tombstones', *BOX_TABLES)

_CREATE_TABLE = re.compile(r'CREATE TABLE (\w+)')
_CREATE_INDEX = re.compile(r'CREATE\s+(?:UNIQUE\s+)?INDEX\s+\w+\s+ON\s+(\w+)')


def upgrade_project(folder) -> MigrationReport:
    """Upgrade the folder's layout 3 data.db in place, with a backup and a report. The caller
    makes sure the project is not loaded. Raises `MigrationError` with data.db untouched."""
    folder = Path(folder)
    data = folder / DATA_DB
    kind, _ = detect(data)
    if kind != KIND_LAYOUT3_V3:
        raise MigrationError(f"{data} is not a layout {SOURCE_VERSION} data.db ({kind})")
    backup, report_path = backup_paths(folder)
    report = MigrationReport(backup=backup.name)
    _backup(data, backup)
    try:
        upgrade_file(data, report)
    except BaseException:
        # the transaction was rolled back: data.db is as it was
        _remove_db(backup)
        raise
    write_report(report_path, report)
    logger.info("upgraded %s to layout %d in %.1f s (backup %s)", data, LAYOUT_VERSION,
                report.seconds, backup.name)
    return report


def upgrade_file(path, report: MigrationReport | None = None) -> MigrationReport:
    """Upgrade one layout 3 file in place, in one checked transaction. Raises `MigrationError`
    (file unchanged) when it has boxes, is not layout 3, or a check fails."""
    path = Path(path)
    report = report or MigrationReport()
    started = time.perf_counter()
    report.source, report.source_kind, report.source_version = str(path), KIND_LAYOUT3_V3, SOURCE_VERSION
    report.started_at = datetime.now().astimezone().isoformat(timespec='seconds')
    report.size_before = _file_size(path)
    conn = sqlite3.connect(str(path), isolation_level=None)
    try:
        check_sqlite_version(conn)
        for pragma in CONNECTION_PRAGMAS:
            conn.execute(pragma)
        conn.execute("BEGIN IMMEDIATE")
        try:
            _upgrade(conn, report)
            conn.execute("COMMIT")
        except BaseException:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        conn.execute("PRAGMA optimize")
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()
    report.size_after = _file_size(path)
    report.seconds = time.perf_counter() - started
    return report


def _upgrade(conn, report: MigrationReport) -> None:
    version = conn.execute("PRAGMA user_version").fetchone()[0]
    if version != SOURCE_VERSION:
        raise MigrationError(f"user_version is {version}, not {SOURCE_VERSION}")
    _refuse_boxes(conn)
    report.counts_before = _counts(conn, _COUNTED)
    for table in BOX_TABLES:
        conn.execute(f"DROP TABLE IF EXISTS {table}")
    n = conn.execute(f"DELETE FROM tombstones WHERE table_id IN {BOX_TABLE_IDS}").rowcount
    if n:
        report.count('box_tombstones_dropped', n)
    _rebuild_instances(conn, report)
    _rewrite_instance_log(conn, report)
    for table in TAG_TABLES:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN weight REAL")
    for table in NEW_TABLES:
        for statement in ddl_for(table):
            conn.execute(statement)
    _create_sets(conn, report)
    _rename_5_to_6(conn)
    conn.execute(f"PRAGMA user_version = {LAYOUT_VERSION}")
    # checks, inside the transaction: a failure rolls everything back
    want, have = fresh_signature(), schema_signature(conn)
    if want != have:
        diff = sorted(k for k in want.keys() | have.keys() if want.get(k) != have.get(k))
        raise MigrationError(f"the upgraded schema differs from a new file's: {diff[:20]}")
    report.verification['schema'] = {'objects': len(have)}
    report.verification['replay'] = check_replay(conn)
    report.counts_after = _counts(conn, _COUNTED_AFTER)


def _refuse_boxes(conn) -> None:
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    for table in BOX_TABLES:
        if table in tables and conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone():
            raise MigrationError(f"data.db has rows in {table}: boxes cannot be upgraded to layout "
                                 f"{LAYOUT_VERSION} (no box property any more)")
    if conn.execute(f"SELECT 1 FROM entity_log WHERE table_id IN {BOX_TABLE_IDS} LIMIT 1").fetchone():
        raise MigrationError("data.db has box history (entity_log rows of tables 6, 7, 8): "
                             f"it cannot be upgraded to layout {LAYOUT_VERSION}")
    box_prop = conn.execute(
        "SELECT 1 FROM properties WHERE dtype = 'box' OR mode = 'box' UNION ALL "
        "SELECT 1 FROM entity_log WHERE table_id = ? AND changes IS NOT NULL AND "
        "(json_extract(changes, '$.dtype') = 'box' OR json_extract(changes, '$.mode') = 'box') "
        "LIMIT 1", (PROPERTIES,)).fetchone()
    if box_prop:
        raise MigrationError(f"data.db has a box property: it cannot be upgraded to layout {LAYOUT_VERSION}")


# The tables layout 3 lacks, as layout 5 made them (before the rename to layout 6 names).
# `instances`, `subimage_values` and `subimage_tag_values` are the same in both.
LAYOUT5_DDL = """\
CREATE TABLE instance_images (
  instance_id INTEGER NOT NULL,
  position    INTEGER NOT NULL,
  image_id    INTEGER NOT NULL,
  file_id     INTEGER,
  PRIMARY KEY (instance_id, position)
) STRICT, WITHOUT ROWID;
CREATE UNIQUE INDEX instance_images_image ON instance_images(image_id, instance_id);
CREATE INDEX instance_images_file ON instance_images(file_id) WHERE file_id IS NOT NULL;
CREATE TABLE subimages (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  image_id INTEGER NOT NULL,
  x0 INTEGER NOT NULL, y0 INTEGER NOT NULL,
  x1 INTEGER NOT NULL, y1 INTEGER NOT NULL,
  sequence INTEGER NOT NULL
) STRICT;
CREATE INDEX subimages_image ON subimages(image_id);
CREATE INDEX subimages_seq   ON subimages(sequence);
"""
_LAYOUT5_TABLES = ('instance_images', 'subimages')


def ddl_for(table: str) -> list[str]:
    """The CREATE TABLE and CREATE INDEX statements of `table`, in order: from `LAYOUT5_DDL`
    for the layout 5 tables the steps build under their old names, else the current DDL."""
    out = []
    for statement in ddl_statements(LAYOUT5_DDL if table in _LAYOUT5_TABLES else DDL):
        bare = _normalize(statement)   # statements may start with comments
        m = _CREATE_TABLE.match(bare) or _CREATE_INDEX.match(bare)
        if m and m.group(1) == table:
            out.append(statement)
    return out


def _rebuild_instances(conn, report: MigrationReport) -> None:
    """instances without image_id / file_id, the image as instance_images position 0."""
    row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = 'instances'").fetchone()
    counter = row[0] if row else 0
    for (index,) in conn.execute("SELECT name FROM sqlite_master WHERE type = 'index' AND "
                                 "tbl_name = 'instances' AND sql IS NOT NULL").fetchall():
        conn.execute(f"DROP INDEX {index}")
    conn.execute("ALTER TABLE instances RENAME TO instances_v3")
    for statement in ddl_for('instances') + ddl_for('instance_images'):
        conn.execute(statement)
    conn.execute("INSERT INTO instances (id, key, sequence) SELECT id, key, sequence FROM instances_v3")
    n = conn.execute("INSERT INTO instance_images (instance_id, position, image_id, file_id) "
                     "SELECT id, 0, image_id, file_id FROM instances_v3 "
                     "WHERE image_id IS NOT NULL").rowcount
    report.count('instance_images_rows', n)
    no_image = conn.execute("SELECT COUNT(*) FROM instances_v3 WHERE image_id IS NULL").fetchone()[0]
    if no_image:
        report.count('instances_without_image', no_image)
    conn.execute("DROP TABLE instances_v3")   # drops its sqlite_sequence row too
    counter = max(counter, conn.execute("SELECT COALESCE(MAX(id), 0) FROM instances").fetchone()[0])
    conn.execute("DELETE FROM sqlite_sequence WHERE name = 'instances'")
    if counter:
        conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES ('instances', ?)", (counter,))


def _rewrite_instance_log(conn, report: MigrationReport) -> None:
    """`image_id` / `file_id` in instance `changes` → `images` (module docstring, step 4)."""
    active = {cid: a == 1 for cid, a in conn.execute("SELECT id, active FROM commits")}
    rows = conn.execute("SELECT k1, commit_id, op, changes FROM entity_log WHERE table_id = ? "
                        "ORDER BY k1, commit_id", (INSTANCES,)).fetchall()
    updates, partial = [], 0
    state, current = {}, None
    for iid, commit_id, op, text in rows:
        if iid != current:
            state, current = {}, iid
        changes = json.loads(text) if text else None
        if op == OP_DELETE or changes is None:
            if active.get(commit_id, commit_id == 0):
                state = {}
            continue
        base = {} if op == OP_CREATE else state
        after = {**base, **changes}
        if active.get(commit_id, commit_id == 0):
            state = after
        if 'image_id' not in changes and 'file_id' not in changes:
            continue
        if ('image_id' in changes) != ('file_id' in changes) and op != OP_CREATE:
            partial += 1
        image_id, file_id = after.get('image_id'), after.get('file_id')
        new = {k: v for k, v in changes.items() if k not in ('image_id', 'file_id')}
        new['images'] = [] if image_id is None else [[image_id, file_id]]
        updates.append((json.dumps(new, separators=(',', ':'), ensure_ascii=False),
                        INSTANCES, iid, commit_id))
    conn.executemany("UPDATE entity_log SET changes = ? WHERE table_id = ? AND k1 = ? AND k2 = 0 "
                     "AND k3 = 0 AND commit_id = ?", updates)
    report.count('instance_log_rows_rewritten', len(updates))
    if partial:
        report.count('instance_log_rows_completed_from_earlier_rows', partial)


def _create_sets(conn, report: MigrationReport) -> None:
    """Set properties above every property / tag list id of the tables, the log and the
    counter (AUTOINCREMENT already covers the tables and the counter)."""
    for table, table_id in (('properties', PROPERTIES), ('tag_lists', TAG_LISTS)):
        top = conn.execute("SELECT COALESCE(MAX(k1), 0) FROM entity_log WHERE table_id = ?",
                           (table_id,)).fetchone()[0]
        row = conn.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)).fetchone()
        if row is None and top:
            conn.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table, top))
        elif row is not None and row[0] < top:
            conn.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = ?", (top, table))
    ids = create_set_properties(conn)
    report.changes['set_properties_created'] = ids


# --- schema comparison ---------------------------------------------------------------------------

def _normalize(sql: str | None) -> str | None:
    if sql is None:
        return None
    sql = re.sub(r'--[^\n]*', '', sql)
    return re.sub(r'\s+', ' ', sql).strip()


def schema_signature(conn) -> dict:
    """The schema as data, formatting left out: per table its columns (name, type, not null,
    default, pk), STRICT and WITHOUT ROWID; per index its table, uniqueness, key columns and
    partial clause. `sqlite_*` objects are left out (sqlite_sequence, sqlite_stat1, autoindexes
    are covered by the table's columns and UNIQUE indexes below)."""
    out = {}
    objects = conn.execute("SELECT type, name, tbl_name, sql FROM sqlite_master "
                           "WHERE name NOT LIKE 'sqlite_%'").fetchall()
    for type_, name, table, sql in objects:
        if type_ == 'table':
            cols = tuple(tuple(r[1:6]) for r in conn.execute(f"PRAGMA table_xinfo({name})"))
            info = conn.execute("SELECT strict, wr FROM pragma_table_list WHERE name = ?", (name,)).fetchone()
            uniques = tuple(sorted(
                (tuple(c[2] for c in conn.execute(f"PRAGMA index_info('{idx[1]}')")), idx[3])
                for idx in conn.execute(f"PRAGMA index_list({name})") if idx[1].startswith('sqlite_')))
            out[('table', name)] = (cols, tuple(info), uniques)
        elif type_ == 'index':
            unique = next(r[2] for r in conn.execute(f"PRAGMA index_list({table})") if r[1] == name)
            keys = tuple((r[2], r[3]) for r in conn.execute(f"PRAGMA index_xinfo('{name}')") if r[5])
            where = _normalize(sql)
            where = where.split(' WHERE ', 1)[1] if where and ' WHERE ' in where else None
            out[('index', name)] = (table, unique, keys, where)
        else:
            out[(type_, name)] = _normalize(sql)
    return out


def fresh_signature() -> dict:
    """`schema_signature` of a new file made from the current DDL."""
    conn = sqlite3.connect(':memory:')
    try:
        for statement in ddl_statements():
            conn.execute(statement)
        return schema_signature(conn)
    finally:
        conn.close()
