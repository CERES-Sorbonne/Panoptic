"""One action made of several commits.

A user's change, a CSV import or a plugin action can write several commits. They share one group, so that
they are switched off and on together. `write_group()` opens a unit on the current thread: each commit of
this thread joins it. A task queued by a plugin action joins the unit of the action (`joined`).
"""
import threading
from contextlib import contextmanager


class WriteGroup:
    """`author`: who started it, None for no user. `undoable`: it goes on the undo list of its author."""

    def __init__(self, author: str | None = None, undoable: bool = True):
        self.author = author
        self.undoable = undoable
        self.commit_id: int | None = None   # its first commit: the others join it
        self.lock = threading.Lock()        # held for the first commit, so that only one thread writes it
        self._writers = 0
        self._writers_lock = threading.Lock()

    @property
    def open(self) -> bool:
        """Something still writes in it."""
        return self._writers > 0

    @contextmanager
    def writing(self):
        with self._writers_lock:
            self._writers += 1
        try:
            yield self
        finally:
            with self._writers_lock:
                self._writers -= 1


_local = threading.local()


def current_group() -> WriteGroup | None:
    return getattr(_local, 'group', None)


@contextmanager
def write_group(author: str | None = None, undoable: bool = True):
    """The commits of this thread are one unit until the block ends. Inside another unit, they are part of it."""
    outer = current_group()
    if outer is not None:
        yield outer
        return
    with joined(WriteGroup(author, undoable)) as group:
        yield group


@contextmanager
def joined(group: WriteGroup | None):
    """The commits of this thread join `group`, opened on another thread, until the block ends."""
    if group is None or current_group() is not None:
        yield current_group()
        return
    _local.group = group
    try:
        with group.writing():
            yield group
    finally:
        _local.group = None
