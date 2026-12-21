"""Steps of one project open or close, sent to the clients while they run.

A `LoadProgress` holds an ordered list of steps. Each step has a key (the front translates it),
a status (`pending`, `running`, `done`, `skipped`, `failed`), its duration once finished, and,
while it runs, an optional detail key and fraction. Every change calls `on_change(snapshot)`;
detail and fraction changes are throttled, step changes are not.

Code that does the work takes a `ProgressFn`: `progress(detail, fraction)`, both optional. It
reports inside the running step. `LoadProgress.sub()` gives one.
"""

import threading
import time
from typing import Callable, Optional

#: progress(detail, fraction) inside the running step; both may be None
ProgressFn = Callable[[Optional[str], Optional[float]], None]

PENDING, RUNNING, DONE, SKIPPED, FAILED = 'pending', 'running', 'done', 'skipped', 'failed'

#: seconds between two throttled emits
MIN_INTERVAL = 0.1


def no_progress(detail=None, fraction=None) -> None:
    pass


class LoadProgress:
    def __init__(self, project_id: str, name: str | None = None,
                 on_change: Callable[[dict], None] | None = None, kind: str = 'open'):
        self.project_id = project_id
        self.name = name
        self.kind = kind            # 'open' or 'close'
        self.status = RUNNING       # running, done, failed
        self.error: str | None = None
        self.result: dict | None = None   # what the work returned, once done
        self._steps: list[dict] = []
        self._on_change = on_change
        self._lock = threading.Lock()
        self._last_emit = 0.0
        self._started = time.monotonic()

    # --- building the list -------------------------------------------------------------------

    def plan(self, *keys: str) -> None:
        """Add pending steps (those not listed yet), in order, so the client sees what is next."""
        with self._lock:
            known = {s['key'] for s in self._steps}
            for key in keys:
                if key not in known:
                    self._steps.append(_new_step(key))
        self._emit(force=True)

    def step(self, key: str, detail: str | None = None) -> None:
        """Finish the running step and start `key` (added after the last started step if new)."""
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
            s.update(status=RUNNING, detail=detail, fraction=None, _t=now)
        self._emit(force=True)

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
        """Detail and fraction of the running step (throttled)."""
        with self._lock:
            s = self._running()
            if s is None:
                return
            if detail is not None:
                s['detail'] = detail
            s['fraction'] = None if fraction is None else max(0.0, min(1.0, float(fraction)))
        self._emit()

    def sub(self) -> ProgressFn:
        """A `ProgressFn` that reports inside the running step."""
        return lambda detail=None, fraction=None: self.update(detail, fraction)

    # --- end ---------------------------------------------------------------------------------

    def done(self) -> None:
        now = time.monotonic()
        with self._lock:
            self._finish_running(now, DONE)
            for s in self._steps:
                if s['status'] == PENDING:
                    s['status'] = SKIPPED
            self.status = DONE
        self._emit(force=True)

    def fail(self, message: str) -> None:
        now = time.monotonic()
        with self._lock:
            self._finish_running(now, FAILED)
            self.status = FAILED
            self.error = message
        self._emit(force=True)

    # --- reading -----------------------------------------------------------------------------

    def snapshot(self) -> dict:
        now = time.monotonic()
        with self._lock:
            steps = []
            for s in self._steps:
                out = {k: v for k, v in s.items() if not k.startswith('_')}
                if s['status'] == RUNNING:
                    out['ms'] = round((now - s['_t']) * 1000)
                steps.append(out)
            return {
                'project_id': self.project_id,
                'name': self.name,
                'kind': self.kind,
                'status': self.status,
                'error': self.error,
                'result': self.result,
                'ms': round((now - self._started) * 1000),
                'steps': steps,
            }

    # --- internals ---------------------------------------------------------------------------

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
            return
        self._last_emit = now
        try:
            self._on_change(self.snapshot())
        except Exception:
            import logging
            logging.exception('load progress callback failed')


def _new_step(key: str) -> dict:
    return {'key': key, 'status': PENDING, 'detail': None, 'fraction': None, 'ms': None, '_t': 0.0}
