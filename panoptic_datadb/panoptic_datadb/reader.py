"""Reader of data.db: column loads per level, the
instance → contents map, subcontents, schema and structure reads, changes since a sequence,
dead-cell erase (layout §1 operations 1 and 3, §2, §7 readers).

Values come out native, as stored (layout §4): numbers as int / float, checkboxes 0 / 1, dates as
unix ms, colors and tag ids as int, texts as str. A stored value of the wrong SQLite type (an
outside writer's) is skipped and counted, never fails a load (note 05 §3.2). The API shapes
(hex sha1, ISO dates, `tag` cells as lists) are the adapter's (`adapter.py`).

Every method reads through `self.conn`. Called inside `snapshot()`, all reads see the file at
one sequence; called outside, each statement sees the file as it is when it runs.
"""
import json
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field

from panoptic_datadb import codec
from panoptic_datadb.schema import read_transaction
from panoptic_datadb.table_ids import (
    FILE_SOURCES, CONTENT_TAG_VALUES, CONTENT_VALUES, INSTANCE_TAG_VALUES, INSTANCE_VALUES,
    INSTANCES, MODE_LEVELS, PROPERTIES, PROPERTY_GROUPS, TABLES, TAG_TABLE_IDS,
    TAGS, TAG_LISTS, VALUE_TABLE_IDS, canonical_level, hidden_cells, level_filter, value_table_id, visible_cells,
)
from panoptic_datadb.resolver import TABLE_MODE
from panoptic_datadb.writer import SYSTEM_DTYPES

# SQL condition keeping the stored values of the SQLite type their dtype stores (layout §4).
_VALID_SQL = {
    codec.NUMBER: "typeof(value) IN ('integer', 'real')",
    codec.CHECKBOX: "typeof(value) = 'integer' AND value IN (0, 1)",
    codec.DATE: "typeof(value) = 'integer'",
    codec.COLOR: "typeof(value) = 'integer'",
    codec.TAG: "typeof(value) = 'integer' AND value >= 1",
    **{dtype: "typeof(value) = 'text'" for dtype in codec.TEXT_DTYPES},
}

# Small tables re-read whole when one of their rows (live or dead) is newer (readers rule 3).
SCHEMA_TABLES = {PROPERTIES: 'properties', PROPERTY_GROUPS: 'property_groups', TAGS: 'tags',
                 TAG_LISTS: 'tag_lists'}

_PROPERTY_COLUMNS = ('id', 'dtype', 'mode', 'name', 'access', 'tag_list_id', 'system_key',
                     'property_group_id', 'sequence')
_FILE_COLUMNS = ('id', 'folder_id', 'content_id', 'name', 'created_at', 'sequence')
_INSTANCE_COLUMNS = ('id', 'key', 'sequence')
# a subcontent: its `contents` row's id and sequence, its zone, and its root content
_SUBCONTENT_COLUMNS = ('id', 'parent_id', 'root_id', 'label', 'x0', 'y0', 'x1', 'y1', 'polygon',
                       'sequence')
# the alive subcontents with their root: one walk up `content_zones` per subcontent
_SUBCONTENTS_SQL = (
    "WITH RECURSIVE up(id, at) AS ("
    "  SELECT z.content_id, z.parent_id FROM content_zones z JOIN contents c ON c.id = z.content_id AND c.deleted = 0{where}"
    "  UNION ALL SELECT up.id, z.parent_id FROM up JOIN content_zones z ON z.content_id = up.at) "
    "SELECT z.content_id, z.parent_id, "
    "  (SELECT up.at FROM up WHERE up.id = z.content_id "
    "   AND up.at NOT IN (SELECT content_id FROM content_zones)), "
    "  z.label, z.x0, z.y0, z.x1, z.y1, z.polygon, c.sequence "
    "FROM content_zones z JOIN contents c ON c.id = z.content_id AND c.deleted = 0{where} ORDER BY z.content_id")
_FOLDER_COLUMNS = ('id', 'source_id', 'parent', 'name', 'sequence')
_SOURCE_COLUMNS = ('id', 'dtype', 'name', 'root_url', 'metadata', 'sequence')
_CONTENT_COLUMNS = ('id', 'kind', 'hash', 'size', 'sequence')

