"""Writer of data.db: commits, entity_log, undo / redo, id reservation and observed state
(layout §7 writer rules 1-10).

A commit is a list of writes, in no order: the writer applies them owners first, a later
write of the same row or cell overrides an earlier one, and a row both written and deleted in
one commit is refused. Each write logs the caller's intent, not a diff against the stored
state (see *What is logged*).

- `Create(table_id, id, fields)` creates a logged row, `Update(table_id, id, fields)` changes
  one: schema (20 properties, 21 property groups, 22 tags, 23 tag lists), structure (10
  instances, 11 files, 12 folders, 13 file sources). Ids are always given:
  the writer never picks one. A create is refused when the id is in use (a row, alive or
  dead: deleted or its creation undone; or log rows), and moves the table's id counter past
  the id, so `reserve_ids` never hands it out. An erased id has neither, so a create that names it
  takes it, by design; only the counter, which never goes back, keeps `reserve_ids` from
  handing it out again. An update is
  refused when the row is not alive. `fields` holds only the fields to set. Placeholder ids
  (the front's negative ids) are resolved before the writer (`placeholders.resolve`).
- `Create(CONTENTS, id, {'kind', 'size', 'hash'})` creates a root content, once: the id
  never used (`Writer.register_contents(hashes)` gives it: the id of the row holding the hash,
  else a new one), the hash held by no row (else `ContentHashTaken`: a lost race). Files and
  instances reference an alive content by id; there is no assertion of a known content. A dead
  content comes back only by undo or redo (`placeholders.resolve` refuses a payload naming one).
- `Create(CONTENTS, id, {'parent_id', 'label', 'x0', 'y0', 'x1', 'y1', 'polygon'})` creates a
  subcontent (layout §3 notes, subcontents): `id` is new (`reserve_ids('contents')`), the parent
  alive after the commit; the commit registers its zone in `content_zones` and logs op 1 with
  the parent's `kind`, `hash` None and `size` 0.
- `Delete(table_id, id)` deletes a row; every delete is undoable (layout §3 deletes, rule 8): undo
  brings it back with its owned rows. A folder delete deletes its subfolders and their files,
  each logged (layout §3 notes, deletes); a file source delete deletes its folders the same
  way. `Delete(CONTENTS, id)` deletes a content: op 3, with its files; it leaves every instance
  list, and an instance left empty is deleted (`Writer.remove`). A content whose last file is
  deleted goes the same way. Its values go with it as owned rows, its subcontents die with it.
- `Value(property_id, row_id, value, level=None)` sets a cell: `row_id` is the instance or
  content id. `level`, when given, checks the row: `LEVEL_FILE` a root content,
  `LEVEL_SUBCONTENT` a subcontent; None takes any row of the mode. `value` is the API value
  (`codec.encode_value`); `None` deletes the cell. For `multi_tags`, `value` is the whole set
  of tag ids of the cell; for `weighted_multi_tags`, the whole list of (tag id, weight).

Instances: the field `contents` is the whole ordered list of `[content_id, file_id]` pairs
(`file_id` None when none). A content appears once per instance, and every content of an
alive instance must be alive and a root content (a file's content too). Properties and tag
lists with ids 1-1000 are system rows (`table_ids.SYSTEM_PROPERTY_ROWS`): no commit creates,
changes or deletes them, and their system keys are refused on any other property; the file
system properties take cells on root contents only.

What is logged (layout §3, history):

- a value set is op 1 with the native value, a value clear op 3, whatever the cell holds: it
  asserts the cell, so the newest write wins whatever older commit is undone (A and B both
  add a tag: A's undo leaves it). A `multi_tags` / `weighted_multi_tags` cell is the whole
  set: op 1 for each tag in it (value = its weight, NULL for `multi_tags`), present or not,
  op 3 for each stored tag it leaves out. A `TagRow` is op 1 (add) or op 3 (remove), always;
- any other row: op 1 with its non-NULL fields, op 2 with the fields the update gives (so an
  undo reverts only the fields its commit set), op 3 with nothing. A field given unchanged is
  asserted too, except the fields set at creation (`_IMMUTABLE`: a property's mode, dtype,
  tag list and system key, a tag's list, a folder's source: re-sent unchanged they log
  nothing, changed they are refused) and an unchanged re-send of a system row. `id` is `k1` and is not repeated in
  `changes`. JSON columns (`tags.parents`, `file_sources.metadata`) are logged as
  JSON values.

Structural rules: an instance created without `key` gets `str(id)`; a file
created without `created_at` gets the commit time. A file's observed fields (`size`, `mtime`,
`status`) and a folder's (`status`) may be
given in its `Create` or `Update`: they are written as observed state after resolution, without log.

A payload with nothing to log (deletes of rows already gone, an empty set on an empty
`multi_tags` cell, updates that only re-send `_IMMUTABLE` fields) writes no commit and
takes no sequence. A payload that logs
nothing but carries observed state writes it under one sequence, with no commit row, and
returns None.
"""
import json
import math
import os
import numbers
import sqlite3
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any, Iterable

from panoptic_datadb import codec
from panoptic_datadb.errors import ConflictError, ContentHashTaken, DeadContentError, WriteError
from panoptic_datadb.resolver import Resolver, from_stored, read_stored
from panoptic_datadb.schema import now_ms, write_transaction
from panoptic_datadb.table_ids import (
    KIND_IMAGE, FILES, FILE_SOURCES, FOLDERS, CONTENTS, INSTANCES, LEVEL_FILE, LEVEL_SUBCONTENT, MODE_FILE, MODE_LEVELS, MODES as TABLE_MODES, OP_CREATE, OP_DELETE,
    OP_UPDATE, PROPERTIES, PROPERTY_GROUPS, RESERVED_MAX_ID, SYSTEM_PROPERTY_IDS,
    TABLES, TAGS, TAG_LISTS, TAG_ROW_DTYPES, canonical_level, is_reserved, value_table_id,
    visible_cells,
)

__all__ = ['Create', 'Update', 'Delete', 'Value', 'TagRow', 'Commit', 'CommitGroup', 'Writer', 'WriteError',
           'ConflictError', 'ContentHashTaken', 'DeadContentError', 'RemoveResult', 'take_ids', 'stacks', 'held_keys']

SCHEMA_TABLE_IDS = (TAG_LISTS, PROPERTY_GROUPS, PROPERTIES, TAGS)
STRUCTURE_TABLE_IDS = (FILE_SOURCES, FOLDERS, FILES, INSTANCES)
# Every table written by `Create` / `Update`, in the order a commit processes them (owners first).
ROW_TABLE_IDS = (*SCHEMA_TABLE_IDS, *STRUCTURE_TABLE_IDS)

# Tables whose ids `reserve_ids` hands out (layout §7 rule 4): every AUTOINCREMENT table but commits.
RESERVABLE_TABLES = frozenset({
    'contents', 'files', 'instances', 'file_sources', 'folders',
    'property_groups', 'properties', 'tag_lists', 'tags',
})

# dtypes of the system properties whose values are computed from the structural tables (the
# instance id, the content hash, the file's folder). They hold no values.
SYSTEM_DTYPES = frozenset({'id', 'sha1', 'folder'})

ALL_DTYPES = codec.VALUE_DTYPES | codec.ROW_DTYPES | SYSTEM_DTYPES
MODES = TABLE_MODES

