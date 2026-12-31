"""Keeps the writes of a project out of a maintenance (compaction, erase, cleaning)."""
import threading
import time
from contextlib import contextmanager

from panoptic.core.errors import BusyError

#: seconds a maintenance waits for the writes under way, and a write for the end of a maintenance
WAIT = 30.0


class Gate:
    def __init__(self):
        self._cond = threading.Condition()
        self._writers = 0
        self._maintenance: int | None = None   # the thread doing one

    @contextmanager
    def write(self):
        """A write, short. It waits for the end of a maintenance."""
        me = threading.get_ident()
        with self._cond:
            if self._maintenance != me and not self._cond.wait_for(lambda: self._maintenance is None, WAIT):
                raise BusyError('A maintenance of the project is running, try again later')
            self._writers += 1
        try:
            yield
        finally:
            with self._cond:
                self._writers -= 1
                self._cond.notify_all()

    @contextmanager
    def maintenance(self):
        """Nothing else writes until the block ends."""
        deadline = time.monotonic() + WAIT
        with self._cond:
            free = self._cond.wait_for(lambda: self._maintenance is None and not self._writers,
                                       max(0.0, deadline - time.monotonic()))
            if not free:
                raise BusyError('The project is being written, try again later')
            self._maintenance = threading.get_ident()
        try:
            yield
        finally:
            with self._cond:
                self._maintenance = None
                self._cond.notify_all()
