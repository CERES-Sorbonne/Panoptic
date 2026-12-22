import logging
import os
from datetime import datetime

from panoptic.core.file_source.base import FileSourceReader, FolderNode, ItemRef, RootMissing, ScanError
from panoptic.core.file_source.processing import IMAGE_EXTENSIONS, ImageTypeSpec, process_bytes

logger = logging.getLogger('LocalFileSourceReader')


def _process_local_item(path: str, image_types: list[ImageTypeSpec]) -> dict | None:
    """Runs in a worker process (must be picklable, hence module-level)."""
    try:
        with open(path, 'rb') as f:
            raw = f.read()
    except Exception as e:
        logger.error('Cannot read %s: %s', path, e)
        return None

    created_at = datetime.fromtimestamp(os.stat(path).st_mtime)
    result = process_bytes(raw, image_types)
    result['created_at'] = created_at
    return result


class LocalFileSourceReader(FileSourceReader):
    dtype = 'local'
    executor = 'process'
    worker_fn = staticmethod(_process_local_item)

    def __init__(self, project, root: str, image_types: list[ImageTypeSpec] | None = None):
        super().__init__(project, os.path.normpath(root))
        self.max_workers = min(os.cpu_count() or 4, 10)
        self.image_types = image_types if image_types is not None else [
            (t.id, t.format, t.width, t.height)
            for t in project.get_image_types()
            if t.auto_gen
        ]

    def existing_source_id(self) -> int | None:
        local = {s.id for s in self.project.get_file_sources() if s.dtype == 'local'}
        return next((f.source_id for f in self.project.get_folders()
                     if f.path == self.root and f.source_id in local), None)

    def ensure_source(self) -> int:
        # one local source per import root (an ancestor's source is reused)
        if self.file_source_id is None:
            self.file_source_id = self.project.local_source_for(self.root)
        return self.file_source_id

    def scan(self) -> tuple[list[FolderNode], list[ItemRef]]:
        root = self.root
        self._check_root()
        folder_path_set: set[str] = set()
        unread: set[str] = set()
        items: list[ItemRef] = []

        def on_error(e: OSError):
            if not isinstance(e, FileNotFoundError):   # gone since it was listed: missing
                logger.warning('Cannot read folder %s: %s', e.filename, e.strerror)
                unread.add(e.filename)

        for dirpath, _, filenames in os.walk(root, onerror=on_error):
            if self.is_cancelled():
                break
            current = dirpath
            while len(current) >= len(root):
                folder_path_set.add(current)
                parent = os.path.dirname(current)
                if parent == current:
                    break
                current = parent

            for name in filenames:
                if name.lower().endswith(IMAGE_EXTENSIONS):
                    items.append(ItemRef(
                        folder_path=dirpath,
                        name=name,
                        fetch=os.path.join(dirpath, name),
                    ))

        self._check_root()   # a disk unplugged during the walk looks like empty folders

        folder_nodes = []
        for path in sorted(folder_path_set | unread):
            parent_path = os.path.dirname(path)
            folder_nodes.append(FolderNode(
                path=path,
                name=os.path.basename(path),
                parent_path=parent_path if parent_path != path and parent_path in folder_path_set else None,
                unread=path in unread,
            ))

        return folder_nodes, items

    def _check_root(self) -> None:
        try:
            os.scandir(self.root).close()
        except (FileNotFoundError, NotADirectoryError) as e:
            raise RootMissing(f'Folder not found: {self.root}') from e
        except OSError as e:
            raise ScanError(f'Cannot read folder {self.root}: {e.strerror or e}') from e

    def worker_args(self, item: ItemRef) -> tuple:
        return (item.fetch, self.image_types)

    def fetch_bytes(self, ref: str) -> bytes:
        with open(ref, 'rb') as f:
            return f.read()
