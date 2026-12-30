"""Read side of the API: reads data.db and returns the structs of `types`.

In a struct a content is a hex sha1, a value date an ISO string, a `tag` cell a list of one id, a
tag list the id of its property, and a mode `'id'`, `'sha1'` or, for some system properties,
`'file'`. An instance shows only the first content of its list, and its file.
One `Adapter` serves one thread at a time."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone

from panoptic.core.databases.data_api import types
from panoptic_databases.data import codec
from panoptic_databases.data.reader import Reader
from panoptic_databases.data.table_ids import (
    CONTENT_TAG_VALUES, CONTENT_VALUES, KIND_IMAGE, INSTANCE_TAG_VALUES, INSTANCE_VALUES, MODE_FILE, MODE_INSTANCE, PROPERTIES, PROPERTY_GROUPS,
    ROW_SYSTEM_KEYS, SYSTEM_PROPERTY_IDS, TAGS,
)

OP_ALIVE = 1      # the struct `operation` of an alive row
OP_DELETED = -1   # the struct `operation` of a delete row

API_MODE = {MODE_INSTANCE: 'id', MODE_FILE: 'sha1'}
STORED_MODE = {'id': MODE_INSTANCE, 'sha1': MODE_FILE}
TAG_DTYPES = frozenset({codec.TAG, codec.MULTI_TAGS})

# System properties with stored values, one per content.
IMAGE_SYSTEM_KEYS = ('width', 'height', 'format')

_STREAM_BATCH = 10_000


class FileModeError(ValueError):
    """A read or write named the API's old file mode, which holds no data."""

    def __init__(self, what: str):
        super().__init__(f"{what}: file-mode properties do not exist; "
                         "their values are instance values")


def local_datetime(ms: int) -> datetime:
    """UTC unix ms → naive local datetime."""
    return datetime.fromtimestamp(ms // 1000, tz=timezone.utc).astimezone().replace(
        tzinfo=None, microsecond=(ms % 1000) * 1000)


def commit_timestamp(ms: int) -> str:
    """UTC unix ms → `YYYY-MM-DDTHH:MM:SS.ffffff`, naive local time."""
    return local_datetime(ms).strftime('%Y-%m-%dT%H:%M:%S.%f')


def api_value(dtype: str, native):
    """A stored value → its API value; None when its type is not the dtype's."""
    if dtype == codec.MULTI_TAGS:
        return list(native) if native else None
    if dtype == codec.WEIGHTED_MULTI_TAGS:   # [[tag id, weight], …]
        return [list(e) for e in native] if native else None
    value = codec.decode_value(dtype, native)
    if dtype == codec.TAG:
        return None if value is None else [value]
    return value


def api_values(dtype: str, natives: list) -> list:
    """`api_value` over a column of valid values."""
    if dtype in (codec.NUMBER, codec.COLOR) or dtype in codec.TEXT_DTYPES:
        return natives
    if dtype == codec.CHECKBOX:
        return [v == 1 for v in natives]
    if dtype == codec.TAG:
        return [[v] for v in natives]
    if dtype == codec.MULTI_TAGS:
        return natives
    if dtype == codec.WEIGHTED_MULTI_TAGS:
        return [[list(e) for e in v] for v in natives]
    if dtype == codec.DATE:
        # a column repeats its dates: format each once
        seen = {}
        return [seen[v] if v in seen else seen.setdefault(v, codec.format_date(v)) for v in natives]
    return [api_value(dtype, v) for v in natives]


def _matches(obj, filters: dict) -> bool:
    """Whether the object passes the filters: a field equals a value, or is in a list. The reads
    return alive rows only: `operation` 0 or 1 keeps them all, -1 none."""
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
    """`(property ids, tag list ids)` not shown without `show_hidden`: the `weighted_multi_tags`
    properties, and the lists only they use."""
    hidden = {pid for pid, p in properties.items()
              if p['dtype'] == codec.WEIGHTED_MULTI_TAGS}
    shown_lists = {p['tag_list_id'] for pid, p in properties.items() if pid not in hidden}
    lists = {properties[pid]['tag_list_id'] for pid in hidden} - shown_lists - {None}
    return hidden, lists