# Field types: str, int, 'id' (an id, 1 or more), 'ids' (a list of ids), 'json' (any JSON
# value), 'real' (a finite number). Every field may be None unless required.
_FIELD_TYPES = {
    CONTENTS: {'kind': int, 'size': int, 'hash': 'hash', 'parent_id': 'id', 'label': str, 'x0': int, 'y0': int,
               'x1': int, 'y1': int, 'polygon': 'json'},
    TAG_LISTS: {'name': str},
    PROPERTY_GROUPS: {'name': str},
    PROPERTIES: {'dtype': str, 'mode': str, 'name': str, 'access': str, 'tag_list_id': 'id',
                 'system_key': str, 'property_group_id': 'id'},
    TAGS: {'list_id': 'id', 'parents': 'ids', 'value': str, 'color': int},
    FILE_SOURCES: {'dtype': str, 'name': str, 'root_url': str, 'metadata': 'json'},
    FOLDERS: {'source_id': 'id', 'parent': 'id', 'name': str},
    FILES: {'folder_id': 'id', 'content_id': 'id', 'name': str, 'created_at': int},
    INSTANCES: {'key': str, 'contents': 'pairs'},
}

# A subcontent's zone (`content_zones`): given in its `Create(CONTENTS)`, registered, not logged.
ZONE_FIELDS = ('parent_id', 'label', 'x0', 'y0', 'x1', 'y1', 'polygon')
_RECT_COORDS = ('x0', 'y0', 'x1', 'y1')

# Observed state (layout §3 notes, rule 5): written without log, never restored by an undo.
OBSERVED_FIELDS = {
    FILES: {'size': int, 'mtime': int, 'status': int},
    FOLDERS: {'status': int},
}

# Fields a new row must have.
_REQUIRED = {
    PROPERTIES: ('dtype', 'mode'),
    FILE_SOURCES: ('dtype', 'root_url'),
    FOLDERS: ('source_id', 'name'),
    FILES: ('folder_id', 'content_id', 'name', 'created_at'),
}

# Fields set once, at creation. An update may re-send one unchanged (it is not logged);
# a change is refused. A property of another dtype is a new property (a copy), not an update.
_IMMUTABLE = {
    PROPERTIES: ('mode', 'dtype', 'tag_list_id', 'system_key'),
    TAGS: ('list_id',),
    FOLDERS: ('source_id',),
}

# Reference fields: the table their ids belong to. A reference must name an alive row after the
# commit.
# A reference whose target may die without its holder: readers hide it (layout §3
# notes, references), an undo of the target's delete brings it back. A write may keep it, not set it.
# `tags.parents` follows the same rule (`_CommitBuilder._check_references`).
_SOFT_REFERENCES = {(PROPERTIES, 'property_group_id')}

_REFERENCES = {
    (PROPERTIES, 'tag_list_id'): TAG_LISTS,
    (PROPERTIES, 'property_group_id'): PROPERTY_GROUPS,
    (TAGS, 'list_id'): TAG_LISTS,
    (FOLDERS, 'source_id'): FILE_SOURCES,
    (FOLDERS, 'parent'): FOLDERS,
    (FILES, 'folder_id'): FOLDERS,
    (FILES, 'content_id'): CONTENTS,
    (CONTENTS, 'parent_id'): CONTENTS,
    # instances: every content of `contents` (checked in `_check_references`)
}



def registered(cur, hashes) -> dict[bytes, int]:
    """`{hash: id}` of the hashes a row holds (`contents.hash`, UNIQUE), alive or dead."""
    return {h: i for h, (i, _d) in hash_states(cur, hashes).items()}


def hash_states(cur, hashes) -> dict[bytes, tuple[int, int]]:
    """`{hash: (id, deleted)}` of the hashes a row holds, alive or dead."""
    out = {}
    hashes = list(hashes)
    for start in range(0, len(hashes), 500):
        chunk = hashes[start:start + 500]
        out.update((bytes(h), (i, d)) for h, i, d in cur.execute(
            f"SELECT hash, id, deleted FROM contents WHERE hash IN ({', '.join('?' * len(chunk))})  -- any row",
            chunk))
    return out


def _check_hash(h) -> bytes:
    if not isinstance(h, (bytes, bytearray)) or len(h) < 2:
        raise WriteError(f"file hash: expected bytes (algorithm byte + digest), got {h!r}")
    return bytes(h)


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
class Delete:
    table_id: int
    id: int


@dataclass(frozen=True)
class Value:
    property_id: int
    row_id: int
    value: Any
    level: str | None = None   # checks the row: LEVEL_FILE a root content, LEVEL_SUBCONTENT a subcontent


@dataclass(frozen=True)
class TagRow:
    """Add (`add=True`, op 1) or remove (op 3) one tag row of a `multi_tags` cell. Logged whatever
    the cell holds: the edit survives the undo of an older one."""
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

    @classmethod
    def from_row(cls, row) -> 'Commit':
        return cls(*row)


@dataclass
class RemoveResult:
    """What `Writer.remove` did: one undoable commit."""
    commit: Commit | None        # None when nothing was deleted
    files: list = field(default_factory=list)       # file ids deleted by the commit
    folders: list = field(default_factory=list)     # folder ids deleted by the commit
    instances: list = field(default_factory=list)   # instance ids deleted by the commit
    sources: list = field(default_factory=list)     # file source ids deleted by the commit
    contents: list = field(default_factory=list)    # content ids deleted by the commit


_COMMIT_COLUMNS = "id, group_id, source, timestamp, active, redoable, undoable, author"


class _NothingToWrite(Exception):
    """Rolls back a write transaction that turned out to change nothing (its sequence too)."""


