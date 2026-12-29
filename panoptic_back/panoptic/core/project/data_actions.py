"""The data actions of Settings › Data: one at a time per project (`exclusive='data'`), each an
action of the project's panel (`data.<kind>`)."""
from __future__ import annotations

from typing import TYPE_CHECKING, Callable

from panoptic.core.actions.results import Maintenance
from panoptic.core.databases.datadb.integrity import check_integrity
from panoptic.models.action_models import ActionContext

if TYPE_CHECKING:
    from panoptic.core.project.project import Project


class DataActions:
    def __init__(self, project: Project):
        self._project = project

    def action(self, kind: str) -> Callable[..., Maintenance]:
        """The function the panel runs for `kind`."""
        return getattr(self, f'_{kind}')

    # --- the work ------------------------------------------------------------------------------

    def _compact(self, ctx: ActionContext, commit_id: int) -> Maintenance:
        """Fold every commit up to `commit_id` in the project as it is: they can no longer be
        undone. Not undoable."""
        ctx.progress.step('compact')
        self._project.data.require_commit(commit_id)
        return Maintenance(count=self._project.compact(commit_id) or 0)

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
