"""Background integrity check of data.db after an open that found no clean-close stamp
(the last session crashed or was killed). Silent when the file is sound; a notification
when it is not."""
import logging

from panoptic.core.databases.datadb.integrity import check_integrity
from panoptic.core.task.task import Task

logger = logging.getLogger(__name__)

#: progress steps of the task (the bar counts per mille)
STEPS = 1000


class IntegrityCheckTask(Task):
    def __init__(self, project):
        super().__init__()
        self.project = project
        self.name = 'Check data file'

    def start(self):
        self.set_total(STEPS)
        with self.project.conns.data_readonly() as conn:
            def report(table, fraction):
                self.set_step('Checking', table)
                target = int((fraction or 0) * STEPS)
                if target > self.state.done:
                    self.advance(target - self.state.done)
            problems = check_integrity(conn, report, cancelled=self.is_cancelled)
        if self.is_cancelled():
            return
        self.project.integrity_checked(problems)
