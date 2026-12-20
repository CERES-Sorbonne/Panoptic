"""Read an older Panoptic data DB for the migration, with plain SQL. The app has no other
reader for these formats. The file is opened read-only and never written.

Three source formats give one `Source` model:

- **v2**: the generic log (`entity_log` with text entity types and JSON keys, `_version` 2).
- **v1**: the same, before `commits.redoable` existed (`_version` 1). The column is taken as 1
  for every commit, as v2's own 1 → 2 migration did.
- **old**: the per-entity-log layout (`<table>_log` tables) or a file with result rows and no
  usable `entity_log`. Its history is not carried over (as `conversion.py` did): its alive
  result rows become genesis log rows (commit 0), so the rest of the migration is the same as
  for v2.

`Source.entities(entity_type)` yields each logged entity with its log rows in commit order, in
the order of `entity_log`'s primary key (entity type, then the JSON key text), streamed from
the file for v2 so a large log is never held in memory whole.

v2 log facts (from the deleted v2 `data/create.py` and `data/resolver.py`): ops are 1 create, 0 update, -1 delete;
keys are JSON lists in the entity's pk order (`instance_tag_value`: `[instance_id,
property_id, tag_id]`, `sha1_tag_value`: `[sha1, property_id, tag_id]`); `changes` is a JSON
object, `{"value": x}` for values, `tag.parents` as `{"add": [...], "remove": [...]}`; commit
0 has no `commits` row and is always enabled.
"""
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import groupby
from pathlib import Path

from panoptic.core.databases.layout3.schema import LAYOUT_V7, LAYOUT_VERSION, PREVIOUS_LAYOUT_VERSION

V2_OP_CREATE, V2_OP_UPDATE, V2_OP_DELETE = 1, 0, -1

KIND_LAYOUT3 = 'layout3'  # the current layout (schema.LAYOUT_VERSION, 6, or 5 before its rename); name kept
KIND_LAYOUT3_V3 = 'layout3_v3'   # layout 3 (user_version 3): upgraded in place (`upgrade.py`)
KIND_V2 = 'v2'
KIND_V1 = 'v1'
KIND_OLD = 'old'
KIND_EMPTY = 'empty'      # no tables: a new project
KIND_UNKNOWN = 'unknown'  # not a data.db this code knows (or a newer v2)

MIGRATABLE = frozenset({KIND_V2, KIND_V1, KIND_OLD, KIND_LAYOUT3_V3})

# Tables that had a per-entity `_log` table before the generic log (conversion.py).
_OLD_LOGGED_TABLES = ('properties', 'property_groups', 'tags', 'instance_values', 'sha1_values',
                      'file_values', 'instance_tag_values', 'sha1_tag_values')

# v2 entity types, in the order of `entity_log`'s primary key.
ENTITY_TYPES = ('file_value', 'group', 'instance_tag_value', 'instance_value', 'property',
                'sha1_tag_value', 'sha1_value', 'tag')


class SourceError(Exception):
    """The file cannot be read as a data.db to migrate."""


@dataclass
class SourceCommit:
    id: int
    group_id: int | None
    source: str
    timestamp: int          # unix ms, UTC
    active: int
    redoable: int
    author: str | None


@dataclass
class Source:
    kind: str
    version: int | None
    commits: dict[int, SourceCommit]
    file_sources: list[dict]
    folders: list[dict]
    files: list[dict]
    instances: list[dict]
    tables: set[str]
    conn: sqlite3.Connection | None = None
    # old layout: the genesis rows, built in memory (entity_type -> [(key, rows)])
    genesis: dict | None = None
    notes: list[str] = field(default_factory=list)
    timestamp_errors: int = 0

    def entities(self, entity_type: str):
        """`(key, [(commit_id, op, changes)])` for every entity of the type: key as a tuple,
        rows in commit order, `changes` decoded (None for presence rows and deletes)."""
        if self.genesis is not None:
            yield from self.genesis.get(entity_type, ())
            return
        if 'entity_log' not in self.tables:
            return
        rows = self.conn.execute(
            "SELECT entity_key, commit_id, op, changes FROM entity_log WHERE entity_type = ? "
            "ORDER BY entity_key, commit_id", (entity_type,))
        for key_text, group in groupby(rows, key=lambda r: r[0]):
            key = tuple(json.loads(key_text))
            yield key, [(c, op, None if ch is None else json.loads(ch)) for _k, c, op, ch in group]

    def result_rows(self, table: str) -> list[dict]:
        """The alive rows of a v2 (or old) result table: `operation` is not -1."""
        if table not in self.tables:
            return []
        rows = _dict_rows(self.conn, table)
        return [r for r in rows if r.get('operation') != V2_OP_DELETE]

    def count_rows(self, table: str) -> int:
        if table not in self.tables:
            return 0
        return self.conn.execute(f"SELECT COUNT(*) FROM {table}{_live(self.conn, table)}").fetchone()[0]

    def max_id(self, table: str) -> int:
        if table not in self.tables or 'id' not in _columns(self.conn, table):
            return 0
        return self.conn.execute(f"SELECT COALESCE(MAX(id), 0) FROM {table}  -- any row").fetchone()[0] or 0

    def close(self) -> None:
        if self.conn is not None:
            self.conn.close()
            self.conn = None


