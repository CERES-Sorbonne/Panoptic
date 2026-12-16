# Copied from panoptic_back/panoptic/core/databases/layout3/writer.py by tools/sync_layout3.py.
# Do not edit: change the backend module, then run the tool.
"""Writer of data.db (layout 5; module name kept from layout 3).

Commits, entity_log, undo / redo, id reservation and observed
state (01 §7 writer rules 1-10).

A commit is a list of writes:

- `Create(table_id, id, fields)` creates a logged row, `Update(table_id, id, fields)` changes
  one: schema (20 properties, 21 property groups, 22 tags, 23 tag lists), structure (10
  instances, 11 files, 12 folders, 13 file sources) or a subimage (8). Ids are always given:
  the writer never picks one. A create is refused when the id was ever used (an alive row, or
  log rows: deleted, or its creation undone; only `compaction.erase_deleted` frees an id), and
  moves the table's id counter past the id, so `reserve_ids` never hands it out. An update is
  refused when the row is not alive. `fields` holds only the fields to set. Placeholder ids
  (the front's negative ids) are resolved before the writer (`placeholders.resolve`).
- `Image(hash, size)` names an image by its hash (`images.hash`, 0x01 + sha1 digest): an
  existing hash is that image, a purged one comes back under its old id (logged), a new one
  is inserted. Image creation is not logged (01 §3): undoing the commit leaves the image row.
  The other writes of the commit refer to an image by id or by its hash (bytes), wherever an
  image id goes (`file_id`, an instance's `files`, the row of an image value).
- `Delete(table_id, id)` deletes a row; every delete is undoable (01 §3 deletes, rule 8): undo
  brings it back with its owned rows. A folder delete deletes its subfolders and their files,
  each logged (01 §8); a file source delete deletes its folders the same way. `Delete(FILES,
  id)` is a purge: logged as op 3 with the image's hash (hex) and size, refused while a file or
  an instance alive after the commit uses the image. An `Image` naming the hash of a purged
  image brings that image back under its old id, logged as op 1 with hash and size.
- `Value(property_id, row_id, value, level=None)` sets a cell: `row_id` is the instance, image
  (or its hash) or subimage id, by `level` (default: the mode's first
  level; an 'image' property also has `LEVEL_SUBIMAGE` cells). `value` is the API value
  (`codec.encode_value`); `None` deletes the cell. For `multi_tags`, `value` is the whole set
  of tag ids of the cell; for `weighted_multi_tags`, the whole list of (tag id, weight).

Instances: the field `files` is the whole ordered list of `[file_id, path_id]` pairs
(`path_id` None when none). An image appears once per instance, and every
image of an alive instance must be alive. Subimages: `Create(SUBIMAGES, id, {'file_id', 'x0',
'y0', 'x1', 'y1'})` creates one on an alive image; a subimage is never updated (refused), only
created and deleted. Properties and tag lists with ids 1-1000 are system rows
(`table_ids.SYSTEM_PROPERTY_ROWS`): no commit creates, changes or deletes them, and their system
keys are refused on any other property; `image_sets` takes image
cells only, `subimage_sets` subimage cells only, and the other image system properties image
cells only.

What is logged (01 §3, history):

- a value set is op 1 with the native value, a value delete op 3; a tag row is op 1 when
  added (value = its weight, NULL for `multi_tags`), op 2 when its weight changes, op 3 when
  removed. A set is always op 1: it asserts the cell, so the newest set
  wins whatever older commit is undone;
- any other row: op 1 with its non-NULL fields, op 2 with only the fields that differ from the
  alive row (partial diff, so an undo reverts only the fields its commit set), op 3 with
  nothing. `id` is `k1` (a subimage: `k1` its image, `k2` its id) and is not repeated in
  `changes`. JSON columns (`tags.parents`, `file_sources.excludes` / `metadata`) are logged as
  JSON values.

Structural rules: an instance created without `key` gets `str(id)` (D8); a file
created without `created_at` gets the commit time. A file's observed fields (`size`, `mtime`,
`status`, `status_scan_id`, `added_scan_id`) and a folder's (`status`, `status_scan_id`) may be
given in its `Create` or `Update`: they are written as observed state after resolution, without log.

A payload that changes nothing writes no commit and takes no sequence. A payload that logs
nothing but adds images or observed state writes them under one sequence, with no commit row,
and returns None.
"""
import json
import math
import numbers
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Iterable

from . import codec
from .errors import ConflictError, WriteError
from .resolver import Resolver, from_stored, read_stored, same_row
from .schema import now_ms, write_transaction
from .table_ids import (
    KIND_IMAGE, SUBIMAGES, SUBIMAGE_TAG_VALUES, SUBIMAGE_VALUES, FILE_PATHS, FILE_SOURCES, FOLDERS, FILES,
    FILE_TAG_VALUES,
    FILE_VALUES, INSTANCES, INSTANCE_TAG_VALUES, INSTANCE_VALUES, LEVEL_FILE, LEVEL_ROW_TABLE,
    LEVEL_SUBIMAGE, MODE_FILE, MODE_LEVELS, MODES as TABLE_MODES, MODE_INSTANCE, OP_CREATE,
    OP_DELETE, OP_UPDATE, PROPERTIES, PROPERTY_GROUPS, RESERVED_MAX_ID, SET_SYSTEM_KEYS,
    SYSTEM_PROPERTY_IDS, TABLES, TAGS, TAG_LISTS, TAG_ROW_DTYPES, is_reserved, value_table_id,
    visible_cells,
)

__all__ = ['Create', 'Update', 'Image', 'Delete', 'Value', 'TagRow', 'Commit', 'CommitGroup', 'Writer', 'WriteError',
           'ConflictError', 'RemoveResult', 'take_ids', 'stacks']

SCHEMA_TABLE_IDS = (TAG_LISTS, PROPERTY_GROUPS, PROPERTIES, TAGS)
STRUCTURE_TABLE_IDS = (FILE_SOURCES, FOLDERS, FILE_PATHS, INSTANCES)
# Every table written by `Create` / `Update`, in the order a commit processes them (owners first).
ROW_TABLE_IDS = (*SCHEMA_TABLE_IDS, *STRUCTURE_TABLE_IDS, SUBIMAGES)

# Tables whose ids `reserve_ids` hands out (01 §7 rule 4): every AUTOINCREMENT table but commits.
RESERVABLE_TABLES = frozenset({
    'files', 'file_paths', 'instances', 'subimages', 'file_sources', 'folders', 'scans',
    'property_groups', 'properties', 'tag_lists', 'tags',
})

# dtypes of the system properties whose values are computed from the structural tables (the
# instance id, the image hash, the file's folder). They hold no values (step 5, additive).
SYSTEM_DTYPES = frozenset({'id', 'sha1', 'folder'})

ALL_DTYPES = codec.VALUE_DTYPES | codec.ROW_DTYPES | SYSTEM_DTYPES
MODES = TABLE_MODES

# Field types: str, int, 'id' (an id, 1 or more), 'ids' (a list of ids), 'json' (any JSON
# value), 'real' (a finite number). Every field may be None unless required.
_FIELD_TYPES = {
    TAG_LISTS: {'name': str},
    PROPERTY_GROUPS: {'name': str},
    PROPERTIES: {'dtype': str, 'mode': str, 'name': str, 'access': str, 'tag_list_id': 'id',
                 'system_key': str, 'property_group_id': 'id'},
    TAGS: {'list_id': 'id', 'parents': 'ids', 'value': str, 'color': int},
    FILE_SOURCES: {'dtype': str, 'name': str, 'root_url': str, 'excludes': 'json', 'metadata': 'json'},
    FOLDERS: {'source_id': 'id', 'parent': 'id', 'name': str},
    FILE_PATHS: {'folder_id': 'id', 'file_id': 'id', 'name': str, 'created_at': int},
    INSTANCES: {'key': str, 'files': 'pairs'},
    # file_id is k1 of the log key, not a logged field
    SUBIMAGES: {'file_id': 'id', 'x0': int, 'y0': int, 'x1': int, 'y1': int},
}

# Observed state (01 §3 notes, rule 5): written without log, never restored by an undo.
OBSERVED_FIELDS = {
    FILE_PATHS: {'size': int, 'mtime': int, 'status': int, 'status_scan_id': 'id', 'added_scan_id': 'id'},
    FOLDERS: {'status': int, 'status_scan_id': 'id'},
}

# Fields a new row must have (a subimage also needs its `file_id`, its log key k1).
_REQUIRED = {
    PROPERTIES: ('dtype', 'mode'),
    FILE_SOURCES: ('dtype', 'root_url'),
    FOLDERS: ('source_id', 'name'),
    FILE_PATHS: ('folder_id', 'file_id', 'name', 'created_at'),
    SUBIMAGES: ('file_id', 'x0', 'y0', 'x1', 'y1'),
}

# Fields set once, at creation.
_IMMUTABLE = {FOLDERS: ('source_id',)}

# Reference fields: the table their ids belong to. A reference must name an alive row after the
# commit (for images: a row of `images`).
# A reference whose target may die without its holder: readers hide it (opti/datadb-deletions.md
# §4 A), an undo of the target's delete brings it back. A write may keep it, not set it.
# `tags.parents` follows the same rule (`_Batch._check_references`).
_SOFT_REFERENCES = {(PROPERTIES, 'property_group_id')}

_REFERENCES = {
    (PROPERTIES, 'tag_list_id'): TAG_LISTS,
    (PROPERTIES, 'property_group_id'): PROPERTY_GROUPS,
    (TAGS, 'list_id'): TAG_LISTS,
    (FOLDERS, 'source_id'): FILE_SOURCES,
    (FOLDERS, 'parent'): FOLDERS,
    (FILE_PATHS, 'folder_id'): FOLDERS,
    (FILE_PATHS, 'file_id'): FILES,
    (SUBIMAGES, 'file_id'): FILES,
    # instances: every image of `images` (checked in `_check_references`)
}