# Above this many cells of one property, a delta reads the property's whole range instead of
# one key lookup per cell.
_RANGE_ABOVE = 2000


class ReaderError(ValueError):
    """A read the layout cannot answer: unknown property, or a property with no value table."""


@dataclass
class Column:
    """One property's cells at one level. `ids` are instance or content ids (`level`: root
    contents, or subcontents), ascending.

    `values[i]` is the native value of `ids[i]`: one tag id for `tag`, the list of tag ids of
    the cell for `multi_tags`, the list of `(tag id, weight)` for `weighted_multi_tags`.
    `skipped` counts the stored values (or weighted rows) of the wrong type left out (counted
    only when asked).
    """
    property_id: int
    dtype: str
    mode: str
    ids: list = field(default_factory=list)
    values: list = field(default_factory=list)
    skipped: int = 0
    level: str = ''


@dataclass
class InstanceFiles:
    """The instance → contents map as a CSR (layout §3 notes, instances): the contents of
    `instance_ids[k]` are `content_ids[offsets[k]:offsets[k + 1]]`, in `position` order, with
    their file hints in `file_ids`. Instances with an empty list are not in it."""
    instance_ids: list = field(default_factory=list)
    offsets: list = field(default_factory=lambda: [0])
    content_ids: list = field(default_factory=list)
    file_ids: list = field(default_factory=list)

    def lists(self) -> dict[int, list[tuple]]:
        """instance id → [(content_id, file_id), …] in position order."""
        o, im, fi = self.offsets, self.content_ids, self.file_ids
        return {iid: list(zip(im[o[k]:o[k + 1]], fi[o[k]:o[k + 1]]))
                for k, iid in enumerate(self.instance_ids)}


@dataclass
class Changes:
    """Everything newer than `since`, read in one snapshot at `sequence` (readers rule 1).

    Apply `dead_rows` first, then the rows (readers rule 2). `dead_rows` are the rows
    (`deleted = 1`) newer than `since`, as `(table_id, k1, k2, k3, sequence)` (`dead_rows`); a
    row that died and came back in the window shows only as alive.
    """
    since: int
    sequence: int
    dead_rows: list = field(default_factory=list)   # (table_id, k1, k2, k3, sequence), by sequence
    values: dict = field(default_factory=dict)       # table_id (1, 2) -> [(property_id, row_id, value, sequence)]
    # table_id (4, 5) -> [(property_id, row_id, tag_id, weight, sequence)]; weight None for multi_tags
    tag_rows: dict = field(default_factory=dict)
    # (table_id, property_id, row_id) -> the cell now: tag ids, or (tag id, weight) when weighted
    tag_cells: dict = field(default_factory=dict)
    contents: list = field(default_factory=list)       # rows with sequence > since (dicts)
    instances: list = field(default_factory=list)    # each with its whole `contents` list (rule 3)
    # instance id -> its list now, re-read whole; None for an instance deleted in the window
    instance_lists: dict = field(default_factory=dict)
    # subcontents whose `contents` row is newer than since (`Reader.subcontents` rows); their
    # deletes are dead content (14) rows
    subcontents: list = field(default_factory=list)
    files: list = field(default_factory=list)
    folders: list = field(default_factory=list)
    small: dict = field(default_factory=dict)        # table name -> whole table, only when changed


def _dicts(columns, rows) -> list[dict]:
    return [dict(zip(columns, r)) for r in rows]


def _json_or_none(text):
    return None if text is None else json.loads(text)


# above this many tags born in a delta window, their rows are read by property range
_BORN_BY_INDEX = 64


def _ids_json(ids) -> str:
    return json.dumps([int(i) for i in ids])


