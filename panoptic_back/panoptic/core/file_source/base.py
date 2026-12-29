import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Optional

from panoptic.core.databases.datadb.models import File, FileSource, Folder, UpsertCommit
from panoptic.core.databases.media.models import Image

logger = logging.getLogger(__name__)


class ScanError(Exception):
    """The source could not be read: the import fails with this message, and nothing the project
    knows about the source is counted as removed."""
    action_error_name = 'SourceUnreadable'   # shown to the user (`TaskManager._run`)


class RootMissing(ScanError):
    """The root folder is not there (deleted, moved, disk unplugged): its files are counted
    as removed in the sync status, and stay in the project."""
    action_error_name = 'SourceMissing'


@dataclass
class FolderNode:
    path: str
    name: str
    parent_path: Optional[str]
    # The folder is there but its content could not be read: never created, and what the project
    # knows under it is not counted as removed
    unread: bool = False


@dataclass
class ItemRef:
    """One importable leaf under a source: identity (folder + name) plus an opaque
    payload telling the reader's worker function how to fetch its bytes."""
    folder_path: str
    name: str   # stored verbatim as File.name
    fetch: Any  # passed to the reader's worker_fn via worker_args()


class FileSourceReader(ABC):
    """Reads one FileSource's tree + bytes.

    Local filesystem, IIIF, etc. each implement this so import tasks and the
    /image/raw serve proxy stay source-agnostic — adding a new source type means
    writing one reader, not touching tasks/routes/the data layer.
    """

    dtype: str
    executor: str = 'thread'  # 'thread' (network-bound) or 'process' (CPU-bound)
    max_workers: int = 4
    worker_fn: Callable  # module-level, executor-submittable: worker_fn(*args) -> dict | None
    # False when an unread folder may go by another name than the one the project has for it
    exact_names: bool = True

    def __init__(self, project, root: str):
        self.project = project
        self.root = root  # folder path for local, manifest/collection URL for IIIF
        self.file_source_id: int | None = None  # set once ensure_source() resolves it
        # Asked between the steps of a scan, set by the import task
        self.is_cancelled: Callable[[], bool] = lambda: False

    @abstractmethod
    def existing_source_id(self) -> int | None:
        """Id of the FileSource that already holds this root, None when it was never imported."""

    @abstractmethod
    def ensure_source(self) -> int:
        """Return this source's FileSource id, creating the row if needed. Called after the scan."""

    @abstractmethod
    def scan(self) -> tuple[list[FolderNode], list[ItemRef]]:
        """Discover the folder tree and importable items under self.root. Writes nothing.
        Raises `ScanError` when the root cannot be read; a folder below it that cannot is
        returned with `unread`."""

    @abstractmethod
    def worker_args(self, item: ItemRef) -> tuple:
        """Positional args to submit to the executor as worker_fn(*args)."""

    def fetch_bytes(self, ref: str) -> bytes:
        """Read raw bytes for a serve-time reference (see resolve_serve_ref).

        Used by the /image/raw proxy. Default raises — local files are served
        straight off disk by the route and never need this.
        """
        raise NotImplementedError(f'{type(self).__name__} does not support fetch_bytes')

    def close(self) -> None:
        """Release what the reader holds open. Called at the end of an import."""

    def on_scan_failed(self, fs_id: int, error: str, removed: int = 0) -> None:
        """The scan of a known source failed: the last counts stay, with the error."""
        source = next((s for s in self.project.get_file_sources() if s.id == fs_id), None)
        if source is None:
            return
        update_file_source(self.project, fs_id, 'sync_status', sync_status={
            **(source.sync_status or {}), 'status': 'failed', 'error': error, 'failed_at': _now(),
            'removed_count': removed})

    def on_import_complete(self, fs_id: int, done: int, failed: int, total: int, removed: int = 0,
                           skipped: int = 0, unread: int = 0) -> None:
        """Post-import hook: snapshots generic sync status onto the FileSource row.

        Subclasses that track dtype-specific history (e.g. IIIF) should call
        ``super().on_import_complete(...)`` first, then layer their own metadata.
        """
        update_sync_status(self.project, fs_id, done, failed, total, removed, skipped, unread)


# ---------------------------------------------------------------------------
# Shared DB-write helpers — identical for every source type today, so a single
# copy lives here instead of one per task.
# ---------------------------------------------------------------------------

def _now() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat() + 'Z'


def update_file_source(project, fs_id: int, commit_source: str, **overrides) -> None:
    """Patch a FileSource row, preserving any field not passed in ``overrides``."""
    source = next((s for s in project.get_file_sources() if s.id == fs_id), None)
    if not source:
        return

    fields = {f: getattr(source, f) for f in ('dtype', 'name', 'root_url', 'metadata', 'sync_status')}
    fields.update(overrides)

    commit = UpsertCommit()
    commit.file_sources[fs_id] = FileSource(id=source.id, **fields)
    project.apply_upsert_commit(commit_source, commit)


