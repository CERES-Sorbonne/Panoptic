"""Reads of data.db: columns of values, objects, and what changed since a sequence.

Values come out as stored: checkboxes as 0 / 1, dates as unix ms, hashes as bytes unless said
otherwise. A stored value of the wrong type is skipped, it never fails a read. Inside `snapshot()`
all reads see the same state; outside, each statement sees the latest one."""
import json
from contextlib import contextmanager
from dataclasses import dataclass, field

from panoptic_db.data import codec
from panoptic_db.data.resolver import logged_objects
from panoptic_db.data.schema import read_transaction
from panoptic_db.data.table_ids import (
    FILE_SOURCES, CONTENT_TAG_VALUES, CONTENT_VALUES, INSTANCE_TAG_VALUES, INSTANCE_VALUES,
    FILES, FOLDERS, CONTENTS, INSTANCES, MODE_CONTENT, LogKind, OP_CREATE, OP_DELETE, PROPERTIES,
    PROPERTY_GROUPS, TABLES, TABLE_MODE, TAG_TABLE_IDS, TAGS, TAG_LISTS, VALUE_TABLE_IDS, hidden_cells,
    value_table_id, visible_cells,
)

# SQL condition keeping the valid stored values of each type
_VALID_SQL = {
    codec.NUMBER: "typeof(value) IN ('integer', 'real')",
    codec.CHECKBOX: "typeof(value) = 'integer' AND value IN (0, 1)",
    codec.DATE: "typeof(value) = 'integer'",
    codec.COLOR: "typeof(value) = 'integer'",
    codec.TAG: "typeof(value) = 'integer' AND value >= 1",
    **{dtype: "typeof(value) = 'text'" for dtype in (*codec.TEXT_DTYPES, codec.ZONES)},
}

# Small tables, sent whole when one of their rows changed
SCHEMA_TABLES = {PROPERTIES: 'properties', PROPERTY_GROUPS: 'property_groups', TAGS: 'tags',
                 TAG_LISTS: 'tag_lists'}

_PROPERTY_COLUMNS = ('id', 'dtype', 'mode', 'name', 'writer', 'tag_list_id', 'property_group_id', 'sequence')
_FILE_COLUMNS = ('id', 'folder_id', 'content_id', 'name', 'created_at', 'sequence')
_INSTANCE_COLUMNS = ('id', 'sequence')
_SUBCONTENT_COLUMNS = ('id', 'parent_id', 'info', 'x0', 'y0', 'x1', 'y1', 'polygon',
                       'sequence')
_FOLDER_COLUMNS = ('id', 'source_id', 'parent', 'name', 'sequence')
_SOURCE_COLUMNS = ('id', 'dtype', 'name', 'root_url', 'sequence')
_COMMIT_COLUMNS = ('id', 'author', 'source', 'timestamp', 'group_id', 'active')
_CONTENT_COLUMNS = ('id', 'kind', 'hash', 'sequence')


# SQL condition on a deleted object `t`: what it belongs to is alive
_OWNERS_ALIVE = {
    PROPERTIES: "AND (t.tag_list_id IS NULL OR t.tag_list_id IN (SELECT id FROM tag_lists WHERE deleted = 0))",
    TAGS: "AND t.list_id IN (SELECT id FROM tag_lists WHERE deleted = 0)",
    FOLDERS: "AND EXISTS (SELECT 1 FROM file_sources s WHERE s.id = t.source_id AND s.deleted = 0) "
             "AND (t.parent IS NULL OR EXISTS (SELECT 1 FROM folders p WHERE p.id = t.parent AND p.deleted = 0))",
    FILES: "AND EXISTS (SELECT 1 FROM folders f WHERE f.id = t.folder_id AND f.deleted = 0) "
           "AND EXISTS (SELECT 1 FROM contents c WHERE c.id = t.content_id AND c.deleted = 0)",
    CONTENTS: "AND NOT EXISTS (SELECT 1 FROM content_zones z JOIN contents p ON p.id = z.parent_id "
              "WHERE z.content_id = t.id AND p.deleted = 1)",
}


class ReaderError(ValueError):
    """A read of an unknown property, or of one that stores no values."""


def _shown_zones(stored: str, dead_tags: set) -> list:
    zones = codec.decode_value(codec.ZONES, stored)
    return codec.without_labels(zones, dead_tags) if dead_tags else zones


@dataclass
class Column:
    """The cells of one property.

    `values[i]` is the value of the row `ids[i]`, ids ascending: a list of tag ids for `multi_tags`, a
    list of `(tag id, weight)` for `weighted_multi_tags`, a list of zones (`codec.encode_zones`) for `zones`.
    `skipped` counts the invalid stored values,
    when asked."""
    property_id: int
    dtype: str
    mode: str
    ids: list = field(default_factory=list)
    values: list = field(default_factory=list)
    skipped: int = 0


