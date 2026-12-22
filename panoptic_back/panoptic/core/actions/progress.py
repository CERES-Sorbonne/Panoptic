"""ProgressReporter: the steps, counters and state of one long operation.

The work names its steps; the reporter keeps them and calls `on_change()` when they change:

    with progress.step('Loading vectors', total=len(ids)) as step:
        for batch in batches:
            load(batch)
            step.advance(len(batch))

A step is a key the UI translates when it knows it, else plain text shown as it is. Steps are a
flat list: starting one ends the running one. `plan()` lists the coming ones, so the UI shows
what is next. Counter and detail changes are throttled, step changes are not.

Every call first runs `check()`, which raises when the user asked to stop: work that reports often
stops cleanly without testing anything itself.

A reporter built without arguments does nothing visible: the default of functions that take one.
"""
from __future__ import annotations

import logging
import threading
import time
from typing import Callable, Optional

#: progress(detail, fraction) inside the running step; both may be None
ProgressFn = Callable[[Optional[str], Optional[float]], None]

PENDING, RUNNING, DONE, SKIPPED, FAILED = 'pending', 'running', 'done', 'skipped', 'failed'
CANCELLED = 'cancelled'

#: seconds between two throttled `on_change` calls
MIN_INTERVAL = 0.1

logger = logging.getLogger(__name__)


class StepHandle:
    """The step `ProgressReporter.step` started. As a context manager it ends the step with the
    block: done, failed when it raised, cancelled when it was stopped. Usable from any thread."""

    def __init__(self, reporter: ProgressReporter, step: dict):
        self._reporter = reporter
        self._step = step

    def advance(self, n: int = 1, failed: int = 0) -> None:
        """Count `n` more items as done and `failed` more as failed."""
        self._reporter._change(self._step, add_done=n, add_failed=failed)

    def update(self, detail: str | None = None, *, done: int | None = None,
               total: int | None = None, fraction: float | None = None) -> None:
        """Set what is given: a text about what happens now, the counters, or a fraction (0 to 1)
        when the work has no count."""
        self._reporter._change(self._step, detail=detail, done=done, total=total, fraction=fraction)

    def __enter__(self) -> StepHandle:
        return self

    def __exit__(self, exc_type, exc, tb) -> bool:
        if exc_type is None:
            status = DONE
        else:   # a stop raises outside Exception (`TaskCancelled`)
            status = FAILED if issubclass(exc_type, Exception) else CANCELLED
        self._reporter._end_step(self._step, status)
        return False


