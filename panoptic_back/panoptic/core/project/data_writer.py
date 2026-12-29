"""DataWriter: the one way the project and its plugins write data.db.

Every write runs on a connection from `open_write` (`ProjectConns.data_write`, whose end tells
the follower to check data.db) through the API writer (`ApiWriter`). A write made inside an
undoable unit (`write_group`) joins the unit's group: the unit's first commit heads it, and a
unit whose first commit was undone or compacted meanwhile starts a new group.
"""
import sqlite3
import weakref
from contextlib import AbstractContextManager, contextmanager
from typing import Callable, Iterator

from panoptic.core.databases.datadb.api import ApiWriter
from panoptic_datadb.errors import WriteError
from panoptic.core.project.write_group import WriteGroup, current_group, is_group_error, is_open


class DataWriter:
    """Writes to data.db over the connections `open_write()` gives (`with open_write() as conn`)."""

    def __init__(self, open_write: Callable[[], AbstractContextManager[sqlite3.Connection]]):
        self._open_write = open_write
        self._groups: weakref.WeakSet[WriteGroup] = weakref.WeakSet()   # the units that wrote here

    @contextmanager
    def writer(self, show_hidden: bool = False) -> Iterator[ApiWriter]:
        """`with data_writer.writer() as w`: the write API of data.db, for writes outside a
        group (allocations, undo and redo)."""
        with self._open_write() as conn:
            yield ApiWriter(conn, show_hidden=show_hidden)

    def write(self, fn: Callable[[ApiWriter, int | None], object], group_id: int | None = None,
              group: WriteGroup | None = None, show_hidden: bool = False):
        """Run `fn(writer, group_id)` and return its result. With no explicit `group_id`, the
        write joins the unit of `group` or of the thread (`write_group`)."""
        group = None if group_id is not None else (group or current_group())
        with self.writer(show_hidden) as w:
            if group is None:
                return fn(w, group_id)
            self._groups.add(group)
            w.writer.author = group.author
            try:
                return _in_group(w, fn, group)
            except WriteError as e:
                if not is_group_error(e):
                    raise
                group.drop()   # its first commit was undone or compacted: a new group
                return _in_group(w, fn, group)

    def open_group_ids(self) -> set[int]:
        """The groups of this file something is still writing (an import that runs)."""
        return {g.id for g in list(self._groups) if g.id is not None and is_open(g)}


def _in_group(w: ApiWriter, fn, group: WriteGroup):
    # one thread at a time writes a unit's first commit (threads that joined it would each start
    # a group), and compaction sees the unit as open before that commit is written
    with group.first_write(w.conn):
        result = fn(w, group.id)
        group.take(commit_id(result))
    return result


def commit_id(result) -> int | None:
    """The commit a write made: a Commit, or the dict of a structural delete (`commit_id`)."""
    if result is None:
        return None
    if isinstance(result, dict):
        return result.get('commit_id')
    return getattr(result, 'id', None)