# ---------------------------------------------------------------------------------------------
# opening and detecting

def open_readonly(path) -> sqlite3.Connection:
    """Read-only connection (`mode=ro`): the WAL, if any, is read, nothing is written."""
    return sqlite3.connect(f"{Path(path).absolute().as_uri()}?mode=ro", uri=True)


def _tables(conn) -> set[str]:
    return {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}


def _columns(conn, table: str) -> list[str]:
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def _live(conn, table: str) -> str:
    """' WHERE deleted = 0' for a layout 8 result table (dead rows), '' for a table without
    the column (v2, layout 7)."""
    return " WHERE deleted = 0" if 'deleted' in _columns(conn, table) else ""


def _dict_rows(conn, table: str) -> list[dict]:
    cur = conn.execute(f"SELECT * FROM {table}{_live(conn, table)}")
    names = [d[0] for d in cur.description]
    return [dict(zip(names, r)) for r in cur]


def detect(path) -> tuple[str, int | None]:
    """`(kind, version)` of a data.db file, read-only. `kind` is one of the KIND_* names;
    `version` is the v2 `_version` (None when absent)."""
    conn = open_readonly(path)
    try:
        return _detect(conn)
    finally:
        conn.close()


def _detect(conn) -> tuple[str, int | None]:
    user_version = conn.execute("PRAGMA user_version").fetchone()[0]
    tables = _tables(conn)
    if user_version in (LAYOUT_VERSION, LAYOUT_V7, PREVIOUS_LAYOUT_VERSION):
        # 7 and 5 open as the current layout: `open_data_db` upgrades them in place
        return KIND_LAYOUT3, None
    if user_version == 3:
        return KIND_LAYOUT3_V3, None
    if user_version != 0:
        return KIND_UNKNOWN, None
    if not tables:
        return KIND_EMPTY, None
    version = None
    if '_version' in tables:
        row = conn.execute("SELECT value FROM _version WHERE key = 'db_version'").fetchone()
        version = int(row[0]) if row else None
    if any(f"{t}_log" in tables for t in _OLD_LOGGED_TABLES):
        return KIND_OLD, version
    has_log = 'entity_log' in tables and conn.execute("SELECT 1 FROM entity_log LIMIT 1").fetchone()
    if not has_log:
        # result rows with no journal (conversion.py's second "outdated" case), or a file with
        # structure only: its state is read from the result tables
        if 'properties' in tables or 'instances' in tables:
            return KIND_OLD, version
        return KIND_UNKNOWN, version
    if 'entity_log' in tables and 'entity_type' not in _columns(conn, 'entity_log'):
        return KIND_UNKNOWN, version
    if version is None or version == 1 or 'redoable' not in _columns(conn, 'commits'):
        return KIND_V1, version
    if version == 2:
        return KIND_V2, version
    return KIND_UNKNOWN, version


# ---------------------------------------------------------------------------------------------
# reading