def update_sync_status(project, fs_id: int, done: int, failed: int, total: int, removed: int = 0,
                       skipped: int = 0, unread: int = 0) -> None:
    """Compute and persist a generic last-sync snapshot for a FileSource. `removed`: the files
    the scan no longer finds (a resync never deletes). `skipped`: files left out because a dead file holds
    their place or their picture is dead (deleted in Panoptic: only undo or redo brings them
    back). `unread`: folders whose content could not be read. `partial`: something failed, or the
    import was stopped (`done` < `total`)."""
    folders = project.get_folders(source_id=fs_id)
    folder_ids = [f.id for f in folders]
    file_count = len(project.get_files(folder_id=folder_ids)) if folder_ids else 0

    sync_status = {
        'last_synced_at': _now(),
        'status': 'partial' if failed or unread or done < total else 'success',
        'folder_count': len(folders),
        'file_count': file_count,
        'imported_count': done - failed,
        'failed_count': failed,
        'removed_count': removed,
    }
    if skipped:
        sync_status['skipped_count'] = skipped
    if unread:
        sync_status['unread_count'] = unread
    update_file_source(project, fs_id, 'sync_status', sync_status=sync_status)


def import_folder_tree(
    project, fs_id: int, folder_nodes: list[FolderNode], commit_source: str,
    report: dict | None = None,
) -> dict[str, int]:
    """Write the scanned folder tree under the file source `fs_id`; returns scan path → folder
    id for every node it placed. `report`, when given, gets `skipped_folders`: the folders left
    out because a dead folder (deleted in Panoptic) holds their place.

    data.db keeps a folder's name and parent only; its path is computed from the source's
    root_url (layout §3). The scan tree is therefore matched by (parent, name), from the
    source's root folder down:

    - the scan's root node is the source's root folder (made when the source has none; its
      path becomes the source's root_url when that is still empty);
    - a local import of a folder inside the source's root gets the folders in between;
    - a local import whose tree holds another local source's root leaves that subtree to it;
    - siblings with the same scanned name (repeated IIIF labels) take `name`, `name (2)` …
      in scan order, the names the writer gives them (`adapter_writes.unique_name`);
    - an `unread` folder is matched, never made.
    """
    sources = {s.id: s for s in project.get_file_sources()}
    source = sources.get(fs_id)
    if source is None or not folder_nodes:
        return {}
    nodes = list(folder_nodes)
    by_path = {n.path: n for n in nodes}
    roots = [n for n in nodes if not n.parent_path or n.parent_path not in by_path]

    if source.dtype == 'local':
        nodes = _local_tree(source, sources, nodes, roots)
        by_path = {n.path: n for n in nodes}
        roots = [n for n in nodes if not n.parent_path or n.parent_path not in by_path]

    existing = project.get_folders(source_id=fs_id)
    children: dict[int, dict[str, int]] = {}
    root_folder = None
    for f in existing:
        if f.parent is None:
            if root_folder is None or f.id < root_folder:
                root_folder = f.id
        else:
            children.setdefault(f.parent, {})[f.name] = f.id

    path_to_id: dict[str, int] = {}
    new_folders: list[tuple[FolderNode, int | None, str]] = []   # node, parent id, name
    claimed: dict[object, dict[str, int]] = {}   # parent key -> scanned name -> times seen

    placed: set[str] = set()
    root_paths = {n.path for n in roots}
    wanted: dict[str, tuple] = {}   # new folder path -> its unique key (writer.held_keys)

    def parent_key(node):
        return path_to_id.get(node.parent_path, ('new', node.parent_path))

    for node in nodes:
        if node.path in placed:
            continue   # a path scanned twice
        if node.path in root_paths:
            if node.path != roots[0].path:
                continue   # one root folder per source: extra roots are not placed
            if root_folder is not None:
                path_to_id[node.path] = root_folder
            else:
                new_folders.append((node, None, ''))
                wanted[node.path] = ('root', fs_id)
            placed.add(node.path)
            continue
        if node.parent_path not in placed:
            continue   # under a node that was left out
        placed.add(node.path)
        key = parent_key(node)
        seen = claimed.setdefault(key, {})
        k = seen.get(node.name, 0) + 1
        seen[node.name] = k
        name = node.name if k == 1 else f"{node.name} ({k})"
        found = children.get(key, {}).get(name) if isinstance(key, int) else None
        if found is not None:
            path_to_id[node.path] = found
        elif not node.unread:
            new_folders.append((node, key, node.name))
            if isinstance(key, int):   # under a new folder, nothing can hold the place
                wanted[node.path] = (key, name)

    # a folder deleted in Panoptic keeps its place for good (only undo or redo brings it back,
    # erasing it frees the place): the scan leaves it out, with everything under it (the
    # writer would refuse it)
    held, _ = project.held_locations(folders=wanted.values())
    if report is not None:
        report['skipped_folders'] = 0
    if held:
        dropped: set[str] = set()
        kept = []
        for node, key, name in new_folders:
            if wanted.get(node.path) in held or (isinstance(key, tuple) and key[1] in dropped):
                dropped.add(node.path)
            else:
                kept.append((node, key, name))
        new_folders = kept
        if report is not None:
            report['skipped_folders'] = len(dropped)
        logger.warning('Scan: %d folders left out: deleted in Panoptic (undo or redo brings them '
                       'back; erasing them frees the place)', len(dropped))

    if not new_folders:
        return path_to_id

    ids = project.allocate_folders(len(new_folders))
    ids = [ids] if isinstance(ids, int) else list(ids)
    pending = {}
    for (node, _key, _name), fid in zip(new_folders, ids):
        pending[node.path] = fid
    commit = UpsertCommit()
    for (node, key, name), fid in zip(new_folders, ids):
        if key is None:
            parent = None
        elif isinstance(key, int):
            parent = key
        else:
            parent = pending.get(key[1], path_to_id.get(key[1]))
        commit.folders[fid] = Folder(id=fid, source_id=fs_id, path=node.path,
                                     name=name, parent=parent)
        path_to_id[node.path] = fid

    project.apply_upsert_commit(commit_source, commit)
    return path_to_id