@dataclass
class InstanceContents:
    """The contents of each instance, as flat lists.

    Those of `instance_ids[k]` are `content_ids[offsets[k]:offsets[k + 1]]`, in order.
    An instance without content is not in it."""
    instance_ids: list = field(default_factory=list)
    offsets: list = field(default_factory=lambda: [0])
    content_ids: list = field(default_factory=list)

    def lists(self) -> dict[int, list[int]]:
        """instance id → its content ids, in order."""
        o = self.offsets
        return {iid: self.content_ids[o[k]:o[k + 1]] for k, iid in enumerate(self.instance_ids)}


@dataclass
class Changes:
    """Everything newer than `since`, as of `sequence`.

    Apply `dead_rows` first, then the rows. A row that died and came back is only among the rows."""
    since: int
    sequence: int
    dead_rows: list = field(default_factory=list)   # (table_id, k1, k2, tag id or 0, sequence), by sequence
    values: dict = field(default_factory=dict)   # table_id -> [(property_id, row_id, value, sequence)]
    # table_id -> [(property_id, row_id, tag_id, weight, sequence)]
    tag_rows: dict = field(default_factory=dict)
    # (table_id, property_id, row_id) -> the whole cell: tag ids, or (tag id, weight) when weighted
    tag_cells: dict = field(default_factory=dict)
    contents: list = field(default_factory=list)
    instances: list = field(default_factory=list)   # each with its whole `contents` list
    # instance id -> its whole list, None for a deleted instance
    instance_lists: dict = field(default_factory=dict)
    subcontents: list = field(default_factory=list)
    files: list = field(default_factory=list)
    folders: list = field(default_factory=list)
    small: dict = field(default_factory=dict)   # table name -> the whole table, only when it changed


def _dicts(columns, rows) -> list[dict]:
    return [dict(zip(columns, r)) for r in rows]


def _json_or_none(text):
    return None if text is None else json.loads(text)


# SQL: not a cell of a deleted property, which stays in its table, hidden. `+`: not by property
_ALIVE_PROPERTY = " AND +property_id NOT IN (SELECT id FROM properties WHERE deleted = 1)"

# Above this many tags back, read their cells by property instead of by tag
_BORN_BY_INDEX = 64


def _ids_json(ids) -> str:
    return json.dumps([int(i) for i in ids])