class Reader:
    """Layout-level reads on one connection from `schema.open_data_db`."""

    def __init__(self, conn):
        self.conn = conn

    # --- snapshot ------------------------------------------------------------------------------

    @contextmanager
    def snapshot(self):
        """One read snapshot (readers rule 1); yields `sequence.id` in it.

        Re-entrant: inside an open transaction on the same connection it reuses that
        transaction's snapshot.
        """
        if self.conn.in_transaction:
            yield self.sequence()
            return
        with read_transaction(self.conn) as (_cur, seq):
            yield seq

    def sequence(self) -> int:
        """The last sequence handed out (layout §7 writers rule 1)."""
        return self.conn.execute("SELECT id FROM sequence").fetchone()[0]

    def erasure(self) -> tuple[int, int]:
        """`(horizon, count)` of the `erasure` row (layout §7 readers rule 4): a client whose last
        sequence is below `horizon` must reload; `count` moves when an erase removes or rewrites
        log or commit rows. `(0, 0)` on a file without the table (read-only, not upgraded)."""
        try:
            row = self.conn.execute("SELECT horizon, count FROM erasure").fetchone()
        except sqlite3.OperationalError as e:
            if 'no such table' not in str(e):
                raise
            return (0, 0)
        return (0, 0) if row is None else (row[0], row[1])

    def stale(self, since: int) -> bool:
        """A client at `since` must reload: an erase removed rows it cannot get from the delta, or
        the file went back (a restored backup) and the client is ahead of it. `since = 0` is a
        client with nothing yet: it misses nothing."""
        return 0 < since < self.erasure()[0] or since > self.sequence()

    # --- schema --------------------------------------------------------------------------------

    # A reference to a deleted schema row is hidden on read (layout §3 notes, references): the
    # row keeps it, so an undo of the delete brings the link back, but readers never see a dead
    # id: a property's group reads as None, a tag's dead parents are left out.

    def properties(self) -> dict[int, dict]:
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
        """Tags by id; `parents` decoded from its JSON array (layout §3), dead parents left out."""
        cols = ('id', 'list_id', 'parents', 'value', 'color', 'sequence')
        out = {}
        for r in _dicts(cols, self.conn.execute(f"SELECT {', '.join(cols)} FROM tags WHERE deleted = 0 ORDER BY id")):
            r['parents'] = _json_or_none(r['parents'])
            out[r['id']] = r
        for r in out.values():
            if r['parents']:
                r['parents'] = [p for p in r['parents'] if p in out]
        return out

    def tags_of_lists(self, list_ids) -> set[int]:
        """Every tag ever created in these tag lists, from `entity_log` (layout §3, finding owned
        rows): the tags of a dead list, alive or not when it died."""
        out = set()
        for list_id in list_ids:
            out.update(r[0] for r in self.conn.execute(
                "SELECT DISTINCT k1 FROM entity_log WHERE table_id = ? "
                "AND json_extract(changes, '$.list_id') = ?", (TAGS, list_id)))
        return out

    # --- columns -------------------------------------------------------------------------------

    def _column_scope(self, pid: int, rows=None, level: str | None = None):
        """What `load_column` reads for one property: (property row, table info, level, row
        column, WHERE clause, params). Dead tags' cells are filtered out."""
        prop = self.property(pid)
        if prop is None:
            raise ReaderError(f"property {pid} is not alive")
        dtype, mode = prop['dtype'], prop['mode']
        if dtype in SYSTEM_DTYPES:
            raise ReaderError(f"property {pid}: a {dtype} system property has no value table")
        try:
            info = TABLES[value_table_id(mode, dtype, level)]
        except ValueError as e:
            raise ReaderError(f"property {pid}: {e}") from None
        level = canonical_level(level) if level is not None else MODE_LEVELS[mode][0]
        row_col = info.keys[1]
        where = "property_id = ? AND deleted = 0" + level_filter(level, row_col)
        params = [pid]
        if rows is not None:
            where += f" AND {row_col} IN (SELECT value FROM json_each(?))"
            params.append(_ids_json(rows))
        # the cells of a dead tag are hidden; no dead tag in the property's list: none to hide
        if prop.get('tag_list_id') is None or self.conn.execute(
                "SELECT EXISTS (SELECT 1 FROM tags INDEXED BY tags_dead "
                "WHERE deleted = 1 AND list_id = ?)", (prop['tag_list_id'],)).fetchone()[0]:
            where += visible_cells(info.id, dtype)
        return prop, info, level, row_col, where, params

    def tag_counts(self, pid: int) -> dict[int, int]:
        """tag id → cells of a `tag` or `multi_tags` property holding it, as `load_column`
        would return them, counted in SQL."""
        with self.snapshot():
            prop, info, _level, _row_col, where, params = self._column_scope(pid)
            if prop['dtype'] == codec.MULTI_TAGS:
                sql = f"SELECT tag_id, count(*) FROM {info.table} WHERE {where} GROUP BY tag_id"
            elif prop['dtype'] == codec.TAG:
                sql = (f"SELECT value, count(*) FROM {info.table} WHERE {where} "
                       f"AND {_VALID_SQL[codec.TAG]} GROUP BY value")
            else:
                raise ReaderError(f"property {pid} is not a tag property")
            return dict(self.conn.execute(sql, params).fetchall())

    def load_column(self, pid: int, rows=None, count_skipped: bool = False,
                    level: str | None = None) -> Column:
        """Every cell of one property at one level: one range read of its table (layout §1
        operation 1, note 05 §5.2).

        `level` is the row level: None = the mode's first (instances, or root contents for a
        'file' property); `LEVEL_SUBCONTENT` reads a 'file' property's cells on subcontents.
        `rows` restricts the read to these row ids of that level.
        """
        with self.snapshot():
            prop, info, level, row_col, where, params = self._column_scope(pid, rows, level)
            dtype, mode = prop['dtype'], prop['mode']
            col = Column(pid, dtype, mode, level=level)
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
            if count_skipped:
                total = self.conn.execute(
                    f"SELECT count(*) FROM {info.table} WHERE {where}", params).fetchone()[0]
                col.skipped = total - len(col.ids)
            return col

    @staticmethod
    def _group_tag_rows(col: Column, rows) -> None:
        # rows come in key order (property, row, tag): one pass groups them by row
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
        # as _group_tag_rows, cells of (tag id, weight); a row with a bad weight is left out
        # and counted (note 05 §3.2). Returns the count.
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

    # --- identity ------------------------------------------------------------------------------

    def instance_files(self, ids=None) -> InstanceFiles:
        """The instance → images map: one scan of `instance_files` in key order, so each
        instance's images come in `position` order (layout §3 notes, instances)."""
        sql = "SELECT instance_id, content_id, file_id FROM instance_files"
        params = ()
        if ids is not None:
            sql += " WHERE instance_id IN (SELECT value FROM json_each(?))"
            params = (_ids_json(ids),)
        out = InstanceFiles()
        last = None
        for iid, content_id, file_id in self.conn.execute(sql + " ORDER BY instance_id, position", params):
            if iid != last:
                if last is not None:
                    out.offsets.append(len(out.content_ids))
                out.instance_ids.append(iid)
                last = iid
            out.content_ids.append(content_id)
            out.file_ids.append(file_id)
        if last is not None:
            out.offsets.append(len(out.content_ids))
        return out

    def _attach_lists(self, rows: list[dict], every: bool = False) -> list[dict]:
        """Give each instance row its `contents` list, [(content_id, file_id), …] by position.
        `every`: the rows are all the alive instances, so the whole map is read unfiltered."""
        if rows:
            lists = self.instance_files(None if every else [r['id'] for r in rows]).lists()
            for r in rows:
                r['contents'] = lists.get(r['id'], [])
        return rows

    # --- subcontents ---------------------------------------------------------------------------

    def subcontents(self, ids=None, parent_ids=None, root_ids=None) -> list[dict]:
        """The alive subcontents (layout §3 notes, subcontents), by id: `id`, `parent_id`, `root_id`
        (the root content up the chain), `label`, the box `x0..y1` in 1/10000, `polygon` (a list,
        or None) and the `sequence` of its `contents` row. `root_ids` keeps those of these roots,
        at any depth."""
        cond, params = [], []
        if ids is not None:
            cond.append("z.content_id IN (SELECT value FROM json_each(?))")
            params.append(_ids_json(ids))
        if parent_ids is not None:
            cond.append("z.parent_id IN (SELECT value FROM json_each(?))")
            params.append(_ids_json(parent_ids))
        where = (" WHERE " + " AND ".join(cond)) if cond else ""
        rows = _dicts(_SUBCONTENT_COLUMNS, self.conn.execute(
            _SUBCONTENTS_SQL.format(where=where), params * 2))
        for r in rows:
            r['polygon'] = _json_or_none(r['polygon'])
        if root_ids is not None:
            roots = {int(i) for i in root_ids}
            rows = [r for r in rows if r['root_id'] in roots]
        return rows

    def content_subcontents(self, content_ids=None) -> dict[int, list[int]]:
        """content id → the ids of its alive subcontents (direct children), ascending (index
        `content_zones_parent`)."""
        sql = ("SELECT z.parent_id, z.content_id FROM content_zones z JOIN contents c "
               "ON c.id = z.content_id AND c.deleted = 0")
        params = ()
        if content_ids is not None:
            sql += " WHERE z.parent_id IN (SELECT value FROM json_each(?))"
            params = (_ids_json(content_ids),)
        out: dict[int, list[int]] = {}
        for parent_id, sid in self.conn.execute(sql + " ORDER BY z.parent_id, z.content_id", params):
            out.setdefault(parent_id, []).append(sid)
        return out

    def content_hashes(self, ids=None) -> dict[int, str]:
        """Content id → hex sha1. Hashes of another algorithm are left out."""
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
        """Hex sha1 → content id, for the hashes that have a content row."""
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

    def dead_hashes(self, hexes) -> set[str]:
        """The hex sha1s of `hexes` whose content row is dead (deleted, or its creation undone):
        only undo or redo brings them back, so a scan leaves them out (layout §3, dead rows)."""
        hexes = list(dict.fromkeys(hexes))
        out = set()
        for start in range(0, len(hexes), 500):
            blobs = [codec.hash_from_hex(h) for h in hexes[start:start + 500]]
            marks = ', '.join('?' * len(blobs))
            out.update(bytes(blob)[1:].hex() for (blob,) in self.conn.execute(
                f"SELECT hash FROM contents WHERE hash IN ({marks}) AND deleted = 1", blobs))
        return out

    # --- structure -----------------------------------------------------------------------------

    def file_sources(self) -> dict[int, dict]:
        """File sources by id; `metadata` decoded from JSON."""
        out = {}
        for r in _dicts(_SOURCE_COLUMNS, self.conn.execute(
                f"SELECT {', '.join(_SOURCE_COLUMNS)} FROM file_sources WHERE deleted = 0 ORDER BY id")):
            r['metadata'] = _json_or_none(r['metadata'])
            out[r['id']] = r
        return out

    def folders(self, sources: dict | None = None) -> dict[int, dict]:
        """Folders by id, each with its `path`: the source's `root_url`, then the names down
        from the root (layout §3). None when its source or a parent is missing."""
        if sources is None:
            sources = self.file_sources()
        folders = {r['id']: r for r in _dicts(_FOLDER_COLUMNS, self.conn.execute(
            f"SELECT {', '.join(_FOLDER_COLUMNS)} FROM folders WHERE deleted = 0 ORDER BY id"))}
        for folder_id in folders:
            self._path_of(folder_id, folders, sources)
        return folders

    @staticmethod
    def _path_of(folder_id, folders, sources):
        """Compute `path` for a folder and its parents (iterative: no recursion limit)."""
        chain = []
        current = folder_id
        while current is not None and current in folders and 'path' not in folders[current]:
            chain.append(current)
            current = folders[current]['parent']
            if current in chain:   # a cycle (outside writer): no path
                break
        # `current` is now a folder whose path is known, a missing parent, or None (a root)
        for fid in reversed(chain):
            f = folders[fid]
            if f['parent'] is None:
                source = sources.get(f['source_id'])
                f['path'] = source['root_url'] if source is not None else None
            else:
                parent = folders.get(f['parent'])
                base = parent.get('path') if parent is not None else None
                f['path'] = None if base is None else base.rstrip('/') + '/' + f['name']
        return folders[folder_id].get('path') if folder_id in folders else None

    def files(self, ids=None, folder_ids=None) -> list[dict]:
        where, params = ["deleted = 0"], []
        if ids is not None:
            where.append("id IN (SELECT value FROM json_each(?))")
            params.append(_ids_json(ids))
        if folder_ids is not None:
            where.append("folder_id IN (SELECT value FROM json_each(?))")
            params.append(_ids_json(folder_ids))
        sql = f"SELECT {', '.join(_FILE_COLUMNS)} FROM files WHERE " + " AND ".join(where)
        return _dicts(_FILE_COLUMNS, self.conn.execute(sql + " ORDER BY id", params))

    def first_files(self, content_ids) -> dict[int, int]:
        """The file (path) that stands for each content: its first one. A content without a file is left out. This is the one rule for the path of an image."""
        out: dict[int, int] = {}
        for file_id, content_id in self.conn.execute(
                "SELECT id, content_id FROM files WHERE deleted = 0 AND content_id IN "
                "(SELECT value FROM json_each(?)) ORDER BY id", (_ids_json(content_ids),)):
            out.setdefault(content_id, file_id)
        return out

    def dead_files(self) -> set[int]:
        return {r[0] for r in self.conn.execute("SELECT id FROM files WHERE deleted = 1")}

    def shown_files(self, pairs, dead: set | None = None) -> list[tuple]:
        """The `(content_id, file_id)` to show for the pairs an instance list holds: the file it
        names while that one exists, else the content's (`first_files`). `dead`: `dead_files()`,
        for a caller with several batches of pairs."""
        pairs = list(pairs)
        if dead is None:
            dead = self.dead_files()
        lost = {c for c, f in pairs if c is not None and (f is None or f in dead)}
        if not lost:
            return pairs
        first = self.first_files(lost)
        return [(c, first.get(c)) if c in lost and (f is None or f in dead) else (c, f) for c, f in pairs]

    def instances(self, ids=None, file_ids=None, content_ids=None) -> list[dict]:
        """Instance rows, each with `contents`: [(content_id, file_id), …] in position order."""
        where, params = ["deleted = 0"], []
        if ids is not None:
            where.append("id IN (SELECT value FROM json_each(?))")
            params.append(_ids_json(ids))
        if file_ids is not None:
            # any entry of the list with one of these file hints
            where.append("id IN (SELECT instance_id FROM instance_files "
                         "WHERE file_id IN (SELECT value FROM json_each(?)))")
            params.append(_ids_json(file_ids))
        if content_ids is not None:
            where.append("id IN (SELECT instance_id FROM instance_files "
                         "WHERE content_id IN (SELECT value FROM json_each(?)))")
            params.append(_ids_json(content_ids))
        sql = f"SELECT {', '.join(_INSTANCE_COLUMNS)} FROM instances WHERE " + " AND ".join(where)
        rows = _dicts(_INSTANCE_COLUMNS, self.conn.execute(sql + " ORDER BY id", params))
        # every instance: one scan of the whole map, no million-id filter
        return self._attach_lists(rows, every=ids is None and file_ids is None and content_ids is None)

    # --- changes since a sequence --------------------------------------------------------------

    def changes_since(self, since: int) -> Changes:
        """What changed after `since`, in one snapshot (layout §7 readers rules 1-3).

        The cost scales with the number of changes (index ranges on `sequence`), except the
        small tables, re-read whole when they changed.
        """
        with self.snapshot() as seq:
            ch = Changes(since=since, sequence=seq)
            ch.dead_rows = dead_rows(self.conn, since)
            # the cells of a dead tag are hidden (layout §3, hidden rows): a `tag` cell holding one
            # reads as emptied, and the cells of a tag born (created or back) in the window
            # are sent again, as a front drops them when the tag dies
            tag_pids = {r[0] for r in self.conn.execute(
                "SELECT id FROM properties WHERE dtype = ? AND deleted = 0", (codec.TAG,))}
            born_rows = self.conn.execute("SELECT id, list_id FROM tags WHERE born > ? AND deleted = 0", (since,)).fetchall()
            born = _ids_json(t for t, _l in born_rows)
            any_born = bool(born_rows)
            # many tags back (a tag list): one primary key range per property of their lists,
            # in key order; a few (new tags): the `tag_id` index
            by_range = len(born_rows) > _BORN_BY_INDEX
            born_lists = _ids_json({l for _t, l in born_rows if l is not None})
            for table_id in (INSTANCE_VALUES, CONTENT_VALUES):
                info = TABLES[table_id]
                # a hidden `tag` cell reads as NULL: emptied
                value = (f"CASE WHEN property_id IN (SELECT value FROM json_each(?)) AND "
                         f"{hidden_cells(table_id, codec.TAG)} THEN NULL ELSE value END")
                rows = self.conn.execute(
                    f"SELECT property_id, {info.keys[1]}, {value}, sequence FROM {info.table} "
                    "WHERE sequence > ? AND deleted = 0", (_ids_json(tag_pids), since)).fetchall()
                if any_born and tag_pids:
                    rows += self.conn.execute(
                        f"SELECT property_id, {info.keys[1]}, value, sequence FROM {info.table} "
                        "WHERE property_id IN (SELECT value FROM json_each(?)) AND value IN "
                        "(SELECT value FROM json_each(?)) AND sequence <= ? AND deleted = 0",
                        (_ids_json(tag_pids), born, since)).fetchall()
                ch.values[table_id] = rows
            for table_id in (INSTANCE_TAG_VALUES, CONTENT_TAG_VALUES):
                info = TABLES[table_id]
                rows = self.conn.execute(
                    f"SELECT property_id, {info.keys[1]}, tag_id, weight, sequence FROM {info.table} "
                    "WHERE sequence > ? AND deleted = 0", (since,)).fetchall()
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
                        "WHERE tag_id IN (SELECT value FROM json_each(?)) AND sequence <= ? AND deleted = 0",
                        (born, since)).fetchall()
                ch.tag_rows[table_id] = rows
            ch.tag_cells = self._touched_tag_cells(ch)
            ch.contents = _dicts(_CONTENT_COLUMNS, self.conn.execute(
                f"SELECT {', '.join(_CONTENT_COLUMNS)} FROM contents WHERE sequence > ? AND deleted = 0", (since,)))
            # readers rule 3: a newer instance row means its whole list is re-read
            ch.instances = self._attach_lists(_dicts(_INSTANCE_COLUMNS, self.conn.execute(
                f"SELECT {', '.join(_INSTANCE_COLUMNS)} FROM instances WHERE sequence > ? AND deleted = 0", (since,))))
            ch.instance_lists = {k1: None for table_id, k1, _k2, _k3, _s in ch.dead_rows
                                 if table_id == INSTANCES}
            ch.instance_lists.update({r['id']: r['contents'] for r in ch.instances})
            new = [r['id'] for r in ch.contents if r['hash'] is None]
            ch.subcontents = self.subcontents(ids=new) if new else []
            ch.files = _dicts(_FILE_COLUMNS, self.conn.execute(
                f"SELECT {', '.join(_FILE_COLUMNS)} FROM files WHERE sequence > ? AND deleted = 0", (since,)))
            ch.folders = _dicts(_FOLDER_COLUMNS, self.conn.execute(
                f"SELECT {', '.join(_FOLDER_COLUMNS)} FROM folders WHERE sequence > ? AND deleted = 0", (since,)))
            ch.small = self._small_tables(since, {t[0] for t in ch.dead_rows})
            return ch

    def _touched_tag_cells(self, ch: Changes) -> dict:
        """The current content of every tag-row cell with a live or dead row in the window:
        tag ids, or (tag id, weight) for a `weighted_multi_tags` property (a bad stored weight
        is left out). An emptied cell maps to []."""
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
            if len(row_ids) > _RANGE_ABOVE:
                rows = self.conn.execute(
                    f"SELECT {row_col}, tag_id, weight FROM {info.table} WHERE property_id = ? AND deleted = 0"
                    + visible_cells(table_id, None), (pid,))
            else:
                rows = self.conn.execute(
                    f"SELECT {row_col}, tag_id, weight FROM {info.table} WHERE property_id = ? AND deleted = 0 "
                    f"AND {row_col} IN (SELECT value FROM json_each(?))" + visible_cells(table_id, None),
                    (pid, _ids_json(row_ids)))
            is_weighted = pid in weighted
            for row_id, tag_id, weight in rows:
                key = (table_id, pid, row_id)
                if key not in cells:
                    continue
                if is_weighted:
                    w = codec.decode_weight(weight)
                    if w is not None:
                        cells[key].append((tag_id, w))
                else:
                    cells[key].append(tag_id)
        return cells

    def _small_tables(self, since: int, deleted_tables: set) -> dict:
        """Readers rule 3: the schema tables and `file_sources`, whole, when one of their rows,
        live or dead, is newer than `since` (`deleted_tables`: tables with a dead row in the
        window, already known)."""
        out = {}

        def changed(table_id: int) -> bool:
            if table_id in deleted_tables:
                return True
            return self.conn.execute(f"SELECT EXISTS (SELECT 1 FROM {TABLES[table_id].table} WHERE sequence > ?)  -- any row",
                                     (since,)).fetchone()[0] == 1

        readers = {'properties': self.properties, 'property_groups': self.property_groups,
                   'tags': self.tags, 'tag_lists': self.tag_lists}
        for table_id, table in SCHEMA_TABLES.items():
            if changed(table_id):
                out[table] = readers[table]()
        if changed(FILE_SOURCES):
            out['file_sources'] = self.file_sources()
        return out


