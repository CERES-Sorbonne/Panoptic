"""ProjectData: the reads and writes of a project's data.db.

Reads go through the adapter (`ProjectConns.data_reader`, the API shapes); every write goes
through one `DataWriter`. Undo, redo, the structural
deletes and the per-commit counts of `/history` are here too. Erasing (compaction, erase of
deleted rows, dead cells) is `ProjectErasure`.
"""
import threading
from typing import Callable, List

from panoptic.core.databases.datadb.models import (
    Commit, DataCommit, DeleteCommit, File, FileSource, Folder, Instance,
    InstanceTagValue, InstanceValue, Property, Sha1TagValue, Sha1Value, Tag, UpsertCommit,
)
from panoptic_datadb.errors import ConflictError, NotFoundError, WriteError
from panoptic.core.project.data_follower import DataChange
from panoptic.core.project.data_writer import DataWriter
from panoptic.core.project.project_conns import ProjectConns
from panoptic.core.project.write_group import WriteGroup


class CommitCounts:
    """The log row counts `Adapter.commit_counts` gives, kept per commit for `/history`, which
    the front asks after every edit: a commit's log rows never change once written, so each
    commit is counted once. Only a compaction or an erase rewrites or removes log rows: then
    `clear` is called. A count read before a `clear` is not kept (`_gen`)."""

    def __init__(self):
        self._rows: dict[int, list] = {}
        self._gen = 0
        self._lock = threading.Lock()

    def clear(self) -> None:
        with self._lock:
            self._rows.clear()
            self._gen += 1

    def get(self, commit_ids, load) -> dict:
        """`{commit_id: rows}` for `commit_ids`; `load(missing_ids)` counts the unknown ones."""
        with self._lock:
            gen = self._gen
            out = {cid: self._rows[cid] for cid in commit_ids if cid in self._rows}
        missing = [cid for cid in commit_ids if cid not in out]
        if missing:
            fresh = load(missing)
            with self._lock:
                if self._gen == gen:
                    self._rows.update(fresh)
            out.update(fresh)
        return out