_RECT_COORDS = ('x0', 'y0', 'x1', 'y1')

# `commits.undoable` of an open plugin commit (rule 10): opened, maybe flushed, not applied
# yet. Undo, redo and the commit timeline never flip it; apply sets `undoable = 1`.
UNDOABLE_OPEN = 2

# The log rows of files by hash, as the partial index `entity_log_hash` reads them (the index
# is used only when the query repeats its expression and its `table_id = 14` literally).
BY_HASH = f"table_id = {FILES} AND json_extract(changes, '$.hash')"
OPEN_PLUGIN_COMMITS = f"SELECT id FROM commits WHERE undoable = {UNDOABLE_OPEN}"

@dataclass(frozen=True)
class Create:
    """Create the row `id` of a logged table (module doc): refused if the id was ever used."""
    table_id: int
    id: int
    fields: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Update:
    """Set `fields` on the alive row `id`: refused if it is not alive."""
    table_id: int
    id: int
    fields: dict = field(default_factory=dict)


@dataclass(frozen=True)
class Image:
    hash: bytes      # images.hash: algorithm byte + digest (codec.hash_from_hex for a sha1)
    size: int = 0    # bytes; 0 when unknown


@dataclass(frozen=True)
class Delete:
    table_id: int
    id: int


@dataclass(frozen=True)
class Value:
    property_id: int
    row_id: int
    value: Any
    level: str | None = None   # LEVEL_SUBIMAGE for the subimage cells of an 'image' property


@dataclass(frozen=True)
class TagRow:
    """Add (`add=True`) or remove one tag row of a `multi_tags` cell, decided inside the write
    transaction: op 1 when absent, op 3 when present, nothing otherwise (set membership)."""
    property_id: int
    row_id: int
    tag_id: int
    add: bool = True
    level: str | None = None


@dataclass
class Commit:
    id: int
    group_id: int | None
    source: str
    timestamp: int          # unix ms, UTC
    active: int
    redoable: int
    undoable: int
    author: str | None
    image_ids: dict = field(default_factory=dict)   # hash -> id of the images the commit named

    @classmethod
    def from_row(cls, row) -> 'Commit':
        return cls(*row)


@dataclass
class RemoveResult:
    """What `Writer.remove` did: one undoable commit (D23, D24)."""
    commit: Commit | None        # None when nothing was deleted
    files: list = field(default_factory=list)       # file ids deleted by the commit
    folders: list = field(default_factory=list)     # folder ids deleted by the commit
    instances: list = field(default_factory=list)   # instance ids deleted by the commit
    sources: list = field(default_factory=list)     # file source ids deleted by the commit
    orphan_images: list = field(default_factory=list)  # image ids purged by the commit


_COMMIT_COLUMNS = "id, group_id, source, timestamp, active, redoable, undoable, author"


class _NothingToWrite(Exception):
    """Rolls back a write transaction that turned out to change nothing (its sequence too)."""


_NO_COMMIT = object()   # `_commit` wrote images or observed state but no commit row