def _local_tree(source, sources: dict, nodes: list[FolderNode], roots: list[FolderNode]):
    """The local scan tree as the source holds it: the folders between the source's root and
    the scanned root are added, the subtrees other local sources own are left out."""
    import os
    root_url = source.root_url
    out = list(nodes)
    if root_url and len(roots) == 1 and roots[0].path != root_url:
        scan_root = roots[0]
        chain = []
        current = os.path.dirname(scan_root.path)
        while len(current) >= len(root_url):
            chain.append(current)
            if current == root_url:
                break
            parent = os.path.dirname(current)
            if parent == current:
                break
            current = parent
        if chain and chain[-1] == root_url:
            added = [FolderNode(path=p, name=os.path.basename(p),
                                parent_path=(os.path.dirname(p) if p != root_url else None))
                     for p in reversed(chain)]
            scan_root = FolderNode(path=scan_root.path, name=scan_root.name,
                                   parent_path=os.path.dirname(scan_root.path))
            out = added + [scan_root] + [n for n in nodes if n is not roots[0]]
    others = [s.root_url for s in sources.values()
              if s.dtype == 'local' and s.id != source.id and s.root_url
              and (not root_url or s.root_url.startswith(root_url.rstrip(os.sep) + os.sep))]
    if others:
        def owned(path):
            return any(path == r or path.startswith(r.rstrip(os.sep) + os.sep) for r in others)
        out = [n for n in out if not owned(n.path)]
    return out


def write_batch(project, results: list[dict], commit_source: str) -> int:
    """results: dicts produced by a reader's worker_fn, each augmented with
    'folder_id' and 'name' (-> File.name) before being passed here.
    Writes files and paths only: a scan creates no instance (instances come from a CSV
    import, a plugin or an explicit action). A file whose picture is dead in Panoptic (deleted,
    or its import undone) is left out, with its media: only undo or redo brings the picture
    back. Returns the number left out."""
    if not results:
        return 0
    dead = project.dead_contents([info['sha1'] for info in results])
    skipped = 0
    if dead:
        kept = [info for info in results if info['sha1'] not in dead]
        skipped, results = len(results) - len(kept), kept
        if not results:
            return skipped

    n = len(results)
    file_ids = project.allocate_files(n)
    if isinstance(file_ids, int):
        file_ids = range(file_ids, file_ids + 1)

    commit = UpsertCommit()
    media: list[tuple[str, int, bytes]] = []   # (sha1, type id, data): ids exist after the commit
    sizes: dict[int, int] = {}

    for info, fid in zip(results, file_ids):
        if info.get('size') is not None:
            sizes[fid] = info['size']   # the content's size
        commit.files[fid] = File(
            id=fid,
            name=info['name'],
            folder_id=info['folder_id'],
            sha1=info['sha1'],
            width=info.get('width'),
            height=info.get('height'),
            format=info.get('format'),
            created_at=info.get('created_at'),
        )
        for type_id, data in info.get('images', []):
            media.append((info['sha1'], type_id, data))

    project.apply_upsert_commit(commit_source, commit, sizes=sizes)
    if media:
        ids = project.content_ids([sha1 for sha1, _t, _d in media])
        project.upsert_images([Image(type_id=t, content_id=ids[sha1], data=d)
                               for sha1, t, d in media if sha1 in ids])
    return skipped