def timestamp_ms(value) -> int | None:
    """A v2 timestamp (naive local time, `YYYY-MM-DD HH:MM:SS.ffffff`) → UTC unix ms. A value
    with a zone is converted from its zone. None when it cannot be read."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return None
    try:
        moment = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    # a naive datetime is local time: .timestamp() reads it so
    return round(moment.timestamp() * 1000)


def load_json(value):
    """A JSON column: text is decoded, anything else returned as is. Text that is not JSON
    (an outside writer's raw string) is kept as the string."""
    if isinstance(value, bytes):
        value = value.decode('utf-8', 'replace')
    if isinstance(value, str):
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def read_source(path) -> Source:
    """Open `path` read-only and read its commits and structure. Raises `SourceError` for a
    file that is not a migratable data.db."""
    conn = open_readonly(path)
    try:
        kind, version = _detect(conn)
        if kind not in MIGRATABLE or kind == KIND_LAYOUT3_V3:   # layout 3: upgrade.py
            raise SourceError(f"{path}: not a data.db to migrate ({kind}, version {version})")
        tables = _tables(conn)
        src = Source(kind=kind, version=version, commits={}, file_sources=[], folders=[],
                     files=[], instances=[], tables=tables, conn=conn)
        _read_commits(src)
        _read_structure(src)
        if kind == KIND_OLD:
            src.commits = {}      # old history is not carried over (as conversion.py)
            src.genesis = _old_genesis(src)
        return src
    except BaseException:
        conn.close()
        raise


def _read_commits(src: Source) -> None:
    if 'commits' not in src.tables:
        return
    cols = set(_columns(src.conn, 'commits'))
    redoable = 'redoable' if 'redoable' in cols else '1'
    author = 'author' if 'author' in cols else 'NULL'
    for cid, group_id, source, ts, active, red, auth in src.conn.execute(
            f"SELECT id, group_id, source, timestamp, active, {redoable}, {author} FROM commits "
            "WHERE id > 0 ORDER BY id"):
        ms = timestamp_ms(ts)
        if ms is None:
            src.timestamp_errors += 1
            ms = 0
        src.commits[cid] = SourceCommit(cid, group_id, source or 'unknown', ms, 1 if active else 0,
                                        1 if red is None else (1 if red else 0), auth)


def _alive(row: dict) -> bool:
    return row.get('operation') != V2_OP_DELETE


def _read_structure(src: Source) -> None:
    def rows(table):
        return _dict_rows(src.conn, table) if table in src.tables else []

    dropped = 0
    for table in ('file_sources', 'folders', 'files', 'instances'):
        alive = [r for r in rows(table) if _alive(r)]
        dropped += src.count_rows(table) - len(alive)
        setattr(src, table, sorted(alive, key=lambda r: r['id']))
    for s in src.file_sources:
        s['metadata'] = load_json(s.get('metadata'))
        s['sync_status'] = load_json(s.get('sync_status'))
    if dropped:
        src.notes.append(f"{dropped} structural rows marked deleted (operation = -1) were left out")


# ---------------------------------------------------------------------------------------------
# old layout: genesis rows from the alive result rows (what conversion.py read)

_TAG_DTYPES = ('tag', 'multi_tags')


def _old_genesis(src: Source) -> dict:
    def alive_rows(table):
        return src.result_rows(table)

    props = {r['id']: r for r in alive_rows('properties')}
    groups = {r['id']: r for r in alive_rows('property_groups')}
    tags = {r['id']: r for r in alive_rows('tags')}
    out: dict[str, dict] = {}   # entity type -> key -> its genesis rows

    def create(entity_type, key, changes):
        out.setdefault(entity_type, {})[key] = [(0, V2_OP_CREATE, changes)]

    for gid, g in sorted(groups.items()):
        create('group', (gid,), {k: v for k, v in (('name', g.get('name')),) if v is not None})
    for pid, p in sorted(props.items()):
        fields = ('dtype', 'mode', 'name', 'access', 'tag_list_id', 'system_key', 'property_group_id')
        create('property', (pid,), {f: p.get(f) for f in fields if p.get(f) is not None})
    for tid, t in sorted(tags.items()):
        changes = {f: t.get(f) for f in ('list_id', 'value', 'color') if t.get(f) is not None}
        parents = load_json(t.get('parents')) or []
        if isinstance(parents, list) and parents:
            changes['parents'] = {'add': sorted(parents), 'remove': []}
        create('tag', (tid,), changes)

    tag_props = {pid for pid, p in props.items() if p.get('dtype') in _TAG_DTYPES}

    def scalar(table, entity_type, anchor):
        for r in alive_rows(table):
            pid = r['property_id']
            if pid not in props:
                continue
            value = load_json(r.get('value'))
            if pid in tag_props and anchor != 'file_id':
                # a tag cell kept as a list in a scalar table (very old files): its tags
                if isinstance(value, list):
                    junction = 'instance_tag_value' if anchor == 'instance_id' else 'sha1_tag_value'
                    for tag_id in value:
                        create(junction, (r[anchor], pid, tag_id), None)
                continue
            create(entity_type, (pid, r[anchor]), {'value': value})

    scalar('instance_values', 'instance_value', 'instance_id')
    scalar('sha1_values', 'sha1_value', 'sha1')
    scalar('file_values', 'file_value', 'file_id')
    for table, entity_type, anchor in (('instance_tag_values', 'instance_tag_value', 'instance_id'),
                                       ('sha1_tag_values', 'sha1_tag_value', 'sha1')):
        for r in alive_rows(table):
            if r['property_id'] in tag_props:
                create(entity_type, (r[anchor], r['property_id'], r['tag_id']), None)
    # the order of entity_log's primary key, like the v2 stream
    return {entity_type: sorted(items.items(), key=lambda kv: json.dumps(list(kv[0]), separators=(',', ':')))
            for entity_type, items in out.items()}


def utc_ms_now() -> int:
    return round(datetime.now(timezone.utc).timestamp() * 1000)