class Writer:
    """Writes data.db through commits, on one connection opened by `schema.open_data_db`."""

    def __init__(self, conn):
        self.conn = conn
        self.last_counts = {}   # what the last resolution pass wrote (tests and timings)

    def _write(self, fn):
        """Run `fn(cur, seq)` in one write transaction. A result of None (or an empty one)
        rolls back, sequence included; a unique index broken by the result is a
        `ConflictError`."""
        try:
            with write_transaction(self.conn) as (cur, seq):
                result = fn(cur, seq)
                if result is None or result == []:
                    raise _NothingToWrite
                return result
        except _NothingToWrite:
            return None
        except sqlite3.IntegrityError as e:
            raise ConflictError(f"the result would break a unique key: {e}") from None

    # --- commits -------------------------------------------------------------------------------

    def commit(self, source: str, author: str | None, changes: Iterable,
               group_id: int | None = None) -> Commit | None:
        """Write `changes` as one commit, in one transaction with one sequence.

        Returns the commit, or None when the payload logs nothing (then no commit row; images
        and observed state it carries are still written). `group_id` joins the group of an
        existing active commit (that commit's group, or a new group headed by it): the group is
        undone and redone as one. Raises `WriteError` (`ConflictError` for a broken structure)
        or `codec.ValueTypeError` before writing anything.
        """
        changes = list(changes)
        result = self._write(lambda cur, seq: self._commit(cur, seq, source, author, changes, group_id))
        return None if result is _NO_COMMIT else result

    def _commit(self, cur, seq, source, author, changes, group_id):
        batch = _Batch(cur, seq)
        batch.build(changes)
        if not batch.log:
            if batch.observed or batch.images_created:
                batch.write_observed()
                return _NO_COMMIT
            return None
        return self._finish_commit(cur, seq, batch, source, author, group_id)

    def _finish_commit(self, cur, seq, batch: '_Batch', source, author, group_id) -> Commit:
        timestamp = now_ms()
        commit_id = cur.execute(
            "INSERT INTO commits (group_id, source, timestamp, active, redoable, undoable, author) "
            "VALUES (NULL, ?, ?, 1, 1, 1, ?) RETURNING id", (source, timestamp, author)
        ).fetchall()[0][0]
        cur.executemany(
            "INSERT INTO entity_log (table_id, k1, k2, k3, commit_id, op, value, changes) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            ((t, k1, k2, k3, commit_id, op, v, c) for t, k1, k2, k3, op, v, c in batch.log))
        if group_id is not None:
            group_id = self._join_group(cur, commit_id, group_id)
        # a new commit ends its author's undone branch (01 §7 rule 7, D17)
        cur.execute("UPDATE commits SET redoable = 0 "
                    "WHERE active = 0 AND redoable = 1 AND author IS ?", (author,))
        resolver = Resolver(cur, seq)
        resolver.add_commits([commit_id])
        self.last_counts = resolver.run()
        batch.write_observed()
        return Commit(commit_id, group_id, source, timestamp, 1, 1, 1, author, batch.image_ids)

    @staticmethod
    def _join_group(cur, commit_id: int, member_id: int) -> int:
        row = cur.execute("SELECT id, group_id, active, undoable FROM commits WHERE id = ?",
                          (member_id,)).fetchone()
        if row is None or row[0] == 0:
            raise WriteError(f"group_id {member_id}: no such commit")
        if not row[2]:
            raise WriteError(f"group_id {member_id}: the commit is undone")
        if row[3] != 1:   # frozen by a compaction: the group would straddle its horizon
            raise WriteError(f"group_id {member_id}: the commit is compacted")
        group_id = row[1] if row[1] is not None else row[0]
        cur.execute("UPDATE commits SET group_id = ? WHERE id = ? AND group_id IS NULL",
                    (group_id, row[0]))
        cur.execute("UPDATE commits SET group_id = ? WHERE id = ?", (group_id, commit_id))
        return group_id

    # --- undo / redo ---------------------------------------------------------------------------

    def undo(self, author: str | None = None) -> list[Commit]:
        """Undo the author's newest active commit, with its group. Returns the commits flipped
        (empty when there is nothing to undo). `author` None is its own stack (D17). What
        hangs on what the flip removes is hidden, not refused (replay order, `resolver`): only
        a unique key taken meanwhile raises `ConflictError` (nothing is flipped)."""
        return self._flip_picked(
            "SELECT id FROM commits WHERE active = 1 AND undoable = 1 AND author IS ? AND id > 0 "
            "ORDER BY id DESC LIMIT 1", (author,), active=False)

    def redo(self, author: str | None = None) -> list[Commit]:
        """Redo the author's oldest undone commit still on the redo stack, with its group."""
        return self._flip_picked(
            "SELECT id FROM commits WHERE active = 0 AND redoable = 1 AND undoable = 1 "
            "AND author IS ? AND id > 0 ORDER BY id ASC LIMIT 1", (author,), active=True)

    def set_commit_active(self, commit_id: int, active: bool) -> list[Commit]:
        """Enable or disable any commit (the commit timeline), with its group. Disabling puts
        it on its author's redo stack. Commit 0 and commits with `undoable = 0` never flip.
        Raises `WriteError` for an open plugin commit (`undoable = 2`)."""
        if self.conn.execute(f"SELECT 1 FROM ({OPEN_PLUGIN_COMMITS}) WHERE id = ?",
                             (commit_id,)).fetchone():
            raise WriteError(f"commit {commit_id} is an open plugin commit")
        return self._flip_picked("SELECT id FROM commits WHERE id = ? AND id > 0",
                                 (commit_id,), active=bool(active))

    def _flip_picked(self, pick_sql: str, params, active: bool) -> list[Commit]:
        def run(cur, seq):
            row = cur.execute(pick_sql, params).fetchone()
            return self._flip(cur, seq, row[0], active) if row else []
        return self._write(run) or []

    def _flip(self, cur, seq, commit_id: int, active: bool) -> list[Commit]:
        group = cur.execute("SELECT group_id FROM commits WHERE id = ?", (commit_id,)).fetchone()[0]
        if group is None:
            members = cur.execute(f"SELECT {_COMMIT_COLUMNS} FROM commits WHERE id = ?",
                                  (commit_id,)).fetchall()
        else:
            members = cur.execute(f"SELECT {_COMMIT_COLUMNS} FROM commits WHERE group_id = ? "
                                  "ORDER BY id", (group,)).fetchall()
        members = [Commit.from_row(r) for r in members]
        # a group flips as one, and never when one of its commits may not be flipped
        if any(c.undoable != 1 or c.id == 0 for c in members):
            return []
        to_flip = [c for c in members if bool(c.active) != active]
        if not to_flip:
            return []
        ids = [c.id for c in to_flip]
        # by group, not `id IN (...)`: a plugin action call can make a group of more commits
        # than SQLite takes bound variables
        where, key = ("id = ?", commit_id) if group is None else ("group_id = ?", group)
        if active:
            cur.execute(f"UPDATE commits SET active = 1 WHERE {where} AND active = 0", (key,))
        else:
            cur.execute(f"UPDATE commits SET active = 0, redoable = 1 WHERE {where} AND active = 1",
                        (key,))
        for c in to_flip:
            c.active = 1 if active else 0
            if not active:
                c.redoable = 1
        # a flip follows replay order: what hangs on something gone is hidden, not refused
        resolver = Resolver(cur, seq, strict=False)
        resolver.add_commits(ids)
        self.last_counts = resolver.run()
        return to_flip

    # --- ids -----------------------------------------------------------------------------------

    def reserve_ids(self, table: str, n: int) -> range:
        """Reserve `n` ids of `table` (01 §7 rule 4, D14): one write transaction, without a
        sequence (no reader sees a reservation). The ids are never handed out again; one never
        used is a hole, like a deleted id."""
        with _plain_transaction(self.conn) as cur:
            return take_ids(cur, table, n)

    # --- plugin commits (01 §7 rule 10) --------------------------------------------------------
    #
    # A plugin call is one commit: opened inactive when the call starts (`active = 0`,
    # `redoable = 0`, `undoable = 2`: nothing flips it), its log flushed in one transaction
    # without sequence when the call returns (no result row, readers see nothing), then applied
    # like a redo in one transaction with one sequence. A call that fails drops its commit.

    def open_plugin_commit(self, source: str, author: str | None = None) -> int:
        """Insert the inactive commit of a plugin call; returns its id."""
        with _plain_transaction(self.conn) as cur:
            return cur.execute(
                "INSERT INTO commits (group_id, source, timestamp, active, redoable, undoable, author) "
                "VALUES (NULL, ?, ?, 0, 0, ?, ?) RETURNING id", (source, now_ms(), UNDOABLE_OPEN, author)
            ).fetchall()[0][0]

    def _open_commit(self, cur, commit_id: int) -> None:
        row = cur.execute("SELECT undoable FROM commits WHERE id = ?", (commit_id,)).fetchone()
        if row is None or commit_id == 0:
            raise WriteError(f"plugin commit {commit_id}: no such commit")
        if row[0] != UNDOABLE_OPEN:
            raise WriteError(f"plugin commit {commit_id} is not an open plugin commit")

    def flush_plugin_commit(self, commit_id: int, changes: Iterable) -> dict:
        """Insert the `entity_log` rows of `changes` under the open commit `commit_id`, in one
        transaction that takes no sequence and writes no value table. Checked like `commit`
        (rule 9, references). Returns the ids of the images it named (`Commit.image_ids`). A payload that
        would add images or observed state is refused (both need a sequence)."""
        changes = list(changes)
        with _plain_transaction(self.conn) as cur:
            self._open_commit(cur, commit_id)
            if cur.execute("SELECT 1 FROM entity_log WHERE commit_id = ? LIMIT 1",
                           (commit_id,)).fetchone():
                raise WriteError(f"plugin commit {commit_id} is already flushed")
            batch = _Batch(cur, None)
            batch.build(changes)
            if batch.images_created or batch.observed:
                raise WriteError("a plugin commit cannot add images or observed state")
            cur.executemany(
                "INSERT INTO entity_log (table_id, k1, k2, k3, commit_id, op, value, changes) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                ((t, k1, k2, k3, commit_id, op, v, c) for t, k1, k2, k3, op, v, c in batch.log))
            return batch.image_ids

    def apply_plugin_commit(self, commit_id: int, group_id: int | None = None) -> Commit | None:
        """Apply a flushed plugin commit like a redo: `active = 1`, `redoable = 1`, its
        entities re-resolved, in one transaction with one sequence. A commit with no log row is
        dropped instead (returns None). `group_id` joins an active commit's group."""
        def run(cur, seq):
            self._open_commit(cur, commit_id)
            if not cur.execute("SELECT 1 FROM entity_log WHERE commit_id = ? LIMIT 1",
                               (commit_id,)).fetchone():
                return None
            cur.execute("UPDATE commits SET active = 1, redoable = 1, undoable = 1 WHERE id = ?",
                        (commit_id,))
            gid = self._join_group(cur, commit_id, group_id) if group_id is not None else None
            author = cur.execute("SELECT author FROM commits WHERE id = ?", (commit_id,)).fetchone()[0]
            # a new commit ends its author's undone branch (rule 7, D17)
            cur.execute("UPDATE commits SET redoable = 0 "
                        "WHERE active = 0 AND redoable = 1 AND author IS ?", (author,))
            resolver = Resolver(cur, seq)
            resolver.add_commits([commit_id])
            self.last_counts = resolver.run()
            row = cur.execute(f"SELECT {_COMMIT_COLUMNS} FROM commits WHERE id = ?",
                              (commit_id,)).fetchone()
            c = Commit.from_row(row)
            c.group_id = gid if gid is not None else c.group_id
            return c
        result = self._write(run)
        if result is None:
            self.drop_plugin_commit(commit_id)
        return result

    def drop_plugin_commit(self, commit_id: int) -> bool:
        """Delete an open plugin commit and its log rows (a failed or empty call). Returns
        False when it is not an open plugin commit (already applied, or unknown)."""
        with _plain_transaction(self.conn) as cur:
            row = cur.execute("SELECT undoable FROM commits WHERE id = ?", (commit_id,)).fetchone()
            if row is None or commit_id == 0 or row[0] != UNDOABLE_OPEN:
                return False
            cur.execute("DELETE FROM entity_log WHERE commit_id = ?", (commit_id,))
            cur.execute("DELETE FROM commits WHERE id = ?", (commit_id,))
            return True

    def drop_open_plugin_commits(self) -> int:
        """At project open: drop the plugin commits a crash left open (no call is running), so
        they stop holding the compaction horizon down. Returns the number dropped."""
        ids = [r[0] for r in self.conn.execute(OPEN_PLUGIN_COMMITS)]
        return sum(self.drop_plugin_commit(i) for i in ids)

    # --- images and observed state (rule 5: a sequence, no commit) -----------------------------

    def add_files(self, images) -> dict[bytes, int]:
        """Images by `(hash, size)`, not logged: returns `{hash: id}`, inserting the new ones.
        Takes a sequence only when one is new."""
        images = list(images)
        out = {}

        def run(cur, seq):
            batch = _Batch(cur, seq, revive=False)   # no commit here to log a revival in
            batch.build([Image(h, s) for h, s in images])
            out.update(batch.image_ids)
            return True if batch.images_created else None
        self._write(run)
        if not out:   # nothing new: the transaction rolled back, read the ids
            for h, _s in images:
                row = self.conn.execute("SELECT id FROM files WHERE hash = ?", (h,)).fetchone()
                if row:
                    out[h] = row[0]
        return out

    def observe(self, files=None, folders=None) -> int | None:
        """Write observed state: `files` / `folders` map a row id to the fields to set
        (`OBSERVED_FIELDS`). Rows that are not alive are skipped. One sequence, stamped on the
        rows that change; None (no sequence) when nothing changes."""
        todo = {FILE_PATHS: dict(files or {}), FOLDERS: dict(folders or {})}
        for table_id, rows in todo.items():
            for row_id, fields in rows.items():
                _check_id(row_id, f"{TABLES[table_id].table} id")
                _check_fields(table_id, fields, OBSERVED_FIELDS[table_id])

        def run(cur, seq):
            n = sum(write_observed(cur, seq, t, rows) for t, rows in todo.items())
            return seq if n else None
        return self._write(run)

    def start_scan(self, source_id: int, mode: int, folder_id: int | None = None,
                   started_at: int | None = None) -> int:
        """Insert a `scans` row (note 04: 0 rescan folders, 1 rescan files, 2 failed read)."""
        return self._write(lambda cur, seq: cur.execute(
            "INSERT INTO scans (source_id, folder_id, mode, started_at, sequence) "
            "VALUES (?, ?, ?, ?, ?) RETURNING id",
            (source_id, folder_id, mode, started_at if started_at is not None else now_ms(), seq)
        ).fetchall()[0][0])

    def finish_scan(self, scan_id: int, finished_at: int | None = None, new_count=None,
                    missing_count=None, changed_count=None, back_count=None) -> None:
        self._write(lambda cur, seq: cur.execute(
            "UPDATE scans SET finished_at = ?, new_count = ?, missing_count = ?, changed_count = ?, "
            "back_count = ?, sequence = ? WHERE id = ?",
            (finished_at if finished_at is not None else now_ms(), new_count, missing_count,
             changed_count, back_count, seq, scan_id)).rowcount or None)

    def replace_pending_changes(self, scan_id: int, scope_file_ids, changes) -> None:
        """Rebuild `pending_changes` for the files of a rescan's scope: `changes` is a list of
        `(path_id, old_file_id)`, open (no decision yet)."""
        scope = list(scope_file_ids)

        def run(cur, seq):
            cur.execute("DELETE FROM pending_changes WHERE path_id IN (SELECT value FROM json_each(?))",
                        (json.dumps(scope),))
            cur.executemany("INSERT INTO pending_changes (scan_id, path_id, old_file_id, decision, "
                            "sequence) VALUES (?, ?, ?, NULL, ?)",
                            [(scan_id, f, img, seq) for f, img in changes])
            # rule 3 of the readers: the tables are re-read whole when one row is newer
            cur.execute("UPDATE scans SET sequence = ? WHERE id = ?", (seq, scan_id))
            return True
        self._write(run)

    def decide_pending_change(self, change_id: int, decision: int | None) -> None:
        self._write(lambda cur, seq: cur.execute(
            "UPDATE pending_changes SET decision = ?, sequence = ? WHERE id = ?",
            (decision, seq, change_id)).rowcount or None)

    # --- structural deletes (01 §3 deletes: every delete is a commit, D23, D24) --------------

    def remove(self, instances=(), files=(), folders=(), sources=(), images=(), changes=(),
               purge_orphans: bool = True, source: str = 'ui', author: str | None = None,
               group_id: int | None = None) -> RemoveResult:
        """Delete structural rows in one undoable commit: file sources (with their folders and
        files), folders (with their subfolders and files), files, instances, and purge images.
        The instances of every deleted file go too (D24). With `purge_orphans`, the images the
        deleted files and instances used, and that no file or instance uses after the commit,
        are purged in the same commit: one undo brings everything back. Image values stay with
        their image. `changes` are the other writes of the same user action (for example the
        schema deletes of one `/commit/delete`): they go in the same commit, so the action is
        one undo step. Returns what the commit deleted; `commit` is None when nothing was."""
        changes = ([Delete(FILE_SOURCES, i) for i in sources] + [Delete(FOLDERS, i) for i in folders]
                   + [Delete(FILE_PATHS, i) for i in files] + [Delete(INSTANCES, i) for i in instances]
                   + [Delete(FILES, i) for i in images] + list(changes))

        def run(cur, seq):
            batch = _Batch(cur, seq)
            batch.build(changes, remove=True, purge_orphans=purge_orphans)
            if not batch.log:
                return None
            gone = {t: [] for t in (FILE_SOURCES, FOLDERS, FILE_PATHS, INSTANCES, FILES)}
            for t, k1, _k2, _k3, op, _v, _c in batch.log:
                if op == OP_DELETE and t in gone:
                    gone[t].append(k1)
            commit = self._finish_commit(cur, seq, batch, source, author, group_id)
            return RemoveResult(commit, sorted(gone[FILE_PATHS]), sorted(gone[FOLDERS]),
                                sorted(gone[INSTANCES]), sorted(gone[FILE_SOURCES]), sorted(gone[FILES]))
        return self._write(run) or RemoveResult(None)

    def delete_instances(self, ids, **kw) -> RemoveResult:
        """Delete instances with their values; their images are purged when nothing else uses
        them (`remove`)."""
        return self.remove(instances=list(ids), **kw)

    def delete_file_sources(self, ids, **kw) -> RemoveResult:
        """Delete file sources with their folders, files and the instances of those files."""
        return self.remove(sources=list(ids), **kw)

    def purge_files(self, ids, **kw) -> RemoveResult:
        """Purge images, with their values and subimages (refused while a file or instance uses
        one)."""
        return self.remove(images=list(ids), **kw)

    def remove_files(self, folder_ids=(), path_ids=(), **kw) -> RemoveResult:
        """*Delete folder / files* (D24): the folders, their subfolders and files, the instances
        of those files and the images left unused, in one undoable commit."""
        return self.remove(folders=list(folder_ids), files=list(path_ids), **kw)


class CommitGroup:
    """Several commits undone and redone as one: an import written in batches (D5), a plugin
    action call (D4, rule 10 in process: one `group_id` per call)."""

    def __init__(self, writer: Writer, source: str, author: str | None = None):
        self.writer = writer
        self.source = source
        self.author = author
        self.id = None   # the group's id: its first commit

    def commit(self, changes) -> Commit | None:
        c = self.writer.commit(self.source, self.author, changes, group_id=self.id)
        if c is not None and self.id is None:
            self.id = c.id
        return c


@contextmanager
def _plain_transaction(conn):
    """`BEGIN IMMEDIATE` … `COMMIT` without a sequence: a write no reader needs to see (the
    open and the flush of a plugin commit, rule 10; an id reservation, rule 4). Rolled back
    on any exception."""
    if conn.in_transaction:
        raise RuntimeError("a transaction is already open on this connection")
    cur = conn.cursor()
    cur.execute("BEGIN IMMEDIATE")
    try:
        yield cur
    except BaseException:
        if conn.in_transaction:
            conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")
    finally:
        cur.close()


def take_ids(cur, table: str, n: int) -> range:
    """Take the next `n` ids of `table` from `sqlite_sequence`, inside the caller's transaction.

    The row is inserted, with the table's largest id or 0, when it is missing (SQLite creates
    it only at the table's first insert). This is the counter AUTOINCREMENT uses, so ids taken
    here are never given to another row.
    """
    if table not in RESERVABLE_TABLES:
        raise WriteError(f"no ids to reserve for table {table!r}")
    if isinstance(n, bool) or not isinstance(n, numbers.Integral) or n < 0:
        raise WriteError(f"reserve_ids: expected a count of 0 or more, got {n!r}")
    last = _sequence_of(cur, table)
    cur.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = ?", (last + n, table))
    return range(last + 1, last + n + 1)


def _sequence_of(cur, table: str) -> int:
    """`sqlite_sequence.seq` of a table, inserting the missing row (rule 4). Never below
    RESERVED_MAX_ID for `properties` / `tag_lists`: their low ids are system rows."""
    floor = RESERVED_MAX_ID if table in _RESERVED_TABLE_NAMES else 0
    row = cur.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (table,)).fetchone()
    if row is not None:
        if row[0] < floor:
            cur.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = ?", (floor, table))
        return max(row[0], floor)
    last = max(cur.execute(f"SELECT COALESCE(MAX(id), 0) FROM {table}").fetchone()[0], floor)
    cur.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (table, last))
    return last


