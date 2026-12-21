"""API adapter, read side: the shapes the routes and plugins read, built on `reader.Reader`.

`Adapter` has one method per read the app uses. It returns the API structs of
`core/databases/data/models.py`, in these shapes:

- contents are hex sha1 strings, dates ISO strings (`…sssZ`), a `tag` cell a list of one id;
- modes are `'id'` / `'sha1'` (stored `instance` / `file`); system properties keep the API
  mode of `SYSTEM_PROPERTY_MAP`, so `name`, `path` and `created_at` read as `'file'`;
- a tag's `list_id` is the id of the property owning its list, and `tag_list_id` the property's
  own id for every user property;
- files carry width, height and format from the content system values, and `created_at` as a
  naive local datetime;
- commit timestamps are naive local datetimes (structs) or `YYYY-MM-DDTHH:MM:SS.ffffff`
  strings (route dicts).

Routes that read with raw SQL or build subtle shapes get a payload builder here: `init_state`,
`delta_result` / `get_delta`, `instances_base_lines`, `column_lines`, `instance_values`,
`history`, `commits`, `commit_info`.

Undone values and tags that name a dead tag are never served. The API's old file mode has no
data: a read that names it raises `FileModeError`; "all file values" reads answer that there
are none.

An instance's single content and file at the API are position 0 of its `instance_files` list
(none when the list is empty; layout §3 notes, instances). `front_hidden` names what the front
never sees: `weighted_multi_tags` properties and their values, subcontents and their cells.
`Adapter(conn)` hides them (the routes); `Adapter(conn, show_hidden=True)` shows them (the
plugin path).

One `Adapter` serves one thread at a time: a snapshot is a transaction of its connection.
"""
import threading
import os
from datetime import datetime, timezone

import orjson

from panoptic.core.databases.data.models import (
    Commit, File, FileSource, Folder, Instance, InstanceTagValue, InstanceValue, Property,
    PropertyGroup, Sha1TagValue, Sha1Value, Tag,
)
from panoptic.core.databases.data.system_properties import SYSTEM_PROPERTY_MAP
from panoptic.core.databases.layout3 import codec
from panoptic.core.databases.layout3.reader import Reader
from panoptic.core.databases.layout3.table_ids import (
    CONTENT_TAG_VALUES, CONTENT_VALUES, INSTANCES, KIND_IMAGE, INSTANCE_TAG_VALUES, INSTANCE_VALUES, MODE_FILE,
    MODE_INSTANCE, PROPERTIES, PROPERTY_GROUPS, TAGS, TAG_LISTS,
)
from panoptic.core.databases.layout3.writer import SYSTEM_DTYPES
from panoptic.models.stream_models import (
    FullInstance, ImageValuesColumn, InstanceValuesColumn, LoadState, StreamChunk, StreamResult,
)

OP_ALIVE = 1      # the struct `operation` of an alive row
OP_DELETED = -1   # the struct `operation` of a delete row (the routes split on it)

API_MODE = {MODE_INSTANCE: 'id', MODE_FILE: 'sha1'}
L3_MODE = {'id': MODE_INSTANCE, 'sha1': MODE_FILE}
TAG_DTYPES = frozenset({codec.TAG, codec.MULTI_TAGS})

# System properties computed from the structural tables. width, height and format are content
# system values instead: plain content values under their system property (layout §3 notes).
COMPUTED_SYSTEM_KEYS = frozenset({'id', 'sha1', 'file_id', 'folder', 'name', 'path', 'created_at'})
IMAGE_SYSTEM_KEYS = ('width', 'height', 'format')
_FILE_SYSTEM_KEYS = frozenset({'folder', 'name', 'path', 'created_at'})

_STREAM_BATCH = 10_000


class FileModeError(ValueError):
    """A read or write named the API's old file mode, which holds no data."""

    def __init__(self, what: str):
        super().__init__(f"{what}: file-mode properties no longer exist (layout 3, D7); "
                         "their values are instance values")


# ---------------------------------------------------------------------------------------------
# small conversions

def local_datetime(ms: int) -> datetime:
    """UTC unix ms → naive local datetime (the API's `commits.timestamp`, `files.created_at`)."""
    return datetime.fromtimestamp(ms // 1000, tz=timezone.utc).astimezone().replace(
        tzinfo=None, microsecond=(ms % 1000) * 1000)


def commit_timestamp(ms: int) -> str:
    """UTC unix ms → `YYYY-MM-DDTHH:MM:SS.ffffff`, naive local time: what the front reads."""
    return local_datetime(ms).strftime('%Y-%m-%dT%H:%M:%S.%f')


def api_value(dtype: str, native):
    """A native stored value → the API value: dates as `…sssZ`, checkboxes as
    booleans, a `tag` cell as `[id]`, `multi_tags` as a list. Wrong stored type → None."""
    if dtype == codec.MULTI_TAGS:
        return list(native) if native else None
    if dtype == codec.WEIGHTED_MULTI_TAGS:   # plugin path only: [[tag id, weight], …]
        return [list(e) for e in native] if native else None
    value = codec.decode_value(dtype, native)
    if dtype == codec.TAG:
        return None if value is None else [value]
    return value


def api_values(dtype: str, natives: list) -> list:
    """`api_value` over a column, with the common dtypes kept cheap."""
    if dtype in (codec.NUMBER, codec.COLOR) or dtype in codec.TEXT_DTYPES:
        return natives            # the reader already filtered the stored type
    if dtype == codec.CHECKBOX:
        return [v == 1 for v in natives]
    if dtype == codec.TAG:
        return [[v] for v in natives]
    if dtype == codec.MULTI_TAGS:
        return natives
    if dtype == codec.WEIGHTED_MULTI_TAGS:
        return [[list(e) for e in v] for v in natives]
    if dtype == codec.DATE:
        # formatting is the slow part, and a column repeats its dates: format each once
        seen = {}
        return [seen[v] if v in seen else seen.setdefault(v, codec.format_date(v)) for v in natives]
    return [api_value(dtype, v) for v in natives]


def dumps(value) -> str:
    """One value as a JSON string (the routes send column values as strings the front
    `JSON.parse`s); datetimes as orjson writes them (the API's `created_at` format)."""
    return orjson.dumps(value, option=orjson.OPT_SERIALIZE_NUMPY).decode()


def _matches(obj, filters: dict) -> bool:
    """The reads' `**filters`: a field equals a value, or is in a list. `operation` 1 (or 0,
    update) keeps every row, since the reads return alive rows only; -1 keeps none."""
    for name, wanted in filters.items():
        many = isinstance(wanted, (list, tuple, set, frozenset))
        if name == 'operation':
            ops = set(wanted) if many else {wanted}
            if not ops & {0, 1}:
                return False
            continue
        value = getattr(obj, name)
        if many:
            if value not in wanted:
                return False
        elif value != wanted:
            return False
    return True


def _filtered(objs, filters):
    return [o for o in objs if _matches(o, filters)] if filters else list(objs)


def _as_list(value):
    if value is None:
        return None
    return list(value) if isinstance(value, (list, tuple, set, frozenset)) else [value]


