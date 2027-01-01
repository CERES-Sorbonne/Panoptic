"""Removes a file source and the contents that have files only in it, for good by default.

The contents are soft-deleted in batches, one commit each, all in one undo group with the source
delete; the batches are coalesced into one change notification because the intermediate commits
only keep each transaction small. Then the source, its folders/files and those contents are purged
for good from data.db and the other files, which asks clients to reload. The pending purge is
recorded in project.db before the commits, so a crash can finish it at the next open. The task
cannot be stopped once running: stopping half way would leave the source with some of its contents
already hidden.

`purge=False` keeps the old soft delete only: it stays undoable and nothing is erased."""
from panoptic.core.project import data_queries
from panoptic.core.project.project_data import UI
from panoptic.core.project.write_group import write_group
from panoptic.core.task.task import Task
from panoptic.panoptic_databases.data.table_ids import CONTENTS
from panoptic.panoptic_databases.data.writer import Delete

BATCH_SIZE = 5_000


class DeleteSourceTask(Task):
    def __init__(self, project, source: dict, purge: bool = True):
        super().__init__()
        self.name = 'Delete source'
        self._project = project
        self.source = source
        self.purge = purge

    def start(self):
        project = self._project
        source_id = self.source['id']
        self.set_step('Finding images')
        with project.data.reader() as reader:
            contents = data_queries.contents_only_in_sources(reader.conn, [source_id])
        self.set_total(len(contents) + 1 + (1 if self.purge else 0))
        if contents:
            self.set_step('Deleting images')
        author = self.job.user_id
        if self.purge:
            project.erasure.set_purge_pending(source_id, contents)
        with project.data.coalesce_changes(), write_group(author=author):
            for start in range(0, len(contents), BATCH_SIZE):
                batch = contents[start:start + BATCH_SIZE]
                project.data.commit(UI, [Delete(CONTENTS, i) for i in batch], author=author)
                self.advance(len(batch))
            self.set_step('Deleting source')
            project.user_commit({'delete': {'sources': [source_id]}}, author)
            self.advance(1)
        if self.purge:
            self.set_step('Erasing source')
            project.erasure.purge_source(source_id, contents)
            self.advance(1)