_RESERVED_TABLE_NAMES = frozenset({'properties', 'tag_lists'})


def _check_not_reserved(table_id: int, row_id) -> None:
    """No commit creates, changes or deletes a system row (01 §3 notes, reserved system ids)."""
    if is_reserved(table_id, row_id):
        raise WriteError(f"{TABLES[table_id].table} {row_id}: ids 1-{RESERVED_MAX_ID} are system "
                         "rows, created with the file; no commit can create, change or delete them")


def stacks(conn, author: str | None) -> tuple[list[int], list[int]]:
    """Commit ids on the author's undo stack and redo stack, oldest first."""
    undo = [r[0] for r in conn.execute(
        "SELECT id FROM commits WHERE active = 1 AND undoable = 1 AND author IS ? AND id > 0 "
        "ORDER BY id", (author,))]
    redo = [r[0] for r in conn.execute(
        "SELECT id FROM commits WHERE active = 0 AND redoable = 1 AND undoable = 1 "
        "AND author IS ? AND id > 0 ORDER BY id", (author,))]
    return undo, redo


def write_observed(cur, seq: int, table_id: int, rows: dict) -> int:
    """Set observed columns (`rows`: id -> fields) on the alive rows whose value differs,
    stamped with `seq`. Returns the number of rows changed."""
    table = TABLES[table_id].table
    by_columns: dict[tuple, list] = {}
    for row_id, fields in rows.items():
        if fields:
            by_columns.setdefault(tuple(fields), []).append((row_id, fields))
    changed = 0
    for cols, items in by_columns.items():
        sets = ', '.join(f"{c} = ?" for c in cols)
        differ = ' OR '.join(f"{c} IS NOT ?" for c in cols)
        cur.executemany(
            f"UPDATE {table} SET {sets}, sequence = ? WHERE id = ? AND ({differ})",
            [(*(f[c] for c in cols), seq, row_id, *(f[c] for c in cols)) for row_id, f in items])
        changed += cur.rowcount
    return changed


# ---------------------------------------------------------------------------------------------
# building a commit's log rows

_DELETED = object()   # the merged write of an entity deleted by the commit


