# Copied from panoptic_back/panoptic/core/databases/layout3/reader.py by tools/sync_layout3.py.
# Do not edit: change the backend module, then run the tool.
"""Reader of data.db layout 5 (module name kept from layout 3): column loads per level, the
instance → images map, subimages, sets, schema and structure reads, changes since a sequence,
tombstone cleanup (01 §1 operations 1 and 3, §2, §7 readers).

Values come out native, as stored (01 §4): numbers as int / float, checkboxes 0 / 1, dates as
unix ms, colors and tag ids as int, texts as str. A stored value of the wrong SQLite type (an
outside writer's) is skipped and counted, never fails a load (note 05 §3.2). The API shapes of
today's routes (hex sha1, ISO dates, `tag` cells as lists) are the adapter's (`adapter.py`).

Every method reads through `self.conn`. Called inside `snapshot()`, all reads see the file at
one sequence; called outside, each statement sees the file as it is when it runs.
"""
import json
from contextlib import contextmanager
from dataclasses import dataclass, field

from . import codec
from .schema import read_transaction
from .table_ids import (
    FILE_SOURCES, FILE_TAG_VALUES, FILE_VALUES, INSTANCE_TAG_VALUES, INSTANCE_VALUES,
    INSTANCES, MODE_LEVELS, PROPERTIES, PROPERTY_GROUPS, SET_SYSTEM_KEYS,
    SUBIMAGE_TAG_VALUES, SUBIMAGE_VALUES, TABLES, TAG_TABLE_IDS, TAGS, TAG_LISTS, value_table_id,
    hidden_cells, visible_cells,
)
from .resolver import TABLE_MODE
from .writer import SYSTEM_DTYPES

# SQL condition keeping the stored values of the SQLite type their dtype stores (01 §4).
_VALID_SQL = {
    codec.NUMBER: "typeof(value) IN ('integer', 'real')",
    codec.CHECKBOX: "typeof(value) = 'integer' AND value IN (0, 1)",
    codec.DATE: "typeof(value) = 'integer'",
    codec.COLOR: "typeof(value) = 'integer'",
    codec.TAG: "typeof(value) = 'integer' AND value >= 1",
    **{dtype: "typeof(value) = 'text'" for dtype in codec.TEXT_DTYPES},
}

# Small tables re-read whole when one of their rows (or tombstones) is newer (readers rule 3).
SCHEMA_TABLES = {PROPERTIES: 'properties', PROPERTY_GROUPS: 'property_groups', TAGS: 'tags',
                 TAG_LISTS: 'tag_lists'}

_PROPERTY_COLUMNS = ('id', 'dtype', 'mode', 'name', 'access', 'tag_list_id', 'system_key',
                     'property_group_id', 'sequence')
_PATH_COLUMNS = ('id', 'folder_id', 'file_id', 'name', 'size', 'mtime', 'created_at', 'status',
                 'status_scan_id', 'added_scan_id', 'sequence')
_INSTANCE_COLUMNS = ('id', 'key', 'sequence')
_SUBIMAGE_COLUMNS = ('id', 'file_id', 'x0', 'y0', 'x1', 'y1', 'sequence')
_FOLDER_COLUMNS = ('id', 'source_id', 'parent', 'name', 'status', 'status_scan_id', 'sequence')
_SOURCE_COLUMNS = ('id', 'dtype', 'name', 'root_url', 'excludes', 'metadata', 'sequence')
_FILE_COLUMNS = ('id', 'kind', 'hash', 'size', 'sequence')

# Above this many cells of one property, a delta reads the property's whole range instead of
# one key lookup per cell.
_RANGE_ABOVE = 2000


class ReaderError(ValueError):
    """A read the layout cannot answer: unknown property, or a property with no value table."""