def live_count(conn, table: str) -> int:
    """The live rows of a result table that has a `<table>_dead` index (`contents`, `files`,
    `instances`, `tags`): all rows minus the dead ones. A bare `COUNT(*)` is SQLite's b-tree
    count, and dead rows are few, so this stays fast where `WHERE deleted = 0` walks the rows."""
    return conn.execute(f"SELECT (SELECT COUNT(*) FROM {table}) - "
                        f"(SELECT COUNT(*) FROM {table} INDEXED BY {table}_dead WHERE deleted = 1)").fetchone()[0]


def held_content_ids(conn) -> list[int]:
    """The id of every `contents` row, alive or dead, in id order. A dead content can come back
    with undo, so only an id missing here is gone for good."""
    return [r[0] for r in conn.execute("SELECT id FROM contents ORDER BY id")]


def content_ids_by_hash(conn) -> dict[str, int]:
    """Hex sha1 → content id, for every content row that holds a sha1, alive or dead."""
    return {bytes(blob)[1:].hex(): content_id for content_id, blob in conn.execute(
        "SELECT id, hash FROM contents WHERE length(hash) = 21 AND unicode(hash) = ?",
        (codec.HASH_SHA1,))}


def dead_rows(conn, since: int, upto: int | None = None, table_ids=None) -> list:
    """The rows that died after `since` (and at or before `upto`), as delete tuples
    `(table_id, k1, k2, k3, sequence)` sorted by sequence (layout §7 readers rule 2). One query per
    base table (`table_ids`, default all), on its `*_seq` or `*_dead` index when it has one."""
    out = []
    for info in TABLES.values():
        if table_ids is not None and info.id not in table_ids:
            continue
        keys = list(info.keys) + ['0'] * (3 - len(info.keys))
        # entity tables: `+` keeps SQLite on `*_seq`, a range of recent rows, not on `*_dead`
        # (every dead row ever: they never leave); cell tables use their partial `*_dead`
        cells = info.id in TAG_TABLE_IDS or info.id in VALUE_TABLE_IDS
        sql = (f"SELECT {info.id}, {', '.join(keys)}, sequence FROM {info.table} "
               f"WHERE sequence > ? AND {'' if cells else '+'}deleted = 1")
        params = [since]
        if upto is not None:
            sql += " AND sequence <= ?"
            params.append(upto)
        out += conn.execute(sql, params).fetchall()
    out.sort(key=lambda t: t[4])
    return out