def front_hidden(properties: dict) -> tuple[set, set]:
    """(property ids, tag list ids) the front never sees: the
    `weighted_multi_tags` properties, and the tag lists only they use."""
    hidden = {pid for pid, p in properties.items()
              if p['dtype'] == codec.WEIGHTED_MULTI_TAGS}
    shown_lists = {p['tag_list_id'] for pid, p in properties.items() if pid not in hidden}
    lists = {properties[pid]['tag_list_id'] for pid in hidden} - shown_lists - {None}
    return hidden, lists


def _first_content(row: dict) -> tuple:
    """(content_id, file_id) of an instance at the API: position 0 of its list, (None, None)
    for an empty list. The API shows the content by its sha1 and keeps `file_id` (`files.id`)
    as the file."""
    return row['contents'][0] if row['contents'] else (None, None)


class _Schema:
    """The schema tables of one read, with the derived maps the API needs. Without
    `show_hidden`, what `front_hidden` names is left out."""

    def __init__(self, reader: Reader, show_hidden: bool = True):
        self._reader = reader
        self._show_hidden = show_hidden
        self._tags = None
        self.properties = reader.properties()
        self.groups = reader.property_groups()
        self.lists = reader.tag_lists()
        self.hidden_properties, self.hidden_lists = front_hidden(self.properties)
        if not show_hidden:
            self.properties = {pid: p for pid, p in self.properties.items()
                               if pid not in self.hidden_properties}
            self.lists = {lid: x for lid, x in self.lists.items() if lid not in self.hidden_lists}
        # a tag's API list_id is the property owning its list (the lowest id if several)
        self.list_owner = {}
        for pid, p in self.properties.items():
            if p['tag_list_id'] is not None:
                self.list_owner.setdefault(p['tag_list_id'], pid)
        self.system = {p['system_key']: pid for pid, p in self.properties.items() if p['system_key']}

    @property
    def tags(self) -> dict[int, dict]:
        """Read on first use: a project can hold many tags, and most commits (a file import)
        touch none."""
        if self._tags is None:
            tags = self._reader.tags()
            if not self._show_hidden:
                tags = {tid: t for tid, t in tags.items() if t['list_id'] not in self.hidden_lists}
            self._tags = tags
        return self._tags

    def dtype(self, pid):
        p = self.properties.get(pid)
        return None if p is None else p['dtype']

    def api_list_id(self, list_id):
        if list_id is None:
            return None
        return self.list_owner.get(list_id, list_id)


class CommitCounts:
    """The log row counts `Adapter.commit_counts` gives, kept per commit for `/history`, which
    the front asks after every edit: a commit's log rows never change once written, so each
    commit is counted once. Only a compaction or an erase rewrites or removes log rows: its
    caller calls `clear`. A count read before a `clear` is not kept (`_gen`)."""

    def __init__(self):
        self._rows: dict[int, list] = {}
        self._gen = 0
        self._lock = threading.Lock()

    def clear(self) -> None:
        with self._lock:
            self._rows.clear()
            self._gen += 1

    def get(self, commit_ids, load) -> dict:
        """`{commit_id: rows}` for `commit_ids`; `load(missing_ids)` counts the unknown ones."""
        with self._lock:
            gen = self._gen
            out = {cid: self._rows[cid] for cid in commit_ids if cid in self._rows}
        missing = [cid for cid in commit_ids if cid not in out]
        if missing:
            fresh = load(missing)
            with self._lock:
                if self._gen == gen:
                    self._rows.update(fresh)
            out.update(fresh)
        return out