def covers(reader: Reader, rows: list[dict]) -> list[tuple]:
    """The `(content_id, file_id)` each instance row shows: the first of its list, with the file of
    `Reader.shown_files`; (None, None) for an empty list."""
    return reader.shown_files(r['contents'][0] if r['contents'] else (None, None) for r in rows)


class _Schema:
    """The schema tables of one read, without what `front_hidden` names unless `show_hidden`."""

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
        # several properties may share a list: the lowest id names it
        self.list_owner = {}
        for pid, p in self.properties.items():
            if p['tag_list_id'] is not None:
                self.list_owner.setdefault(p['tag_list_id'], pid)
        self.system = {p['system_key']: pid for pid, p in self.properties.items() if p['system_key']}

    @property
    def tags(self) -> dict[int, dict]:
        """Read on first use: there can be many, and most commits touch none."""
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


class Adapter:
    """The reads of a data.db connection. `show_hidden`: also show what `front_hidden` names."""

    models = types

    def __init__(self, conn, show_hidden: bool = False):
        self.conn = conn
        self.reader = Reader(conn)
        self.show_hidden = show_hidden

    def snapshot(self):
        return self.reader.snapshot()

    # --- sequence and commits ---

    def get_sequence(self) -> int:
        """The last sequence given to a write."""
        return self.reader.sequence()

    def get_max_commit_id(self) -> int:
        return self.conn.execute("SELECT COALESCE(MAX(id), 0) FROM commits").fetchone()[0]

    def _commit(self, row) -> Commit:
        cid, group_id, source, ts, active, author = row
        # an ungrouped commit is its own group
        return self.models.Commit(id=cid, group_id=group_id if group_id is not None else cid, source=source,
                      timestamp=local_datetime(ts), active=active, author=author)

    _COMMIT_SQL = ("SELECT id, group_id, source, timestamp, active, author "
                   "FROM commits")

    def get_commits(self, offset: int = None, limit: int = None, group_id: int = None) -> list[Commit]:
        """The commits above the compaction horizon, newest first."""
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

    def get_commit_stats(self, commit_ids, counts=None) -> dict:
        """`{commit_id: {'tags': n, 'values': m}}`: how many tag cells and other cells each commit
        wrote. System properties are not counted, nor hidden ones without `show_hidden`. `counts`: a
        cache, `counts.get(ids, load)` calls `load` (`commit_counts`) for the commits it lacks."""
        stats = {cid: {'tags': 0, 'values': 0} for cid in commit_ids}
        if not stats:
            return stats
        ids = list(stats)
        per_commit = counts.get(ids, self.commit_counts) if counts else self.commit_counts(ids)
        rows = [(cid, t, k1, n) for cid in ids for t, k1, n in per_commit[cid]]
        dtypes = self._logged_dtypes({k1 for _c, t, k1, _n in rows if t in (INSTANCE_VALUES, CONTENT_VALUES)})
        # an import writes width, height and format: not user edits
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
        """`{commit_id: [(table_id, property_id, n)]}`: the log rows of value and tag cells."""
        out = {cid: [] for cid in commit_ids}
        for cid, table_id, k1, n in self.conn.execute(
                "SELECT commit_id, table_id, k1, COUNT(*) FROM entity_log "
                "WHERE commit_id IN (SELECT value FROM json_each(?)) AND table_id IN (?, ?, ?, ?) "
                "GROUP BY commit_id, table_id, k1",
                (json.dumps(list(out), separators=(',', ':')), INSTANCE_VALUES, CONTENT_VALUES,
                 INSTANCE_TAG_VALUES, CONTENT_TAG_VALUES)):
            out[cid].append((table_id, k1, n))
        return out

    def _logged_dtypes(self, pids) -> dict:
        """The dtype of each property; for a dead one, the last its log gives."""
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
        """The last tag list the log gives a tag."""
        row = self.conn.execute(
            "SELECT json_extract(changes, '$.list_id') FROM entity_log WHERE table_id = ? AND k1 = ? "
            "AND json_extract(changes, '$.list_id') IS NOT NULL ORDER BY commit_id DESC LIMIT 1",
            (TAGS, tid)).fetchone()
        return row[0] if row else None

    def commit_info(self, c: Commit) -> dict:
        return {'id': c.id, 'group_id': c.group_id, 'source': c.source,
                'timestamp': c.timestamp.strftime('%Y-%m-%dT%H:%M:%S.%f'),
                'active': c.active, 'author': c.author}

    def commits(self, limit: int = 500) -> list[dict]:
        """The last `limit` commits, newest first."""
        return [self.commit_info(c) for c in self.get_commits(limit=limit)]

    # --- schema ---

    def schema(self) -> _Schema:
        return _Schema(self.reader, self.show_hidden)

    def _property(self, pid: int) -> dict | None:
        """An alive property, None when it is dead or hidden."""
        p = self.reader.property(pid)
        if p is None or self.show_hidden:
            return p
        return None if pid in front_hidden({pid: p})[0] else p

    def _last_commits(self, table_id: int) -> dict:
        """`{k1: last active commit that logged it}`."""
        return dict(self.conn.execute(
            "SELECT e.k1, MAX(e.commit_id) FROM entity_log e JOIN commits c ON c.id = e.commit_id "
            "WHERE e.table_id = ? AND c.active = 1 GROUP BY e.k1", (table_id,)).fetchall())

    def api_property(self, p: dict, commit_id=None) -> Property:
        key = p['system_key']
        if key in self.models.SYSTEM_PROPERTY_MAP:
            mode = self.models.SYSTEM_PROPERTY_MAP[key].mode
        else:
            mode = API_MODE.get(p['mode'], p['mode'])
        return self.models.Property(id=p['id'], dtype=p['dtype'], mode=mode, name=p['name'],
                        access=p['access'], tag_list_id=None if key else p['id'],
                        system_key=key, property_group_id=p['property_group_id'],
                        commit_id=commit_id, operation=OP_ALIVE)

    def api_tag(self, t: dict, schema: _Schema, commit_id=None) -> Tag:
        return self.models.Tag(id=t['id'], list_id=schema.api_list_id(t['list_id']),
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
            groups = [self.models.PropertyGroup(id=g['id'], name=g['name'], commit_id=last.get(gid),
                                    operation=OP_ALIVE)
                      for gid, g in self.reader.property_groups().items()]
        return _filtered(groups, filters)

    def get_tags(self, **filters) -> list[Tag]:
        with self.snapshot():
            schema = self.schema()
            last = self._last_commits(TAGS)
            tags = [self.api_tag(t, schema, last.get(tid)) for tid, t in schema.tags.items()]
        return _filtered(tags, filters)

    # --- structure ---

    @staticmethod
    def _root_name(source: dict | None) -> str | None:
        """The name of a source's root folder, which is stored without one: the last part of a local
        path, the source's name for another source."""
        if source is None:
            return None
        if source['dtype'] != 'local' and source['name']:
            return source['name']
        root = (source['root_url'] or '').rstrip('/\\')
        return os.path.basename(root) or root

    def get_file_sources(self, **filters) -> list[FileSource]:
        out = []
        for sid, s in self.reader.file_sources().items():
            # `root_url` is '' until the root folder of a local source is imported
            out.append(self.models.FileSource(id=sid, dtype=s['dtype'], name=s['name'],
                                  root_url=s['root_url'] or None,
                                  metadata=s['metadata'] or None))
        return _filtered(out, filters)

    def get_folders(self, **filters) -> list[Folder]:
        with self.snapshot():
            sources = self.reader.file_sources()
            folders = self.reader.folders(sources)
        return _filtered([self._api_folder(f, sources) for f in folders.values()], filters)

    def _api_folder(self, f: dict, sources: dict) -> Folder:
        return self.models.Folder(
            id=f['id'], source_id=f['source_id'], path=f['path'], parent=f['parent'],
            name=self._root_name(sources.get(f['source_id'])) if f['parent'] is None else f['name'])

    def _content_system_values(self, schema: _Schema, content_ids) -> dict[str, dict]:
        """`{'width' | 'height' | 'format': {content_id: value}}`."""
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
        # 0 means unknown
        return None if not ms else local_datetime(ms)

    def _files(self, rows: list[dict], schema: _Schema) -> list[File]:
        content_ids = list({r['content_id'] for r in rows})
        hashes = self.reader.content_hashes(content_ids)
        sysv = self._content_system_values(schema, content_ids)
        return [self.models.File(id=r['id'], name=r['name'], folder_id=r['folder_id'],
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
        firsts = covers(self.reader, rows)
        hashes = self.reader.content_hashes({cid for cid, _f in firsts if cid is not None})
        return [self.models.Instance(id=r['id'], file_id=f, sha1=hashes.get(cid), content_id=cid)
                for r, (cid, f) in zip(rows, firsts)]

    def get_instances(self, **filters) -> list[Instance]:
        with self.snapshot():
            # an instance may show a file its list does not name: narrow by content, then
            # `_filtered` keeps those that show the file asked for
            files = _as_list(filters.get('file_id'))
            contents = None if files is None or None in files else \
                {f['content_id'] for f in self.reader.files(ids=files)}
            rows = self.reader.instances(ids=_as_list(filters.pop('id', None)), content_ids=contents)
            instances = self._instances(rows)
        return _filtered(instances, filters)

    def count_image_files(self) -> int:
        """The number of image contents, with or without an instance."""
        return self.conn.execute(
            "SELECT COUNT(*) FROM contents WHERE kind = ? AND hash IS NOT NULL AND deleted = 0", (KIND_IMAGE,)).fetchone()[0]

    # --- value rows (API value structs) ---

    def _value_props(self, schema: _Schema, mode: str, tags: bool, pids) -> list[dict]:
        """The user properties of a mode, those whose cells are tags (`tags`) or the others. System
        properties are left out: `File` carries width, height and format."""
        out = []
        for p in schema.properties.values():
            if p['mode'] != mode or p['system_key'] is not None:
                continue
            if (p['dtype'] in TAG_DTYPES) != tags:
                continue
            if pids is not None and p['id'] not in pids:
                continue
            out.append(p)
        return out

    def get_instance_values(self, **filters) -> list[InstanceValue]:
        """The instance values, without the tag cells (`get_instance_tag_values`)."""
        pids = _as_list(filters.pop('property_id', None))
        rows = _as_list(filters.pop('instance_id', None))
        out = []
        with self.snapshot():
            for p in self._value_props(self.schema(), MODE_INSTANCE, False, pids):
                col = self.reader.load_column(p['id'], rows=rows)
                out += [self.models.InstanceValue(property_id=p['id'], instance_id=i, value=v, operation=OP_ALIVE)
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
                out += [self.models.Sha1Value(property_id=col.property_id, sha1=hashes.get(i), value=v,
                                  operation=OP_ALIVE, content_id=i)
                        for i, v in zip(col.ids, api_values(col.dtype, col.values))]
        return _filtered(out, filters)

    def _tag_rows(self, mode: str, pids, rows):
        """`(property_id, row_id, tag_id)` of the tag cells of a mode."""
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
            out = [self.models.InstanceTagValue(instance_id=r, property_id=p, tag_id=t, operation=OP_ALIVE)
                   for p, r, t in self._tag_rows(MODE_INSTANCE, pids, rows)]
        return _filtered(out, filters)

    def get_sha1_tag_values(self, **filters) -> list[Sha1TagValue]:
        pids = _as_list(filters.pop('property_id', None))
        sha1s = _as_list(filters.pop('sha1', None))
        with self.snapshot():
            rows = None if sha1s is None else list(self.reader.content_ids(sha1s).values())
            found = self._tag_rows(MODE_FILE, pids, rows)
            hashes = self.reader.content_hashes({r for _p, r, _t in found})
            out = [self.models.Sha1TagValue(sha1=hashes.get(r), property_id=p, tag_id=t, operation=OP_ALIVE)
                   for p, r, t in found]
        return _filtered(out, filters)

    def iter_instance_base(self, batch_size: int):
        """Batches of `(ids, content_ids, sha1s, file_ids)` of every instance, by id."""
        with self.snapshot():
            rows = self.reader.instances()
            firsts = covers(self.reader, rows)
            hashes = self.reader.content_hashes()
        for start in range(0, len(rows), batch_size):
            shown = firsts[start:start + batch_size]
            yield ([r['id'] for r in rows[start:start + batch_size]], [cid for cid, _f in shown],
                   [hashes.get(cid) for cid, _f in shown], [f for _cid, f in shown])

    # --- system values ---

    def _system_values(self, prop_id: int, instance_ids=None, with_missing=False) -> dict:
        """`{instance_id: value}` of a property read from the rows. `with_missing`: None for the instances
        without a value."""
        col = self.reader.load_column(prop_id, rows=instance_ids)
        values = map(self._created_at, col.values) if col.dtype == codec.DATE else col.values
        found = dict(zip(col.ids, values))
        if with_missing:
            return {i: found.get(i) for (i,) in self.conn.execute("SELECT id FROM instances WHERE deleted = 0 ORDER BY id")}
        return found

    # --- columns ---

    def _expanded(self, prop: dict, instance_ids=None) -> tuple[list, list]:
        """`(instance ids, API values)` of a property. A content's value goes to every instance that
        shows it."""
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
        return key if key in ROW_SYSTEM_KEYS else None

    def get_values_for_instances(self, instance_ids, prop_id: int, mode: str,
                                 system_key: str | None) -> dict:
        """`{instance_id: value}` of one property."""
        if not instance_ids:
            return {}
        with self.snapshot():
            prop = self._property(prop_id)
            key = self._system_key(prop, system_key)
            if key:
                return self._system_values(SYSTEM_PROPERTY_IDS[key], instance_ids)
            if mode == 'file':
                raise FileModeError(f"property {prop_id}")
            if prop is None:
                return {}
            ids, values = self._expanded(prop, list(instance_ids))
            return dict(zip(ids, values))

    def get_full_column(self, prop_id: int, mode: str, system_key: str | None) -> tuple[list, list]:
        """`(instance_ids, values)` of the instances with a value; of every instance for a computed
        system property."""
        with self.snapshot():
            prop = self._property(prop_id)
            key = self._system_key(prop, system_key)
            if key:
                found = self._system_values(SYSTEM_PROPERTY_IDS[key], with_missing=True)
                return list(found), list(found.values())
            if mode == 'file':
                raise FileModeError(f"property {prop_id}")
            if prop is None:
                return [], []
            return self._expanded(prop)

    def instance_values(self, instance_ids, prop_ids) -> dict:
        """`{instance_id: {prop_id: value}}`."""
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

    # --- contents and paths ---

    def resolve_image_ref(self, content_id: int) -> dict | None:
        """Where to read a content: `{'kind': 'local', 'path'}` or `{'kind': 'iiif', 'url',
        'source_id'}`. None when it has no file."""
        with self.snapshot():
            file_ids = [r[0] for r in self.conn.execute(
                "SELECT id FROM files WHERE deleted = 0 AND content_id = ? ORDER BY id", (content_id,))]
            if not file_ids:
                return None
            files = {f['id']: f for f in self.reader.files(ids=file_ids)}
            paths = self.reader.file_paths(list(files.values()))
            sources, folders = self.reader.file_sources(), self.reader.folders()
            dtypes = {fid: (sources.get(f['source_id']) or {}).get('dtype') for fid, f in folders.items()}
            source_ids = dict(self.conn.execute(
                "SELECT id, source_id FROM folders WHERE deleted = 0 AND id IN "
                "(SELECT value FROM json_each(?))", (json.dumps([f['folder_id'] for f in files.values()]),)))
        refs = []
        for file_id in file_ids:
            folder_id = files[file_id]['folder_id']
            path = paths[file_id]
            if dtypes.get(folder_id) == 'iiif':
                refs.append({'kind': 'iiif', 'url': path, 'source_id': source_ids.get(folder_id)})
            elif path is not None:
                refs.append({'kind': 'local', 'path': path})
        return self._first_readable(refs)

    @staticmethod
    def _first_readable(refs: list[dict]) -> dict | None:
        """The first file that is on this computer (a remote one counts), else the first one. A single
        file is not checked."""
        if len(refs) < 2:
            return refs[0] if refs else None
        return next((r for r in refs if r['kind'] != 'local' or os.path.isfile(r['path'])), refs[0])

    def get_file_path(self, content_id: int) -> str | None:
        ref = self.resolve_image_ref(content_id)
        return ref['path'] if ref and ref['kind'] == 'local' else None

    def get_local_paths(self) -> dict[int, str]:
        """`{content_id: path}` of the contents with a local file, chosen by `_first_readable`."""
        with self.snapshot():
            files = self.reader.files()
            sources = self.reader.file_sources()
            folders = self.reader.folders(sources)
            paths = self.reader.file_paths(files)
        dtypes = {fid: (sources.get(f['source_id']) or {}).get('dtype') for fid, f in folders.items()}
        refs: dict[int, list[dict]] = {}
        for f in files:
            if dtypes.get(f['folder_id']) == 'iiif':
                continue
            path = paths[f['id']]
            if path is not None:
                refs.setdefault(f['content_id'], []).append({'kind': 'local', 'path': path})
        return {cid: self._first_readable(held)['path'] for cid, held in refs.items()}

    # --- counts ---

    def get_tag_counts(self, property_id: int | None = None) -> list[dict]:
        """`[{tag_id, instance_count, sha1_count}]`, by tag id: the cells holding each tag."""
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

    def count_instances_per_folder(self) -> dict[int, int]:
        """`{folder_id: number of instances in it and its subfolders}`."""
        with self.snapshot():
            # count per file before the join: much faster than joining first
            direct = dict(self.conn.execute(
                "WITH c AS (SELECT file_id, COUNT(*) AS n FROM instance_files "
                "WHERE position = 0 AND file_id IS NOT NULL GROUP BY file_id) "
                "SELECT f.folder_id, SUM(c.n) FROM c JOIN files f ON f.id = c.file_id "
                "WHERE f.deleted = 0 GROUP BY f.folder_id").fetchall())
            # an instance whose file is gone shows another of its content (`Reader.shown_files`)
            lost = dict(self.conn.execute(
                "SELECT content_id, COUNT(*) FROM instance_files WHERE position = 0 AND (file_id IS NULL "
                "OR file_id IN (SELECT id FROM files WHERE deleted = 1)) GROUP BY content_id").fetchall())
            if lost:
                first = self.reader.first_files(lost)
                folder_of = {f['id']: f['folder_id'] for f in self.reader.files(ids=set(first.values()))}
                for content_id, file_id in first.items():
                    folder_id = folder_of[file_id]
                    direct[folder_id] = direct.get(folder_id, 0) + lost[content_id]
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