_NO_COMMIT = object()   # `_commit` wrote observed state but no commit row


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

        Returns the commit, or None when the payload logs nothing (then no commit row; the
        observed state it carries is still written). `group_id` joins the group of an
        existing active commit (that commit's group, or a new group headed by it): the group is
        undone and redone as one. Raises `WriteError` (`ConflictError` for a broken structure)
        or `codec.ValueTypeError` before writing anything.
        """
        changes = list(changes)
        result = self._write(lambda cur, seq: self._commit(cur, seq, source, author, changes, group_id))
        return None if result is _NO_COMMIT else result

    def _commit(self, cur, seq, source, author, changes, group_id):
        batch = _CommitBuilder(cur, seq)
        batch.build(changes)
        if not batch.log:
            if batch.observed:
                batch.write_observed()
                return _NO_COMMIT
            return None
        return self._finish_commit(cur, seq, batch, source, author, group_id)

    def _finish_commit(self, cur, seq, batch: '_CommitBuilder', source, author, group_id) -> Commit:
        _check_held_keys(cur, batch)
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
        # a new commit ends its author's undone branch (layout §7 rule 7)
        cur.execute("UPDATE commits SET redoable = 0 "
                    "WHERE active = 0 AND redoable = 1 AND author IS ?", (author,))
        resolver = Resolver(cur, seq)
        resolver.add_commits([commit_id])
        self.last_counts = resolver.run()
        batch.write_observed()
        return Commit(commit_id, group_id, source, timestamp, 1, 1, 1, author)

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
        (empty when there is nothing to undo). `author` None is its own stack. What
        hangs on what the flip removes is hidden, not refused (replay order, `resolver`). A
        unique key a flip can give back stays held (`_check_held_keys`). A flip that would
        still give a row back a key another row holds, alive or dead (one commit renamed A away
        from k and created B at k), raises `ConflictError` naming the key and B; nothing is
        flipped."""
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
        it on its author's redo stack. Commit 0 and commits with `undoable = 0` never flip."""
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
        """Reserve `n` ids of `table` (layout §7 rule 4): one write transaction, without a
        sequence (no reader sees a reservation). The ids are never handed out again; one never
        used is a hole, like a deleted id. A root content's id comes from `register_contents`;
        `contents` ids reserved here are for subcontents."""
        with _plain_transaction(self.conn) as cur:
            return take_ids(cur, table, n)

    def register_contents(self, hashes) -> dict[bytes, int]:
        """The id of each content, by hash (`contents.hash`: 0x01 + sha1 digest,
        `codec.hash_from_hex`): the id of the row that holds the hash (alive or dead), else a new
        id, taken like a reserved id. It writes no row: an id for a new hash is a reservation; the
        `Create(CONTENTS, id, {'hash': h})` that carries the hash makes it the content's id, and
        the first commit wins (`ContentHashTaken` for the other). One plain transaction, no
        sequence. Two callers registering one new hash before a create may get two ids."""
        hashes = list(dict.fromkeys(_check_hash(h) for h in hashes))
        if not hashes:
            return {}
        with _plain_transaction(self.conn) as cur:
            out = registered(cur, hashes)
            new = [h for h in hashes if h not in out]
            out.update(zip(new, take_ids(cur, 'contents', len(new))))
        return {h: out[h] for h in hashes}

    # --- observed state (rule 5: a sequence, no commit) --------------------------------------

    def observe(self, files=None, folders=None) -> int | None:
        """Write observed state: `files` / `folders` map a row id to the fields to set
        (`OBSERVED_FIELDS`). Rows that are not alive are skipped. One sequence, stamped on the
        rows that change; None (no sequence) when nothing changes."""
        todo = {FILES: dict(files or {}), FOLDERS: dict(folders or {})}
        for table_id, rows in todo.items():
            for row_id, fields in rows.items():
                _check_id(row_id, f"{TABLES[table_id].table} id")
                _check_fields(table_id, fields, OBSERVED_FIELDS[table_id])

        def run(cur, seq):
            n = sum(write_observed(cur, seq, t, rows) for t, rows in todo.items())
            return seq if n else None
        return self._write(run)

    # --- structural deletes (layout §3 deletes: every delete is a commit) -----------------------

    def remove(self, instances=(), files=(), folders=(), sources=(), contents=(), changes=(),
               source: str = 'ui', author: str | None = None,
               group_id: int | None = None) -> RemoveResult:
        """Delete structural rows in one undoable commit: file sources (with their folders and
        files), folders (with their subfolders and files), files, instances, and delete contents.
        Nothing is refused: a content whose last file is deleted is deleted, a deleted content
        takes its files and leaves every instance list, and an instance left empty is deleted,
        all in this commit: one undo brings everything back. An instance's file id is a hint and
        stays when its file is deleted. A deleted instance never touches its contents. Content
        values stay with their content. `changes` are the other writes of the same user action (for example the
        schema deletes of one `/commit/delete`): they go in the same commit, so the action is
        one undo step. Returns what the commit deleted; `commit` is None when nothing was."""
        changes = ([Delete(FILE_SOURCES, i) for i in sources] + [Delete(FOLDERS, i) for i in folders]
                   + [Delete(FILES, i) for i in files] + [Delete(INSTANCES, i) for i in instances]
                   + [Delete(CONTENTS, i) for i in contents] + list(changes))

        def run(cur, seq):
            batch = _CommitBuilder(cur, seq)
            batch.build(changes)
            if not batch.log:
                return None
            gone = {t: [] for t in (FILE_SOURCES, FOLDERS, FILES, INSTANCES, CONTENTS)}
            for t, k1, _k2, _k3, op, _v, _c in batch.log:
                if op == OP_DELETE and t in gone:
                    gone[t].append(k1)
            commit = self._finish_commit(cur, seq, batch, source, author, group_id)
            return RemoveResult(commit, sorted(gone[FILES]), sorted(gone[FOLDERS]),
                                sorted(gone[INSTANCES]), sorted(gone[FILE_SOURCES]), sorted(gone[CONTENTS]))
        return self._write(run) or RemoveResult(None)

    def delete_instances(self, ids, **kw) -> RemoveResult:
        """Delete instances with their values. Their contents are never touched (`remove`)."""
        return self.remove(instances=list(ids), **kw)

    def delete_file_sources(self, ids, **kw) -> RemoveResult:
        """Delete file sources with their folders and files, and what follows (`remove`)."""
        return self.remove(sources=list(ids), **kw)

    def delete_contents(self, ids, **kw) -> RemoveResult:
        """Delete contents, with their values, subcontents and files; they leave every instance
        list, and an instance left empty is deleted (`remove`)."""
        return self.remove(contents=list(ids), **kw)

    def remove_files(self, folder_ids=(), file_ids=(), **kw) -> RemoveResult:
        """*Delete folder / files*: the folders, their subfolders and files, and the contents left
        with no file, in one undoable commit (`remove`)."""
        return self.remove(folders=list(folder_ids), files=list(file_ids), **kw)


class CommitGroup:
    """Several commits undone and redone as one: an import written in batches, or an
    in-process plugin action call (one `group_id` per call, layout §7 rule 10)."""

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
    """`BEGIN IMMEDIATE` … `COMMIT` without a sequence: a write no reader needs to see (an
    id reservation, rule 4). Rolled back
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
    if last + n > MAX_ID:
        raise WriteError(f"reserve_ids: {n} ids of {table} would pass the largest id {MAX_ID}")
    cur.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = ?", (last + n, table))
    return range(last + 1, last + n + 1)


# The unique keys of the logged rows (layout §3): a key a row held and that an undo or redo can give
# back stays its own. A root folder (no parent) is keyed by its source.
_UNIQUE_KEYS = {
    INSTANCES: ('key',),
    FOLDERS: ('parent', 'name'),
    FILES: ('folder_id', 'name'),
}


def _unique_key(table_id: int, state: dict) -> tuple:
    if table_id == FOLDERS and state['parent'] is None:
        return ('root', state['source_id'])
    return tuple(state[f] for f in _UNIQUE_KEYS[table_id])


def _check_held_keys(cur, batch: '_CommitBuilder') -> None:
    """Refuse a row that takes a unique key another row holds or can get back by undo or redo.

    Every row holds the key in its columns, alive or dead (only undo or redo brings a dead row
    back; erasing it frees the key: layout §3, dead rows). A renamed row also keeps its old keys
    while a commit that set them is not compacted, active or not (`set_commit_active` can
    re-enable any of them): so undo and redo never break a unique key."""
    wanted: dict[int, dict[tuple, int]] = {}
    for (table_id, row_id), state in batch.after.items():
        if state is None or table_id not in _UNIQUE_KEYS:
            continue
        key = _unique_key(table_id, state)
        before = batch.stored(table_id, row_id)
        if before is None or _unique_key(table_id, before) != key:
            wanted.setdefault(table_id, {})[key] = row_id
    for table_id, keys in wanted.items():
        table = TABLES[table_id].table
        for key, (row_id, deleted) in _row_holders(cur, table_id, keys).items():
            taker = keys[key]
            if taker != row_id and not _moves_away(batch, table_id, row_id, key):
                state = ("deleted (only undo or redo brings it back; erasing it frees the key)"
                         if deleted else "alive")
                raise ConflictError(f"{table} {taker}: the key {_show_key(key)} belongs to "
                                    f"{table} {row_id}, {state}")
        for row_id, held in _held_keys(cur, table_id, keys).items():
            for key in held:
                taker = keys.get(key)
                if taker is not None and taker != row_id:
                    raise ConflictError(
                        f"{table} {taker}: the key {_show_key(key)} belongs to {table} {row_id}, "
                        "which undo or redo can give it back")


def _moves_away(batch: '_CommitBuilder', table_id: int, row_id: int, key: tuple) -> bool:
    """The live holder of `key` leaves it in this commit (a rename, or a swap of names)."""
    state = batch.after.get((table_id, row_id), False)
    return state is not False and state is not None and _unique_key(table_id, state) != key


def held_keys(conn, table_id: int, keys) -> set[tuple]:
    """The keys of `keys` that a create cannot take: held by a row, alive or dead, or by a
    rename undo or redo can revert (`_check_held_keys`). Scans skip them. `table_id`:
    INSTANCES (`(key,)`), FOLDERS (`(parent, name)`, `('root', source_id)`) or FILES
    (`(folder_id, name)`)."""
    keys = set(keys)
    if not keys:
        return set()
    cur = conn.cursor()
    held = set(_row_holders(cur, table_id, keys))
    for row_keys in _held_keys(cur, table_id, keys).values():
        held |= row_keys & keys
    return held


def _row_holders(cur, table_id: int, keys) -> dict[tuple, tuple[int, int]]:
    """`{key: (row id, deleted)}` of the keys of `keys` a row holds in its columns, any row: one
    lookup per key on the unique index (`files_location`, `folders_location`, `folders_root`,
    `instances_key`)."""
    table = TABLES[table_id].table
    out = {}
    if table_id == FOLDERS:
        roots = [k[1] for k in keys if k[0] == 'root']
        places = [list(k) for k in keys if k[0] != 'root']
        if roots:
            for source_id, row_id, deleted in cur.execute(
                    "SELECT f.source_id, f.id, f.deleted FROM json_each(?) j CROSS JOIN folders f "
                    "ON f.source_id = j.value AND f.parent IS NULL  -- any row", (json.dumps(roots),)):
                out[('root', source_id)] = (row_id, deleted)
        if places:
            for parent, name, row_id, deleted in cur.execute(
                    "SELECT f.parent, f.name, f.id, f.deleted FROM json_each(?) j CROSS JOIN folders f "
                    "ON f.parent = json_extract(j.value, '$[0]') AND f.name = json_extract(j.value, '$[1]')  -- any row",
                    (json.dumps(places),)):
                out[(parent, name)] = (row_id, deleted)
        return out
    fields = _UNIQUE_KEYS[table_id]
    on = ' AND '.join(f"t.{f} = json_extract(j.value, '$[{n}]')" for n, f in enumerate(fields))
    for row in cur.execute(
            f"SELECT {', '.join('t.' + f for f in fields)}, t.id, t.deleted FROM json_each(?) j "
            f"CROSS JOIN {table} t ON {on}  -- any row", (json.dumps([list(k) for k in keys]),)):
        out[tuple(row[:len(fields)])] = (row[-2], row[-1])
    return out


def _held_keys(cur, table_id: int, keys) -> dict[int, set[tuple]]:
    """The keys each renamed row may get back by a flip: every key its log gave it, and the
    ones a mix of its edits can give. Only rows with a key edit (op 2) in a commit that is not
    compacted, active or not, and that once had one of the names of `keys`. A dead row's key is
    in its columns (`_row_holders`)."""
    fields = _UNIQUE_KEYS[table_id]
    name = fields[-1]   # `key` or `name`: the column a lookup can match first
    names = json.dumps(sorted({k[-1] for k in keys if k[0] != 'root'} |
                              ({''} if any(k[0] == 'root' for k in keys) else set())))
    # `holders` reads the partial index `entity_log_update` (op 2 written as a literal: SQLite
    # uses a partial index only when the query states its condition). CROSS JOIN keeps those
    # few rows as the outer loop: otherwise SQLite may scan every log row of the table.
    touched = ' OR '.join(f"json_type(l.changes, '$.{f}') IS NOT NULL" for f in fields)
    rows = cur.execute(f"""
        WITH holders(id) AS (
          SELECT DISTINCT l.k1 FROM entity_log l
          JOIN commits c ON c.id = l.commit_id
          WHERE c.id > 0 AND c.undoable = 1 AND l.table_id = ? AND l.op = 2 AND ({touched})),
        named(id) AS (
          SELECT DISTINCT h.id FROM holders h CROSS JOIN entity_log m ON m.table_id = ? AND m.k1 = h.id
          WHERE json_extract(m.changes, '$.{name}') IN (SELECT value FROM json_each(?)))
        SELECT l.k1, l.op, l.changes FROM named n CROSS JOIN entity_log l ON l.table_id = ? AND l.k1 = n.id
        WHERE l.changes IS NOT NULL""",
        (table_id, table_id, names, table_id)).fetchall()
    seen: dict[int, dict[str, set]] = {}
    for row_id, op, changes in rows:
        row = seen.setdefault(row_id, {f: set() for f in (*fields, 'source_id')})
        changes = json.loads(changes)
        if table_id == FOLDERS and op == OP_CREATE and 'parent' not in changes:
            row['parent'].add(None)   # a create logs no NULL field: a root has no `parent` there
        for f, v in changes.items():
            if f in row:
                row[f].add(v)
    held = {}
    for row_id, row in seen.items():
        if table_id == FOLDERS:
            held[row_id] = {('root', s) if p is None else (p, n)
                            for p in row['parent'] for n in row['name'] for s in row['source_id']}
            continue
        combos = {()}
        for f in fields:
            combos = {(*k, v) for k in combos for v in row[f]}
        held[row_id] = combos
    return held


def _show_key(key: tuple) -> str:
    if key[0] == 'root':
        return f"(root of file source {key[1]})"
    return repr(key[0]) if len(key) == 1 else repr(key)


def _sequence_of(cur, table: str) -> int:
    """`sqlite_sequence.seq` of a table (its API name; the row is the base table's), inserting
    the missing row (rule 4). Never below RESERVED_MAX_ID for `properties` / `tag_lists`: their
    low ids are system rows."""
    floor = RESERVED_MAX_ID if table in _RESERVED_TABLE_NAMES else 0
    base = table
    row = cur.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (base,)).fetchone()
    if row is not None:
        if row[0] < floor:
            cur.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = ?", (floor, base))
        return max(row[0], floor)
    last = max(cur.execute(f"SELECT COALESCE(MAX(id), 0) FROM {base}  -- any row").fetchone()[0], floor)
    cur.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (base, last))
    return last


_RESERVED_TABLE_NAMES = frozenset({'properties', 'tag_lists'})

# Largest id a row can have. Far below SQLite's 2**63 - 1, so that a counter pushed up by
# a large reservation or an explicit id can never overflow (no later create could succeed).
MAX_ID = 2 ** 62


def _was_used(cur, table_id: int, row_id) -> bool:
    """The id has a base row (alive or dead) or log rows: a create cannot take it."""
    if cur.execute(f"SELECT 1 FROM {TABLES[table_id].table} WHERE id = ?  -- any row",
                   (row_id,)).fetchone():
        return True
    return cur.execute("SELECT 1 FROM entity_log WHERE table_id = ? AND k1 = ? LIMIT 1",
                       (table_id, row_id)).fetchone() is not None


def _take_id(cur, table: str, row_id: int) -> None:
    """Move the table's id counter past an id a create takes, so `reserve_ids` never hands it out."""
    if row_id > _sequence_of(cur, table):
        cur.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = ?", (row_id, table))


def _check_not_reserved(table_id: int, row_id) -> None:
    """No commit creates, changes or deletes a system row (layout §3 notes, reserved system ids)."""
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
            f"UPDATE {table} SET {sets}, sequence = ? WHERE id = ? AND deleted = 0 AND ({differ})",
            [(*(f[c] for c in cols), seq, row_id, *(f[c] for c in cols)) for row_id, f in items])
        changed += cur.rowcount
    return changed


# ---------------------------------------------------------------------------------------------
# building a commit's log rows

_DELETED = object()   # the merged write of an entity deleted by the commit


class _CommitBuilder:
    """The log rows of one commit, built from its writes against the current result tables.

    `log` holds `(table_id, k1, k2, k3, op, value, changes)`; the commit id is added when the
    commit row is written (only when there is something to log)."""

    def __init__(self, cur, seq: int):
        self.cur = cur
        self.seq = seq
        self.log: list[tuple] = []
        self._content_log: dict[int, int] = {}   # content id -> index of its last log row
        self.after: dict[tuple[int, int], dict | None] = {}   # rows this commit writes
        self.observed: dict[int, dict[int, dict]] = {}       # table_id -> id -> observed fields
        self._stored: dict[tuple[int, int], dict | None] = {}
        self._zones: dict[int, dict | None] = {}     # content id -> its zone, None for a root
        self.created: set[tuple[int, int]] = set()   # rows this commit creates

    def build(self, changes: list) -> None:
        """Build the log rows of `changes`. A delete is never refused: what uses a deleted row
        follows it in the same commit (`_follow_content_deletes`)."""
        contents, rows, deletes, values = [], [], [], []
        for w in changes:
            if isinstance(w, Create) and w.table_id == CONTENTS:
                contents.append(w)
            elif isinstance(w, (Create, Update)):
                rows.append(w)
            elif isinstance(w, Delete):
                deletes.append(w)
            elif isinstance(w, (Value, TagRow)):
                values.append(w)
            else:
                raise WriteError(f"unknown write {w!r}")
        for w in rows:
            if w.table_id not in ROW_TABLE_IDS:
                raise WriteError(f"table {w.table_id} is not written by Update"
                                 if w.table_id == CONTENTS else
                                 f"table {w.table_id} is not written by Create / Update")
        for w in deletes:
            if w.table_id not in ROW_TABLE_IDS and w.table_id != CONTENTS:
                raise WriteError(f"table {w.table_id} is not written by Delete")
        content_deletes = [d.id for d in deletes if d.table_id == CONTENTS]
        deletes = [d for d in deletes if d.table_id != CONTENTS]
        self._contents(contents, content_deletes)
        deletes = self._expand_source_deletes(deletes)
        deletes = self._expand_folder_deletes(deletes)
        content_deletes = self._rows(rows, deletes, content_deletes)
        dying = {(t, r) for (t, r), state in self.after.items() if t == INSTANCES and state is None}
        dying |= {(CONTENTS, c) for c in content_deletes}
        self._values(values, dying)
        self._delete_contents(content_deletes)

    # --- files (contents) ------------------------------------------------------------------

    def _contents(self, creates: list[Create], deletes: list[int]) -> None:
        """`Create(CONTENTS, id, fields)` creates a content once (layout §7 rule 3): the id never
        used (no row, no log row). A root content carries its `hash` (`register_contents` gave the
        id); another row holding the hash is a lost race (`ContentHashTaken`, nothing written). A
        subcontent carries its zone (`parent_id` and box), registered in `content_zones`. There
        is no assertion of a known content: a file or an instance references an alive one by id."""
        if not creates:
            return
        merged: dict[int, dict] = {}
        for w in creates:
            _check_id(w.id, "content id")
            if w.id in deletes:
                raise WriteError(f"content {w.id}: written and deleted in the same commit")
            fields = dict(w.fields)
            _check_fields(CONTENTS, fields, _FIELD_TYPES[CONTENTS])
            merged[w.id] = {**merged.get(w.id, {}), **fields}
        new_zones = {}
        hashes: dict[bytes, int] = {}
        for content_id, fields in merged.items():
            zone = {f: fields.pop(f) for f in ZONE_FIELDS if f in fields}
            if fields.get('size') is not None and fields['size'] < 0:
                raise WriteError(f"content {content_id}: size {fields['size']} is below 0")
            if _was_used(self.cur, CONTENTS, content_id):
                raise WriteError(f"content {content_id} exists or was deleted: a content is created "
                                 "once; name an alive one by its hash, which references it")
            h = fields.get('hash')
            if h is not None:
                h = _check_hash(h)
                if zone:
                    raise WriteError(f"content {content_id} is a root content (it has a hash): "
                                     "it takes no zone")
                if h in hashes:
                    raise WriteError(f"contents {hashes[h]} and {content_id}: one hash, two creates")
                hashes[h] = content_id
                row = self.cur.execute("SELECT id FROM contents WHERE hash = ?  -- any row",
                                       (h,)).fetchone()
                if row is not None:
                    raise ContentHashTaken(h, row[0])
                _take_id(self.cur, 'contents', content_id)
                state = {'kind': fields.get('kind') or KIND_IMAGE, 'hash': h.hex(),
                         'size': fields.get('size') or 0}
            else:
                new_zones[content_id] = self._new_zone(content_id, zone)
                state = {'kind': KIND_IMAGE, 'hash': None, 'size': 0}
            self._log(CONTENTS, content_id, 0, 0, OP_CREATE, changes=state)
            self.after[(CONTENTS, content_id)] = state
            self.created.add((CONTENTS, content_id))
        for content_id, zone in new_zones.items():   # the parents may be created by this commit
            self._check_parent(content_id, zone['parent_id'], new_zones)
            parent = self.alive_after(CONTENTS, zone['parent_id'])
            self.after[(CONTENTS, content_id)]['kind'] = parent.get('kind') or KIND_IMAGE
            self._log_kind(content_id, self.after[(CONTENTS, content_id)])
        self.cur.executemany(
            "INSERT INTO content_zones (content_id, parent_id, label, x0, y0, x1, y1, polygon) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            [(i, z['parent_id'], z['label'], *(z[c] for c in _RECT_COORDS),
              None if z['polygon'] is None else json.dumps(z['polygon'], separators=(',', ':')))
             for i, z in new_zones.items()])
        for i, z in new_zones.items():
            self._zones[i] = z

    def _new_zone(self, content_id: int, zone: dict) -> dict:
        """The zone of a new subcontent, checked: its parent and box given (the id is new,
        checked by the caller)."""
        if zone.get('parent_id') is None:
            raise WriteError(f"content {content_id}: a root content needs its hash (its id from "
                             "Writer.register_contents), a subcontent needs parent_id and its zone")
        for c in _RECT_COORDS:
            if zone.get(c) is None:
                raise WriteError(f"subcontent {content_id}: {c} is required")
        rect = codec.check_rect(*(zone[c] for c in _RECT_COORDS))
        polygon = codec.check_polygon(zone.get('polygon'), rect)
        _take_id(self.cur, 'contents', content_id)
        return {'parent_id': zone['parent_id'], 'label': zone.get('label'),
                **dict(zip(_RECT_COORDS, rect)), 'polygon': polygon}

    def _check_parent(self, content_id: int, parent_id: int, new_zones: dict) -> None:
        """A new subcontent's parent is alive after the commit, and its chain of parents ends at
        a root content (a cycle can only close among the subcontents this commit creates)."""
        if self.alive_after(CONTENTS, parent_id) is None:
            raise WriteError(f"subcontent {content_id}: its parent {parent_id} is not alive")
        seen, cur = {content_id}, parent_id
        while cur in new_zones:
            if cur in seen:
                raise WriteError(f"subcontent {content_id}: its parents form a cycle")
            seen.add(cur)
            cur = new_zones[cur]['parent_id']

    def _log_kind(self, content_id: int, state: dict) -> None:
        """Rewrite the log row of a new subcontent with its kind, known once its parent is."""
        text = json.dumps(state, separators=(',', ':'), ensure_ascii=False)
        n = self._content_log.get(content_id)
        if n is not None:
            self.log[n] = (*self.log[n][:6], text)

    def zone(self, content_id: int) -> dict | None:
        """The registered zone of a subcontent (`content_zones`), None for a root content."""
        if content_id not in self._zones:
            row = self.cur.execute(
                "SELECT parent_id, label, x0, y0, x1, y1, polygon FROM content_zones WHERE content_id = ?",
                (content_id,)).fetchone()
            self._zones[content_id] = None if row is None else {
                'parent_id': row[0], 'label': row[1], 'x0': row[2], 'y0': row[3], 'x1': row[4],
                'y1': row[5], 'polygon': None if row[6] is None else json.loads(row[6])}
        return self._zones[content_id]

    # --- references ------------------------------------------------------------------------

    def _ref(self, table_id: int, value):
        """A written id, checked: the writer takes real ids only."""
        if _is_int(value) and value < 0:
            raise WriteError(f"id {value} of table {table_id}: the writer takes real ids "
                             "(placeholders are resolved before it: placeholders.resolve)")
        return value

    # --- rows ------------------------------------------------------------------------------

    def stored(self, table_id: int, row_id) -> dict | None:
        """The alive result row of a logged entity as a field dict, or None (a content: its kind
        and size)."""
        key = (table_id, row_id)
        if key not in self._stored:
            if table_id == CONTENTS:
                row = self.cur.execute("SELECT kind, size FROM contents WHERE id = ? AND deleted = 0", (row_id,)).fetchone()
                self._stored[key] = None if row is None else {'kind': row[0], 'size': row[1]}
            else:
                info = TABLES[table_id]
                rows = list(read_stored(self.cur, info, "r.id = ?", (row_id,)).items())
                self._stored[key] = from_stored(info, rows[0][1]) if rows else None
        return self._stored[key]

    def alive_after(self, table_id: int, row_id) -> dict | None:
        """A row as it will be after this commit, or None when it will not be alive."""
        key = (table_id, row_id)
        if key in self.after:
            return self.after[key]
        return self.stored(table_id, row_id)

    def _expand_source_deletes(self, deletes: list[Delete]) -> list[Delete]:
        """A file source delete deletes its folders (then their files, below), each its own log
        row and dead row: sources own nothing (layout §3 deletes, per row)."""
        sources = [d.id for d in deletes if d.table_id == FILE_SOURCES and _is_int(d.id)]
        if not sources:
            return deletes
        have = {(d.table_id, d.id) for d in deletes}
        folders = [r[0] for r in self.cur.execute(
            "SELECT id FROM folders WHERE deleted = 0 AND source_id IN (SELECT value FROM json_each(?)) ORDER BY id",
            (json.dumps(sources),))]
        return deletes + [Delete(FOLDERS, f) for f in folders if (FOLDERS, f) not in have]

    # --- deletes (layout §3 deletes) ----------------------------------------------------

    def _follow_content_deletes(self, merged: dict, creates: set, content_deletes: list) -> list[int]:
        """Make the rows that use a deleted content follow it, in `merged` (the commit's row
        writes), so that the commit is correct and one undo brings everything back:
        - a content whose last file this commit deletes, or points to another content, is
          deleted too;
        - the files of a deleted content are deleted (a file of it created here is dropped);
        - an instance loses the deleted contents from its list, and is deleted when its list is
          left empty (an instance created here stays, empty).
        Returns every content to delete, in order."""
        def content_after(file_id):
            fields = merged.get((FILES, file_id))
            if fields is _DELETED:
                return None
            if fields is not None and 'content_id' in fields:
                return fields['content_id']
            stored = self.stored(FILES, file_id)
            return None if stored is None else stored.get('content_id')

        gone = list(dict.fromkeys(content_deletes))
        # contents left with no file
        emptied = set()
        for (t, file_id), fields in merged.items():
            if t == FILES and (fields is _DELETED or 'content_id' in fields):
                before = (self.stored(FILES, file_id) or {}).get('content_id')
                if fields is _DELETED or fields['content_id'] != before:
                    emptied.add(before)
        emptied -= {None, *gone}
        if emptied:
            used = {content_after(f) for (t, f) in merged if t == FILES}
            used |= {c for f, c in self.cur.execute(
                "SELECT id, content_id FROM files WHERE deleted = 0 AND content_id IN "
                "(SELECT value FROM json_each(?))", (json.dumps(sorted(emptied)),)).fetchall()
                if (FILES, f) not in merged}
            gone += sorted(emptied - used)
        if not gone:
            return gone
        dead, ids = set(gone), json.dumps(sorted(set(gone)))
        # files and instances that use them
        for (file_id,) in self.cur.execute(
                "SELECT id FROM files WHERE deleted = 0 AND content_id IN (SELECT value FROM json_each(?))",
                (ids,)).fetchall():
            merged.setdefault((FILES, file_id), {})
        for (instance_id,) in self.cur.execute(
                "SELECT DISTINCT instance_id FROM instance_files WHERE content_id IN (SELECT value FROM json_each(?))",
                (ids,)).fetchall():
            if self.stored(INSTANCES, instance_id) is not None:
                merged.setdefault((INSTANCES, instance_id), {})
        for key, fields in list(merged.items()):
            table_id, row_id = key
            if fields is _DELETED:
                continue
            if table_id == FILES and content_after(row_id) in dead:
                if key in creates:
                    del merged[key]
                    creates.discard(key)
                else:
                    merged[key] = _DELETED
            elif table_id == INSTANCES:
                pairs = fields['contents'] if 'contents' in fields else \
                    (self.stored(INSTANCES, row_id) or {}).get('contents') or []
                kept = [p for p in pairs if not (isinstance(p, (list, tuple)) and p and p[0] in dead)]
                if len(kept) == len(pairs):
                    continue
                merged[key] = {**fields, 'contents': kept} if kept or key in creates else _DELETED
        return gone

    def _delete_contents(self, content_ids) -> None:
        """Log the delete of each alive content: op 3. The files and instances that used it
        were made to follow it before (`_follow_content_deletes`)."""
        for content_id in content_ids:
            _check_id(content_id, "content id")
            if (CONTENTS, content_id) in self.after:
                continue   # deleted by this commit already
            if self.stored(CONTENTS, content_id) is None:
                continue   # deleting what is not alive changes nothing
            self._log(CONTENTS, content_id, 0, 0, OP_DELETE)
            self.after[(CONTENTS, content_id)] = None
            self._stored[(CONTENTS, content_id)] = {}

    def _expand_folder_deletes(self, deletes: list[Delete]) -> list[Delete]:
        """A folder delete deletes its subfolders and their files, each its own log row and
        dead row (layout §3: folders own nothing)."""
        roots = [d.id for d in deletes if d.table_id == FOLDERS and _is_int(d.id)]
        if not roots:
            return deletes
        folders, frontier = set(roots), list(roots)
        while frontier:
            frontier = [r[0] for r in self.cur.execute(
                "SELECT id FROM folders WHERE deleted = 0 AND parent IN (SELECT value FROM json_each(?))",
                (json.dumps(frontier),)) if r[0] not in folders]
            folders.update(frontier)
        files = [r[0] for r in self.cur.execute(
            "SELECT id FROM files WHERE deleted = 0 AND folder_id IN (SELECT value FROM json_each(?)) ORDER BY id",
            (json.dumps(sorted(folders)),))]
        have = {(d.table_id, d.id) for d in deletes}
        extra = [Delete(FOLDERS, f) for f in sorted(folders) if (FOLDERS, f) not in have]
        extra += [Delete(FILES, f) for f in files if (FILES, f) not in have]
        return deletes + extra

    def _rows(self, rows: list, deletes: list[Delete], content_deletes: list) -> list[int]:
        """Log the row writes and deletes. Returns the contents to delete (`_follow_content_deletes`)."""
        # merge the writes of each entity, in payload order: an update after the create of the
        # same commit joins it
        merged: dict[tuple[int, int], Any] = {}
        creates: set[tuple[int, int]] = set()
        for w in rows:
            row_id = w.id
            _check_id(row_id, f"table {w.table_id} id")
            key = (w.table_id, row_id)
            if isinstance(w, Create):
                if key in merged:
                    raise WriteError(f"{TABLES[w.table_id].table} {row_id}: created after another "
                                     "write of the same commit")
                creates.add(key)
            fields = dict(w.fields)
            if w.table_id == INSTANCES and 'contents' in fields and fields['contents'] is None:
                fields['contents'] = []   # no list is the empty list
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
            if merged.get((d.table_id, d.id), _DELETED) is not _DELETED:   # no order between writes
                raise WriteError(f"{TABLES[d.table_id].table} {d.id}: written and deleted in the "
                                 "same commit")
            merged[(d.table_id, d.id)] = _DELETED
        content_deletes = self._follow_content_deletes(merged, creates, content_deletes)

        ordered = sorted(merged.items(), key=lambda kv: ROW_TABLE_IDS.index(kv[0][0]))
        for (table_id, row_id), fields in ordered:
            current = self.stored(table_id, row_id)
            table = TABLES[table_id].table
            if fields is _DELETED:
                if current is not None:   # deleting what is not alive changes nothing
                    _check_not_reserved(table_id, row_id)
                    self._log_row(table_id, row_id, OP_DELETE)
                    self.after[(table_id, row_id)] = None
            elif (table_id, row_id) in creates:
                if current is not None:
                    raise WriteError(f"{table} {row_id} already exists: update it")
                _check_not_reserved(table_id, row_id)
                self._create(table_id, row_id, fields)
            elif current is None:
                raise WriteError(f"{table} {row_id} is not alive: nothing to update (a deleted row "
                                 "comes back by undo)")
            else:
                self._update(table_id, row_id, current, fields)
        for (table_id, row_id), state in self.after.items():
            if state is not None:
                self._check_references(table_id, row_id, state)
                self._check_row(table_id, row_id, state)
        return content_deletes

    def _mapped_field(self, table_id: int, name: str, value):
        if (table_id, name) == (INSTANCES, 'contents') and isinstance(value, (list, tuple)):
            return [[self._ref(CONTENTS, p[0]), self._ref(FILES, p[1])]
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
        if _was_used(self.cur, table_id, row_id):
            raise WriteError(f"{table} {row_id} was used before: deleted or its creation undone; "
                             "a create takes a new id")
        _take_id(self.cur, table, row_id)
        self.created.add((table_id, row_id))
        if table_id == INSTANCES and fields.get('key') is None:
            fields = {**fields, 'key': str(row_id)}
        if table_id == FILES and fields.get('created_at') is None:
            fields = {**fields, 'created_at': now_ms()}
        for f in _REQUIRED.get(table_id, ()):
            if fields.get(f) is None:
                raise WriteError(f"{table} {row_id}: {f} is required")
        state = dict.fromkeys(TABLES[table_id].fields)
        state.update(fields)
        if table_id == INSTANCES and state['contents'] is None:
            state['contents'] = []
        logged = {f: v for f, v in fields.items() if v is not None}
        self._log_row(table_id, row_id, OP_CREATE, changes=logged)
        self.after[(table_id, row_id)] = state

    def _update(self, table_id: int, row_id: int, current: dict, fields: dict) -> None:
        # `diff` (the fields that change) is what the rules check; the log takes the intent:
        # every field given, so an equal re-send still asserts it, except the fields set at
        # creation (`_IMMUTABLE`), which can only be re-sent unchanged
        diff = {f: v for f, v in fields.items() if not _same_field(current[f], v)}
        if is_reserved(table_id, row_id):
            if diff:
                _check_not_reserved(table_id, row_id)
            return   # a system row is fixed: an unchanged re-send of it asserts nothing
        table = TABLES[table_id].table
        immutable = _IMMUTABLE.get(table_id, ())
        for f in immutable:
            if f in diff:
                raise WriteError(f"{table} {row_id}: {f} is set once, at creation")
        logged = {f: v for f, v in fields.items() if f not in immutable}
        if not logged:
            return
        for f in _REQUIRED.get(table_id, ()):
            if f in diff and diff[f] is None:
                raise WriteError(f"{table} {row_id}: {f} cannot be NULL")
        if table_id == FILES and 'folder_id' in diff:
            old, new = self.alive_after(FOLDERS, current['folder_id']), self.alive_after(FOLDERS, diff['folder_id'])
            if old is not None and new is not None and old['source_id'] != new['source_id']:
                raise WriteError(f"file {row_id}: a file cannot move to another file source")
        self._log_row(table_id, row_id, OP_UPDATE, changes=logged)
        self.after[(table_id, row_id)] = {**current, **logged}

    def _check_references(self, table_id: int, row_id: int, state: dict) -> None:
        for (t, name), target in _REFERENCES.items():
            # a content's `parent_id` is its zone's (checked in `_contents`), not in its state
            if t == table_id and state.get(name) is not None and self.alive_after(target, state[name]) is None:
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
            # is intent like any write: the resolver cuts it in the result, as it does one an
            # undo or redo makes, by the cycle rule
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
            # every content must be alive; a file hint is checked when the pair is new (an old
            # hint may name a deleted file, layout §3 deletes, references)
            old = self.stored(INSTANCES, row_id) if (INSTANCES, row_id) not in self.created else None
            old_pairs = {tuple(p) for p in (old or {}).get('contents') or []}
            for content_id, file_id in state['contents'] or []:
                if self.alive_after(CONTENTS, content_id) is None:
                    raise WriteError(f"instance {row_id}: image {content_id} is not an alive image")
                if self.zone(content_id) is not None:
                    raise WriteError(f"instance {row_id}: content {content_id} is a subcontent: an "
                                     "instance holds root contents only")
                if file_id is not None and (content_id, file_id) not in old_pairs \
                        and self.alive_after(FILES, file_id) is None:
                    raise WriteError(f"instance {row_id}: file {file_id} is not an alive file")

    def _check_row(self, table_id: int, row_id: int, state: dict) -> None:
        if table_id == FOLDERS and state['parent'] is not None:
            if self._is_local(state['source_id']):
                _check_name('folder', row_id, state['name'])
            parent = self.alive_after(FOLDERS, state['parent'])
            if parent['source_id'] != state['source_id']:
                raise WriteError(f"folder {row_id}: its parent is in another file source")
        elif table_id == FILES:
            if self.zone(state['content_id']) is not None:
                raise WriteError(f"file {row_id}: content {state['content_id']} is a subcontent: a "
                                 "file holds a root content")
            folder = self.alive_after(FOLDERS, state['folder_id'])
            if folder is not None and self._is_local(folder['source_id']):
                _check_name('file', row_id, state['name'])

    def _is_local(self, source_id) -> bool:
        """Whether a file source is a disk folder, whose paths are root_url + names (an IIIF
        source names its files by URL)."""
        source = self.alive_after(FILE_SOURCES, source_id)
        return source is not None and source['dtype'] == 'local'

    # --- values ----------------------------------------------------------------------------

    def _values(self, values: list[Value], dying: set = frozenset()) -> None:
        """Log the value writes. A write on a row this commit deletes (`dying`: `(table, id)`) is
        dropped: the delete wins, it is not refused."""
        by_property: dict[tuple, list] = {}
        for v in values:
            pid = self._ref(PROPERTIES, v.property_id)
            _check_id(pid, "property id")
            by_property.setdefault((pid, v.level), []).append(v)
        for (pid, level), writes in by_property.items():
            prop = self.alive_after(PROPERTIES, pid)
            if prop is None:
                raise WriteError(f"property {pid} is not alive")
            dtype, mode = prop['dtype'], prop['mode']
            if dtype in SYSTEM_DTYPES:
                raise WriteError(f"property {pid}: a {dtype} system property holds no values")
            level = _check_level(pid, prop, level)
            row_table = CONTENTS if mode == MODE_FILE else INSTANCES
            table_id = value_table_id(mode, dtype)
            cells, edits = {}, {}
            for v in writes:
                row_id = self._ref(row_table, v.row_id)
                _check_id(row_id, "row id")
                if (row_table, row_id) in dying:
                    continue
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
            if row_table == CONTENTS:
                self._check_content_level(pid, prop, level, list(cells) + [r for r, _t in edits])
            if edits:
                self._tag_row_edits(pid, prop, edits, table_id)
            if dtype == codec.MULTI_TAGS:
                self._tag_cells(pid, prop, cells, table_id)
            elif dtype == codec.WEIGHTED_MULTI_TAGS:
                self._weighted_cells(pid, prop, cells, table_id)
            else:
                self._scalar_cells(pid, prop, cells, table_id)

    def _check_content_level(self, pid: int, prop: dict, level, row_ids: list) -> None:
        """The content rows of a write fit its level (`_check_level`): a file system property
        and an explicit `LEVEL_FILE` take root contents, `LEVEL_SUBCONTENT`
        subcontents."""
        key = prop.get('system_key')
        roots_only = level == LEVEL_FILE or key is not None
        if not roots_only and level != LEVEL_SUBCONTENT:
            return
        for r in dict.fromkeys(row_ids):
            if (self.zone(r) is not None) == roots_only:
                what = "a subcontent" if roots_only else "a root content"
                raise WriteError(f"property {pid}: content {r} is {what}, not a row of the "
                                 f"{'file' if roots_only else 'subcontent'} level"
                                 + (f" ({key!r} takes root contents only)" if key else ""))

    def _check_rows_alive(self, table_id: int, row_ids: list) -> None:
        """A value needs its instance or content alive after the commit (its owner)."""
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
            f"SELECT id FROM {TABLES[table_id].table} WHERE deleted = 0 "
            "AND id IN (SELECT value FROM json_each(?))", (json.dumps(unknown),))}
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
        # intent, not diff: a set asserts the cell (op 1) and a clear asserts it empty (op 3),
        # even when the cell already holds that, so the write survives the undo of an older one
        for row_id, value in encoded.items():
            if value is None:
                self._log(table_id, pid, row_id, 0, OP_DELETE)
            else:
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
                f"SELECT {info.keys[1]}, tag_id FROM {info.table} WHERE property_id = ? AND deleted = 0 "
                f"AND {info.keys[1]} IN (SELECT value FROM json_each(?))" + visible_cells(table_id, None),
                (pid, json.dumps(list(wanted)))):
            stored.setdefault(row_id, set()).add(tag_id)
        for row_id, tags in wanted.items():
            # the whole set: every tag in it is asserted (op 1, even when present); the stored
            # tags it leaves out are removed (op 3)
            for tag_id in sorted(stored.get(row_id, set()) - tags):
                self._log(table_id, pid, row_id, tag_id, OP_DELETE)
            for tag_id in sorted(tags):
                self._log(table_id, pid, row_id, tag_id, OP_CREATE)

    def _tag_row_edits(self, pid: int, prop: dict, edits: dict, table_id: int) -> None:
        """One tag row per `(row, tag)`: op 1 for an add, op 3 for a remove, whatever the cell
        holds (intent: the edit survives the undo of an older one)."""
        self._check_tags(pid, prop, {t for (_r, t), a in edits.items() if a})
        for (row_id, tag_id), add in sorted(edits.items()):
            self._log(table_id, pid, row_id, tag_id, OP_CREATE if add else OP_DELETE)

    def _weighted_cells(self, pid: int, prop: dict, cells: dict, table_id: int) -> None:
        """A `weighted_multi_tags` cell is the whole list of (tag id, weight): op 1 asserts
        each row with its weight (even when present), op 3 removes a stored row left out."""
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
                f"SELECT {info.keys[1]}, tag_id, weight FROM {info.table} WHERE property_id = ? AND deleted = 0 "
                f"AND {info.keys[1]} IN (SELECT value FROM json_each(?))" + visible_cells(table_id, None),
                (pid, json.dumps(list(wanted)))):
            stored.setdefault(row_id, {})[tag_id] = weight
        for row_id, tags in wanted.items():
            old = stored.get(row_id, {})
            for tag_id in sorted(old.keys() - tags.keys()):
                self._log(table_id, pid, row_id, tag_id, OP_DELETE)
            for tag_id in sorted(tags):
                self._log(table_id, pid, row_id, tag_id, OP_CREATE, value=tags[tag_id])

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

    def _log_row(self, table_id, row_id, op, changes=None) -> None:
        """The log row of a `Create` / `Update` / `Delete` entity: key `(id)`."""
        self._log(table_id, row_id, 0, 0, op, changes=changes)

    def _log(self, table_id, k1, k2, k3, op, value=None, changes=None) -> None:
        text = None if changes is None else json.dumps(changes, separators=(',', ':'),
                                                       ensure_ascii=False)
        if table_id == CONTENTS:
            self._content_log[k1] = len(self.log)
        self.log.append((table_id, k1, k2, k3, op, value, text))

    def write_observed(self) -> None:
        for table_id, rows in self.observed.items():
            write_observed(self.cur, self.seq, table_id, rows)


