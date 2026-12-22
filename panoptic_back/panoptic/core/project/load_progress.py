"""Steps of one project open or close, sent to the clients while they run.

A `LoadProgress` is a `ProgressReporter` whose every change calls `on_change(snapshot)`. Code that
does the work takes a `ProgressFn`: `progress(detail, fraction)`, both optional.
`LoadProgress.sub()` gives one.
"""
from typing import Callable

from panoptic.core.actions.progress import CANCELLED, FAILED, ProgressFn, ProgressReporter

__all__ = ['LoadProgress', 'ProgressFn', 'no_progress']

#: what the clients read of a step
_STEP_KEYS = ('key', 'status', 'detail', 'fraction', 'ms')


def no_progress(detail=None, fraction=None) -> None:
    pass


class LoadProgress(ProgressReporter):
    def __init__(self, project_id: str, name: str | None = None,
                 on_change: Callable[[dict], None] | None = None, kind: str = 'open'):
        super().__init__(None if on_change is None else lambda: on_change(self.snapshot()))
        self.project_id = project_id
        self.name = name
        self.kind = kind            # 'open' or 'close'

    def snapshot(self) -> dict:
        return progress_snapshot(self, self.project_id, self.kind, self.name)


def progress_snapshot(progress: ProgressReporter, project_id: str, kind: str,
                      name: str | None = None, result: dict | None = None) -> dict:
    """The state of a reporter as the open, close, data action and dendro screens read it.
    They know no cancelled state: it shows as failed, with the error `cancelled`."""
    cancelled = progress.status == CANCELLED

    def step(s: dict) -> dict:
        s = {k: s[k] for k in _STEP_KEYS}
        return {**s, 'status': FAILED} if s['status'] == CANCELLED else s

    return {
        'project_id': project_id,
        'name': name,
        'kind': kind,
        'status': FAILED if cancelled else progress.status,
        'error': 'cancelled' if cancelled else progress.error,
        'result': result,
        'ms': progress.ms,
        'steps': [step(s) for s in progress.steps()],
    }