def erase_dead_cells(conn, below: int | None = None) -> int:
    """Dead-cell erase (layout §7 readers rule 4): remove the dead value and tag cells for good,
    all of them at project open (`below=None`), else those with `sequence < below`. Returns the
    number removed. Dead entity rows are never removed: they keep their ids taken.

    Not a data change: no sequence, no commit. One short write transaction, which raises
    `erasure.horizon` to the highest sequence of the cells it removed: a client below it
    cannot get those deletes from `changes_since` and must reload.
    """
    if conn.in_transaction:
        raise RuntimeError("erase_dead_cells: a transaction is already open on this connection")
    conn.execute("BEGIN IMMEDIATE")
    try:
        n, top = 0, 0
        cond = "deleted = 1" if below is None else "deleted = 1 AND sequence < ?"
        params = () if below is None else (below,)
        for table_id in (*VALUE_TABLE_IDS, *TAG_TABLE_IDS):
            base = TABLES[table_id].table
            high = conn.execute(f"SELECT MAX(sequence) FROM {base} WHERE {cond}", params).fetchone()[0]
            top = max(top, high or 0)
            n += conn.execute(f"DELETE FROM {base} WHERE {cond}", params).rowcount
        if n:
            conn.execute("UPDATE erasure SET horizon = MAX(horizon, ?)", (top,))
        conn.execute("COMMIT")
        return n
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
