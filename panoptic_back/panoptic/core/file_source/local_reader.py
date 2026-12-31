import logging
import os

from panoptic.core.file_source.base import FileSourceReader, FolderNode, ItemRef, RootMissing, ScanError, is_under
from panoptic.core.file_source.processing import IMAGE_EXTENSIONS, Processed, process_bytes
from panoptic.core.project.project_data import IMPORT
from panoptic.panoptic_databases.data.table_ids import FILE_SOURCES
from panoptic.panoptic_databases.data.writer import Create
from panoptic.panoptic_databases.media.reader import LargeType

logger = logging.getLogger(__name__)


def _process(path: str, types: list[LargeType]) -> Processed | None:
    """Runs in a worker process."""
    try:
        with open(path, 'rb') as f:
            raw = f.read()
        modified = os.stat(path).st_mtime
    except OSError as e:
        logger.error('Cannot read %s: %s', path, e)
        return None
    out = process_bytes(raw, types)
    out.created_at = round(modified * 1000)
    return out


class LocalFileSourceReader(FileSourceReader):
    """A folder of this computer. A folder inside the root of a source belongs to that source; otherwise it is the
    root of a new one."""

    dtype = 'local'
    executor = 'process'
    worker_fn = staticmethod(_process)

    def __init__(self, project, root: str):
        super().__init__(project, os.path.normpath(root))
        self.max_workers = min(os.cpu_count() or 4, 10)

    def _sources(self) -> dict[int, str]:
        with self.project.data.reader() as reader:
            return {s['id']: os.path.normpath(s['root_url']) for s in reader.file_sources().values()
                    if s['dtype'] == 'local'}

    def known_source(self) -> int | None:
        """The one with the closest root above this folder."""
        owners = {i: root for i, root in self._sources().items() if is_under(self.root, root)}
        return max(owners, key=lambda i: len(owners[i])) if owners else None

    def ensure_source(self) -> int:
        source_id = self.known_source()
        if source_id is None:
            source_id, = self.project.data.reserve('file_sources', 1)
            self.project.data.commit(IMPORT, [Create(FILE_SOURCES, source_id, {
                'dtype': 'local', 'name': os.path.basename(self.root) or self.root, 'root_url': self.root})])
        return source_id

    def scan(self) -> tuple[list[FolderNode], list[ItemRef]]:
        self._check_root()
        sources = self._sources()
        source_root = sources.get(self.known_source(), self.root)
        others = {r for r in sources.values() if r != source_root and is_under(r, source_root)}   # they have their own
        unread: set[str] = set()
        paths: list[str] = []
        items: list[ItemRef] = []

        def on_error(e: OSError):
            if not isinstance(e, FileNotFoundError):   # gone since it was listed: missing
                logger.warning('Cannot read folder %s: %s', e.filename, e.strerror)
                unread.add(e.filename)

        for folder, subfolders, names in os.walk(self.root, onerror=on_error):
            if self.is_cancelled():
                break
            subfolders[:] = sorted(d for d in subfolders if os.path.join(folder, d) not in others)
            paths.append(folder)
            items += [ItemRef(folder, name, os.path.join(folder, name)) for name in sorted(names)
                      if name.lower().endswith(IMAGE_EXTENSIONS)]
        self._check_root()   # a disk unplugged during the walk looks like empty folders

        # the folders between the root of the source and this one
        above, path = [], self.root
        while path != source_root:
            path = os.path.dirname(path)
            above.append(path)
        nodes = [FolderNode(p, os.path.basename(p) or p, None if p == source_root else os.path.dirname(p),
                            unread=p in unread)
                 for p in sorted({*above, *paths, *unread}, key=lambda p: p.split(os.sep))]
        nodes.sort(key=lambda n: n.path != source_root)
        return nodes, items

    def _check_root(self) -> None:
        try:
            os.scandir(self.root).close()
        except (FileNotFoundError, NotADirectoryError) as e:
            raise RootMissing(f'Folder not found: {self.root}') from e
        except OSError as e:
            raise ScanError(f'Cannot read folder {self.root}: {e.strerror or e}') from e

    def worker_args(self, item: ItemRef) -> tuple:
        return item.fetch, self.types
