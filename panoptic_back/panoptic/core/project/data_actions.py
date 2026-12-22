"""The data actions of Settings › Data: one at a time per project (`exclusive='data'`), each an
action of the project's panel (`data.<kind>`)."""
from __future__ import annotations

from typing import TYPE_CHECKING, Callable

from panoptic.core.actions.action_job import current_job
from panoptic.core.actions.progress import ProgressReporter
from panoptic.core.actions.results import Maintenance
from panoptic.core.databases.datadb.integrity import check_integrity
from panoptic.core.project.load_progress import progress_snapshot
from panoptic.models.action_models import ActionContext

if TYPE_CHECKING:
    from panoptic.core.actions.action_job import ActionJob
    from panoptic.core.project.project import Project


class DataActionRun:
    """One run of a data action, as `/data/action_progress` shows it."""

    def __init__(self, folder: str, kind: str, job: ActionJob):
        self._folder = folder
        self._kind = kind
        self._progress: ProgressReporter = job.job.progress
        self.result: dict | None = None

    @property
    def status(self) -> str:
        """running, done, failed or cancelled."""
        return self._progress.status

    def snapshot(self) -> dict:
        return progress_snapshot(self._progress, self._folder, self._kind,
                                 result=self.result if self.status == 'done' else None)


class DataActions:
    def __init__(self, project: Project):
        self._project = project
        self.last: DataActionRun | None = None   # the last data action

    def run(self, kind: str, author: str = None) -> dict:
        """Run the data action `kind` (`deleteAll`, `eraseDeleted`, `vacuum`, `integrity`,
        `exportMedia`) to its end. Returns `{'count', 'reload'}` and what the kind adds. Raises
        `ActionBusy` while another one runs."""
        if f'data.{kind}' not in self._project.actions.actions:
            raise ValueError(f'unknown data action {kind}')
        return _as_dict(self._project.actions.run(f'data.{kind}', user_id=author).result)

    def action(self, kind: str) -> Callable[[ActionContext], Maintenance]:
        """The function the panel runs for `kind`."""
        work = getattr(self, f'_{kind}')

        def fn(ctx: ActionContext) -> Maintenance:
            run = self.last = DataActionRun(str(self._project.folder), kind, current_job())
            result = work(ctx)
            run.result = _as_dict(result)
            return result
        fn.__doc__ = work.__doc__
        return fn

    # --- the work ------------------------------------------------------------------------------

    def _deleteAll(self, ctx: ActionContext) -> Maintenance:
        """Delete every instance, in one undoable commit."""
        p = ctx.progress
        p.plan('list', 'delete')
        p.step('list')
        ids = [i.id for i in self._project.get_instances()]
        p.step('delete')
        if ids:
            self._project.delete_instances(ids, author=ctx.user_id)
        return Maintenance(count=len(ids), reload=bool(ids))

    def _eraseDeleted(self, ctx: ActionContext) -> Maintenance:
        """Erase for good everything deleted now. Not undoable."""
        ctx.progress.plan('find', 'erase', 'vacuum', 'media')
        n = self._project.erase_deleted(progress=ctx.progress)
        return Maintenance(count=n, reload=bool(n))

    def _integrity(self, ctx: ActionContext) -> Maintenance:
        """Check data.db."""
        ctx.progress.step('integrity')
        with self._project.conns.data_readonly() as conn:
            problems = check_integrity(conn, ctx.progress.sub())
        self._project.integrity_checked(problems)
        return Maintenance(count=len(problems), details={'problems': problems})

    def _exportMedia(self, ctx: ActionContext) -> Maintenance:
        """Make media.db and vectors.db usable by another project."""
        ctx.progress.step('exportMedia')
        done = self._project.make_media_exportable()
        return Maintenance(count=done['media'] + done['vectors'], details=done)

    def _vacuum(self, ctx: ActionContext) -> Maintenance:
        """Free the disk space held by the rows of deleted tags."""
        ctx.progress.step('vacuum')
        return Maintenance(count=self._project.vacuum()['rows'])


def _as_dict(result: Maintenance) -> dict:
    return {'count': result.count, 'reload': result.reload, **result.details}