class ProgressReporter:
    def __init__(self, on_change: Callable[[], None] | None = None,
                 check: Callable[[], None] | None = None):
        self.status = RUNNING       # running, done, failed, cancelled
        self.error: str | None = None
        self.title: str | None = None
        self._steps: list[dict] = []
        self._on_change = on_change
        self._check = check
        self._lock = threading.Lock()
        self._last_emit = 0.0
        self._late: threading.Timer | None = None   # tells the changes held back by the throttle
        self._started = time.monotonic()
        self._ended: float | None = None

    # --- what the work reports ---------------------------------------------------------------

    def set_title(self, title: str) -> None:
        """Name the operation more precisely than its action does."""
        self.title = title
        self._emit(force=True)

    def plan(self, *keys: str) -> None:
        """Add pending steps (those not listed yet), in order, so the client sees what is next."""
        with self._lock:
            known = {s['key'] for s in self._steps}
            for key in keys:
                if key not in known:
                    self._steps.append(_new_step(key))
        self._emit(force=True)

    def step(self, key: str, detail: str | None = None, total: int | None = None) -> StepHandle:
        """Finish the running step and start `key` (added after the last started step if new)."""
        self.check()
        now = time.monotonic()
        with self._lock:
            self._finish_running(now, DONE)
            s = self._find(key)
            if s is None:
                s = _new_step(key)
                # after the last step that started, before the pending ones
                at = max((i + 1 for i, x in enumerate(self._steps) if x['status'] != PENDING),
                         default=0)
                self._steps.insert(at, s)
            s.update(status=RUNNING, detail=detail, fraction=None, done=0, failed=0, total=total, _t=now)
        self._emit(force=True)
        return StepHandle(self, s)

    def skip(self, key: str) -> None:
        with self._lock:
            s = self._find(key)
            if s is None:
                s = _new_step(key)
                self._steps.append(s)
            if s['status'] == PENDING:
                s['status'] = SKIPPED
        self._emit(force=True)

    def update(self, detail: str | None = None, fraction: float | None = None) -> None:
        """Detail and fraction of the running step."""
        with self._lock:
            s = self._running()
        self._change(s, detail=detail, fraction=fraction)

    def advance(self, n: int = 1, failed: int = 0) -> None:
        """Count items in the running step."""
        with self._lock:
            s = self._running()
        self._change(s, add_done=n, add_failed=failed)

    def sub(self) -> ProgressFn:
        """A `ProgressFn` that reports inside the running step."""
        return lambda detail=None, fraction=None: self.update(detail, fraction)

    def check(self) -> None:
        """Raise when a stop was requested."""
        if self._check is not None:
            self._check()

    # --- end, told by whoever runs the work ---------------------------------------------------

    def done(self) -> None:
        self._end(DONE)

    def fail(self, message: str) -> None:
        self._end(FAILED, message)

    def cancel(self) -> None:
        self._end(CANCELLED)

    def _end(self, status: str, error: str | None = None) -> None:
        now = time.monotonic()
        with self._lock:
            self._finish_running(now, status)
            if status == DONE:
                for s in self._steps:
                    if s['status'] == PENDING:
                        s['status'] = SKIPPED
            self.status = status
            self.error = error
            self._ended = now
        self._emit(force=True)

    # --- reading -----------------------------------------------------------------------------

    def running_step(self) -> dict | None:
        """The running step (a copy), None between steps."""
        with self._lock:
            s = self._running()
            return dict(s) if s is not None else None

    def steps(self) -> list[dict]:
        """Every step: key, status, detail, fraction, ms, done, failed, total."""
        now = time.monotonic()
        with self._lock:
            out = []
            for s in self._steps:
                step = {k: v for k, v in s.items() if not k.startswith('_')}
                if s['status'] == RUNNING:
                    step['ms'] = round((now - s['_t']) * 1000)
                out.append(step)
            return out

    @property
    def ms(self) -> int:
        end = self._ended if self._ended is not None else time.monotonic()
        return round((end - self._started) * 1000)

    # --- internals ---------------------------------------------------------------------------

    def _change(self, s: dict | None, *, detail=None, done=None, total=None, fraction=None,
                add_done: int = 0, add_failed: int = 0) -> None:
        self.check()
        with self._lock:
            if s is None or s['status'] != RUNNING:
                return
            if detail is not None:
                s['detail'] = detail
            if total is not None:
                s['total'] = total
            if done is not None:
                s['done'] = done
            s['done'] += add_done
            s['failed'] += add_failed
            if fraction is None and s['total']:
                fraction = (s['done'] + s['failed']) / s['total']
            s['fraction'] = None if fraction is None else max(0.0, min(1.0, float(fraction)))
        self._emit()

    def _end_step(self, s: dict, status: str) -> None:
        with self._lock:
            if s['status'] != RUNNING:
                return
            self._finish_running(time.monotonic(), status)
        self._emit(force=True)

    def _find(self, key):
        return next((s for s in self._steps if s['key'] == key), None)

    def _running(self):
        return next((s for s in self._steps if s['status'] == RUNNING), None)

    def _finish_running(self, now: float, status: str) -> None:
        s = self._running()
        if s is not None:
            s.update(status=status, ms=round((now - s['_t']) * 1000), fraction=None)

    def _emit(self, force: bool = False) -> None:
        if self._on_change is None:
            return
        now = time.monotonic()
        if not force and now - self._last_emit < MIN_INTERVAL:
            # told a little later, or the last change before a long silence would never show
            if self._late is None:
                self._late = threading.Timer(MIN_INTERVAL, self._emit, kwargs={'force': True})
                self._late.daemon = True
                self._late.start()
            return
        late, self._late = self._late, None
        if late is not None:
            late.cancel()
        self._last_emit = now
        try:
            self._on_change()
        except Exception:
            logger.exception('progress callback failed')


def _new_step(key: str) -> dict:
    return {'key': key, 'status': PENDING, 'detail': None, 'fraction': None, 'ms': None,
            'done': 0, 'failed': 0, 'total': None, '_t': 0.0}