@dataclass
class Column:
    """One property's cells at one level. `ids` are instance, image or subimage ids (`level`),
    ascending.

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
    """The instance → images map as a CSR (01 §3 notes, instances): the images of
    `instance_ids[k]` are `file_ids[offsets[k]:offsets[k + 1]]`, in `position` order, with
    their file hints in `path_ids`. Instances with an empty list are not in it."""
    instance_ids: list = field(default_factory=list)
    offsets: list = field(default_factory=lambda: [0])
    file_ids: list = field(default_factory=list)
    path_ids: list = field(default_factory=list)

    def lists(self) -> dict[int, list[tuple]]:
        """instance id → [(file_id, path_id), …] in position order."""
        o, im, fi = self.offsets, self.file_ids, self.path_ids
        return {iid: list(zip(im[o[k]:o[k + 1]], fi[o[k]:o[k + 1]]))
                for k, iid in enumerate(self.instance_ids)}


@dataclass
class Changes:
    """Everything newer than `since`, read in one snapshot at `sequence` (readers rule 1).

    Apply `tombstones` first, then the rows (readers rule 2): a cell deleted then set again is
    back in its table, and the set wins.
    """
    since: int
    sequence: int
    tombstones: list = field(default_factory=list)   # (table_id, k1, k2, k3, sequence), by sequence
    values: dict = field(default_factory=dict)       # table_id (1, 2, 6) -> [(property_id, row_id, value, sequence)]
    # table_id (4, 5, 7) -> [(property_id, row_id, tag_id, weight, sequence)]; weight None for multi_tags
    tag_rows: dict = field(default_factory=dict)
    # (table_id, property_id, row_id) -> the cell now: tag ids, or (tag id, weight) when weighted
    tag_cells: dict = field(default_factory=dict)
    images: list = field(default_factory=list)       # rows with sequence > since (dicts)
    instances: list = field(default_factory=list)    # each with its whole `files` list (rule 3)
    # instance id -> its list now, re-read whole; None for an instance deleted in the window
    instance_lists: dict = field(default_factory=dict)
    subimages: list = field(default_factory=list)    # rows with sequence > since; deletes are table 8 tombstones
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
        """The last sequence handed out (01 §7 writers rule 1)."""
        return self.conn.execute("SELECT id FROM sequence").fetchone()[0]

    # --- schema --------------------------------------------------------------------------------

    # A reference to a deleted schema row is hidden on read (opti/datadb-deletions.md §4 A): the
    # row keeps it, so an undo of the delete brings the link back, but readers never see a dead
    # id: a property's group reads as None, a tag's dead parents are left out.

    def properties(self) -> dict[int, dict]:
        rows = self.conn.execute(f"SELECT {', '.join(_PROPERTY_COLUMNS)} FROM properties ORDER BY id")
        out = {r['id']: r for r in _dicts(_PROPERTY_COLUMNS, rows)}
        groups = {r[0] for r in self.conn.execute("SELECT id FROM property_groups")}
        for r in out.values():
            if r['property_group_id'] not in groups:
                r['property_group_id'] = None
        return out

    def property(self, pid: int) -> dict | None:
        row = self.conn.execute(f"SELECT {', '.join(_PROPERTY_COLUMNS)} FROM properties WHERE id = ?",
                                (pid,)).fetchone()
        if row is None:
            return None
        r = dict(zip(_PROPERTY_COLUMNS, row))
        if r['property_group_id'] is not None and self.conn.execute(
                "SELECT 1 FROM property_groups WHERE id = ?", (r['property_group_id'],)).fetchone() is None:
            r['property_group_id'] = None
        return r

    def property_groups(self) -> dict[int, dict]:
        rows = self.conn.execute("SELECT id, name, sequence FROM property_groups ORDER BY id")
        return {r['id']: r for r in _dicts(('id', 'name', 'sequence'), rows)}

    def tag_lists(self) -> dict[int, dict]:
        rows = self.conn.execute("SELECT id, name, sequence FROM tag_lists ORDER BY id")
        return {r['id']: r for r in _dicts(('id', 'name', 'sequence'), rows)}

    def tags(self) -> dict[int, dict]:
        """Tags by id; `parents` decoded from its JSON array (01 §3), dead parents left out."""
        cols = ('id', 'list_id', 'parents', 'value', 'color', 'sequence')
        out = {}
        for r in _dicts(cols, self.conn.execute(f"SELECT {', '.join(cols)} FROM tags ORDER BY id")):
            r['parents'] = _json_or_none(r['parents'])
            out[r['id']] = r
        for r in out.values():
            if r['parents']:
                r['parents'] = [p for p in r['parents'] if p in out]
        return out

    def tags_of_lists(self, list_ids) -> set[int]:
        """Every tag ever created in these tag lists, from `entity_log` (01 §3, finding owned
        rows): a list's tags leave no tombstone of their own when the list dies."""
        out = set()
        for list_id in list_ids:
            out.update(r[0] for r in self.conn.execute(
                "SELECT DISTINCT k1 FROM entity_log WHERE table_id = ? "
                "AND json_extract(changes, '$.list_id') = ?", (TAGS, list_id)))
        return out

    # --- columns -------------------------------------------------------------------------------

    def load_column(self, pid: int, rows=None, count_skipped: bool = False,
                    level: str | None = None) -> Column:
        """Every cell of one property at one level: one range read of its table (01 §1
        operation 1, note 05 §5.2).

        `level` is the row level: None = the mode's first (instances, or files for a 'file'
        property); `LEVEL_SUBIMAGE` reads a 'file' property's subimage cells. `rows`
        restricts the read to these row ids of that level.
        """
        with self.snapshot():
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
            row_col = info.keys[1]
            where = "property_id = ?"
            params = [pid]
            if rows is not None:
                where += f" AND {row_col} IN (SELECT value FROM json_each(?))"
                params.append(_ids_json(rows))
            where += visible_cells(info.id, dtype)   # the cells of a dead tag are hidden
            col = Column(pid, dtype, mode, level=level or MODE_LEVELS[mode][0])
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
        instance's images come in `position` order (01 §3 notes, instances)."""
        sql = "SELECT instance_id, file_id, path_id FROM instance_files"
        params = ()
        if ids is not None:
            sql += " WHERE instance_id IN (SELECT value FROM json_each(?))"
            params = (_ids_json(ids),)
        out = InstanceFiles()
        last = None
        for iid, file_id, path_id in self.conn.execute(sql + " ORDER BY instance_id, position", params):
            if iid != last:
                if last is not None:
                    out.offsets.append(len(out.file_ids))
                out.instance_ids.append(iid)
                last = iid
            out.file_ids.append(file_id)
            out.path_ids.append(path_id)
        if last is not None:
            out.offsets.append(len(out.file_ids))
        return out

    def _attach_lists(self, rows: list[dict]) -> list[dict]:
        """Give each instance row its `files` list, [(file_id, path_id), …] by position."""
        if rows:
            lists = self.instance_files([r['id'] for r in rows]).lists()
            for r in rows:
                r['files'] = lists.get(r['id'], [])
        return rows

    # --- subimages -----------------------------------------------------------------------------

    def subimages(self, ids=None, file_ids=None) -> list[dict]:
        """Subimage rows (id, file_id, x0..y1 in 1/10000, sequence), by id."""
        where, params = [], []
        if ids is not None:
            where.append("id IN (SELECT value FROM json_each(?))")
            params.append(_ids_json(ids))
        if file_ids is not None:
            where.append("file_id IN (SELECT value FROM json_each(?))")
            params.append(_ids_json(file_ids))
        sql = f"SELECT {', '.join(_SUBIMAGE_COLUMNS)} FROM subimages"
        if where:
            sql += " WHERE " + " AND ".join(where)
        return _dicts(_SUBIMAGE_COLUMNS, self.conn.execute(sql + " ORDER BY id", params))

    def image_subimages(self, file_ids=None) -> dict[int, list[int]]:
        """image id → its subimage ids, ascending (index `subimages_file`)."""
        sql, params = "SELECT file_id, id FROM subimages", ()
        if file_ids is not None:
            sql += " WHERE file_id IN (SELECT value FROM json_each(?))"
            params = (_ids_json(file_ids),)
        out: dict[int, list[int]] = {}
        for file_id, sid in self.conn.execute(sql + " ORDER BY file_id, id", params):
            out.setdefault(file_id, []).append(sid)
        return out

    # --- sets ----------------------------------------------------------------------------------

    def set_properties(self) -> dict[str, dict]:
        """system_key (`instance_sets`, `file_sets`, `subimage_sets`) → its property row
        (01 §3 notes, sets). Found by system key, never by id."""
        keys = list(SET_SYSTEM_KEYS)
        rows = self.conn.execute(
            f"SELECT {', '.join(_PROPERTY_COLUMNS)} FROM properties WHERE system_key IN "
            f"({', '.join('?' * len(keys))})", keys)
        return {r['system_key']: r for r in _dicts(_PROPERTY_COLUMNS, rows)}

    def set_members(self, system_key: str, set_id: int, direct: bool = False) -> list[int]:
        """Ids of the entities in set `set_id` (a tag of the kind's set list) and in all its
        sub-sets, distinct, ascending (01 §3 notes, sets); `direct=True`: its own members only.
        Each set is one covering range of the `*_tag_values_tag` index."""
        if system_key not in SET_SYSTEM_KEYS:
            raise ReaderError(f"{system_key!r} is not a set kind")
        prop = self.set_properties().get(system_key)
        if prop is None:
            raise ReaderError(f"no {system_key} property in this file")
        info = TABLES[value_table_id(prop['mode'], prop['dtype'], SET_SYSTEM_KEYS[system_key][1])]
        sets = [set_id] if direct else self.set_descendants(prop['tag_list_id'], set_id)
        return [r[0] for r in self.conn.execute(
            f"SELECT DISTINCT {info.keys[1]} FROM {info.table} WHERE property_id = ? AND tag_id IN "
            f"(SELECT value FROM json_each(?)){visible_cells(info.id, None)} ORDER BY {info.keys[1]}", (prop['id'], _ids_json(sets)))]

    def set_descendants(self, list_id: int, set_id: int) -> list[int]:
        """`set_id` and every set under it in its list (a tree, one parent at most)."""
        children: dict[int, list[int]] = {}
        for tid, parents in self.conn.execute("SELECT id, parents FROM tags WHERE list_id = ?", (list_id,)):
            for p in _json_or_none(parents) or []:
                children.setdefault(p, []).append(tid)
        out, todo = [set_id], [set_id]
        seen = {set_id}
        while todo:
            for c in children.get(todo.pop(), ()):
                if c not in seen:
                    seen.add(c)
                    out.append(c)
                    todo.append(c)
        return out

    def file_hashes(self, ids=None) -> dict[int, str]:
        """Image id → hex sha1 (D9). Hashes of another algorithm are left out."""
        if ids is None:
            rows = self.conn.execute("SELECT id, hash FROM files")
        else:
            rows = self.conn.execute(
                "SELECT id, hash FROM files WHERE id IN (SELECT value FROM json_each(?))",
                (_ids_json(ids),))
        out = {}
        for file_id, blob in rows:
            if len(blob) == 21 and blob[0] == codec.HASH_SHA1:
                out[file_id] = blob[1:].hex()
        return out

    def file_ids(self, hexes) -> dict[str, int]:
        """Hex sha1 → image id, for the hashes that have an image row."""
        hexes = list(dict.fromkeys(hexes))
        out = {}
        for start in range(0, len(hexes), 500):
            chunk = hexes[start:start + 500]
            blobs = [codec.hash_from_hex(h) for h in chunk]
            marks = ', '.join('?' * len(blobs))
            for blob, file_id in self.conn.execute(
                    f"SELECT hash, id FROM files WHERE hash IN ({marks})", blobs):
                out[bytes(blob)[1:].hex()] = file_id
        return out

    # --- structure -----------------------------------------------------------------------------

    def file_sources(self) -> dict[int, dict]:
        """File sources by id; `excludes` and `metadata` decoded from JSON."""
        out = {}
        for r in _dicts(_SOURCE_COLUMNS, self.conn.execute(
                f"SELECT {', '.join(_SOURCE_COLUMNS)} FROM file_sources ORDER BY id")):
            r['excludes'] = _json_or_none(r['excludes'])
            r['metadata'] = _json_or_none(r['metadata'])
            out[r['id']] = r
        return out

    def folders(self, sources: dict | None = None) -> dict[int, dict]:
        """Folders by id, each with its `path`: the source's `root_url`, then the names down
        from the root (01 §3, D21). None when its source or a parent is missing."""
        if sources is None:
            sources = self.file_sources()
        folders = {r['id']: r for r in _dicts(_FOLDER_COLUMNS, self.conn.execute(
            f"SELECT {', '.join(_FOLDER_COLUMNS)} FROM folders ORDER BY id"))}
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
        where, params = [], []
        if ids is not None:
            where.append("id IN (SELECT value FROM json_each(?))")
            params.append(_ids_json(ids))
        if folder_ids is not None:
            where.append("folder_id IN (SELECT value FROM json_each(?))")
            params.append(_ids_json(folder_ids))
        sql = f"SELECT {', '.join(_PATH_COLUMNS)} FROM file_paths"
        if where:
            sql += " WHERE " + " AND ".join(where)
        return _dicts(_PATH_COLUMNS, self.conn.execute(sql + " ORDER BY id", params))

    def instances(self, ids=None, path_ids=None) -> list[dict]:
        """Instance rows, each with `files`: [(file_id, path_id), …] in position order."""
        where, params = [], []
        if ids is not None:
            where.append("id IN (SELECT value FROM json_each(?))")
            params.append(_ids_json(ids))
        if path_ids is not None:
            # any entry of the list with one of these file hints
            where.append("id IN (SELECT instance_id FROM instance_files "
                         "WHERE path_id IN (SELECT value FROM json_each(?)))")
            params.append(_ids_json(path_ids))
        sql = f"SELECT {', '.join(_INSTANCE_COLUMNS)} FROM instances"
        if where:
            sql += " WHERE " + " AND ".join(where)
        return self._attach_lists(_dicts(_INSTANCE_COLUMNS, self.conn.execute(sql + " ORDER BY id", params)))

    # --- changes since a sequence --------------------------------------------------------------

    def changes_since(self, since: int) -> Changes:
        """What changed after `since`, in one snapshot (01 §7 readers rules 1-3).

        The cost scales with the number of changes (index ranges on `sequence`), except the
        small tables, re-read whole when they changed.
        """
        with self.snapshot() as seq:
            ch = Changes(since=since, sequence=seq)
            ch.tombstones = self.conn.execute(
                "SELECT table_id, k1, k2, k3, sequence FROM tombstones WHERE sequence > ? "
                "ORDER BY sequence", (since,)).fetchall()
            # the cells of a dead tag are hidden (01 §3, hidden rows): a `tag` cell holding one
            # reads as emptied, and the cells of a tag born (created or back) in the window
            # are sent again, as a front drops them when the tag dies
            tag_pids = {r[0] for r in self.conn.execute(
                "SELECT id FROM properties WHERE dtype = ?", (codec.TAG,))}
            born_rows = self.conn.execute("SELECT id, list_id FROM tags WHERE born > ?", (since,)).fetchall()
            born = _ids_json(t for t, _l in born_rows)
            any_born = bool(born_rows)
            # many tags back (a tag list): one primary key range per property of their lists,
            # in key order; a few (new tags): the `tag_id` index
            by_range = len(born_rows) > _BORN_BY_INDEX
            born_lists = _ids_json({l for _t, l in born_rows if l is not None})
            for table_id in (INSTANCE_VALUES, FILE_VALUES, SUBIMAGE_VALUES):
                info = TABLES[table_id]
                # a hidden `tag` cell reads as NULL: emptied
                value = (f"CASE WHEN property_id IN (SELECT value FROM json_each(?)) AND "
                         f"{hidden_cells(table_id, codec.TAG)} THEN NULL ELSE value END")
                rows = self.conn.execute(
                    f"SELECT property_id, {info.keys[1]}, {value}, sequence FROM {info.table} "
                    "WHERE sequence > ?", (_ids_json(tag_pids), since)).fetchall()
                if any_born and tag_pids:
                    rows += self.conn.execute(
                        f"SELECT property_id, {info.keys[1]}, value, sequence FROM {info.table} "
                        "WHERE property_id IN (SELECT value FROM json_each(?)) AND value IN "
                        "(SELECT value FROM json_each(?)) AND sequence <= ?",
                        (_ids_json(tag_pids), born, since)).fetchall()
                ch.values[table_id] = rows
            for table_id in (INSTANCE_TAG_VALUES, FILE_TAG_VALUES, SUBIMAGE_TAG_VALUES):
                info = TABLES[table_id]
                rows = self.conn.execute(
                    f"SELECT property_id, {info.keys[1]}, tag_id, weight, sequence FROM {info.table} "
                    "WHERE sequence > ?", (since,)).fetchall()
                if any_born and by_range:
                    for (pid,) in self.conn.execute(
                            "SELECT id FROM properties WHERE dtype IN (?, ?) AND mode = ? AND tag_list_id IN "
                            "(SELECT value FROM json_each(?))", (codec.MULTI_TAGS, codec.WEIGHTED_MULTI_TAGS,
                                                                  TABLE_MODE[table_id], born_lists)).fetchall():
                        rows += self.conn.execute(
                            f"SELECT property_id, {info.keys[1]}, tag_id, weight, sequence FROM {info.table} "
                            "WHERE property_id = ? AND +tag_id IN (SELECT value FROM json_each(?)) "
                            "AND sequence <= ?", (pid, born, since)).fetchall()
                elif any_born:
                    rows += self.conn.execute(
                        f"SELECT property_id, {info.keys[1]}, tag_id, weight, sequence FROM {info.table} "
                        "WHERE tag_id IN (SELECT value FROM json_each(?)) AND sequence <= ?",
                        (born, since)).fetchall()
                ch.tag_rows[table_id] = rows
            ch.tag_cells = self._touched_tag_cells(ch)
            ch.images = _dicts(_FILE_COLUMNS, self.conn.execute(
                f"SELECT {', '.join(_FILE_COLUMNS)} FROM files WHERE sequence > ?", (since,)))
            # readers rule 3: a newer instance row means its whole list is re-read
            ch.instances = self._attach_lists(_dicts(_INSTANCE_COLUMNS, self.conn.execute(
                f"SELECT {', '.join(_INSTANCE_COLUMNS)} FROM instances WHERE sequence > ?", (since,))))
            ch.instance_lists = {k1: None for table_id, k1, _k2, _k3, _s in ch.tombstones
                                 if table_id == INSTANCES}
            ch.instance_lists.update({r['id']: r['files'] for r in ch.instances})
            ch.subimages = _dicts(_SUBIMAGE_COLUMNS, self.conn.execute(
                f"SELECT {', '.join(_SUBIMAGE_COLUMNS)} FROM subimages WHERE sequence > ?", (since,)))
            ch.files = _dicts(_PATH_COLUMNS, self.conn.execute(
                f"SELECT {', '.join(_PATH_COLUMNS)} FROM file_paths WHERE sequence > ?", (since,)))
            ch.folders = _dicts(_FOLDER_COLUMNS, self.conn.execute(
                f"SELECT {', '.join(_FOLDER_COLUMNS)} FROM folders WHERE sequence > ?", (since,)))
            ch.small = self._small_tables(since, {t[0] for t in ch.tombstones})
            return ch

    def _touched_tag_cells(self, ch: Changes) -> dict:
        """The current content of every tag-row cell with a row or a tombstone in the window:
        tag ids, or (tag id, weight) for a `weighted_multi_tags` property (a bad stored weight
        is left out). An emptied cell maps to []."""
        touched: dict[tuple, set] = {}
        for table_id, rows in ch.tag_rows.items():
            for pid, row_id, _tag, _w, _seq in rows:
                touched.setdefault((table_id, pid), set()).add(row_id)
        for table_id, k1, k2, _k3, _seq in ch.tombstones:
            if table_id in TAG_TABLE_IDS:
                touched.setdefault((table_id, k1), set()).add(k2)
        weighted = {r[0] for r in self.conn.execute(
            "SELECT id FROM properties WHERE dtype = ?", (codec.WEIGHTED_MULTI_TAGS,))}
        cells = {}
        for (table_id, pid), row_ids in touched.items():
            info = TABLES[table_id]
            row_col = info.keys[1]
            for row_id in row_ids:
                cells[(table_id, pid, row_id)] = []
            if len(row_ids) > _RANGE_ABOVE:
                rows = self.conn.execute(
                    f"SELECT {row_col}, tag_id, weight FROM {info.table} WHERE property_id = ?"
                    + visible_cells(table_id, None), (pid,))
            else:
                rows = self.conn.execute(
                    f"SELECT {row_col}, tag_id, weight FROM {info.table} WHERE property_id = ? "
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

    def _small_tables(self, since: int, tombstoned_tables: set) -> dict:
        """Readers rule 3: the schema tables, `file_sources`, `scans` and `pending_changes`,
        whole, when one of their rows is newer than `since` (or, for the logged ones, one of
        their tombstones)."""
        out = {}

        def changed(table: str, table_id=None) -> bool:
            if table_id is not None and table_id in tombstoned_tables:
                return True
            return self.conn.execute(f"SELECT EXISTS (SELECT 1 FROM {table} WHERE sequence > ?)",
                                     (since,)).fetchone()[0] == 1

        readers = {'properties': self.properties, 'property_groups': self.property_groups,
                   'tags': self.tags, 'tag_lists': self.tag_lists}
        for table_id, table in SCHEMA_TABLES.items():
            if changed(table, table_id):
                out[table] = readers[table]()
        if changed('file_sources', FILE_SOURCES):
            out['file_sources'] = self.file_sources()
        if changed('scans') or changed('pending_changes'):
            # a rescan rebuilds pending_changes and writes a scans row in the same transaction
            for table in ('scans', 'pending_changes'):
                cur = self.conn.execute(f"SELECT * FROM {table} ORDER BY id")
                cols = [d[0] for d in cur.description]
                out[table] = _dicts(cols, cur.fetchall())
        return out


def drop_tombstones(conn, below: int | None = None) -> int:
    """Tombstone cleanup (01 §7 readers rule 4): every tombstone at project open
    (`below=None`), else those with `sequence < below`. Returns the number deleted.

    Not a data change: no sequence, no commit. One short write transaction.
    """
    if conn.in_transaction:
        raise RuntimeError("drop_tombstones: a transaction is already open on this connection")
    conn.execute("BEGIN IMMEDIATE")
    try:
        if below is None:
            n = conn.execute("DELETE FROM tombstones").rowcount
        else:
            n = conn.execute("DELETE FROM tombstones WHERE sequence < ?", (below,)).rowcount
        conn.execute("COMMIT")
        return n
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise


class TombstoneFloor:
    """The lowest sequence every front has caught up to, for tombstone cleanup while the
    backend runs (01 §7 readers rule 4). A front reports each `changes_since` answer it applied
    with `caught_up`; `drop` deletes the tombstones every known front has seen.

    The policy (which fronts count, when a silent front is forgotten and must reload, how often
    to drop) is the Project's, step 7. With no front known nothing is dropped: the cleanup at
    project open (`drop_tombstones(conn)`) handles that case.
    """

    def __init__(self):
        self.seen: dict = {}

    def caught_up(self, client, sequence: int) -> None:
        self.seen[client] = max(self.seen.get(client, 0), sequence)

    def forget(self, client) -> None:
        self.seen.pop(client, None)

    def floor(self) -> int | None:
        return min(self.seen.values()) if self.seen else None

    def drop(self, conn) -> int:
        floor = self.floor()
        return 0 if floor is None else drop_tombstones(conn, below=floor + 1)