class Adapter:
    """The reads the routes use, in their API shapes, on a data.db connection (`schema.open_data_db`)."""

    def __init__(self, conn, show_hidden: bool = False):
        self.conn = conn
        self.reader = Reader(conn)
        self.show_hidden = show_hidden   # False for the front's routes, True for plugins

    def snapshot(self):
        return self.reader.snapshot()

    # --- sequence and commits ------------------------------------------------------------------

    def get_next_sequence(self) -> int:
        """One more than the last sequence stamped."""
        return self.reader.sequence() + 1

    def get_max_commit_id(self) -> int:
        return self.conn.execute("SELECT COALESCE(MAX(id), 0) FROM commits").fetchone()[0]

    @staticmethod
    def _commit(row) -> Commit:
        cid, group_id, source, ts, active, redoable, _undoable, author = row
        # the API gives an ungrouped commit group_id = its own id
        return Commit(id=cid, group_id=group_id if group_id is not None else cid, source=source,
                      timestamp=local_datetime(ts), active=active, author=author,
                      redoable=redoable)

    _COMMIT_SQL = ("SELECT id, group_id, source, timestamp, active, redoable, undoable, author "
                   "FROM commits")

    def get_commits_since(self, last_commit_id: int) -> list[Commit]:
        return [self._commit(r) for r in self.conn.execute(
            f"{self._COMMIT_SQL} WHERE id > MAX(?, (SELECT horizon FROM baseline)) ORDER BY id",
            (last_commit_id,))]

    def get_commits(self, offset: int = None, limit: int = None, group_id: int = None) -> list[Commit]:
        """Newest first; the baseline (commit 0 and the frozen commits up to the horizon) is
        never listed."""
        sql, params = f"{self._COMMIT_SQL} WHERE id > (SELECT horizon FROM baseline)", []
        if group_id is not None:
            sql += " AND COALESCE(group_id, id) = ?"
            params.append(group_id)
        sql += " ORDER BY id DESC"
        if limit is not None:
            sql += " LIMIT ?"
            params.append(int(limit))
        elif offset is not None:
            sql += " LIMIT -1"
        if offset is not None:
            sql += " OFFSET ?"
            params.append(int(offset))
        return [self._commit(r) for r in self.conn.execute(sql, params)]

    def get_commit_by_id(self, commit_id: int) -> Commit:
        row = self.conn.execute(f"{self._COMMIT_SQL} WHERE id = ?", (commit_id,)).fetchone()
        if row is None:
            raise IndexError(f"no commit {commit_id}")
        return self._commit(row)

    def get_undo_redo(self, author: str = None, all_authors: bool = False) -> tuple[list[Commit], list[Commit]]:
        """(undo, redo), ascending. Only commits an undo or redo may flip (`undoable = 1`, as
        `writer.stacks`); `all_authors` keeps everyone's, for display."""
        # each stack read from its partial index (`commits_undo`, `commits_redo`), not every commit
        mine, params = ("", ()) if all_authors else (" AND author IS ?", (author,))
        undo = [self._commit(r) for r in self.conn.execute(
            f"{self._COMMIT_SQL} INDEXED BY commits_undo WHERE active = 1 AND undoable = 1"
            f"{mine} AND id > 0 ORDER BY id", params)]
        redo = [self._commit(r) for r in self.conn.execute(
            f"{self._COMMIT_SQL} INDEXED BY commits_redo WHERE active = 0 AND redoable = 1 "
            f"AND undoable = 1{mine} AND id > 0 ORDER BY id", params)]
        return undo, redo

    def get_commit_stats(self, commit_ids, counts: 'CommitCounts | None' = None) -> dict:
        """`{commit_id: {'tags': n, 'values': m}}`: log rows of tag cells (`multi_tags` rows and
        `tag` cells count as tags) and of the other values. `counts` keeps the log
        row counts of commits already seen, so only new commits are counted."""
        stats = {cid: {'tags': 0, 'values': 0} for cid in commit_ids}
        if not stats:
            return stats
        ids = list(stats)
        per_commit = counts.get(ids, self.commit_counts) if counts else self.commit_counts(ids)
        rows = [(cid, t, k1, n) for cid in ids for t, k1, n in per_commit[cid]]
        dtypes = self._logged_dtypes({k1 for _c, t, k1, _n in rows if t in (INSTANCE_VALUES, CONTENT_VALUES)})
        # the content system values an import writes (width, height, format) are not user edits
        system = {r[0] for r in self.conn.execute(
            "SELECT id FROM properties WHERE system_key IS NOT NULL AND deleted = 0")}
        if not self.show_hidden:
            system |= {pid for pid, d in dtypes.items() if d == codec.WEIGHTED_MULTI_TAGS}
            system |= {pid for pid, d in self._logged_dtypes(
                {k1 for _c, t, k1, _n in rows if t in (INSTANCE_TAG_VALUES, CONTENT_TAG_VALUES)}).items()
                if d == codec.WEIGHTED_MULTI_TAGS}
        for cid, table_id, k1, n in rows:
            if k1 in system:
                continue
            is_tag = table_id in (INSTANCE_TAG_VALUES, CONTENT_TAG_VALUES) or dtypes.get(k1) == codec.TAG
            stats[cid]['tags' if is_tag else 'values'] += n
        return stats

    def commit_counts(self, commit_ids) -> dict:
        """`{commit_id: [(table_id, property_id, n)]}`: the log rows of value and tag cells each
        commit wrote, per table and property (empty list for a commit with none)."""
        out = {cid: [] for cid in commit_ids}
        for cid, table_id, k1, n in self.conn.execute(
                "SELECT commit_id, table_id, k1, COUNT(*) FROM entity_log "
                "WHERE commit_id IN (SELECT value FROM json_each(?)) AND table_id IN (?, ?, ?, ?) "
                "GROUP BY commit_id, table_id, k1",
                (orjson.dumps(list(out)).decode(), INSTANCE_VALUES, CONTENT_VALUES,
                 INSTANCE_TAG_VALUES, CONTENT_TAG_VALUES)):
            out[cid].append((table_id, k1, n))
        return out

    def _logged_dtypes(self, pids) -> dict:
        """dtype of each property, alive or not (the last dtype its log rows set)."""
        out = {}
        for pid in pids:
            row = self.conn.execute("SELECT dtype FROM properties WHERE id = ? AND deleted = 0", (pid,)).fetchone()
            if row is None:
                row = self.conn.execute(
                    "SELECT json_extract(changes, '$.dtype') FROM entity_log WHERE table_id = ? "
                    "AND k1 = ? AND json_extract(changes, '$.dtype') IS NOT NULL "
                    "ORDER BY commit_id DESC LIMIT 1", (PROPERTIES, pid)).fetchone()
            out[pid] = row[0] if row else None
        return out

    def _last_list(self, tid: int):
        """The last tag list a dead tag's log rows name."""
        row = self.conn.execute(
            "SELECT json_extract(changes, '$.list_id') FROM entity_log WHERE table_id = ? AND k1 = ? "
            "AND json_extract(changes, '$.list_id') IS NOT NULL ORDER BY commit_id DESC LIMIT 1",
            (TAGS, tid)).fetchone()
        return row[0] if row else None

    def commit_info(self, c: Commit) -> dict:
        """The dict `/undo`, `/redo` and `/commits` send for a commit."""
        return {'id': c.id, 'group_id': c.group_id, 'source': c.source,
                'timestamp': c.timestamp.strftime('%Y-%m-%dT%H:%M:%S.%f'),
                'active': c.active, 'author': c.author}

    def commits(self, limit: int = 500) -> list[dict]:
        """`GET /commits`: newest first."""
        return [self.commit_info(c) for c in self.get_commits(limit=limit)]

    def history(self, user_id: str = None, scope: str = 'own') -> dict:
        """`GET /history`: `{undo: [E], redo: [E]}` ascending."""
        undo, redo = self.get_undo_redo(author=user_id, all_authors=(scope == 'all'))
        stats = self.get_commit_stats([c.id for c in undo + redo])

        def entry(c):
            s = stats[c.id]
            return {'id': c.id, 'timestamp': c.timestamp.strftime('%Y-%m-%dT%H:%M:%S.%f'),
                    'author': c.author, 'source': c.source, 'own': c.author == user_id,
                    'tags': s['tags'], 'values': s['values']}

        return {'undo': [entry(c) for c in undo], 'redo': [entry(c) for c in redo]}

    # --- schema --------------------------------------------------------------------------------

    def schema(self) -> _Schema:
        return _Schema(self.reader, self.show_hidden)

    def _property(self, pid: int) -> dict | None:
        """One alive property, None when dead or hidden from this adapter."""
        p = self.reader.property(pid)
        if p is None or self.show_hidden:
            return p
        return None if pid in front_hidden({pid: p})[0] else p

    def _last_commits(self, table_id: int) -> dict:
        """k1 → the last active commit with a log row for it (the API `commit_id` of a row)."""
        return dict(self.conn.execute(
            "SELECT e.k1, MAX(e.commit_id) FROM entity_log e JOIN commits c ON c.id = e.commit_id "
            "WHERE e.table_id = ? AND c.active = 1 GROUP BY e.k1", (table_id,)).fetchall())

    @staticmethod
    def api_property(p: dict, commit_id=None) -> Property:
        key = p['system_key']
        if key in SYSTEM_PROPERTY_MAP:
            mode = SYSTEM_PROPERTY_MAP[key].mode
        else:
            mode = API_MODE.get(p['mode'], p['mode'])
        return Property(id=p['id'], dtype=p['dtype'], mode=mode, name=p['name'],
                        access=p['access'], tag_list_id=None if key else p['id'],
                        system_key=key, property_group_id=p['property_group_id'],
                        commit_id=commit_id, operation=OP_ALIVE)

    @staticmethod
    def api_tag(t: dict, schema: _Schema, commit_id=None) -> Tag:
        return Tag(id=t['id'], list_id=schema.api_list_id(t['list_id']),
                   parents=list(t['parents'] or []), value=t['value'], color=t['color'],
                   commit_id=commit_id, operation=OP_ALIVE)

    def get_properties(self, **filters) -> list[Property]:
        with self.snapshot():
            last = self._last_commits(PROPERTIES)
            props = [self.api_property(p, last.get(pid)) for pid, p in self.schema().properties.items()]
        return _filtered(props, filters)

    def get_property_groups(self, **filters) -> list[PropertyGroup]:
        with self.snapshot():
            last = self._last_commits(PROPERTY_GROUPS)
            groups = [PropertyGroup(id=g['id'], name=g['name'], commit_id=last.get(gid),
                                    operation=OP_ALIVE)
                      for gid, g in self.reader.property_groups().items()]
        return _filtered(groups, filters)

    def get_tags(self, **filters) -> list[Tag]:
        with self.snapshot():
            schema = self.schema()
            last = self._last_commits(TAGS)
            tags = [self.api_tag(t, schema, last.get(tid)) for tid, t in schema.tags.items()]
        return _filtered(tags, filters)

    def is_tag_property(self, prop_id: int) -> bool:
        p = self._property(prop_id)
        return p is not None and p['dtype'] in TAG_DTYPES

    _is_tag_property = is_tag_property   # the name the column route uses

    # --- structure -----------------------------------------------------------------------------

    @staticmethod
    def _root_name(source: dict | None) -> str | None:
        """API name of a source's root folder (stored as '' by layout §3): the last part of a local
        root's path, the source's name for the others (IIIF: the manifest label)."""
        if source is None:
            return None
        if source['dtype'] != 'local' and source['name']:
            return source['name']
        root = (source['root_url'] or '').rstrip('/\\')
        return os.path.basename(root) or root

    def get_file_sources(self, **filters) -> list[FileSource]:
        out = []
        for sid, s in self.reader.file_sources().items():
            meta = dict(s['metadata']) if isinstance(s['metadata'], dict) else s['metadata']
            sync = meta.pop('sync_status', None) if isinstance(meta, dict) else None
            # '' is the root_url of a local source whose root folder is not imported yet (the
            # empty default source of a new project): the API shows it as None
            out.append(FileSource(id=sid, dtype=s['dtype'], name=s['name'],
                                  root_url=s['root_url'] or None,
                                  metadata=meta or None, sync_status=sync))
        return _filtered(out, filters)

    def get_folders(self, **filters) -> list[Folder]:
        with self.snapshot():
            sources = self.reader.file_sources()
            folders = self.reader.folders(sources)
        out = [Folder(id=f['id'], source_id=f['source_id'], path=f['path'],
                      name=self._root_name(sources.get(f['source_id'])) if f['parent'] is None else f['name'],
                      parent=f['parent'])
               for f in folders.values()]
        return _filtered(out, filters)

    def _content_system_values(self, schema: _Schema, content_ids) -> dict[str, dict]:
        """`{width|height|format: {content_id: value}}`, read from the image system values."""
        out = {}
        for key in IMAGE_SYSTEM_KEYS:
            pid = schema.system.get(key)
            out[key] = {}
            if pid is not None and schema.properties[pid]['mode'] == MODE_FILE and content_ids:
                col = self.reader.load_column(pid, rows=content_ids)
                out[key] = dict(zip(col.ids, api_values(col.dtype, col.values)))
        return out

    @staticmethod
    def _created_at(ms):
        # 0 is "unknown" (e.g. IIIF files): the API shows None
        return None if not ms else local_datetime(ms)

    def _files(self, rows: list[dict], schema: _Schema) -> list[File]:
        content_ids = list({r['content_id'] for r in rows})   # API File = a `files` row
        hashes = self.reader.content_hashes(content_ids)
        sysv = self._content_system_values(schema, content_ids)
        return [File(id=r['id'], name=r['name'], folder_id=r['folder_id'],
                     sha1=hashes.get(r['content_id']), width=sysv['width'].get(r['content_id']),
                     height=sysv['height'].get(r['content_id']), format=sysv['format'].get(r['content_id']),
                     created_at=self._created_at(r['created_at']))
                for r in rows]

    def get_files(self, **filters) -> list[File]:
        with self.snapshot():
            rows = self.reader.files(ids=_as_list(filters.pop('id', None)),
                                     folder_ids=_as_list(filters.pop('folder_id', None)))
            files = self._files(rows, self.schema())
        return _filtered(files, filters)

    def _instances(self, rows: list[dict]) -> list[Instance]:
        firsts = [_first_content(r) for r in rows]
        hashes = self.reader.content_hashes({cid for cid, _f in firsts if cid is not None})
        return [Instance(id=r['id'], file_id=f, sha1=hashes.get(cid))
                for r, (cid, f) in zip(rows, firsts)]

    def get_instances(self, **filters) -> list[Instance]:
        with self.snapshot():
            # the reader narrows on any entry's file; `_filtered` keeps the API file (position 0)
            rows = self.reader.instances(ids=_as_list(filters.pop('id', None)),
                                         file_ids=_as_list(filters.get('file_id')))
            instances = self._instances(rows)
        return _filtered(instances, filters)

    def count_image_files(self) -> int:
        """Image files of the project, with or without an instance: a scan makes files and
        no instance, and thumbnails and vectors are computed per file (`get_image_stats`,
        `get_vector_stats`)."""
        return self.conn.execute(
            "SELECT COUNT(*) FROM contents WHERE kind = ? AND hash IS NOT NULL AND deleted = 0", (KIND_IMAGE,)).fetchone()[0]

    # --- value rows (API value structs) --------------------------------------------------------

    def _value_props(self, schema: _Schema, mode: str, tags: bool, pids) -> list[dict]:
        """User value properties of a mode: tag ones (`tags`) or the others. System properties
        are left out: the API sends width, height and format as file columns, never as value
        rows."""
        out = []
        for p in schema.properties.values():
            if p['mode'] != mode or p['dtype'] in SYSTEM_DTYPES:
                continue
            if p.get('system_key') is not None:
                continue
            if (p['dtype'] in TAG_DTYPES) != tags:
                continue
            if pids is not None and p['id'] not in pids:
                continue
            out.append(p)
        return out

    def get_instance_values(self, **filters) -> list[InstanceValue]:
        """Alive scalar values of instance-mode properties (tag cells are tag value rows:
        see `get_instance_tag_values`)."""
        pids = _as_list(filters.pop('property_id', None))
        rows = _as_list(filters.pop('instance_id', None))
        out = []
        with self.snapshot():
            for p in self._value_props(self.schema(), MODE_INSTANCE, False, pids):
                col = self.reader.load_column(p['id'], rows=rows)
                out += [InstanceValue(property_id=p['id'], instance_id=i, value=v, operation=OP_ALIVE)
                        for i, v in zip(col.ids, api_values(col.dtype, col.values))]
        return _filtered(out, filters)

    def get_sha1_values(self, **filters) -> list[Sha1Value]:
        pids = _as_list(filters.pop('property_id', None))
        sha1s = _as_list(filters.pop('sha1', None))
        out = []
        with self.snapshot():
            content_rows = None
            if sha1s is not None:
                content_rows = list(self.reader.content_ids(sha1s).values())
            props = self._value_props(self.schema(), MODE_FILE, False, pids)
            cols = [self.reader.load_column(p['id'], rows=content_rows) for p in props]
            hashes = self.reader.content_hashes({i for c in cols for i in c.ids})
            for col in cols:
                out += [Sha1Value(property_id=col.property_id, sha1=hashes.get(i), value=v,
                                  operation=OP_ALIVE)
                        for i, v in zip(col.ids, api_values(col.dtype, col.values))]
        return _filtered(out, filters)

    def get_file_values(self, **filters) -> list:
        """The API's old file mode holds no values."""
        return []

    def _tag_rows(self, mode: str, pids, rows):
        """(property_id, row_id, tag_id) of the tag cells of a mode, `multi_tags` and `tag`."""
        out = []
        for p in self._value_props(self.schema(), mode, True, pids):
            col = self.reader.load_column(p['id'], rows=rows)
            if col.dtype == codec.TAG:
                out += [(p['id'], r, t) for r, t in zip(col.ids, col.values)]
            else:
                out += [(p['id'], r, t) for r, tags in zip(col.ids, col.values) for t in tags]
        return out

    def get_instance_tag_values(self, **filters) -> list[InstanceTagValue]:
        pids = _as_list(filters.pop('property_id', None))
        rows = _as_list(filters.pop('instance_id', None))
        with self.snapshot():
            out = [InstanceTagValue(instance_id=r, property_id=p, tag_id=t, operation=OP_ALIVE)
                   for p, r, t in self._tag_rows(MODE_INSTANCE, pids, rows)]
        return _filtered(out, filters)

    def get_sha1_tag_values(self, **filters) -> list[Sha1TagValue]:
        pids = _as_list(filters.pop('property_id', None))
        sha1s = _as_list(filters.pop('sha1', None))
        with self.snapshot():
            rows = None if sha1s is None else list(self.reader.content_ids(sha1s).values())
            found = self._tag_rows(MODE_FILE, pids, rows)
            hashes = self.reader.content_hashes({r for _p, r, _t in found})
            out = [Sha1TagValue(sha1=hashes.get(r), property_id=p, tag_id=t, operation=OP_ALIVE)
                   for p, r, t in found]
        return _filtered(out, filters)

    def count_instance_values(self) -> int:
        return len(self.get_instance_values())

    def count_sha1_values(self) -> int:
        return len(self.get_sha1_values())

    def count_file_values(self) -> int:
        return 0

    def iter_instance_values(self, batch_size: int):
        rows = self.get_instance_values()
        for start in range(0, len(rows), batch_size):
            yield rows[start:start + batch_size]

    def iter_sha1_values(self, batch_size: int):
        rows = self.get_sha1_values()
        for start in range(0, len(rows), batch_size):
            yield rows[start:start + batch_size]

    def iter_file_values(self, batch_size: int):
        return iter(())

    def iter_instance_base(self, batch_size: int):
        """Batches of (ids, sha1s, file_ids) of every instance, in id order."""
        with self.snapshot():
            rows = self.reader.instances()
            hashes = self.reader.content_hashes()
        for start in range(0, len(rows), batch_size):
            batch = rows[start:start + batch_size]
            firsts = [_first_content(r) for r in batch]
            yield ([r['id'] for r in batch], [hashes.get(cid) for cid, _f in firsts],
                   [f for _img, f in firsts])

    def instances_base_lines(self, batch_size: int = _STREAM_BATCH):
        """`GET /instances/base` lines: `{ids, sha1s, file_ids}`, `total` on the first."""
        total = self.conn.execute("SELECT COUNT(*) FROM instances WHERE deleted = 0").fetchone()[0]
        first = True
        for ids, sha1s, file_ids in self.iter_instance_base(batch_size):
            line = {'ids': ids, 'sha1s': sha1s, 'file_ids': file_ids}
            if first:
                line['total'] = total
                first = False
            yield line

    # --- system values -------------------------------------------------------------------------

    def _file_info(self, file_ids) -> tuple[dict, dict, dict]:
        """(files by id, folder paths by id, source dtype by folder id) for these files."""
        files = {f['id']: f for f in self.reader.files(ids=file_ids)}
        sources = self.reader.file_sources()
        folders = self.reader.folders(sources)
        paths = {fid: f['path'] for fid, f in folders.items()}
        dtypes = {fid: (sources.get(f['source_id']) or {}).get('dtype') for fid, f in folders.items()}
        return files, paths, dtypes

    @staticmethod
    def _file_path(f: dict, paths: dict, dtypes: dict):
        """A file's full path: folder path + '/' + name; an IIIF file name that already is a
        URL is used alone."""
        name = f['name']
        if name is None:
            return None
        if dtypes.get(f['folder_id']) == 'iiif' and '://' in name:
            return name
        base = paths.get(f['folder_id'])
        return None if base is None else base.rstrip('/') + '/' + name

    def file_system_values(self, system_key: str, file_ids) -> dict:
        """`{file_id: value}` of a file-sourced system property."""
        files, paths, dtypes = self._file_info(list(file_ids))
        if system_key == 'path':
            return {fid: self._file_path(f, paths, dtypes) for fid, f in files.items()}
        if system_key == 'folder':
            return {fid: f['folder_id'] for fid, f in files.items()}
        if system_key == 'name':
            return {fid: f['name'] for fid, f in files.items()}
        if system_key == 'created_at':
            return {fid: self._created_at(f['created_at']) for fid, f in files.items()}
        raise ValueError(f"{system_key!r} is not a file-sourced system property")

    def _system_values(self, system_key: str, instance_ids=None, with_missing_files=False) -> dict:
        """`{instance_id: value}` of a computed system property. File-sourced ones only list
        instances with a file, unless `with_missing_files` (then None for the others)."""
        rows = [{'id': r['id'], 'content_id': cid, 'file_id': f}
                for r in self.reader.instances(ids=instance_ids) for cid, f in (_first_content(r),)]
        if system_key == 'id':
            return {r['id']: r['id'] for r in rows}
        if system_key == 'file_id':
            return {r['id']: r['file_id'] for r in rows}
        if system_key == 'sha1':
            hashes = self.reader.content_hashes({r['content_id'] for r in rows if r['content_id'] is not None})
            return {r['id']: hashes.get(r['content_id']) for r in rows}
        with_file = [r for r in rows if r['file_id'] is not None]
        by_file = self.file_system_values(system_key, {r['file_id'] for r in with_file}) if with_file else {}
        out = {r['id']: by_file.get(r['file_id']) for r in with_file}
        if with_missing_files:
            return {r['id']: out.get(r['id']) for r in rows}
        return out

    # --- columns -------------------------------------------------------------------------------

    def _expanded(self, prop: dict, instance_ids=None) -> tuple[list, list]:
        """(instance ids, API values) of a value property; content values expanded to every
        instance whose API content (position 0) it is."""
        if prop['mode'] == MODE_INSTANCE:
            col = self.reader.load_column(prop['id'], rows=instance_ids)
            return col.ids, api_values(col.dtype, col.values)
        m = self.reader.instance_files(instance_ids)
        firsts = [m.content_ids[m.offsets[k]] for k in range(len(m.instance_ids))]
        wanted = None if instance_ids is None else set(firsts)
        col = self.reader.load_column(prop['id'], rows=wanted)
        by_content = dict(zip(col.ids, api_values(col.dtype, col.values)))
        ids, values = [], []
        for i, cid in zip(m.instance_ids, firsts):
            if cid in by_content:
                ids.append(i)
                values.append(by_content[cid])
        return ids, values

    def _system_key(self, prop: dict | None, system_key):
        key = system_key or (prop['system_key'] if prop else None)
        return key if key in COMPUTED_SYSTEM_KEYS else None

    def get_values_for_instances(self, instance_ids, prop_id: int, mode: str,
                                 system_key: str | None) -> dict:
        """`{instance_id: value}` for one property and a subset of instances."""
        if not instance_ids:
            return {}
        with self.snapshot():
            prop = self._property(prop_id)
            key = self._system_key(prop, system_key)
            if key:
                return self._system_values(key, instance_ids)
            if mode == 'file':
                raise FileModeError(f"property {prop_id}")
            if prop is None:
                return {}
            ids, values = self._expanded(prop, list(instance_ids))
            return dict(zip(ids, values))

    def get_full_column(self, prop_id: int, mode: str, system_key: str | None) -> tuple[list, list]:
        """(instance_ids, values) of every instance with a value (exporter)."""
        with self.snapshot():
            prop = self._property(prop_id)
            key = self._system_key(prop, system_key)
            if key:
                found = self._system_values(key, with_missing_files=True)
                return list(found), list(found.values())
            if mode == 'file':
                raise FileModeError(f"property {prop_id}")
            if prop is None:
                return [], []
            return self._expanded(prop)

    def count_column_values(self, prop_id: int) -> tuple[int, str]:
        """(cells, mode): `'tag'` for tag properties, else the API mode."""
        with self.snapshot():
            prop = self._property(prop_id)
            key = self._system_key(prop, None)
            if key:
                return self.conn.execute("SELECT COUNT(*) FROM instances WHERE deleted = 0").fetchone()[0], 'id'
            if prop is None:
                return 0, 'id'
            ids, _ = self._expanded(prop)
            return len(ids), 'tag' if prop['dtype'] in TAG_DTYPES else API_MODE[prop['mode']]

    def column_lines(self, prop_id: int, batch_size: int = _STREAM_BATCH):
        """`GET /instances/column/{prop_id}`: StreamResult lines with
        `instance_values: [{property_id, ids, values}]` (values as JSON strings) and
        `state: {counter_instance_value, max_instance_value}`. Nothing for an empty column.
        Raises `KeyError` for an unknown property."""
        with self.snapshot():
            prop = self._property(prop_id)
            if prop is None:
                raise KeyError(prop_id)
            key = self._system_key(prop, None)
            if key:
                found = self._system_values(key)
                ids, values = list(found), list(found.values())
            else:
                ids, values = self._expanded(prop)
        n = len(ids)
        for start in range(0, n, batch_size):
            chunk_ids = ids[start:start + batch_size]
            yield StreamResult(
                instance_values=[InstanceValuesColumn(prop_id, chunk_ids,
                                                      [dumps(v) for v in values[start:start + batch_size]])],
                state=LoadState(counter_instance_value=start + len(chunk_ids), max_instance_value=n))

    def instance_values(self, instance_ids, prop_ids) -> dict:
        """`POST /instances/values`: `{instance_id: {prop_id: value}}`."""
        if not instance_ids or not prop_ids:
            return {}
        out: dict = {}
        with self.snapshot():
            props = {p.id: p for p in self.get_properties()}
            for pid in prop_ids:
                p = props.get(pid)
                if p is None:
                    continue
                found = self.get_values_for_instances(instance_ids, pid, p.mode or 'id', p.system_key)
                for iid, v in found.items():
                    out.setdefault(iid, {})[pid] = v
        return out

    # --- contents and paths --------------------------------------------------------------------

    def resolve_image_ref(self, sha1: str) -> dict | None:
        """`{'kind': 'local', 'path'}` or `{'kind': 'iiif', 'url', 'source_id'}` of the first
        file of a content (present files first), None when it has none."""
        try:
            blob = codec.hash_from_hex(sha1)
        except codec.ValueTypeError:
            return None
        with self.snapshot():
            row = self.conn.execute(
                "SELECT f.id, f.folder_id, f.name FROM contents i JOIN files f ON f.content_id = i.id "
                "WHERE i.hash = ? AND i.deleted = 0 AND f.deleted = 0 ORDER BY f.status, f.id LIMIT 1", (blob,)).fetchone()
            if row is None:
                return None
            file_id = row[0]
            files, paths, dtypes = self._file_info([file_id])
            source_id = self.conn.execute(
                "SELECT source_id FROM folders WHERE id = ? AND deleted = 0", (row[1],)).fetchone()
        path = self._file_path(files[file_id], paths, dtypes)
        if dtypes.get(row[1]) == 'iiif':
            return {'kind': 'iiif', 'url': path, 'source_id': source_id[0] if source_id else None}
        return None if path is None else {'kind': 'local', 'path': path}

    def get_file_path_for_sha1(self, sha1: str) -> str | None:
        ref = self.resolve_image_ref(sha1)
        return ref['path'] if ref and ref['kind'] == 'local' else None

    def get_local_paths(self) -> dict[str, str]:
        """`{sha1: local path}` for every content with a local file (first file wins)."""
        with self.snapshot():
            files = self.reader.files()
            sources = self.reader.file_sources()
            folders = self.reader.folders(sources)
            hashes = self.reader.content_hashes()
        paths = {fid: f['path'] for fid, f in folders.items()}
        dtypes = {fid: (sources.get(f['source_id']) or {}).get('dtype') for fid, f in folders.items()}
        out = {}
        for f in sorted(files, key=lambda f: (f['status'], f['id'])):
            if dtypes.get(f['folder_id']) == 'iiif':
                continue
            sha1 = hashes.get(f['content_id'])
            path = self._file_path(f, paths, dtypes)
            if sha1 is not None and path is not None:
                out.setdefault(sha1, path)
        return out

    # --- counts --------------------------------------------------------------------------------

    def get_tag_counts(self, property_id: int | None = None) -> list[dict]:
        """`[{tag_id, instance_count, sha1_count}]` by tag id: cells holding each tag
        (`multi_tags` rows and `tag` cells), instance-mode and content-mode."""
        counts: dict[int, list[int]] = {}
        with self.snapshot():
            schema = self.schema()
            for p in schema.properties.values():
                if p['dtype'] not in TAG_DTYPES or (property_id is not None and p['id'] != property_id):
                    continue
                slot = 0 if p['mode'] == MODE_INSTANCE else 1
                for t, n in self.reader.tag_counts(p['id']).items():
                    counts.setdefault(t, [0, 0])[slot] += n
        return [{'tag_id': t, 'instance_count': c[0], 'sha1_count': c[1]}
                for t, c in sorted(counts.items())]

    def count_instances_per_tag(self, property_id: int | None = None) -> dict[int, int]:
        return {c['tag_id']: c['instance_count'] for c in self.get_tag_counts(property_id)
                if c['instance_count']}

    def count_sha1s_per_tag(self, property_id: int | None = None) -> dict[int, int]:
        return {c['tag_id']: c['sha1_count'] for c in self.get_tag_counts(property_id)
                if c['sha1_count']}

    def count_instances_per_folder(self) -> dict[int, int]:
        """`{folder_id: instances under it}`, parents included."""
        with self.snapshot():
            # an instance has one position 0: count per file first (one scan of the map),
            # then join the few counted files; the join first read files in folder order (20x)
            direct = dict(self.conn.execute(
                "WITH c AS (SELECT file_id, COUNT(*) AS n FROM instance_files "
                "WHERE position = 0 AND file_id IS NOT NULL GROUP BY file_id) "
                "SELECT f.folder_id, SUM(c.n) FROM c JOIN files f ON f.id = c.file_id "
                "WHERE f.deleted = 0 GROUP BY f.folder_id").fetchall())
            parents = dict(self.conn.execute("SELECT id, parent FROM folders WHERE deleted = 0").fetchall())
        totals = dict(direct)
        for folder_id, n in direct.items():
            seen = {folder_id}
            ancestor = parents.get(folder_id)
            while ancestor is not None and ancestor not in seen:
                seen.add(ancestor)
                totals[ancestor] = totals.get(ancestor, 0) + n
                ancestor = parents.get(ancestor)
        return totals

    # --- init state ----------------------------------------------------------------------------

    @staticmethod
    def _to_dict(obj) -> dict:
        """An API struct as the routes send it (`_db_to_dict`: no `commit_id`, `operation`)."""
        # `__struct_fields__`, not `msgspec.structs.fields`: that one evaluates the class's
        # annotations on every call (1 s for the 37k tags of a large project)
        return {name: getattr(obj, name) for name in type(obj).__struct_fields__
                if name not in ('commit_id', 'operation')}

    def init_state(self) -> dict:
        """`GET /init_state`, in one snapshot."""
        with self.snapshot() as seq:
            return {
                'file_sources': [self._to_dict(x) for x in self.get_file_sources()],
                'folders': [self._to_dict(x) for x in self.get_folders()],
                'properties': [self._to_dict(x) for x in self.get_properties()],
                'property_groups': [self._to_dict(x) for x in self.get_property_groups()],
                'tags': [self._to_dict(x) for x in self.get_tags()],
                'sequence': seq,
            }

    # --- delta ---------------------------------------------------------------------------------

    def get_delta(self, since: int, full_prop_ids=None, point_prop_ids=None, instance_ids=None) -> dict:
        """Rows changed after `since`, deletes as structs with `operation = -1`,
        in one snapshot (readers rules 1 and 2). Keys: instances, empty_instances, files, folders, properties,
        property_groups, tags, instance_values, image_values, file_values, sequence.

        Rules: a scalar cell deleted is an `operation = -1` row, sent whatever the
        property filters, unless set again since; a `tag` / `multi_tags` cell touched is sent
        whole, `None` when empty, unfiltered; values of a property that is not alive are left
        out; the tags of a deleted tag list are deletes (dead rows, also found from the log).
        `files` holds the files changed since and those of the changed instances.
        """
        filtering = full_prop_ids is not None or point_prop_ids is not None
        full = set(full_prop_ids or [])
        point = set(point_prop_ids or [])
        point_rows = set(instance_ids or [])
        with self.snapshot():
            ch = self.reader.changes_since(since)
            schema = self.schema()
            props = schema.properties

            def kept(pid, row_id, table_id):
                if not filtering:
                    return True
                if table_id == CONTENT_VALUES:
                    return pid in full or pid in point
                return pid in full or (pid in point and row_id in point_rows)

            # schema rows: upserts newer than `since`, deletes from dead rows (deletes before
            # sets: an entity alive again is an upsert)
            dead = {t: [] for t in (PROPERTIES, PROPERTY_GROUPS, TAGS, TAG_LISTS)}
            for table_id, k1, _k2, _k3, _seq in ch.dead_rows:
                if table_id in dead and k1 not in dead[table_id]:
                    dead[table_id].append(k1)
            last_p, last_g, last_t = (self._last_commits(t) for t in (PROPERTIES, PROPERTY_GROUPS, TAGS))
            # a group or a parent tag back (or renamed) re-sends the rows naming it: readers
            # hide a reference to a dead row, so the front lost it (layout §3 notes, references)
            groups_back = {gid for gid, g in schema.groups.items() if g['sequence'] > since}
            properties = [self.api_property(p, last_p.get(pid)) for pid, p in props.items()
                          if p['sequence'] > since or p['property_group_id'] in groups_back]
            # a dead property leaves as a delete, unless the front never saw it (hidden)
            gone = [pid for pid in dead[PROPERTIES] if pid not in schema.hidden_properties]
            if not self.show_hidden:
                gone = [pid for pid in gone if self._logged_dtypes([pid])[pid] != codec.WEIGHTED_MULTI_TAGS]
            properties += [Property(id=pid, operation=OP_DELETED) for pid in gone if pid not in props]
            groups = [PropertyGroup(id=gid, name=g['name'], commit_id=last_g.get(gid), operation=OP_ALIVE)
                      for gid, g in schema.groups.items() if g['sequence'] > since]
            groups += [PropertyGroup(id=gid, operation=OP_DELETED) for gid in dead[PROPERTY_GROUPS]
                       if gid not in schema.groups]
            # no tag written since `since` (an import): the tag table is not read (`schema.tags`)
            tags = []
            if self.reader.conn.execute("SELECT 1 FROM tags WHERE sequence > ? LIMIT 1  -- any row",
                                        (since,)).fetchone():
                tags_back = {tid for tid, t in schema.tags.items() if t['sequence'] > since}
                tags = [self.api_tag(t, schema, last_t.get(tid)) for tid, t in schema.tags.items()
                        if t['sequence'] > since or tags_back.intersection(t['parents'] or ())]
            dead_tags = list(dead[TAGS])
            dead_lists = [lid for lid in dead[TAG_LISTS] if lid not in schema.lists]
            dead_tags += sorted(self.reader.tags_of_lists(dead_lists) - set(dead_tags))
            if not self.show_hidden:
                dead_tags = [tid for tid in dead_tags if self._last_list(tid) not in schema.hidden_lists]
            tags += [Tag(id=tid, operation=OP_DELETED) for tid in dead_tags if tid not in schema.tags]

            # values: (table_id, pid, row_id) -> API value, or _GONE for a scalar delete. The
            # content system values (width, height, format) are not sent: the API has them as
            # file columns, and the files of changed instances carry them
            system_pids = set(schema.system.values())
            cells: dict[tuple, object] = {}
            for table_id, k1, k2, _k3, _seq in ch.dead_rows:
                if table_id in (INSTANCE_VALUES, CONTENT_VALUES) and k1 not in system_pids:
                    dtype = schema.dtype(k1)
                    if dtype == codec.TAG:
                        cells[(table_id, k1, k2)] = None    # a tag cell emptied: an upsert of null
                    elif dtype is not None and dtype not in TAG_DTYPES and dtype not in codec.ROW_DTYPES:
                        cells[(table_id, k1, k2)] = _GONE
            for table_id, rows in ch.values.items():
                if table_id not in (INSTANCE_VALUES, CONTENT_VALUES):
                    continue
                for pid, row_id, value, _seq in rows:
                    dtype = schema.dtype(pid)
                    if dtype is None or dtype in codec.ROW_DTYPES or pid in system_pids:
                        continue
                    if dtype == codec.TAG or kept(pid, row_id, table_id):
                        cells[(table_id, pid, row_id)] = api_value(dtype, value)
                    elif cells.get((table_id, pid, row_id)) is _GONE:
                        del cells[(table_id, pid, row_id)]   # set again: no longer a delete
            for (table_id, pid, row_id), tag_ids in ch.tag_cells.items():
                if table_id not in (INSTANCE_TAG_VALUES, CONTENT_TAG_VALUES):
                    continue
                value_table = INSTANCE_VALUES if table_id == INSTANCE_TAG_VALUES else CONTENT_VALUES
                if schema.dtype(pid) == codec.MULTI_TAGS:
                    cells[(value_table, pid, row_id)] = sorted(tag_ids) or None
                elif schema.dtype(pid) == codec.WEIGHTED_MULTI_TAGS:   # plugin path only
                    cells[(value_table, pid, row_id)] = api_value(codec.WEIGHTED_MULTI_TAGS, sorted(tag_ids))

            content_ids = {row for (t, _p, row) in cells if t == CONTENT_VALUES}
            changed_instances = [{'id': r['id'], 'content_id': cid, 'file_id': f}
                                 for r in ch.instances for cid, f in (_first_content(r),)]
            # instances deleted in the window and not alive again (deletes before sets)
            alive_again = {r['id'] for r in changed_instances}
            dead_instances = sorted({k1 for table_id, k1, _k2, _k3, _seq in ch.dead_rows
                                     if table_id == INSTANCES and k1 not in alive_again})
            hashes = self.reader.content_hashes(content_ids | {r['content_id'] for r in changed_instances
                                                           if r['content_id'] is not None})
            file_ids = {f['id'] for f in ch.files} | {r['file_id'] for r in changed_instances
                                                     if r['file_id'] is not None}
            files = self._files(self.reader.files(ids=file_ids), schema) if file_ids else []
            folders_now = self.reader.folders()
            seq = ch.sequence

        instance_values, image_values = [], []
        for (table_id, pid, row_id), value in cells.items():
            if table_id == INSTANCE_VALUES:
                instance_values.append(
                    InstanceValue(property_id=pid, instance_id=row_id, operation=OP_DELETED)
                    if value is _GONE else
                    InstanceValue(property_id=pid, instance_id=row_id, value=value, operation=OP_ALIVE))
            else:
                sha1 = hashes.get(row_id)
                if sha1 is None:
                    continue   # a subcontent's cell: not in the API delta
                image_values.append(
                    Sha1Value(property_id=pid, sha1=sha1, operation=OP_DELETED)
                    if value is _GONE else
                    Sha1Value(property_id=pid, sha1=sha1, value=value, operation=OP_ALIVE))
        folders = [Folder(id=f['id'], source_id=f['source_id'], path=folders_now.get(f['id'], {}).get('path'),
                          name=f['name'], parent=f['parent']) for f in ch.folders]
        return {
            'instances': [Instance(id=r['id'], file_id=r['file_id'], sha1=hashes.get(r['content_id']))
                          for r in changed_instances],
            'empty_instances': dead_instances,
            'files': files,
            'folders': folders,
            'properties': properties,
            'property_groups': groups,
            'tags': tags,
            'instance_values': instance_values,
            'image_values': image_values,
            'file_values': [],
            'sequence': seq,
        }

    def delta_result(self, since: int, full_prop_ids=None, point_prop_ids=None,
                     instance_ids=None) -> StreamResult:
        """`GET /delta`: the StreamResult the route sends, built from `get_delta`."""
        raw = self.get_delta(since, full_prop_ids, point_prop_ids, instance_ids)
        file_map = {f.id: f for f in raw['files']}

        def upserts(rows):
            return [x for x in rows if x.operation != OP_DELETED]

        def deletes(rows):
            return [x.id for x in rows if x.operation == OP_DELETED]

        full_instances = []
        for inst in raw['instances']:
            f = file_map.get(inst.file_id)
            full_name = (f.name or '') if f else ''
            basename = os.path.basename(full_name)
            full_instances.append(FullInstance(
                id=inst.id, sha1=inst.sha1, name=basename, ahash='',
                width=(f.width or 0) if f else 0, height=(f.height or 0) if f else 0,
                url=full_name, folder_id=f.folder_id if f else None, file_id=inst.file_id,
                extension=os.path.splitext(basename)[1].lstrip('.'), properties={}))

        iv_cols: dict[int, InstanceValuesColumn] = {}
        delete_iv = []
        for iv in raw['instance_values']:
            if iv.operation == OP_DELETED:
                delete_iv.append({'property_id': iv.property_id, 'instance_id': iv.instance_id})
                continue
            col = iv_cols.setdefault(iv.property_id, InstanceValuesColumn(iv.property_id, [], []))
            col.ids.append(iv.instance_id)
            col.values.append(dumps(iv.value))
        sv_cols: dict[int, ImageValuesColumn] = {}
        delete_sv = []
        for sv in raw['image_values']:
            if sv.operation == OP_DELETED:
                delete_sv.append({'property_id': sv.property_id, 'sha1': sv.sha1})
                continue
            col = sv_cols.setdefault(sv.property_id, ImageValuesColumn(sv.property_id, [], []))
            col.sha1s.append(sv.sha1)
            col.values.append(dumps(sv.value))

        up_props, up_tags, up_groups = (upserts(raw[k]) for k in ('properties', 'tags', 'property_groups'))
        del_props, del_tags, del_groups = (deletes(raw[k]) for k in ('properties', 'tags', 'property_groups'))
        any_chunk = (full_instances or raw['empty_instances'] or up_props or up_tags or up_groups or del_props or del_tags
                     or del_groups or delete_iv or delete_sv)
        return StreamResult(
            state=LoadState(finished_property=True, finished_instance=True, finished_tags=True,
                            finished_instance_values=True, finished_image_values=True,
                            finished_file_values=True, finished_property_groups=True,
                            max_sequence=raw['sequence']),
            chunk=StreamChunk(
                instances=full_instances or None,
                empty_instances=raw['empty_instances'] or None,
                properties=[self._to_dict(p) for p in up_props] or None,
                tags=[self._to_dict(t) for t in up_tags] or None,
                property_groups=[self._to_dict(g) for g in up_groups] or None,
                empty_properties=del_props or None,
                empty_tags=del_tags or None,
                empty_property_groups=del_groups or None,
                empty_instance_values=delete_iv or None,
                empty_image_values=delete_sv or None,
            ) if any_chunk else None,
            instance_values=list(iv_cols.values()) or None,
            image_values=list(sv_cols.values()) or None,
        )


_GONE = object()   # a scalar cell deleted in the delta window
