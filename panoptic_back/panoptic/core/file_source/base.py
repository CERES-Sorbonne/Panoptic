"""A source and what an import writes of it: its folders, its files and their contents."""
import logging
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass
from typing import Any, Callable

from panoptic.core.file_source.processing import Processed
from panoptic.core.project import data_queries
from panoptic.core.project.project_data import IMPORT, SYSTEM
from panoptic.panoptic_databases.data import codec
from panoptic.panoptic_databases.data.table_ids import CONTENTS, FILES, FOLDERS, KIND_IMAGE
from panoptic.panoptic_databases.data.writer import Create, Restore, Value, hash_states

logger = logging.getLogger(__name__)

#: the built-in properties an import writes, by field of `Processed`
_BUILT_IN = {'format': 16, 'width': 17, 'height': 18, 'size': 20}


class ScanError(Exception):
    """The source could not be read: the import fails with this message, and nothing is flagged as missing."""
    action_error_name = 'SourceUnreadable'   # shown to the user (`TaskManager._run`)


class RootMissing(ScanError):
    """The root folder is not there: deleted, moved, or its disk is unplugged."""
    action_error_name = 'SourceMissing'


@dataclass
class FolderNode:
    path: str
    name: str
    parent_path: str | None
    #: the folder is there but could not be read: never created, and nothing under it is missing
    unread: bool = False


@dataclass
class ItemRef:
    """An image to import: its folder, its name, and what the worker of the reader needs to get its bytes."""
    folder_path: str
    name: str
    fetch: Any


class FileSourceReader(ABC):
    """Reads the tree and the bytes of one source. A new type of source is a new reader."""

    dtype: str
    executor: str = 'thread'   # 'thread' (waits for the network) or 'process' (computes)
    max_workers: int = 4
    worker_fn: Callable        # of a module, for the executor: worker_fn(*args) -> Processed | None
    #: False when an unread folder may go by another name than the one the project has for it
    exact_names: bool = True

    def __init__(self, project, root: str):
        self.project = project
        self.root = root
        self.types = [t for t in project.media.types.values() if t.at_import]
        self.is_cancelled: Callable[[], bool] = lambda: False   # set by the import

    @abstractmethod
    def known_source(self) -> int | None:
        """The source that already holds this root, None when there is none."""

    @abstractmethod
    def ensure_source(self) -> int:
        """The source of this root, made when there is none. Called after the scan."""

    @abstractmethod
    def scan(self) -> tuple[list[FolderNode], list[ItemRef]]:
        """The folders, parents first, and the images under the root. Writes nothing. Raises `ScanError` when the
        root cannot be read; a folder below that cannot is given as `unread`."""

    @abstractmethod
    def worker_args(self, item: ItemRef) -> tuple:
        ...

    def close(self) -> None:
        """Release what the reader holds open."""


def is_under(path: str, root: str) -> bool:
    """`path` is `root` or inside it (normalized local paths)."""
    return path == root or path.startswith(root.rstrip(os.sep) + os.sep)


# --- Folders

def import_folders(project, source_id: int, nodes: list[FolderNode]) -> dict[str, int]:
    """Make the folders of a scan that are new. Returns the folder of each path; a folder deleted in Panoptic
    is left out, with all it holds: its place is taken until it is erased.

    A folder is known by its parent and its name. The first node is the root folder of the source. Folders of one
    parent with the same name (labels of IIIF) take `name`, `name (2)`…, in the order of the scan."""
    with project.data.reader() as reader:
        known = {(f['parent'], f['name'] if f['parent'] is not None else ''): f['id']
                 for f in reader.folders().values() if f['source_id'] == source_id}
        deleted = {(parent, name if parent is not None else '')
                   for parent, name in data_queries.deleted_folders(reader.conn, source_id)}
    out: dict[str, int] = {}
    new: list[tuple[FolderNode, int | None, str]] = []
    seen: dict[tuple[str | None, str], int] = {}
    fresh: dict[str, tuple[str | None, str]] = {}   # path -> parent path and name, for the new ones
    for i, node in enumerate(nodes):
        if node.path in out or node.path in fresh:
            continue
        if i > 0 and node.parent_path not in out and node.parent_path not in fresh:
            continue   # its parent was left out
        n = seen[node.parent_path, node.name] = seen.get((node.parent_path, node.name), 0) + 1
        name = '' if i == 0 else node.name if n == 1 else f'{node.name} ({n})'
        parent = None if i == 0 else out.get(node.parent_path)
        if i == 0 or parent is not None:
            if (parent, name) in known:
                out[node.path] = known[parent, name]
                continue
            if (parent, name) in deleted:
                continue
        if not node.unread:
            fresh[node.path] = (None if i == 0 else node.parent_path, node.name if i == 0 else name)
    if fresh:
        ids = dict(zip(fresh, project.data.reserve('folders', len(fresh))))
        out.update(ids)
        project.data.commit(IMPORT, [
            Create(FOLDERS, ids[path], {'source_id': source_id, 'name': name,
                                        'parent': None if parent is None else out[parent]})
            for path, (parent, name) in fresh.items()])
    return out


# --- Files and contents

@dataclass
class Imported:
    folder_id: int
    name: str
    image: Processed


def write_files(project, batch: list[Imported]) -> None:
    """Write files, their contents and the images of those. A content is made once whatever its files, and a
    deleted one comes back. No instance is made: they come from a CSV, a plugin or the user."""
    hashes = {f.image.sha1: codec.hash_from_hex(f.image.sha1) for f in batch}
    with project.conns.data() as conn:
        states = hash_states(conn, hashes.values())
    unknown = [h for h in hashes.values() if h not in states]
    made = project.data.register_contents(unknown) if unknown else {}
    content = {sha1: made[h] if h in made else states[h][0] for sha1, h in hashes.items()}
    changes: list = [Restore(CONTENTS, content_id) for content_id, deleted in states.values() if deleted]
    changes += [Create(CONTENTS, i, {'kind': KIND_IMAGE, 'hash': h}) for h, i in made.items()]
    ids = project.data.reserve('files', len(batch))
    changes += [Create(FILES, i, {'folder_id': f.folder_id, 'content_id': content[f.image.sha1], 'name': f.name,
                                  'created_at': f.image.created_at}) for i, f in zip(ids, batch)]
    project.data.commit(IMPORT, changes)

    first = {f.image.sha1: f.image for f in reversed(batch)}
    new = {content[sha1]: image for sha1, image in first.items() if hashes[sha1] in made}
    facts = [Value(pid, content_id, getattr(image, field)) for content_id, image in new.items()
             for field, pid in _BUILT_IN.items() if getattr(image, field) is not None]
    if facts:
        project.data.commit(SYSTEM, facts)
    images = {content[sha1]: image.images for sha1, image in first.items() if image.images}
    project.media.put_images([s for i, r in images.items() for s in r.small_images(i)],
                             [l for i, r in images.items() for l in r.large_images(i)])
