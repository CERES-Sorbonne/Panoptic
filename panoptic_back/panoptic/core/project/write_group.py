"""One undoable unit made of several writes.

An import (folder, IIIF, CSV) and a plugin action call write data.db in several commits, each on
its own connection. They must still be undone and redone as one: every commit of the unit joins
the group of the unit's first commit (`commits.group_id`, layout §7 rule 2).

`write_group()` opens a unit on the current thread; `Project` and the plugin interface pass
`current_group()` to each write they make on that thread. Nested scopes share the outer unit.
`open_group_ids()` lists the units still writing: a compaction stays below them, so it never
folds half of a unit (layout §7 rule 11).
"""
import threading
from contextlib import contextmanager


class WriteGroup:
    """The group of one unit: `id` is its first commit (None until a write commits). `author`: the
    user who started it, of every commit of the unit that names no other: they can undo it."""

    def __init__(self, author: str | None = None):
        self.author = author
        self.id: int | None = None
        # while the first commit is being written: an id at or below it (`open_group_ids`)
        self._pending: int | None = None
        self._first = threading.Lock()

    def take(self, commit_id: int | None) -> None:
        if commit_id is not None and self.id is None:
            with _open_lock:
                self.id = commit_id

    def drop(self) -> None:
        with _open_lock:
            self.id = None

    @contextmanager
    def first_write(self, conn):
        """Wrap each write of the unit (`take` inside). Until the unit has an id, one thread at a
        time writes (a second thread then joins the first one's group), and the unit counts as
        open from an id at or below its first commit, read before that commit's transaction:
        a compaction that freezes after it stays below; one that froze before it ran first."""
        if self.id is not None:
            yield
            return
        with self._first:
            if self.id is not None:
                yield
                return
            last = conn.execute("SELECT COALESCE(MAX(id), 0) FROM commits").fetchone()[0]
            with _open_lock:
                self._pending = last + 1
            try:
                yield
            finally:
                with _open_lock:
                    self._pending = None


_local = threading.local()
_open: dict[WriteGroup, int] = {}   # unit -> number of blocks (any thread) writing in it
_open_lock = threading.Lock()


def open_group_ids() -> list[int]:
    """The first commit of every unit still writing (none for a unit that wrote nothing yet;
    a lower bound for one whose first commit is being written)."""
    with _open_lock:
        ids = []
        for g in _open:
            if g.id is not None:
                ids.append(g.id)
            elif g._pending is not None:
                ids.append(g._pending)
        return ids


def is_open(group: WriteGroup) -> bool:
    """Something still writes in `group`."""
    with _open_lock:
        return group in _open


@contextmanager
def _writing(group: WriteGroup):
    with _open_lock:
        _open[group] = _open.get(group, 0) + 1
    try:
        yield
    finally:
        with _open_lock:
            _open[group] -= 1
            if not _open[group]:
                del _open[group]


def held_open(group: WriteGroup):
    """Count `group` as writing (`open_group_ids`) until the block ends, for a unit passed
    explicitly rather than through the thread (`write_group`)."""
    return _writing(group)


def current_group() -> WriteGroup | None:
    return getattr(_local, 'group', None)


@contextmanager
def write_group(author: str | None = None):
    """Make the writes of this thread one undoable unit, of `author`, until the block ends."""
    outer = current_group()
    if outer is not None:
        yield outer
        return
    group = WriteGroup(author)
    _local.group = group
    try:
        with _writing(group):
            yield group
    finally:
        _local.group = None


@contextmanager
def joined(group: WriteGroup | None):
    """Make the writes of this thread join `group` (a unit opened on another thread: a task a
    plugin queued during its action call) until the block ends."""
    if group is None or current_group() is not None:
        yield current_group()
        return
    _local.group = group
    try:
        with _writing(group):
            yield group
    finally:
        _local.group = None


def is_group_error(exc: Exception) -> bool:
    """The writer refused to join a group (its first commit was undone, compacted or is gone)."""
    return str(exc).startswith('group_id ')
