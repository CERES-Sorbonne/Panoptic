import logging
import time
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed

from panoptic.core.file_source.base import FileSourceReader, FolderNode, Imported, ScanError, import_folders, write_files
from panoptic.core.project import data_queries
from panoptic.core.project.write_group import write_group
from panoptic.core.task.task import Task, TaskCancelled
from panoptic.panoptic_databases.project.writer import Writer as ProjectWriter

logger = logging.getLogger(__name__)

WRITE_BATCH = 200


class ImportSourceTask(Task):
    """Imports the images of a source, or scans it again: the new files are added, and those not found any more are
    flagged as missing, never deleted. The commits are one group, out of the undo of the user.

    Only a scan of what was already imported is recorded in project.db. A file deleted in Panoptic is left out."""

    def __init__(self, project, reader: FileSourceReader):
        super().__init__()
        self.name = f'Import {reader.dtype}'
        self._project = project
        self._reader = reader
        self._scan: int | None = None
        reader.is_cancelled = self._cancel_event.is_set
        self._tell_source(reader.known_source())

    def start(self):
        with self._project.data.reader() as reader:
            last = max(data_queries.known(reader.conn, 'contents'), default=0)
        source_id = self._reader.known_source()   # an import queued before this one may have made it
        self._tell_source(source_id)
        root_folder_id = None
        try:
            if source_id is not None:
                with self._project.conns.project() as conn:
                    self._scan = ProjectWriter(conn).start_scan(source_id)
            with write_group(author=self.job.user_id, undoable=False):
                root_folder_id = self._import()
        except TaskCancelled:
            self._scan_failed('stopped')
            raise
        except BaseException as e:
            self._scan_failed(str(e) or type(e).__name__)
            raise
        finally:
            self._reader.close()
        self._project.plugin_host.trigger_import_complete(root_folder_id)
        self._project.plugin_host.trigger_new_contents(last)

    def _tell_source(self, source_id: int | None) -> None:
        """Tell the clients the source this import is of."""
        self.source = {'id': source_id, 'dtype': self._reader.dtype, 'root': self._reader.root}
        self._notify()

    def _scan_failed(self, error: str) -> None:
        if self._scan is not None:
            with self._project.conns.project() as conn:
                ProjectWriter(conn).fail_scan(self._scan, error)
            self._scan = None

    def _import(self) -> int | None:
        started = time.monotonic()
        reader = self._reader
        self.set_step('Scanning folder structure')
        try:
            nodes, items = reader.scan()
        except ScanError as e:
            self.state.detail = str(e)
            raise
        if self.is_cancelled():   # an unfinished scan says nothing of what is missing
            raise TaskCancelled()
        source_id = reader.ensure_source()
        self._tell_source(source_id)
        folder_of = import_folders(self._project, source_id, nodes)
        read = {folder_of[n.path] for n in nodes if n.path in folder_of and not n.unread}

        with self._project.data.reader() as data:
            folders = {f['id']: f for f in data.folders().values() if f['source_id'] == source_id}
            root_id = folder_of.get(reader.root)
            scanned = self._scanned(folders, nodes, folder_of, root_id, read)
            known = {(f['folder_id'], f['name']): f['id'] for f in data.files(folder_ids=scanned | read)}
            deleted = data_queries.deleted_files(data.conn, read)
        pending, left_out, found = [], 0, []
        for item in items:
            place = (folder_of.get(item.folder_path), item.name)
            if place[0] is None or place in deleted:
                left_out += 1
            elif place in known:
                found.append(known[place])
            else:
                pending.append((place[0], item))
                known[place] = 0   # listed twice
        seen = set(found)
        missing = [i for place, i in known.items() if i and place[0] in scanned and i not in seen]
        unreadable, failed = self._import_items(pending)
        if self.is_cancelled():
            raise TaskCancelled()

        unread = sum(n.unread for n in nodes)
        if self._scan is not None:
            with self._project.conns.project() as conn:
                ProjectWriter(conn).finish_scan(self._scan, missing, found, {
                    'new': len(pending) - failed, 'missing': len(missing), 'failed': failed,
                    'unreadable': len(unreadable), 'left_out': left_out, 'unread_folders': unread})
            self._scan = None
        logger.info('import of %s: %d new files, %d failed, %d missing, %.1f s', reader.root, len(pending) - failed,
                    failed, len(missing), time.monotonic() - started)
        self._report(unreadable, unread, left_out)
        return root_id

    def _scanned(self, folders: dict[int, dict], nodes: list[FolderNode], folder_of: dict[str, int],
                 root_id: int | None, read: set[int]) -> set[int]:
        """The known folders this scan speaks of: those under its root, without what could not be read. An unread folder the
        project does not know may be one it has under another name (`exact_names`): any one its parent holds and nothing read."""
        children = defaultdict(list)
        for f in folders.values():
            children[f['parent']].append(f['id'])

        def subtree(folder_id: int | None) -> set[int]:
            out, todo = set(), [folder_id] if folder_id in folders else []
            while todo:
                i = todo.pop()
                if i not in out:
                    out.add(i)
                    todo += children[i]
            return out

        scanned = subtree(root_id)
        for node in nodes:
            if node.unread:
                folder_id = folder_of.get(node.path)
                if folder_id is None and not self._reader.exact_names:
                    scanned -= subtree(folder_of.get(node.parent_path)) - read
                scanned -= subtree(folder_id)
        return scanned

    def _import_items(self, pending: list) -> tuple[list[str], int]:
        """Read and write the new files: the names of those whose image cannot be decoded, which are imported, and
        the number of those that could not be read at all."""
        reader = self._reader
        self.state.total = len(pending)
        self.set_step('Importing files')
        self.set_workers(reader.max_workers)
        self.restart_clock()   # the rate and remaining time count the import, not the scan
        unreadable, failed = [], 0
        batch: list[Imported] = []
        pool_of = ProcessPoolExecutor if reader.executor == 'process' else ThreadPoolExecutor
        with pool_of(max_workers=reader.max_workers) as pool:
            futures = {pool.submit(reader.worker_fn, *reader.worker_args(item)): (folder_id, item)
                       for folder_id, item in pending}
            for future in as_completed(futures):
                if self.is_cancelled():
                    pool.shutdown(wait=False, cancel_futures=True)   # else the block waits for every one
                    break
                folder_id, item = futures.pop(future)   # a kept future holds its images until the end
                try:
                    image = future.result()
                except Exception as e:
                    logger.error('%s: %s', item.name, e)
                    image = None
                if image is None:
                    failed += 1
                else:
                    if image.error:
                        unreadable.append(item.name)
                        logger.error('Unreadable image %s in %s: %s', item.name, item.folder_path, image.error)
                    batch.append(Imported(folder_id, item.name, image))
                    if len(batch) >= WRITE_BATCH:
                        write_files(self._project, batch)
                        batch.clear()
                self.state.failed = failed + len(unreadable)
                self.state.done += 1
                self._notify()
        if batch:
            write_files(self._project, batch)
        return unreadable, failed

    def _report(self, unreadable: list[str], unread: int, left_out: int) -> None:
        """What went wrong, in the detail line of the finished task."""
        lines = []
        if unreadable:
            names = ', '.join(unreadable[:3]) + (', …' if len(unreadable) > 3 else '')
            lines.append(f'{len(unreadable)} unreadable images: {names}')
        if unread:
            lines.append(f'{unread} folders could not be read')
        if left_out:
            lines.append(f'{left_out} files left out: deleted in Panoptic ("Erase deleted data" lets them be '
                         'imported again)')
        if lines:
            self.state.detail = '; '.join(lines)
            self._notify()