class Reader:
    """Reads on one connection from `schema.open_data_db`."""

    def __init__(self, conn):
        self.conn = conn

    # Snapshot

    @contextmanager
    def snapshot(self):
        """One read snapshot; yields its sequence. Inside an open transaction, reuses it."""
        if self.conn.in_transaction:
            yield self.sequence()
            return
        with read_transaction(self.conn) as (_cur, seq):
            yield seq

    def sequence(self) -> int:
        """The last sequence handed out."""
        return self.conn.execute("SELECT id FROM sequence").fetchone()[0]

    def erasure(self) -> int:
        """The sequence of the last compaction or erase: a client below it must reload."""
        return self.conn.execute("SELECT horizon FROM erasure").fetchone()[0]

    # The history

    def commits(self, before: int | None = None, limit: int = 100) -> list[dict]:
        """The last `limit` commits, newest first, those older than the commit `before` if given. A commit is
        `switchable` until it is compacted."""
        horizon = self.conn.execute("SELECT horizon FROM baseline").fetchone()[0]
        out = _dicts(_COMMIT_COLUMNS, self.conn.execute(
            f"SELECT {', '.join(_COMMIT_COLUMNS)} FROM commits WHERE id > 0 AND (?1 IS NULL OR id < ?1) "
            "ORDER BY id DESC LIMIT ?2", (before, limit)))
        for c in out:
            c['active'] = c['active'] == 1
            c['switchable'] = c['id'] > horizon   # a compaction never splits a group
        return out

    def deleted(self, table_id: int, before: int | None = None, limit: int = 100) -> list[dict]:
        """The last `limit` deleted objects of a table that a `Restore` can bring back, by id, highest first, those
        below the id `before` if given. Each has its `id` and its fields as they were written, and a subcontent its
        parent, zone and `info`. Not those whose creation is switched off, nor those hidden because what they
        belong to is."""
        info = TABLES.get(table_id)
        if info is None or info.log is not LogKind.CHANGES:
            raise ReaderError(f"table {table_id!r} holds no objects")
        with self.snapshot():
            ids = [r[0] for r in self.conn.execute(
                f"SELECT t.id FROM {info.table} t WHERE t.deleted = 1 AND (?1 IS NULL OR t.id < ?1) "
                f"{_OWNERS_ALIVE.get(table_id, '')} AND EXISTS (SELECT 1 FROM entity_log e CROSS JOIN commits c "
                "ON c.id = e.commit_id WHERE e.table_id = ?2 AND e.k1 = t.id AND e.k2 = 0 AND c.active = 1 "
                "AND (e.op = ?3 OR (e.op = ?4 AND e.changes IS NOT NULL))) ORDER BY t.id DESC LIMIT ?5",
                (before, table_id, OP_CREATE, OP_DELETE, limit))]
            logged = logged_objects(self.conn, table_id, ids)
            zones = self._zones(ids) if table_id == CONTENTS else {}
        return [{'id': i, **logged[i][0], **zones.get(i, {})} for i in ids]

    def _zones(self, ids) -> dict[int, dict]:
        """`{id: parent, zone and info}` of the subcontents among these contents, alive or not."""
        cols = ('parent_id', 'info', 'x0', 'y0', 'x1', 'y1', 'polygon')
        out = {}
        for i, *row in self.conn.execute(
                f"SELECT content_id, {', '.join(cols)} FROM content_zones "
                "WHERE content_id IN (SELECT value FROM json_each(?))", (_ids_json(ids),)):
            out[i] = z = dict(zip(cols, row))
            z['polygon'], z['info'] = _json_or_none(z['polygon']), _json_or_none(z['info'])
        return out

    # Properties and tags

    # A row keeps its reference to a deleted group or parent tag, so that both come back together;
    # reads leave it out.

    def properties(self) -> dict[int, dict]:
        """Every property by id, the built-in ones included."""
        rows = self.conn.execute(f"SELECT {', '.join(_PROPERTY_COLUMNS)} FROM properties WHERE deleted = 0 ORDER BY id")
        out = {r['id']: r for r in _dicts(_PROPERTY_COLUMNS, rows)}
        groups = {r[0] for r in self.conn.execute("SELECT id FROM property_groups WHERE deleted = 0")}
        for r in out.values():
            if r['property_group_id'] not in groups:
                r['property_group_id'] = None
        return out

    def property(self, pid: int) -> dict | None:
        row = self.conn.execute(f"SELECT {', '.join(_PROPERTY_COLUMNS)} FROM properties WHERE id = ? AND deleted = 0",
                                (pid,)).fetchone()
        if row is None:
            return None
        r = dict(zip(_PROPERTY_COLUMNS, row))
        if r['property_group_id'] is not None and self.conn.execute(
                "SELECT 1 FROM property_groups WHERE id = ? AND deleted = 0", (r['property_group_id'],)).fetchone() is None:
            r['property_group_id'] = None
        return r

    def property_groups(self) -> dict[int, dict]:
        rows = self.conn.execute("SELECT id, name, sequence FROM property_groups WHERE deleted = 0 ORDER BY id")
        return {r['id']: r for r in _dicts(('id', 'name', 'sequence'), rows)}

    def tag_lists(self) -> dict[int, dict]:
        rows = self.conn.execute("SELECT id, name, sequence FROM tag_lists WHERE deleted = 0 ORDER BY id")
        return {r['id']: r for r in _dicts(('id', 'name', 'sequence'), rows)}

    def tags(self) -> dict[int, dict]:
        cols = ('id', 'list_id', 'parents', 'value', 'color', 'sequence')
        out = {}
        for r in _dicts(cols, self.conn.execute(f"SELECT {', '.join(cols)} FROM tags WHERE deleted = 0 ORDER BY id")):
            r['parents'] = _json_or_none(r['parents'])
            out[r['id']] = r
        for r in out.values():
            if r['parents']:
                r['parents'] = [p for p in r['parents'] if p in out]
        for child, parent in loop_links({i: r['parents'] for i, r in out.items() if r['parents']}):
            out[child]['parents'].remove(parent)
        return out

    # Columns

    def _column_scope(self, pid: int, rows=None, roots_only: bool = False):
        """What a read of one property needs: (property, table info, row column, WHERE, params)."""
        prop = self.property(pid)
        if prop is None:
            raise ReaderError(f"property {pid} is not alive")
        dtype, mode = prop['dtype'], prop['mode']
        info = TABLES[value_table_id(mode, dtype)]
        row_col = info.keys[1]
        where = "property_id = ? AND deleted = 0"
        if roots_only:
            if mode != MODE_CONTENT:
                raise ReaderError(f"property {pid}: `roots_only` needs a property of contents")
            where += f" AND {row_col} NOT IN (SELECT content_id FROM content_zones)"
        params = [pid]
        if rows is not None:
            where += f" AND {row_col} IN (SELECT value FROM json_each(?))"
            params.append(_ids_json(rows))
        # filter the hidden cells only when the property has a dead tag
        if prop.get('tag_list_id') is None or self.conn.execute(
                "SELECT EXISTS (SELECT 1 FROM tags INDEXED BY tags_dead "
                "WHERE deleted = 1 AND list_id = ?)", (prop['tag_list_id'],)).fetchone()[0]:
            where += visible_cells(info.id, dtype)
        return prop, info, row_col, where, params

    def tag_counts(self, pid: int, roots_only: bool = False) -> dict[int, int]:
        """tag id → number of cells holding it, for a `tag`, `multi_tags` or `weighted_multi_tags`
        property."""
        with self.snapshot():
            prop, info, _row_col, where, params = self._column_scope(pid, roots_only=roots_only)
            if prop['dtype'] in (codec.MULTI_TAGS, codec.WEIGHTED_MULTI_TAGS):
                # by the tag index, already in tag order (`+` keeps SQLite off the primary key)
                sql = (f"SELECT tag_id, count(*) FROM {info.table} WHERE +{where} "
                       "AND tag_id IN (SELECT id FROM tags WHERE list_id = ?) GROUP BY tag_id")
                params = [*params, prop['tag_list_id']]
            elif prop['dtype'] == codec.TAG:
                sql = (f"SELECT value, count(*) FROM {info.table} WHERE {where} "
                       f"AND {_VALID_SQL[codec.TAG]} GROUP BY value")
            else:
                raise ReaderError(f"property {pid} is not a tag property")
            return dict(self.conn.execute(sql, params).fetchall())

    def load_column(self, pid: int, rows=None, count_skipped: bool = False,
                    roots_only: bool = False) -> Column:
        """The cells of one property. `rows` keeps only these row ids; `roots_only` leaves out the
        subcontents."""
        with self.snapshot():
            prop, info, row_col, where, params = self._column_scope(pid, rows, roots_only)
            dtype, mode = prop['dtype'], prop['mode']
            col = Column(pid, dtype, mode)
            if dtype == codec.WEIGHTED_MULTI_TAGS:
                col.skipped = self._group_weighted_rows(col, self.conn.execute(
                    f"SELECT {row_col}, tag_id, weight FROM {info.table} WHERE {where} "
                    f"ORDER BY {row_col}, tag_id", params))
                if not count_skipped:
                    col.skipped = 0
                return col
            if dtype == codec.MULTI_TAGS:
                self._group_tag_rows(col, self.conn.execute(
                    f"SELECT {row_col}, tag_id FROM {info.table} WHERE {where} "
                    f"ORDER BY {row_col}, tag_id", params))
                return col
            valid = _VALID_SQL[dtype]
            got = self.conn.execute(
                f"SELECT {row_col}, value FROM {info.table} WHERE {where} AND {valid} "
                f"ORDER BY {row_col}", params).fetchall()
            if got:
                col.ids, col.values = (list(t) for t in zip(*got))
            if dtype == codec.ZONES:
                dead = self._dead_tags()
                col.values = [_shown_zones(v, dead) for v in col.values]
            if count_skipped:
                total = self.conn.execute(
                    f"SELECT count(*) FROM {info.table} WHERE {where}", params).fetchone()[0]
                col.skipped = total - len(col.ids)
            return col

    def zones_labelled(self, pid: int, tag_id: int, min_weight: float = 0) -> list[tuple[int, int, float]]:
        """The `(content id, position, weight)` of the zones with this tag in a `zones` property. `position` is that
        of the zone in the list of its cell, from 0."""
        return self.conn.execute(
            "SELECT content_id, position, weight FROM zone_labels WHERE property_id = ? AND tag_id = ? AND weight >= ? "
            "AND tag_id IN (SELECT id FROM tags WHERE deleted = 0) AND EXISTS (SELECT 1 FROM properties WHERE id = ? "
            "AND deleted = 0) ORDER BY content_id, position", (pid, tag_id, min_weight, pid)).fetchall()

    def _dead_tags(self) -> set[int]:
        return {r[0] for r in self.conn.execute("SELECT id FROM tags WHERE deleted = 1")}

    @staticmethod
    def _group_tag_rows(col: Column, rows) -> None:
        # rows come in key order: one pass groups them by row
        last = None
        tags = None
        for row_id, tag_id in rows:
            if row_id != last:
                last = row_id
                tags = []
                col.ids.append(row_id)
                col.values.append(tags)
            tags.append(tag_id)

    @staticmethod
    def _group_weighted_rows(col: Column, rows) -> int:
        # returns the number of rows left out for a bad weight
        last = None
        cell = None
        bad = 0
        for row_id, tag_id, weight in rows:
            w = codec.decode_weight(weight)
            if w is None:
                bad += 1
                continue
            if row_id != last:
                last = row_id
                cell = []
                col.ids.append(row_id)
                col.values.append(cell)
            cell.append((tag_id, w))
        return bad

    # Instances and contents

    def instance_contents(self, ids=None) -> InstanceContents:
        """The contents of each instance, in order; `ids` keeps only these instances."""
        sql = "SELECT instance_id, content_id FROM instance_contents"
        params = ()
        if ids is not None:
            sql += " WHERE instance_id IN (SELECT value FROM json_each(?))"
            params = (_ids_json(ids),)
        out = InstanceContents()
        last = None
        for iid, content_id in self.conn.execute(sql + " ORDER BY instance_id, position", params):
            if iid != last:
                if last is not None:
                    out.offsets.append(len(out.content_ids))
                out.instance_ids.append(iid)
                last = iid
            out.content_ids.append(content_id)
        if last is not None:
            out.offsets.append(len(out.content_ids))
        return out

    def _attach_lists(self, rows: list[dict], every: bool = False) -> list[dict]:
        """Give each instance row its `contents` list. `every`: the rows are all the alive instances."""
        if rows:
            lists = self.instance_contents(None if every else [r['id'] for r in rows]).lists()
            for r in rows:
                r['contents'] = lists.get(r['id'], [])
        return rows

    def subcontents(self, ids=None, parent_ids=None) -> list[dict]:
        """The alive subcontents, by id, each with its zone, its `info` and its `parent_id`, a root content."""
        where, params = "", []
        if ids is not None:
            where += " AND z.content_id IN (SELECT value FROM json_each(?))"
            params.append(_ids_json(ids))
        if parent_ids is not None:
            where += " AND z.parent_id IN (SELECT value FROM json_each(?))"
            params.append(_ids_json(parent_ids))
        rows = _dicts(_SUBCONTENT_COLUMNS, self.conn.execute(
            "SELECT z.content_id, z.parent_id, z.info, z.x0, z.y0, z.x1, z.y1, z.polygon, c.sequence "
            f"FROM content_zones z JOIN contents c ON c.id = z.content_id AND c.deleted = 0{where} "
            "ORDER BY z.content_id", params))
        for r in rows:
            r['polygon'], r['info'] = _json_or_none(r['polygon']), _json_or_none(r['info'])
        return rows

    def content_hashes(self, ids=None) -> dict[int, str]:
        """Content id → hex sha1, for the alive contents."""
        if ids is None:
            rows = self.conn.execute("SELECT id, hash FROM contents WHERE deleted = 0")
        else:
            rows = self.conn.execute(
                "SELECT id, hash FROM contents WHERE deleted = 0 AND id IN (SELECT value FROM json_each(?))",
                (_ids_json(ids),))
        out = {}
        for content_id, blob in rows:
            if blob is not None and len(blob) == 21 and blob[0] == codec.HASH_SHA1:
                out[content_id] = blob[1:].hex()
        return out

    def content_ids(self, hexes) -> dict[str, int]:
        """Hex sha1 → content id, for the hashes of alive contents."""
        hexes = list(dict.fromkeys(hexes))
        out = {}
        for start in range(0, len(hexes), 500):
            chunk = hexes[start:start + 500]
            blobs = [codec.hash_from_hex(h) for h in chunk]
            marks = ', '.join('?' * len(blobs))
            for blob, content_id in self.conn.execute(
                    f"SELECT hash, id FROM contents WHERE deleted = 0 AND hash IN ({marks})", blobs):
                out[bytes(blob)[1:].hex()] = content_id
        return out

    # Sources, folders, files

    def file_sources(self) -> dict[int, dict]:
        rows = self.conn.execute(f"SELECT {', '.join(_SOURCE_COLUMNS)} FROM file_sources WHERE deleted = 0 ORDER BY id")
        return {r['id']: r for r in _dicts(_SOURCE_COLUMNS, rows)}

    def folders(self, sources: dict | None = None) -> dict[int, dict]:
        """Folders by id, each with its full `path`, None when its source or a parent is missing."""
        if sources is None:
            sources = self.file_sources()
        folders = {r['id']: r for r in _dicts(_FOLDER_COLUMNS, self.conn.execute(
            f"SELECT {', '.join(_FOLDER_COLUMNS)} FROM folders WHERE deleted = 0 ORDER BY id"))}
        for folder_id in folders:
            self._path_of(folder_id, folders, sources)
        return folders

    @staticmethod
    def _path_of(folder_id, folders, sources):
        """Set the `path` of a folder and of its parents."""
        chain = []
        current = folder_id
        while current in folders and 'path' not in folders[current]:
            chain.append(current)
            current = folders[current]['parent']
            if current in chain:   # a damaged file: no path, instead of no end
                break
        # `current` has its path, or is missing, or is None (the chain ends at a root)
        for fid in reversed(chain):
            f = folders[fid]
            if f['parent'] is None:
                source = sources.get(f['source_id'])
                f['path'] = source['root_url'] if source is not None else None
            else:
                parent = folders.get(f['parent'])
                base = parent.get('path') if parent is not None else None
                f['path'] = None if base is None else base.rstrip('/') + '/' + f['name']

    def files(self, ids=None, folder_ids=None, content_ids=None) -> list[dict]:
        """File rows by id. A content can have several, or none; a subcontent has none of its own."""
        where, params = ["deleted = 0"], []
        if ids is not None:
            where.append("id IN (SELECT value FROM json_each(?))")
            params.append(_ids_json(ids))
        if folder_ids is not None:
            where.append("folder_id IN (SELECT value FROM json_each(?))")
            params.append(_ids_json(folder_ids))
        if content_ids is not None:
            where.append("content_id IN (SELECT value FROM json_each(?))")
            params.append(_ids_json(content_ids))
        sql = f"SELECT {', '.join(_FILE_COLUMNS)} FROM files WHERE " + " AND ".join(where)
        return _dicts(_FILE_COLUMNS, self.conn.execute(sql + " ORDER BY id", params))

    def file_paths(self, files: list[dict]) -> dict[int, str | None]:
        """File id → original path or URL, of these rows of `files`. The file does not have to be on this
        computer. An IIIF file name that is a URL is used alone."""
        sources = self.file_sources()
        folders = self.folders(sources)
        out = {}
        for f in files:
            folder, name = folders.get(f['folder_id']) or {}, f['name']
            source = sources.get(folder.get('source_id')) or {}
            base = folder.get('path')
            if name is not None and source.get('dtype') == 'iiif' and '://' in name:
                out[f['id']] = name
            else:
                out[f['id']] = None if name is None or base is None else base.rstrip('/') + '/' + name
        return out

    def instances(self, ids=None, content_ids=None) -> list[dict]:
        """Instance rows, each with `contents`: its content ids, in order."""
        where, params = ["deleted = 0"], []
        if ids is not None:
            where.append("id IN (SELECT value FROM json_each(?))")
            params.append(_ids_json(ids))
        if content_ids is not None:
            where.append("id IN (SELECT instance_id FROM instance_contents "
                         "WHERE content_id IN (SELECT value FROM json_each(?)))")
            params.append(_ids_json(content_ids))
        sql = f"SELECT {', '.join(_INSTANCE_COLUMNS)} FROM instances WHERE " + " AND ".join(where)
        rows = _dicts(_INSTANCE_COLUMNS, self.conn.execute(sql + " ORDER BY id", params))
        return self._attach_lists(rows, every=ids is None and content_ids is None)

    # Changes since a sequence

    def changes_since(self, since: int) -> Changes | None:
        """What changed after `since`, in one snapshot. None: the client must load everything again, as it missed
        a compaction or an erase, or the file went back. `since = 0` is a client that has nothing yet: it misses nothing."""
        with self.snapshot() as seq:
            if 0 < since < self.erasure() or since > seq:
                return None
            ch = Changes(since=since, sequence=seq)
            ch.dead_rows = dead_rows(self.conn, since)
            # A dead tag hides its cells without writing them, so a delta must tell it: a `tag` cell holding
            # one is sent empty, and the cells of a tag back since then are sent again.
            tag_pids = {r[0] for r in self.conn.execute(
                "SELECT id FROM properties WHERE dtype = ? AND deleted = 0", (codec.TAG,))}
            born_rows = self.conn.execute("SELECT id, list_id FROM tags WHERE born > ? AND deleted = 0", (since,)).fetchall()
            born = _ids_json(t for t, _l in born_rows)
            any_born = bool(born_rows)
            # many tags: one range read per property; a few: the tag index
            by_range = len(born_rows) > _BORN_BY_INDEX
            born_lists = _ids_json({l for _t, l in born_rows})
            # the same for a deleted property: its cells are left out, and sent again when it comes back
            back = _ids_json(r[0] for r in self.conn.execute(
                "SELECT id FROM properties WHERE born > ? AND deleted = 0", (since,)))
            for table_id in (INSTANCE_VALUES, CONTENT_VALUES):
                info = TABLES[table_id]
                value = (f"CASE WHEN property_id IN (SELECT value FROM json_each(?)) AND "
                         f"{hidden_cells(table_id, codec.TAG)} THEN NULL ELSE value END")
                rows = self.conn.execute(
                    f"SELECT property_id, {info.keys[1]}, {value}, sequence FROM {info.table} "
                    f"WHERE sequence > ? AND deleted = 0{_ALIVE_PROPERTY}", (_ids_json(tag_pids), since)).fetchall()
                if back != '[]':
                    rows += self.conn.execute(
                        f"SELECT property_id, {info.keys[1]}, {value}, sequence FROM {info.table} WHERE property_id IN "
                        "(SELECT value FROM json_each(?)) AND sequence <= ? AND deleted = 0",
                        (_ids_json(tag_pids), back, since)).fetchall()
                if any_born:   # a range read per `tag` property of their lists: `value` has no index
                    rows += self.conn.execute(
                        f"SELECT property_id, {info.keys[1]}, value, sequence FROM {info.table} "
                        "WHERE property_id IN (SELECT id FROM properties WHERE dtype = ? AND deleted = 0 AND "
                        "tag_list_id IN (SELECT value FROM json_each(?))) AND value IN "
                        "(SELECT value FROM json_each(?)) AND sequence <= ? AND deleted = 0",
                        (codec.TAG, born_lists, born, since)).fetchall()
                if table_id == CONTENT_VALUES:
                    rows = self._zone_changes(rows, born, since)
                ch.values[table_id] = rows
            for table_id in (INSTANCE_TAG_VALUES, CONTENT_TAG_VALUES):
                info = TABLES[table_id]
                rows = self.conn.execute(
                    f"SELECT property_id, {info.keys[1]}, tag_id, weight, sequence FROM {info.table} "
                    f"WHERE sequence > ? AND deleted = 0{_ALIVE_PROPERTY}", (since,)).fetchall()
                if back != '[]':
                    rows += self.conn.execute(
                        f"SELECT property_id, {info.keys[1]}, tag_id, weight, sequence FROM {info.table} WHERE "
                        "property_id IN (SELECT value FROM json_each(?)) AND sequence <= ? AND deleted = 0",
                        (back, since)).fetchall()
                if any_born and by_range:
                    for (pid,) in self.conn.execute(
                            "SELECT id FROM properties WHERE deleted = 0 AND dtype IN (?, ?) AND mode = ? AND tag_list_id IN "
                            "(SELECT value FROM json_each(?))", (codec.MULTI_TAGS, codec.WEIGHTED_MULTI_TAGS,
                                                                  TABLE_MODE[table_id], born_lists)).fetchall():
                        rows += self.conn.execute(
                            f"SELECT property_id, {info.keys[1]}, tag_id, weight, sequence FROM {info.table} "
                            "WHERE property_id = ? AND +tag_id IN (SELECT value FROM json_each(?)) "
                            "AND sequence <= ? AND deleted = 0", (pid, born, since)).fetchall()
                elif any_born:
                    rows += self.conn.execute(
                        f"SELECT property_id, {info.keys[1]}, tag_id, weight, sequence FROM {info.table} "
                        f"WHERE tag_id IN (SELECT value FROM json_each(?)) AND sequence <= ? AND deleted = 0{_ALIVE_PROPERTY}",
                        (born, since)).fetchall()
                ch.tag_rows[table_id] = rows
            ch.tag_cells = self._touched_tag_cells(ch)
            ch.contents = _dicts(_CONTENT_COLUMNS, self.conn.execute(
                f"SELECT {', '.join(_CONTENT_COLUMNS)} FROM contents WHERE sequence > ? AND deleted = 0", (since,)))
            ch.instances = self._attach_lists(_dicts(_INSTANCE_COLUMNS, self.conn.execute(
                f"SELECT {', '.join(_INSTANCE_COLUMNS)} FROM instances WHERE sequence > ? AND deleted = 0", (since,))))
            ch.instance_lists = {k1: None for table_id, k1, _k2, _k3, _s in ch.dead_rows
                                 if table_id == INSTANCES}
            ch.instance_lists.update({r['id']: r['contents'] for r in ch.instances})
            ch.subcontents = self.subcontents(ids=[r['id'] for r in ch.contents]) if ch.contents else []
            ch.files = _dicts(_FILE_COLUMNS, self.conn.execute(
                f"SELECT {', '.join(_FILE_COLUMNS)} FROM files WHERE sequence > ? AND deleted = 0", (since,)))
            ch.folders = _dicts(_FOLDER_COLUMNS, self.conn.execute(
                f"SELECT {', '.join(_FOLDER_COLUMNS)} FROM folders WHERE sequence > ? AND deleted = 0", (since,)))
            ch.small = self._small_tables(since)
            return ch

    def _zone_changes(self, rows: list, born: str, since: int) -> list:
        """`rows` with the `zones` cells decoded, and those with a label of a tag in `born` added."""
        pids = {r[0] for r in self.conn.execute(
            "SELECT id FROM properties WHERE dtype = ? AND deleted = 0", (codec.ZONES,))}
        if not pids:
            return rows
        rows += self.conn.execute(
            "SELECT property_id, content_id, value, sequence FROM content_values WHERE (property_id, content_id) IN "
            "(SELECT property_id, content_id FROM zone_labels WHERE tag_id IN (SELECT value FROM json_each(?))) "
            f"AND sequence <= ? AND deleted = 0{_ALIVE_PROPERTY}", (born, since)).fetchall()
        dead = self._dead_tags()
        return [(pid, row_id, _shown_zones(value, dead), seq) if pid in pids else (pid, row_id, value, seq)
                for pid, row_id, value, seq in rows]

    def _touched_tag_cells(self, ch: Changes) -> dict:
        """The whole content now of every tag cell with a row in the window; [] when it is empty."""
        touched: dict[tuple, set] = {}
        for table_id, rows in ch.tag_rows.items():
            for pid, row_id, _tag, _w, _seq in rows:
                touched.setdefault((table_id, pid), set()).add(row_id)
        for table_id, k1, k2, _k3, _seq in ch.dead_rows:
            if table_id in TAG_TABLE_IDS:
                touched.setdefault((table_id, k1), set()).add(k2)
        weighted = {r[0] for r in self.conn.execute(
            "SELECT id FROM properties WHERE dtype = ? AND deleted = 0", (codec.WEIGHTED_MULTI_TAGS,))}
        cells = {}
        for (table_id, pid), row_ids in touched.items():
            info = TABLES[table_id]
            row_col = info.keys[1]
            for row_id in row_ids:
                cells[(table_id, pid, row_id)] = []
            rows = self.conn.execute(
                f"SELECT {row_col}, tag_id, weight FROM {info.table} WHERE property_id = ? AND deleted = 0 "
                f"AND {row_col} IN (SELECT value FROM json_each(?))" + visible_cells(table_id, None),
                (pid, _ids_json(row_ids)))
            is_weighted = pid in weighted
            for row_id, tag_id, weight in rows:
                key = (table_id, pid, row_id)
                if is_weighted:
                    w = codec.decode_weight(weight)
                    if w is not None:
                        cells[key].append((tag_id, w))
                else:
                    cells[key].append(tag_id)
        return cells

    def _small_tables(self, since: int) -> dict:
        """The small tables with a row newer than `since`, whole."""
        out = {}

        def changed(table_id: int) -> bool:
            return self.conn.execute(f"SELECT EXISTS (SELECT 1 FROM {TABLES[table_id].table} WHERE sequence > ?)  -- any row",
                                     (since,)).fetchone()[0] == 1

        readers = {'properties': self.properties, 'property_groups': self.property_groups,
                   'tags': self.tags, 'tag_lists': self.tag_lists}
        for table_id, table in SCHEMA_TABLES.items():
            # a property is read without its deleted group: the group alone changes, the property looks changed
            if changed(table_id) or (table_id == PROPERTIES and changed(PROPERTY_GROUPS)):
                out[table] = readers[table]()
        if changed(FILE_SOURCES):
            out['file_sources'] = self.file_sources()
        return out