class ProjectData:
    """The data.db of one project, over its connections (`ProjectConns`)."""

    def __init__(self, conns: ProjectConns):
        self.conns = conns
        self.writer = DataWriter(conns.data_write)
        self.commit_counts = CommitCounts()   # /history; cleared when an erase rewrites the log
        # called with the folders a delete removed, once it is committed (`PluginHost`)
        self.on_folders_deleted: Callable[[List[Folder]], None] | None = None
        conns.follower.subscribe(self._on_data_change)

    def _on_data_change(self, change: DataChange) -> None:
        if change.rewritten or change.reset:   # the counted commits may be gone or rewritten
            self.commit_counts.clear()

    def reader(self):
        """`with data.reader() as r`: the read API of data.db (the adapter's API shapes)."""
        return self.conns.data_reader()

    # ------------------------------------------------------------------
    # Reads
    # ------------------------------------------------------------------

    def get_commits(self, **filters) -> List[Commit]:
        with self.reader() as r:
            return r.get_commits(**filters)

    def history(self, user_id: str = None, scope: str = 'own') -> dict:
        """The undo and redo stacks (`Adapter.history`)."""
        with self.reader() as r:
            return r.history(user_id, scope, counts=self.commit_counts)

    def get_undo_redo(self, author: str = None,
                      all_authors: bool = False) -> tuple[List[Commit], List[Commit]]:
        with self.reader() as r:
            return r.get_undo_redo(author=author, all_authors=all_authors)

    def get_file_sources(self, **filters) -> List[FileSource]:
        with self.reader() as r:
            return r.get_file_sources(**filters)

    def get_folders(self, **filters) -> List[Folder]:
        with self.reader() as r:
            return r.get_folders(**filters)

    def get_files(self, **filters) -> List[File]:
        with self.reader() as r:
            return r.get_files(**filters)

    def get_instances(self, **filters) -> List[Instance]:
        with self.reader() as r:
            return r.get_instances(**filters)

    def get_properties(self, **filters) -> List[Property]:
        with self.reader() as r:
            return r.get_properties(**filters)

    def get_property_groups(self, **filters):
        with self.reader() as r:
            return r.get_property_groups(**filters)

    def get_tags(self, **filters) -> List[Tag]:
        with self.reader() as r:
            return r.get_tags(**filters)

    def get_instance_values(self, **filters) -> List[InstanceValue]:
        with self.reader() as r:
            return r.get_instance_values(**filters)

    def get_sha1_values(self, **filters) -> List[Sha1Value]:
        with self.reader() as r:
            return r.get_sha1_values(**filters)

    def get_instance_tag_values(self, **filters) -> List[InstanceTagValue]:
        with self.reader() as r:
            return r.get_instance_tag_values(**filters)

    def get_sha1_tag_values(self, **filters) -> List[Sha1TagValue]:
        with self.reader() as r:
            return r.get_sha1_tag_values(**filters)

    def get_sequence(self) -> int:
        """The last data.db sequence handed out."""
        with self.reader() as r:
            return r.get_sequence()

    def count_image_files(self) -> int:
        with self.reader() as r:
            return r.count_image_files()

    def get_file_path(self, content_id: int) -> str | None:
        with self.reader() as r:
            return r.get_file_path(content_id)

    def get_local_paths(self) -> dict:
        with self.reader() as r:
            return r.get_local_paths()

    def resolve_image_ref(self, content_id: int) -> dict | None:
        """Resolve a content id to a fetchable image ref ({'kind': 'local'|'iiif', ...})."""
        with self.reader() as r:
            return r.resolve_image_ref(content_id)

    def held_locations(self, folders=(), files=()) -> tuple[set, set]:
        """The folder keys (`(parent, name)`, `('root', source_id)`) and file keys
        (`(folder_id, name)`) held by a row, alive or dead, or by a rename undo can revert:
        a scan skips them (`writer.held_keys`)."""
        from panoptic_datadb.table_ids import FILES, FOLDERS
        from panoptic_datadb.writer import held_keys
        with self.conns.data() as conn:
            return held_keys(conn, FOLDERS, folders), held_keys(conn, FILES, files)

    def content_ids(self, sha1s) -> dict[str, int]:
        """Hex sha1 -> id of the alive content holding that hash (identity lookup: media and
        vectors are keyed by the id). On a kept connection."""
        with self.conns.reader() as r:
            return r.content_ids(sha1s)

    def dead_contents(self, sha1s) -> set[str]:
        """The hex sha1s of `sha1s` whose picture is dead in Panoptic (deleted, or its import
        undone): a scan leaves them out, since only undo or redo brings them back."""
        with self.reader() as r:
            return r.reader.dead_hashes(sha1s)

    def max_content_id(self) -> int:
        """The highest content id (0 with none)."""
        from panoptic_datadb import plugin_api
        with self.reader() as r:
            return plugin_api.max_content_id(r.reader)

    def contents_after(self, after_content_id: int) -> list[int]:
        """Ids of the root contents made after `after_content_id`, ascending."""
        from panoptic_datadb import plugin_api
        with self.reader() as r:
            return plugin_api.contents_after(r.reader, after_content_id)

    # ------------------------------------------------------------------
    # Id allocation: data ids are reserved in data.db (layout §7 rule 4)
    # ------------------------------------------------------------------

    def allocate(self, table: str, val):
        """v2's allocation shape: one id → an int, n ids → a range, a list of structs → the
        same list with their `id` set."""
        items = None if isinstance(val, int) else val
        n = val if items is None else len(items)
        if n == 0:
            return items if items is not None else range(0)
        with self.writer.writer() as w:
            ids = w.allocate(table, n)
        if items is not None:
            for obj, i in zip(items, ids):
                obj.id = i
            return items
        return ids[0] if n == 1 else range(ids[0], ids[-1] + 1)

    # ------------------------------------------------------------------
    # Writes (the writer behind the API payloads)
    # ------------------------------------------------------------------

    def apply_commit(self, source: str, commit: DataCommit, group_id: int = None,
                     author: str = None, group: WriteGroup | None = None) -> Commit | None:
        """Unified create/update/delete for the logged (revertable) entities.

        ``author`` (optional) tags the commit for per-user, non-sequential selective undo.
        Returns None when the payload logs nothing (no commit is written). A write that sets
        what is already stored still logs it (the writer logs intent, not a diff).
        """
        return self.writer.write(
            lambda w, gid: w.apply_commit(source, commit, group_id=gid, author=author),
            group_id, group)

    def apply_upsert_commit(self, source: str, commit: UpsertCommit, group_id: int = None,
                            author: str = None, group: WriteGroup | None = None,
                            sizes: dict | None = None) -> Commit | None:
        """An UpsertCommit: its structural rows (sources, folders, files, instances) and the rest
        in one commit. `sizes`: bytes of each new file, read from disk."""
        return self.writer.write(
            lambda w, gid: w.apply_upsert_commit(source, commit, group_id=gid, author=author,
                                                 sizes=sizes),
            group_id, group)

    def commit(self, payload: dict, author: str = None, source: str = 'ui') -> dict:
        """The write of a user, one undoable commit, all of it or nothing (`user_commit`, for the
        payload and its rules). Returns `{commit_id, sequence, ids}`."""
        def write():
            return self.writer.write(lambda w, gid: w.commit(payload, author=author, source=source, group_id=gid))
        deleted = payload.get('delete') or {}
        if deleted.get('folders') or deleted.get('file_sources'):
            return self._deleting_folders(write)
        return write()

    def apply_delete_commit(self, source: str, commit: DeleteCommit, group_id: int = None,
                            author: str = None, group: WriteGroup | None = None) -> Commit | None:
        """Every delete of `commit` in one undoable commit: the structural rows (with what
        follows them, `Writer.remove`) and the schema rows. The media of deleted
        images stays until `erase_deleted`, as for the other structural deletes."""
        def write():
            return self.writer.write(
                lambda w, gid: w.apply_delete_commit(source, commit, group_id=gid, author=author),
                group_id, group)
        if not (commit.folders or commit.file_sources):
            return write()
        return self._deleting_folders(write)

    def _deleting_folders(self, write: Callable):
        """Run `write()`, a delete that removes folders (named, or with their source or parent),
        and tell `on_folders_deleted` which ones it removed."""
        if self.on_folders_deleted is None:
            return write()
        before = self.get_folders()
        result = write()
        alive = {f.id for f in self.get_folders()}
        gone = [f for f in before if f.id not in alive]
        if gone:
            self.on_folders_deleted(gone)
        return result

    # Structural deletes: each one undoable commit, never refused. Contents left with no file
    # are deleted, they leave every instance list, and an instance left empty is deleted
    # (`Writer.remove`). Their media stays until `erase_deleted` erases them.

    def delete_instances(self, instance_ids: list[int], source: str = 'ui', author: str = None) -> dict:
        return self.writer.write(
            lambda w, gid: w.delete_instances(instance_ids, source=source, author=author, group_id=gid))

    def delete_files(self, file_ids: list[int], source: str = 'ui', author: str = None) -> dict:
        return self.writer.write(
            lambda w, gid: w.delete_files(file_ids, source=source, author=author, group_id=gid))

    def delete_folders(self, folder_ids: list[int], source: str = 'ui', author: str = None) -> dict:
        return self._deleting_folders(lambda: self.writer.write(
            lambda w, gid: w.delete_folders(folder_ids, source=source, author=author, group_id=gid)))

    def delete_file_sources(self, source_ids: list[int], source: str = 'ui', author: str = None) -> dict:
        return self._deleting_folders(lambda: self.writer.write(
            lambda w, gid: w.delete_file_sources(source_ids, source=source, author=author, group_id=gid)))

    def require_commit(self, commit_id: int) -> None:
        """Raises `NotFoundError` for a commit that does not exist (never did, erased or folded
        in the baseline)."""
        with self.conns.data() as conn:
            if conn.execute("SELECT 1 FROM commits WHERE id = ? AND id > (SELECT horizon FROM baseline)",
                            (commit_id,)).fetchone() is None:
                raise NotFoundError('commit', [commit_id])

    def set_commit_active(self, commit_id: int, active: bool):
        """Raises `NotFoundError` for an unknown commit, `ConflictError` when the flip would break
        the structure, `WriteError` for one that never flips (compacted): nothing changes."""
        self.require_commit(commit_id)
        with self.writer.writer() as w:
            if w.set_commit_active(commit_id, active) is None and \
                    bool(w.adapter.get_commit_by_id(commit_id).active) != active:
                raise WriteError(f'commit {commit_id} can no longer be undone or redone')

    def undo(self, author: str = None) -> Commit | None:
        """Undo ``author``'s most recent commit (with its group). Returns it, or None when there
        is nothing. Raises `ConflictError` when the undo would break the structure, or when that
        commit is of an import or an action that still writes."""
        with self.writer.writer() as w:
            writing = self.writer.open_group_ids()
            if writing:
                undo, _redo = w.adapter.get_undo_redo(author)
                if undo and undo[-1].group_id in writing:
                    raise ConflictError('your last change is still being written: wait for its end, or stop it')
            return w.undo(author)

    def redo(self, author: str = None) -> Commit | None:
        """Redo ``author``'s oldest undone commit. Returns it, or None when there is nothing."""
        with self.writer.writer() as w:
            return w.redo(author)

