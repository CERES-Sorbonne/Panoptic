"""One undoable unit made of several writes (layout3_plan.md D4, D5).

An import (folder, IIIF, CSV) and a plugin action call write data.db in several commits, each on
its own connection. They must still be undone and redone as one: every commit of the unit joins
the group of the unit's first commit (`commits.group_id`, 01 §7 rule 2).

`write_group()` opens a unit on the current thread; `Project` and the plugin interface pass
`current_group()` to each write they make on that thread. Nested scopes share the outer unit.
"""
import threading
from contextlib import contextmanager


class WriteGroup:
    """The group of one unit: `id` is its first commit (None until a write commits)."""

    def __init__(self):
        self.id: int | None = None

    def take(self, commit_id: int | None) -> None:
        if commit_id is not None and self.id is None:
            self.id = commit_id


_local = threading.local()


def current_group() -> WriteGroup | None:
    return getattr(_local, 'group', None)


@contextmanager
def write_group():
    """Make the writes of this thread one undoable unit until the block ends."""
    outer = current_group()
    if outer is not None:
        yield outer
        return
    group = WriteGroup()
    _local.group = group
    try:
        yield group
    finally:
        _local.group = None


@contextmanager
def joined(group: WriteGroup | None):
    """Make the writes of this thread join `group` (a unit opened on another thread: a task a
    plugin queued during its action call, D4) until the block ends."""
    if group is None or current_group() is not None:
        yield current_group()
        return
    _local.group = group
    try:
        yield group
    finally:
        _local.group = None


def is_group_error(exc: Exception) -> bool:
    """The writer refused to join a group (its first commit was undone or is gone)."""
    return str(exc).startswith('group_id ')
