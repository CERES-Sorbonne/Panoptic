from contextlib import closing

from panoptic.core.importer.importer import Column, Upload
from panoptic.core.task.task import Task


class ImportCsvTask(Task):
    """Writes the values of a CSV file. The progress counts its rows. Stopped, it keeps those already written: the
    import is undone at once, like any other change."""

    def __init__(self, upload: Upload, columns: dict[int, Column], relative: bool, ignore_empty: bool):
        super().__init__()
        self.name = f'Import {upload.name}'
        self._upload = upload
        self._options = columns, relative, ignore_empty

    def start(self):
        self.set_step('Importing values', self._upload.name)
        try:
            with closing(self._upload.write(*self._options)) as parts:
                for done, total, failed in parts:
                    self.state.done, self.state.total, self.state.failed = done, total, failed
                    self._notify()
                    if self.is_cancelled():
                        break
        finally:
            self._upload.delete_file()