def dead_rows(conn, since: int) -> list:
    """The rows that died after `since`: `(table_id, k1, k2, tag id or 0, sequence)`, by sequence."""
    out = []
    for info in TABLES.values():
        keys = list(info.keys) + ['0'] * (3 - len(info.keys))
        # the dead rows of objects are never removed by a delete, so their index grows: `+` keeps SQLite
        # on the sequence index, a range of recent rows. The dead index of cells is by sequence already
        cells = info.id in TAG_TABLE_IDS or info.id in VALUE_TABLE_IDS
        sql = (f"SELECT {info.id}, {', '.join(keys)}, sequence FROM {info.table} "
               f"WHERE sequence > ? AND {'' if cells else '+'}deleted = 1{_ALIVE_PROPERTY if cells else ''}")
        out += conn.execute(sql, (since,)).fetchall()
    out.sort(key=lambda t: t[4])
    return out


def hidden_tag_links(cur) -> set:
    """The `(child, parent)` links hidden to break the loops of tags."""
    tags = {i: json.loads(p) for i, p in cur.execute("SELECT id, parents FROM tags WHERE deleted = 0")}
    return loop_links({i: [p for p in parents if p in tags] for i, parents in tags.items() if parents})


def loop_links(parents: dict) -> set:
    """The `(child, parent)` links to hide so that no loop of tags is left. `parents`: tag -> its parents.
    Links are taken by lowest child id, then parent id; one is hidden when the links kept so far
    already lead from its parent up to its child."""
    up: dict = {}     # kept links: tag -> its kept parents
    down: dict = {}   # and the other way: tag -> its kept children
    hidden = set()
    for child in sorted(parents):
        for parent in sorted(set(parents[child])):
            if _leads_up(up, down, parent, child):
                hidden.add((child, parent))
            else:
                up.setdefault(child, []).append(parent)
                down.setdefault(parent, []).append(child)
    return hidden


def _leads_up(up: dict, down: dict, start, target) -> bool:
    """Whether the kept links lead from `start` up to `target`. Searched from both ends, growing
    the smaller side, so a long chain costs what its short side does."""
    if start == target:
        return True
    above, below = {start}, {target}
    rising, falling = [start], [target]
    while rising and falling:
        grow_up = len(above) <= len(below)
        frontier, links, mine, theirs = (rising, up, above, below) if grow_up else (falling, down, below, above)
        nxt = []
        for node in frontier:
            for other in links.get(node, ()):
                if other in theirs:
                    return True
                if other not in mine:
                    mine.add(other)
                    nxt.append(other)
        if grow_up:
            rising = nxt
        else:
            falling = nxt
    return False