def _check_level(pid: int, prop: dict, level) -> str | None:
    """The level of a write on a property: one of its mode's levels (`canonical_level`), or None
    when not given. The rows are checked against an explicit level only
    (`_CommitBuilder._check_content_level`): a 'file' write without one takes any content."""
    if level is None:
        return None
    level = canonical_level(level)
    if level not in MODE_LEVELS[prop['mode']]:
        raise WriteError(f"property {pid}: a property of mode {prop['mode']!r} has no {level!r} cells")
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
    if value > MAX_ID:
        raise WriteError(f"{what}: id {value} is above the largest id {MAX_ID}")


def _same_field(a, b) -> bool:
    if isinstance(a, (list, dict)) or isinstance(b, (list, dict)):
        return a == b
    return type(a) is type(b) and a == b


def _check_pairs(table: str, name: str, value) -> None:
    """An instance's `contents`: a list of [content_id, file_id or None], a content at most once."""
    if not isinstance(value, list):
        raise WriteError(f"{table}.{name}: expected a list of [content_id, file_id] pairs, got {value!r}")
    seen = set()
    for p in value:
        if not isinstance(p, list) or len(p) != 2:
            raise WriteError(f"{table}.{name}: expected a [content_id, file_id] pair, got {p!r}")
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
    character of a file name on macOS and Linux; on Windows it is a separator, and `:` starts
    a drive or a stream, so both are refused there."""
    if name in ('', '.', '..') or '/' in name or '\0' in name \
            or (os.name == 'nt' and ('\\' in name or ':' in name)):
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
        elif kind == 'hash':
            _check_hash(value)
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