class _Batch:
    """The log rows of one commit, built from its writes against the current result tables.

    `log` holds `(table_id, k1, k2, k3, op, value, changes)`; the commit id is added when the
    commit row is written (only when there is something to log)."""

    def __init__(self, cur, seq: int, revive: bool = True):
        self.cur = cur
        self.seq = seq
        self.revive = revive   # an Image naming a purged image's hash brings it back (logged)
        self.log: list[tuple] = []
        self.image_ids: dict[bytes, int] = {}   # the images this commit named, by hash
        self.after: dict[tuple[int, int], dict | None] = {}   # rows this commit writes
        self.observed: dict[int, dict[int, dict]] = {}       # table_id -> id -> observed fields
        self.images_created = 0
        self._stored: dict[tuple[int, int], dict | None] = {}
        self.created: set[tuple[int, int]] = set()   # rows this commit creates
        self._file_hashes: dict[int, bytes] = {}   # images named by this commit

    def build(self, changes: list, remove: bool = False, purge_orphans: bool = False) -> None:
        """Build the log rows of `changes`. `remove` (Writer.remove) also deletes the instances
        of the deleted files and, with `purge_orphans`, purges the images left unused."""
        images, rows, deletes, values = [], [], [], []
        for w in changes:
            if isinstance(w, (Create, Update)):
                rows.append(w)
            elif isinstance(w, Image):
                images.append(w)
            elif isinstance(w, Delete):
                deletes.append(w)
            elif isinstance(w, (Value, TagRow)):
                values.append(w)
            else:
                raise WriteError(f"unknown write {w!r}")
        for w in rows:
            if w.table_id not in ROW_TABLE_IDS:
                raise WriteError(f"table {w.table_id} is not written by Create / Update "
                                 "(images: Image writes)")
        for w in deletes:
            if w.table_id not in ROW_TABLE_IDS and w.table_id != FILES:
                raise WriteError(f"table {w.table_id} is not written by Delete")
        purges = [d.id for d in deletes if d.table_id == FILES]
        deletes = [d for d in deletes if d.table_id != FILES]
        self._images(images)
        deletes = self._expand_source_deletes(deletes)
        deletes = self._expand_folder_deletes(deletes)
        if remove:
            deletes = self._add_file_instances(deletes)
        self._rows(rows, deletes)
        self._values(values)
        if remove and purge_orphans:
            purges += [i for i in self._orphans() if i not in purges]
        self._purge(purges)

    # --- images ----------------------------------------------------------------------------

    def _images(self, images: list[Image]) -> None:
        sizes: dict[bytes, int] = {}
        for w in images:
            if not isinstance(w.hash, (bytes, bytearray)) or not w.hash:
                raise WriteError(f"Image hash: expected bytes, got {w.hash!r}")
            if not _is_int(w.size) or w.size < 0:
                raise WriteError(f"Image size: expected bytes (0 or more), got {w.size!r}")
            sizes.setdefault(bytes(w.hash), w.size)
        if not sizes:
            return
        found: dict[bytes, int] = {}
        hashes = list(sizes)
        for start in range(0, len(hashes), 500):
            chunk = hashes[start:start + 500]
            found.update((bytes(h), i) for h, i in self.cur.execute(
                f"SELECT hash, id FROM files WHERE hash IN ({', '.join('?' * len(chunk))})", chunk))
        revived = self._revive([h for h in hashes if h not in found], sizes) if self.revive else {}
        found.update(revived)
        new = [h for h in hashes if h not in found]
        ids = take_ids(self.cur, 'files', len(new))
        self.cur.executemany("INSERT INTO files (id, kind, hash, size, sequence) VALUES (?, ?, ?, ?, ?)",
                             [(i, KIND_IMAGE, h, sizes[h], self.seq) for i, h in zip(ids, new)])
        found.update(zip(new, ids))
        self.images_created = len(new)
        self.image_ids.update(found)
        self._file_hashes.update((i, h) for h, i in found.items())
        self._stored.update(((FILES, i), {}) for i in found.values())

    def _revive(self, hashes: list[bytes], sizes: dict) -> dict[bytes, int]:
        """Purged images whose hash an `Image` names again: the newest one of each hash comes
        back under its old id, logged as op 1 with its hash and size, so its values and subimages
        come back with it (the resolver inserts the row). Returns `{hash: id}`. A compaction
        keeps a purged image's log row (the baseline purge row), so this finds it after one too;
        only `compaction.erase_deleted` forgets it."""
        out: dict[bytes, int] = {}
        for start in range(0, len(hashes), 500):
            chunk = [h.hex() for h in hashes[start:start + 500]]
            # no ORDER BY: it would make SQLite scan the FILES log by key instead of the index
            for file_id, changes in self.cur.execute(
                    f"SELECT k1, changes FROM entity_log WHERE {BY_HASH} "
                    f"IN ({', '.join('?' * len(chunk))})", chunk).fetchall():
                h = bytes.fromhex(json.loads(changes)['hash'])
                out[h] = max(out.get(h, 0), file_id)
        for h, file_id in out.items():
            if (FILES, file_id) in self.after:
                continue
            old = json.loads(self.cur.execute(
                "SELECT changes FROM entity_log WHERE table_id = ? AND k1 = ? ORDER BY commit_id DESC "
                "LIMIT 1", (FILES, file_id)).fetchone()[0])
            self._log(FILES, file_id, 0, 0, OP_CREATE,
                      changes={'kind': old.get('kind', KIND_IMAGE), 'hash': h.hex(),
                               'size': sizes.get(h) or old.get('size') or 0})
            self.after[(FILES, file_id)] = {}
        return out

    def _image_hash(self, file_id) -> bytes | None:
        if file_id not in self._file_hashes:
            row = self.cur.execute("SELECT hash FROM files WHERE id = ?", (file_id,)).fetchone()
            self._file_hashes[file_id] = None if row is None else bytes(row[0])
        return self._file_hashes[file_id]

    # --- references ------------------------------------------------------------------------

    def _ref(self, table_id: int, value):
        """A written id, checked: the writer takes real ids only. An image may be named by its
        hash (bytes), which maps to its id."""
        if table_id == FILES and isinstance(value, (bytes, bytearray)):
            h = bytes(value)
            if h not in self.image_ids:
                row = self.cur.execute("SELECT id FROM files WHERE hash = ?", (h,)).fetchone()
                if row is None:
                    raise WriteError(f"image {h.hex()}: no image with this hash (name it with an Image write)")
                self.image_ids[h] = row[0]
            return self.image_ids[h]
        if _is_int(value) and value < 0:
            raise WriteError(f"id {value} of table {table_id}: the writer takes real ids "
                             "(placeholders are resolved before it: placeholders.resolve)")
        return value

    # --- rows ------------------------------------------------------------------------------

    def stored(self, table_id: int, row_id) -> dict | None:
        """The alive result row of a logged entity as a field dict, or None (an image: {})."""
        key = (table_id, row_id)
        if key not in self._stored:
            if table_id == FILES:
                row = self.cur.execute("SELECT 1 FROM files WHERE id = ?", (row_id,)).fetchone()
                self._stored[key] = None if row is None else {}
            else:
                info = TABLES[table_id]
                rows = list(read_stored(self.cur, info, "r.id = ?", (row_id,)).items())
                if not rows:
                    self._stored[key] = None
                else:
                    k, stored = rows[0]
                    state = from_stored(info, stored)
                    if table_id == SUBIMAGES:
                        state['file_id'] = k[0]
                    self._stored[key] = state
        return self._stored[key]

    def alive_after(self, table_id: int, row_id) -> dict | None:
        """A row as it will be after this commit, or None when it will not be alive."""
        key = (table_id, row_id)
        if key in self.after:
            return self.after[key]
        return self.stored(table_id, row_id)

    def _expand_source_deletes(self, deletes: list[Delete]) -> list[Delete]:
        """A file source delete deletes its folders (then their files, below), each its own log
        row and tombstone: sources own nothing (01 §3 deletes, per row)."""
        sources = [d.id for d in deletes if d.table_id == FILE_SOURCES and _is_int(d.id)]
        if not sources:
            return deletes
        have = {(d.table_id, d.id) for d in deletes}
        folders = [r[0] for r in self.cur.execute(
            "SELECT id FROM folders WHERE source_id IN (SELECT value FROM json_each(?)) ORDER BY id",
            (json.dumps(sources),))]
        return deletes + [Delete(FOLDERS, f) for f in folders if (FOLDERS, f) not in have]

    def _add_file_instances(self, deletes: list[Delete]) -> list[Delete]:
        """The instances whose every image entry has its file among the deleted files go with
        them (D24, 01 §3 deletes). An instance with an entry elsewhere stays whole."""
        files = {d.id for d in deletes if d.table_id == FILE_PATHS and _is_int(d.id)}
        if not files:
            return deletes
        have = {(d.table_id, d.id) for d in deletes}
        candidates = [r[0] for r in self.cur.execute(
            "SELECT DISTINCT instance_id FROM instance_files WHERE path_id IN "
            "(SELECT value FROM json_each(?)) ORDER BY instance_id", (json.dumps(sorted(files)),))]
        out = []
        for i in candidates:
            state = self.stored(INSTANCES, i)
            if state is not None and (INSTANCES, i) not in have and \
                    all(f in files for _img, f in state['files']):
                out.append(Delete(INSTANCES, i))
        return deletes + out

    # --- purges (01 §3 deletes, purges) ----------------------------------------------------

    def _images_used_by_after(self) -> set:
        """Image ids the files and instances this commit writes use after it."""
        used = set()
        for (t, _r), state in self.after.items():
            used |= _images_of(t, state)
        return used

    def _image_used_after(self, file_id: int, used: set) -> bool:
        """A file or an instance alive after this commit points to the image. `used` is
        _images_used_by_after(), computed once by the caller."""
        if file_id in used:
            return True
        for table_id, sql in ((FILE_PATHS, "SELECT id FROM file_paths WHERE file_id = ?"),
                              (INSTANCES, "SELECT instance_id FROM instance_files WHERE file_id = ?")):
            for (row_id,) in self.cur.execute(sql, (file_id,)).fetchall():
                if file_id in _images_of(table_id, self.alive_after(table_id, row_id)):
                    return True
        return False

    def _orphans(self) -> list[int]:
        """Images used by the files and instances this commit deletes and by nothing after it."""
        images = set()
        for (t, row_id), state in self.after.items():
            if t in (FILE_PATHS, INSTANCES) and state is None:
                images.update(_images_of(t, self.stored(t, row_id)))
        used = self._images_used_by_after()
        return [i for i in sorted(images) if not self._image_used_after(i, used)]

    def _purge(self, file_ids) -> None:
        """Log the purge of each alive image: op 3 with its hash (hex) and size, so an undo can
        re-insert the row (01 §3, history)."""
        used = self._images_used_by_after()   # the loop adds only FILES entries, which use no image
        for file_id in file_ids:
            _check_id(file_id, "image id")
            if (FILES, file_id) in self.after:
                continue   # named or purged by this commit already
            row = self.cur.execute("SELECT hash, size, kind FROM files WHERE id = ?", (file_id,)).fetchone()
            if row is None:
                continue   # purging what is not alive changes nothing
            if self._image_used_after(file_id, used):
                raise WriteError(f"image {file_id} is still used by a file or an instance")
            self._log(FILES, file_id, 0, 0, OP_DELETE,
                      changes={'kind': row[2], 'hash': bytes(row[0]).hex(), 'size': row[1]})
            self.after[(FILES, file_id)] = None
            self._stored[(FILES, file_id)] = {}

    def _expand_folder_deletes(self, deletes: list[Delete]) -> list[Delete]:
        """A folder delete deletes its subfolders and their files, each its own log row and
        tombstone (01 §8: folders own nothing)."""
        roots = [d.id for d in deletes if d.table_id == FOLDERS and _is_int(d.id)]
        if not roots:
            return deletes
        folders, frontier = set(roots), list(roots)
        while frontier:
            frontier = [r[0] for r in self.cur.execute(
                "SELECT id FROM folders WHERE parent IN (SELECT value FROM json_each(?))",
                (json.dumps(frontier),)) if r[0] not in folders]
            folders.update(frontier)
        files = [r[0] for r in self.cur.execute(
            "SELECT id FROM file_paths WHERE folder_id IN (SELECT value FROM json_each(?)) ORDER BY id",
            (json.dumps(sorted(folders)),))]
        have = {(d.table_id, d.id) for d in deletes}
        extra = [Delete(FOLDERS, f) for f in sorted(folders) if (FOLDERS, f) not in have]
        extra += [Delete(FILE_PATHS, f) for f in files if (FILE_PATHS, f) not in have]
        return deletes + extra

    def _rows(self, rows: list, deletes: list[Delete]) -> None:
        # merge the writes of each entity, in payload order: an update after the create of the
        # same commit joins it
        merged: dict[tuple[int, int], Any] = {}
        creates: set[tuple[int, int]] = set()
        for w in rows:
            row_id = w.id
            _check_id(row_id, f"table {w.table_id} id")
            key = (w.table_id, row_id)
            if merged.get(key) is _DELETED:
                raise WriteError(f"table {w.table_id} row {row_id}: written after its delete")
            if isinstance(w, Create):
                if key in merged:
                    raise WriteError(f"{TABLES[w.table_id].table} {row_id}: created after another "
                                     "write of the same commit")
                creates.add(key)
            fields = dict(w.fields)
            if w.table_id == INSTANCES and 'files' in fields and fields['files'] is None:
                fields['files'] = []   # no list is the empty list
            observed = OBSERVED_FIELDS.get(w.table_id, {})
            seen = {f: fields.pop(f) for f in list(fields) if f in observed}
            if seen:
                _check_fields(w.table_id, seen, observed)
                self.observed.setdefault(w.table_id, {}).setdefault(row_id, {}).update(seen)
            fields = {f: self._mapped_field(w.table_id, f, v) for f, v in fields.items()}
            _check_fields(w.table_id, fields, _FIELD_TYPES[w.table_id])
            merged[key] = {**merged.get(key, {}), **fields}
        for d in deletes:
            _check_id(d.id, f"table {d.table_id} id")
            merged[(d.table_id, d.id)] = _DELETED

        ordered = sorted(merged.items(), key=lambda kv: ROW_TABLE_IDS.index(kv[0][0]))
        for (table_id, row_id), fields in ordered:
            current = self.stored(table_id, row_id)
            table = TABLES[table_id].table
            if fields is _DELETED:
                if current is not None:   # deleting what is not alive changes nothing
                    _check_not_reserved(table_id, row_id)
                    self._log_row(table_id, row_id, OP_DELETE, file_id=current.get('file_id'))
                    self.after[(table_id, row_id)] = None
            elif (table_id, row_id) in creates:
                if current is not None:
                    raise WriteError(f"{table} {row_id} already exists: update it")
                _check_not_reserved(table_id, row_id)
                self._create(table_id, row_id, fields)
            elif current is None:
                raise WriteError(f"{table} {row_id} is not alive: nothing to update (a deleted row "
                                 "comes back by undo)")
            elif table_id == SUBIMAGES:
                raise WriteError(f"subimage {row_id}: a subimage is not editable (01 §3 notes): "
                                 "delete it and create a new one")
            else:
                self._update(table_id, row_id, current, fields)
        for (table_id, row_id), state in self.after.items():
            if state is not None:
                self._check_references(table_id, row_id, state)
                self._check_row(table_id, row_id, state)

    def _mapped_field(self, table_id: int, name: str, value):
        if (table_id, name) == (INSTANCES, 'files') and isinstance(value, (list, tuple)):
            return [[self._ref(FILES, p[0]), self._ref(FILE_PATHS, p[1])]
                    if isinstance(p, (list, tuple)) and len(p) == 2 else p for p in value]
        if (table_id, name) in _REFERENCES:
            return self._ref(_REFERENCES[(table_id, name)], value)
        if (table_id, name) == (TAGS, 'parents') and isinstance(value, (list, tuple)):
            return [self._ref(TAGS, v) for v in value]
        return value

    def _create(self, table_id: int, row_id: int, fields: dict) -> None:
        table = TABLES[table_id].table
        if table_id == PROPERTIES and fields.get('system_key') in SYSTEM_PROPERTY_IDS:
            raise WriteError(f"property {row_id}: system key {fields['system_key']!r} belongs to "
                             "a system property created with the file")
        if table_id == SUBIMAGES:   # key (file_id, id)
            has_log = fields.get('file_id') is not None and self.cur.execute(
                "SELECT 1 FROM entity_log WHERE table_id = ? AND k1 = ? AND k2 = ? LIMIT 1",
                (table_id, fields['file_id'], row_id)).fetchone()
        else:
            has_log = self.cur.execute(
                "SELECT 1 FROM entity_log WHERE table_id = ? AND k1 = ? LIMIT 1",
                (table_id, row_id)).fetchone()
        if has_log:
            raise WriteError(f"{table} {row_id} is deleted (or its creation undone): "
                             "undo brings it back, a create cannot")
        if row_id > _sequence_of(self.cur, table):   # reserve_ids never hands it out
            self.cur.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = ?", (row_id, table))
        self.created.add((table_id, row_id))
        if table_id == INSTANCES and fields.get('key') is None:
            fields = {**fields, 'key': str(row_id)}   # D8
        if table_id == FILE_PATHS and fields.get('created_at') is None:
            fields = {**fields, 'created_at': now_ms()}
        for f in _REQUIRED.get(table_id, ()):
            if fields.get(f) is None:
                raise WriteError(f"{table} {row_id}: {f} is required")
        state = dict.fromkeys(TABLES[table_id].fields)
        state.update(fields)
        if table_id == INSTANCES and state['files'] is None:
            state['files'] = []
        logged = {f: v for f, v in fields.items() if v is not None}
        if table_id == SUBIMAGES:
            logged.pop('file_id', None)   # k1 of the key
        self._log_row(table_id, row_id, OP_CREATE, changes=logged, file_id=fields.get('file_id'))
        self.after[(table_id, row_id)] = state

    def _update(self, table_id: int, row_id: int, current: dict, fields: dict) -> None:
        diff = {f: v for f, v in fields.items() if not _same_field(current[f], v)}
        if not diff:
            return
        _check_not_reserved(table_id, row_id)   # a no-op re-send of a system row is fine
        table = TABLES[table_id].table
        for f in _IMMUTABLE.get(table_id, ()):
            if f in diff:
                raise WriteError(f"{table} {row_id}: {f} is set once, at creation")
        for f in _REQUIRED.get(table_id, ()):
            if f in diff and diff[f] is None:
                raise WriteError(f"{table} {row_id}: {f} cannot be NULL")
        if table_id == PROPERTIES:
            if diff.get('system_key') in SYSTEM_PROPERTY_IDS:
                raise WriteError(f"property {row_id}: system key {diff['system_key']!r} belongs to "
                                 "a system property created with the file")
            if 'mode' in diff:
                raise WriteError(f"property {row_id}: the mode of a property cannot change")
            if 'dtype' in diff and frozenset((current['dtype'], diff['dtype'])) not in _DTYPE_CHANGES:
                raise WriteError(f"property {row_id}: dtype {current['dtype']} cannot change to "
                                 f"{diff['dtype']} (only tag <-> multi_tags and multi_tags <-> "
                                 "weighted_multi_tags)")
            if 'tag_list_id' in diff and current['tag_list_id'] is not None:
                raise WriteError(f"property {row_id}: its tag list cannot change")
        if table_id == TAGS and 'list_id' in diff and current['list_id'] is not None:
            raise WriteError(f"{table} {row_id}: a tag cannot move to another tag list")
        if table_id == FILE_PATHS and 'folder_id' in diff:
            old, new = self.alive_after(FOLDERS, current['folder_id']), self.alive_after(FOLDERS, diff['folder_id'])
            if old is not None and new is not None and old['source_id'] != new['source_id']:
                raise WriteError(f"file {row_id}: a file cannot move to another file source")
        self._log_row(table_id, row_id, OP_UPDATE, changes=diff)
        self.after[(table_id, row_id)] = {**current, **diff}
        if table_id == PROPERTIES and 'dtype' in diff:
            self._convert_cells(row_id, current['mode'], current['dtype'], diff['dtype'])

    def _check_references(self, table_id: int, row_id: int, state: dict) -> None:
        for (t, name), target in _REFERENCES.items():
            if t == table_id and state[name] is not None and self.alive_after(target, state[name]) is None:
                if (t, name) in _SOFT_REFERENCES and (table_id, row_id) not in self.created \
                        and (self.stored(table_id, row_id) or {}).get(name) == state[name]:
                    continue   # kept from before the target died: hidden on read, not refused
                raise WriteError(f"{TABLES[table_id].table} {row_id}: {name} {state[name]} is not "
                                 f"an alive {TABLES[target].table} row")
        if table_id == TAGS and state.get('parents'):
            parents = state['parents']
            if row_id in parents:
                raise WriteError(f"tag {row_id}: a tag cannot be its own parent")
            if len(set(parents)) != len(parents):
                raise WriteError(f"tag {row_id}: parents {parents} name a tag twice")
            # a dead parent is a soft reference too: kept if stored, refused if new. A cycle
            # is refused by the resolver; one an undo or redo makes follows the cycle rule
            # (`resolver.refused_links`)
            old = self.stored(TAGS, row_id) if (TAGS, row_id) not in self.created else None
            kept = set((old or {}).get('parents') or ())
            for parent in parents:
                if parent in kept:
                    continue
                target = self.alive_after(TAGS, parent)
                if target is None:
                    raise WriteError(f"tag {row_id}: parent {parent} is not an alive tag")
                if target['list_id'] != state['list_id']:
                    raise WriteError(f"tag {row_id}: parent {parent} is in another tag list")
        if table_id == INSTANCES:
            # every image must be alive; a file hint is checked when the pair is new (an old
            # hint may name a deleted file, 01 §3 deletes, references)
            old = self.stored(INSTANCES, row_id) if (INSTANCES, row_id) not in self.created else None
            old_pairs = {tuple(p) for p in (old or {}).get('files') or []}
            for file_id, path_id in state['files'] or []:
                if self.alive_after(FILES, file_id) is None:
                    raise WriteError(f"instance {row_id}: image {file_id} is not an alive image")
                if path_id is not None and (file_id, path_id) not in old_pairs \
                        and self.alive_after(FILE_PATHS, path_id) is None:
                    raise WriteError(f"instance {row_id}: file {path_id} is not an alive file")

    def _check_row(self, table_id: int, row_id: int, state: dict) -> None:
        if table_id == SUBIMAGES:
            codec.check_rect(*(state[c] for c in _RECT_COORDS))
        elif table_id == FOLDERS and state['parent'] is not None:
            if self._is_local(state['source_id']):
                _check_name('folder', row_id, state['name'])
            parent = self.alive_after(FOLDERS, state['parent'])
            if parent['source_id'] != state['source_id']:
                raise WriteError(f"folder {row_id}: its parent is in another file source")
        elif table_id == FILE_PATHS:
            folder = self.alive_after(FOLDERS, state['folder_id'])
            if folder is not None and self._is_local(folder['source_id']):
                _check_name('file', row_id, state['name'])

    def _is_local(self, source_id) -> bool:
        """Whether a file source is a disk folder, whose paths are root_url + names (an IIIF
        source names its files by URL)."""
        source = self.alive_after(FILE_SOURCES, source_id)
        return source is not None and source['dtype'] == 'local'

    def _convert_cells(self, pid: int, mode: str, old: str, new: str) -> None:
        for level in MODE_LEVELS[mode]:
            self._convert_level(pid, mode, level, old, new)

    def _convert_level(self, pid: int, mode: str, level: str, old: str, new: str) -> None:
        """Move a property's cells between `tag` and `multi_tags` (01 §4): op 3 on each cell of
        the old form, op 1 on its new form. A cell of several tags keeps the highest tag id
        (D16). The resolver drops rows whose table does not match the property's kind.
        `multi_tags` <-> `weighted_multi_tags` keeps the rows: op 2 on each, weight 1.0 to
        weighted, NULL back (01 §3 notes, weighted tags)."""
        value_table = value_table_id(mode, codec.TAG, level)
        tag_table = value_table_id(mode, codec.MULTI_TAGS, level)
        row_col = TABLES[value_table].keys[1]
        if old in TAG_ROW_DTYPES and new in TAG_ROW_DTYPES:
            weight = 1.0 if new == codec.WEIGHTED_MULTI_TAGS else None
            for row_id, tag_id in self.cur.execute(
                    f"SELECT {row_col}, tag_id FROM {TABLES[tag_table].table} WHERE property_id = ?"
                    + visible_cells(tag_table, old), (pid,)).fetchall():
                self._log(tag_table, pid, row_id, tag_id, OP_UPDATE, value=weight)
            return
        if old == codec.TAG:
            for row_id, tag_id in self.cur.execute(
                    f"SELECT {row_col}, value FROM {TABLES[value_table].table} WHERE property_id = ?"
                    + visible_cells(value_table, old), (pid,)).fetchall():
                self._log(value_table, pid, row_id, 0, OP_DELETE)
                self._log(tag_table, pid, row_id, tag_id, OP_CREATE)
        else:
            cells: dict[int, list[int]] = {}
            for row_id, tag_id in self.cur.execute(
                    f"SELECT {row_col}, tag_id FROM {TABLES[tag_table].table} WHERE property_id = ?"
                    + visible_cells(tag_table, old), (pid,)).fetchall():
                cells.setdefault(row_id, []).append(tag_id)
                self._log(tag_table, pid, row_id, tag_id, OP_DELETE)
            for row_id, tags in cells.items():
                self._log(value_table, pid, row_id, 0, OP_CREATE, value=max(tags))

    # --- values ----------------------------------------------------------------------------

    def _values(self, values: list[Value]) -> None:
        by_property: dict[tuple, list] = {}
        for v in values:
            pid = self._ref(PROPERTIES, v.property_id)
            _check_id(pid, "property id")
            by_property.setdefault((pid, v.level), []).append(v)
        for (pid, level), writes in by_property.items():
            prop = self.alive_after(PROPERTIES, pid)
            if prop is None:
                raise WriteError(f"property {pid} is not alive")
            current = self.stored(PROPERTIES, pid) if (PROPERTIES, pid) not in self.created else None
            if current is not None and current['dtype'] != prop['dtype']:
                raise WriteError(f"property {pid}: values cannot be written in the commit that "
                                 "changes its dtype")
            dtype, mode = prop['dtype'], prop['mode']
            if dtype in SYSTEM_DTYPES:
                raise WriteError(f"property {pid}: a {dtype} system property holds no values")
            level = _check_level(pid, prop, level)
            row_table = LEVEL_ROW_TABLE[level]
            table_id = value_table_id(mode, dtype, level)
            cells, edits = {}, {}
            for v in writes:
                row_id = self._ref(row_table, v.row_id)
                _check_id(row_id, "row id")
                if isinstance(v, TagRow):
                    if dtype != codec.MULTI_TAGS:
                        raise WriteError(f"property {pid}: a tag row edit needs a multi_tags property")
                    tag_id = self._ref(TAGS, v.tag_id)
                    if row_id in cells:   # after a whole-cell write: edit that cell
                        cur = set(cells[row_id] or ())
                        cells[row_id] = sorted(cur | {tag_id} if v.add else cur - {tag_id})
                    else:
                        edits[(row_id, tag_id)] = bool(v.add)   # the last edit wins
                else:
                    if edits:
                        edits = {k: a for k, a in edits.items() if k[0] != row_id}
                    cells[row_id] = v.value   # the last write of a cell wins
            self._check_rows_alive(row_table, [r for r, v in cells.items() if v is not None
                                               and not (dtype in TAG_ROW_DTYPES and not v)]
                                   + sorted({r for (r, _t), a in edits.items() if a}))
            if edits:
                self._tag_row_edits(pid, prop, edits, table_id)
            if dtype == codec.MULTI_TAGS:
                self._tag_cells(pid, prop, cells, table_id)
            elif dtype == codec.WEIGHTED_MULTI_TAGS:
                self._weighted_cells(pid, prop, cells, table_id)
            else:
                self._scalar_cells(pid, prop, cells, table_id)

    def _check_rows_alive(self, table_id: int, row_ids: list) -> None:
        """A value needs its instance, image or subimage alive after the commit (its owner)."""
        unknown = []
        for r in row_ids:
            key = (table_id, r)
            if key in self.after or key in self._stored:
                if self.alive_after(table_id, r) is None:
                    raise WriteError(f"{TABLES[table_id].table} {r} is not alive: it holds no values")
            else:
                unknown.append(r)
        if not unknown:
            return
        found = {row[0] for row in self.cur.execute(
            f"SELECT id FROM {TABLES[table_id].table} WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(unknown),))}
        missing = [r for r in unknown if r not in found]
        if missing:
            raise WriteError(f"{TABLES[table_id].table} {missing[:5]} not alive: they hold no values")

    def _scalar_cells(self, pid: int, prop: dict, cells: dict, table_id: int) -> None:
        dtype = prop['dtype']
        if dtype == codec.TAG:
            cells = {r: self._ref(TAGS, v) for r, v in cells.items()}
        encoded = {r: codec.encode_value(dtype, v) for r, v in cells.items()}
        if dtype == codec.TAG:
            self._check_tags(pid, prop, {t for t in encoded.values() if t is not None})
        info = TABLES[table_id]
        stored = dict(self.cur.execute(
            f"SELECT {info.keys[1]}, value FROM {info.table} WHERE property_id = ? "
            f"AND {info.keys[1]} IN (SELECT value FROM json_each(?))" + visible_cells(table_id, dtype),
            (pid, json.dumps(list(encoded)))))
        for row_id, value in encoded.items():
            old = stored.get(row_id)
            if value is None:
                if old is not None:
                    self._log(table_id, pid, row_id, 0, OP_DELETE)
            elif old is None or not same_row((value,), (old,)):
                self._log(table_id, pid, row_id, 0, OP_CREATE, value=value)

    def _tag_cells(self, pid: int, prop: dict, cells: dict, table_id: int) -> None:
        wanted = {}
        for row_id, value in cells.items():
            if value is None:
                value = []
            if not isinstance(value, (list, tuple, set, frozenset)):
                raise codec.ValueTypeError(codec.MULTI_TAGS, value, "expected a list of tag ids")
            for t in value:
                if isinstance(t, (list, tuple)):
                    raise codec.ValueTypeError(codec.MULTI_TAGS, t, "a multi_tags cell takes no "
                                               "weight (weighted_multi_tags does)")
            wanted[row_id] = {codec.encode_tag_id(self._ref(TAGS, t), codec.MULTI_TAGS)
                              for t in value}
        self._check_tags(pid, prop, set().union(*wanted.values()))
        info = TABLES[table_id]
        stored: dict[int, set] = {}
        for row_id, tag_id in self.cur.execute(
                f"SELECT {info.keys[1]}, tag_id FROM {info.table} WHERE property_id = ? "
                f"AND {info.keys[1]} IN (SELECT value FROM json_each(?))" + visible_cells(table_id, None),
                (pid, json.dumps(list(wanted)))):
            stored.setdefault(row_id, set()).add(tag_id)
        for row_id, tags in wanted.items():
            old = stored.get(row_id, set())
            for tag_id in sorted(old - tags):
                self._log(table_id, pid, row_id, tag_id, OP_DELETE)
            for tag_id in sorted(tags - old):
                self._log(table_id, pid, row_id, tag_id, OP_CREATE)

    def _tag_row_edits(self, pid: int, prop: dict, edits: dict, table_id: int) -> None:
        """One tag row per `(row, tag)`: op 1 if absent and added, op 3 if present and removed."""
        self._check_tags(pid, prop, {t for (_r, t), a in edits.items() if a})
        info = TABLES[table_id]
        present = {(r, t) for r, t in self.cur.execute(
            f"SELECT {info.keys[1]}, tag_id FROM {info.table} WHERE property_id = ? AND "
            f"({info.keys[1]}, tag_id) IN (SELECT json_extract(value, '$[0]'), json_extract(value, '$[1]') FROM json_each(?))"
            + visible_cells(table_id, None), (pid, json.dumps([list(k) for k in edits])))}
        for (row_id, tag_id), add in sorted(edits.items()):
            if add and (row_id, tag_id) not in present:
                self._log(table_id, pid, row_id, tag_id, OP_CREATE)
            elif not add and (row_id, tag_id) in present:
                self._log(table_id, pid, row_id, tag_id, OP_DELETE)

    def _weighted_cells(self, pid: int, prop: dict, cells: dict, table_id: int) -> None:
        """A `weighted_multi_tags` cell is the whole list of (tag id, weight): op 1 adds a row
        with its weight, op 2 changes a weight, op 3 removes a row."""
        wanted: dict[int, dict] = {}
        for row_id, value in cells.items():
            if isinstance(value, (list, tuple)):
                value = [[self._ref(TAGS, p[0]), p[1]] if isinstance(p, (list, tuple)) and len(p) == 2
                         else p for p in value]
            rows = codec.encode_weighted_tags(value)
            wanted[row_id] = dict(rows or [])
        self._check_tags(pid, prop, set().union(*(set(w) for w in wanted.values())))
        info = TABLES[table_id]
        stored: dict[int, dict] = {}
        for row_id, tag_id, weight in self.cur.execute(
                f"SELECT {info.keys[1]}, tag_id, weight FROM {info.table} WHERE property_id = ? "
                f"AND {info.keys[1]} IN (SELECT value FROM json_each(?))" + visible_cells(table_id, None),
                (pid, json.dumps(list(wanted)))):
            stored.setdefault(row_id, {})[tag_id] = weight
        for row_id, tags in wanted.items():
            old = stored.get(row_id, {})
            for tag_id in sorted(old.keys() - tags.keys()):
                self._log(table_id, pid, row_id, tag_id, OP_DELETE)
            for tag_id in sorted(tags):
                if tag_id not in old:
                    self._log(table_id, pid, row_id, tag_id, OP_CREATE, value=tags[tag_id])
                elif not same_row((tags[tag_id],), (old[tag_id],)):
                    self._log(table_id, pid, row_id, tag_id, OP_UPDATE, value=tags[tag_id])

    def _check_tags(self, pid: int, prop: dict, tag_ids: set) -> None:
        """Every tag of a `tag` / `multi_tags` value must be alive in the property's tag list."""
        if not tag_ids:
            return
        list_id = prop['tag_list_id']
        for tag_id in tag_ids:
            tag = self.alive_after(TAGS, tag_id)
            if tag is None or list_id is None or tag['list_id'] != list_id:
                raise codec.ValueTypeError(prop['dtype'], tag_id,
                                           f"not an alive tag of the tag list of property {pid}")

    # --- log rows and observed state -------------------------------------------------------

    def _log_row(self, table_id, row_id, op, changes=None, file_id=None) -> None:
        """The log row of a `Create` / `Update` entity: key `(id)`, `(file_id, id)` for a subimage."""
        if table_id == SUBIMAGES:
            self._log(table_id, file_id, row_id, 0, op, changes=changes)
        else:
            self._log(table_id, row_id, 0, 0, op, changes=changes)

    def _log(self, table_id, k1, k2, k3, op, value=None, changes=None) -> None:
        text = None if changes is None else json.dumps(changes, separators=(',', ':'),
                                                       ensure_ascii=False)
        self.log.append((table_id, k1, k2, k3, op, value, text))

    def write_observed(self) -> None:
        for table_id, rows in self.observed.items():
            write_observed(self.cur, self.seq, table_id, rows)


_DTYPE_CHANGES = frozenset({frozenset((codec.TAG, codec.MULTI_TAGS)),
                            frozenset((codec.MULTI_TAGS, codec.WEIGHTED_MULTI_TAGS))})


def _images_of(table_id: int, state) -> set:
    """Image ids a file or instance state uses."""
    if state is None:
        return set()
    if table_id == FILE_PATHS:
        return {state['file_id']} if state.get('file_id') is not None else set()
    if table_id == INSTANCES:
        return {p[0] for p in state.get('files') or []}
    return set()


def _check_level(pid: int, prop: dict, level) -> str:
    """The level of a property's cells (01 §3 notes, subimages and sets): one of its mode's
    levels; a set property takes its one level only, the other image system properties
    image cells only."""
    levels = MODE_LEVELS[prop['mode']]
    if level is None:
        level = levels[0]
    if level not in levels:
        raise WriteError(f"property {pid}: a property of mode {prop['mode']!r} has no {level!r} cells")
    key = prop.get('system_key')
    if key in SET_SYSTEM_KEYS:
        if SET_SYSTEM_KEYS[key][1] != level:
            raise WriteError(f"property {pid}: {key!r} takes {SET_SYSTEM_KEYS[key][1]} cells only")
    elif key is not None and prop['mode'] == MODE_FILE and level != LEVEL_FILE:
        raise WriteError(f"property {pid}: the image system property {key!r} takes file cells only")
    return level


def _is_int(value) -> bool:
    if type(value) is int:   # the common case, without the slow abstract class check
        return True
    return isinstance(value, numbers.Integral) and not isinstance(value, bool)


def _check_id(value, what: str) -> None:
    if _is_int(value) and value < 0:
        raise WriteError(f"{what}: {value} is a placeholder id: placeholders are resolved before "
                         "the writer (placeholders.resolve)")
    if not _is_int(value) or value < 1:
        raise WriteError(f"{what}: expected an id (integer, 1 or more), got {value!r}")


def _same_field(a, b) -> bool:
    if isinstance(a, (list, dict)) or isinstance(b, (list, dict)):
        return a == b
    return type(a) is type(b) and a == b


def _check_pairs(table: str, name: str, value) -> None:
    """An instance's `images`: a list of [file_id, path_id or None], an image at most once."""
    if not isinstance(value, list):
        raise WriteError(f"{table}.{name}: expected a list of [file_id, path_id] pairs, got {value!r}")
    seen = set()
    for p in value:
        if not isinstance(p, list) or len(p) != 2:
            raise WriteError(f"{table}.{name}: expected an [file_id, path_id] pair, got {p!r}")
        _check_id(p[0], f"{table}.{name} image id")
        if p[1] is not None:
            _check_id(p[1], f"{table}.{name} file id")
        if p[0] in seen:
            raise WriteError(f"{table}.{name}: image {p[0]} appears twice (an image is at most "
                             "once in an instance)")
        seen.add(p[0])


def _check_name(what: str, row_id: int, name: str) -> None:
    """One step of a disk path (a `local` source: path = root_url + names): not empty, no `/`
    or NUL, not `.` or `..`. A root folder's name is free (often empty). A backslash is a legal
    character of a file name on macOS and Linux."""
    if name in ('', '.', '..') or '/' in name or '\0' in name:
        raise WriteError(f"{what} {row_id}: {name!r} is not a valid name")


def _check_fields(table_id: int, fields: dict, types: dict) -> None:
    table = TABLES[table_id].table
    for name, value in fields.items():
        kind = types.get(name)
        if kind is None:
            raise WriteError(f"{table}: unknown field {name!r}")
        if value is None:
            continue
        if kind == 'id':
            _check_id(value, f"{table}.{name}")
        elif kind == 'ids':
            if not isinstance(value, list):
                raise WriteError(f"{table}.{name}: expected a list of ids, got {value!r}")
            for v in value:
                _check_id(v, f"{table}.{name}")
        elif kind == 'json':
            try:   # stored as UTF-8 (a lone surrogate raises UnicodeEncodeError, a ValueError)
                json.dumps(value, allow_nan=False, ensure_ascii=False).encode('utf-8')
            except (TypeError, ValueError):
                raise WriteError(f"{table}.{name}: expected a JSON value, got {value!r}") from None
        elif kind == 'pairs':
            _check_pairs(table, name, value)
        elif kind == 'real':
            if isinstance(value, bool) or not isinstance(value, numbers.Real) or not math.isfinite(value):
                raise WriteError(f"{table}.{name}: expected a finite number, got {value!r}")
        elif kind is int:
            if not _is_int(value):
                raise WriteError(f"{table}.{name}: expected an integer, got {value!r}")
        elif not isinstance(value, kind):
            raise WriteError(f"{table}.{name}: expected {kind.__name__}, got {value!r}")
        elif kind is str and not codec.is_utf8(value):
            raise WriteError(f"{table}.{name}: expected valid text (a lone surrogate), got {value!r}")
    if table_id == PROPERTIES:
        if fields.get('dtype') is not None and fields['dtype'] not in ALL_DTYPES:
            raise WriteError(f"properties.dtype: unknown type {fields['dtype']!r}")
        if fields.get('mode') is not None and fields['mode'] not in MODES:
            raise WriteError(f"properties.mode: unknown mode {fields['mode']!r}")
