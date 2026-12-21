import logging
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor, as_completed

from panoptic.core.file_source.base import FileSourceReader, import_folder_tree, write_batch
from panoptic.core.project.write_group import write_group
from panoptic.core.task.task import Task

logger = logging.getLogger('ImportSourceTask')

WRITE_BATCH = 60


class ImportSourceTask(Task):
    """Imports a FileSourceReader's tree: scan -> fetch+process (parallel) -> write.

    Source-specific behavior (filesystem walk vs IIIF manifest traversal, local read
    vs HTTP download) lives entirely in the reader; this task just drives it.
    """

    def __init__(self, project, reader: FileSourceReader, commit_source: str):
        super().__init__()
        self.name = f'Import {reader.dtype}'
        self._project = project
        self._reader = reader
        self._commit_source = commit_source
        # Only meaningful to readers whose scan() can take a while (e.g. IIIF
        # traversing a large collection) — local's os.walk doesn't check it.
        reader.is_cancelled = self._cancel_event.is_set

    def start(self):
        # every commit of one import (source, folders, file batches, removals, sync
        # status) is one undoable group; plugins hear about it after the group is closed
        before = self._project.max_content_id()
        with write_group():
            root_folder_id = self._import()
        self._project._trigger_import_complete(root_folder_id)
        self._project._trigger_new_files(before)

    def _import(self) -> int | None:
        t0 = time.monotonic()
        reader = self._reader

        self.set_step('Scanning folder structure')
        fs_id = reader.ensure_source()

        # Resync support: if this root was already imported, capture its previous
        # folder/file tree before rescanning (missing ones included: a path or folder found
        # again is matched to its row, never created twice), to reconcile below.
        # Scoped to reader.root's subtree (not the whole file source): a local import of a
        # folder inside a source's root reuses that source. Folder paths are computed
        # from the source's root_url and the folder names.
        pre_existing_folders = self._project.get_folders(source_id=fs_id)
        root_folder = next((f for f in pre_existing_folders if f.path == reader.root), None)
        old_folder_ids: set[int] = set()
        if root_folder is not None:
            children_by_parent: dict[int, list[int]] = {}
            for f in pre_existing_folders:
                if f.parent is not None:
                    children_by_parent.setdefault(f.parent, []).append(f.id)
            frontier = [root_folder.id]
            old_folder_ids.add(root_folder.id)
            while frontier:
                frontier = [c for p in frontier for c in children_by_parent.get(p, []) if c not in old_folder_ids]
                old_folder_ids.update(frontier)

        old_files_by_key = {
            (f.folder_id, f.name): f.id
            for f in self._project.get_files(folder_id=list(old_folder_ids))
            if f.name and f.folder_id is not None
        } if old_folder_ids else {}

        folder_nodes, items = reader.scan()

        tree_report: dict = {}
        path_to_folder_id = import_folder_tree(self._project, fs_id, folder_nodes, self._commit_source,
                                               report=tree_report)

        pending = []
        for item in items:
            folder_id = path_to_folder_id.get(item.folder_path)
            if folder_id is None or (folder_id, item.name) in old_files_by_key:
                continue
            pending.append((folder_id, item))
        # a file deleted in Panoptic keeps its place for good (only undo or redo brings it
        # back, erasing it frees the place): left out
        _, held = self._project.held_locations(files=[(f, item.name) for f, item in pending])
        if held:
            pending = [(f, item) for f, item in pending if (f, item.name) not in held]
            logger.warning('Import: %d files left out: deleted in Panoptic (undo or redo brings '
                           'them back; erasing them frees the place)', len(held))
        dead_pictures = 0   # files left out because their picture is dead (`write_batch`)

        # a resync marks what it no longer finds missing (`status = 1`), never deletes it: a
        # delete could only be undone, never scanned again (a moved file, an unplugged disk).
        # What it finds again is present (`status = 0`). `removed_files` (the front's
        # `removed_count`) counts the files marked missing.
        removed_files = 0
        if old_folder_ids:
            self.set_step('Reconciling removed files')
            current_folder_ids = {path_to_folder_id[n.path] for n in folder_nodes if n.path in path_to_folder_id}
            missing_folder_ids = old_folder_ids - current_folder_ids
            seen_now = {(path_to_folder_id.get(item.folder_path), item.name) for item in items}
            missing_file_ids = [fid for key, fid in old_files_by_key.items()
                                if key not in seen_now or key[0] in missing_folder_ids]
            removed_files = len(missing_file_ids)
            present = {fid for key, fid in old_files_by_key.items() if key in seen_now}
            self._project.observe(
                files={**{fid: {'status': 1} for fid in missing_file_ids},
                       **{fid: {'status': 0} for fid in present}},
                folders={**{fid: {'status': 1} for fid in missing_folder_ids},
                         **{fid: {'status': 0} for fid in old_folder_ids & current_folder_ids}})

        self.state.total = len(pending)
        self.set_step('Importing files')
        self.set_workers(reader.max_workers)
        self.restart_clock()   # the rate and remaining time count the import, not the scan

        executor_cls = ProcessPoolExecutor if reader.executor == 'process' else ThreadPoolExecutor
        batch: list[dict] = []

        with executor_cls(max_workers=reader.max_workers) as pool:
            futures = {
                pool.submit(reader.worker_fn, *reader.worker_args(item)): (folder_id, item)
                for folder_id, item in pending
            }
            for future in as_completed(futures):
                if self._cancel_event.is_set():
                    # Drop the items not started yet, or leaving the `with` block
                    # would wait for every one of them.
                    pool.shutdown(wait=False, cancel_futures=True)
                    break

                # pop: a kept future holds its rendered thumbnails until the import ends
                folder_id, item = futures.pop(future)
                result = None
                try:
                    result = future.result()
                except Exception as e:
                    logger.error('Worker failed: %s', e)

                if result:
                    result['folder_id'] = folder_id
                    result['name'] = item.name
                    batch.append(result)
                    if len(batch) >= WRITE_BATCH:
                        dead_pictures += write_batch(self._project, batch, self._commit_source)
                        batch.clear()
                else:
                    self.state.failed += 1

                self.state.done += 1
                self._notify()

        if batch:
            dead_pictures += write_batch(self._project, batch, self._commit_source)
        if dead_pictures:
            logger.warning('Import: %d files left out: their picture was deleted in Panoptic',
                           dead_pictures)

        elapsed = time.monotonic() - t0
        rate = self.state.done / elapsed if elapsed > 0 else 0
        logger.info('Import done: %s items in %.1fs (%.1f/s, %s failed, %s removed)',
                     self.state.done, elapsed, rate, self.state.failed, removed_files)

        reader.on_import_complete(fs_id, self.state.done, self.state.failed, self.state.total, removed_files,
                                  skipped=len(held) + dead_pictures)

        # Plugins run their own follow-up compute tasks (e.g. vector computation) scoped to
        # this import's root folder subtree (the scan's root node; for IIIF its id may not be
        # the entry URL itself).
        root_folder_id = path_to_folder_id.get(reader.root)
        if root_folder_id is None:
            scan_root = next((n for n in folder_nodes if not n.parent_path), None)
            root_folder_id = path_to_folder_id.get(scan_root.path) if scan_root else None
        return root_folder_id

    def on_last(self) -> None:
        from panoptic.core.task.generate_atlas_task import GenerateAtlasTask
        self._project.add_task(GenerateAtlasTask(self._project))
