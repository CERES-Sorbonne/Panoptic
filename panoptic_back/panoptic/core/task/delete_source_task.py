"""Removes a file source and the contents that have files only in it.

The contents are deleted in batches, one commit each, all in one undo group with the source delete.
The task cannot be stopped once running: stopping half way would leave the source with some of its
contents already hidden."""
from panoptic.core.project import data_queries
from panoptic.core.project.project_data import UI
from panoptic.core.project.write_group import write_group
from panoptic.core.task.task import Task
from panoptic.panoptic_databases.data.table_ids import CONTENTS
from panoptic.panoptic_databases.data.writer import Delete

BATCH_SIZE = 5_000


class DeleteSourceTask(Task):
    def __init__(self, project, source: dict):
        super().__init__()
        self.name = 'Delete source'
        self._project = project
        self.source = source

    def start(self):
        project = self._project
        source_id = self.source['id']
        self.set_step('Finding images')
        with project.data.reader() as reader:
            contents = data_queries.contents_only_in_sources(reader.conn, [source_id])
        self.set_total(len(contents) + 1)
        if contents:
            self.set_step('Deleting images')
        author = self.job.user_id
        with write_group(author=author):
            for start in range(0, len(contents), BATCH_SIZE):
                batch = contents[start:start + BATCH_SIZE]
                project.data.commit(UI, [Delete(CONTENTS, i) for i in batch], author=author)
                self.advance(len(batch))
            self.set_step('Deleting source')
            project.user_commit({'delete': {'sources': [source_id]}}, author)
            self.advance(1)
