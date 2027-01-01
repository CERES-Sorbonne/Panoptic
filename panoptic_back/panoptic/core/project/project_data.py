"""The data.db of a project: every commit goes through `ProjectData.commit`, every read through `reader`."""
from __future__ import annotations

import logging
import threading
import weakref
from contextlib import contextmanager
from typing import Any, Iterable, Iterator

from panoptic.core.errors import BusyError, NotFoundError
from panoptic.core.project.gate import Gate
from panoptic.core.project.project_conns import ProjectConns
from panoptic.core.project.undo import UndoLists
from panoptic.core.project.user_commit import UserCommit
from panoptic.core.project.write_group import WriteGroup, current_group
from panoptic.panoptic_databases.data.codec import ValueTypeError
from panoptic.panoptic_databases.data.errors import WriteError
from panoptic.panoptic_databases.data.reader import Reader
from panoptic.panoptic_databases.data.writer import Commit, Delete, Restore, Writer

logger = logging.getLogger(__name__)

#: the source of the commits a user makes in the interface, of an import, and of the built-in properties
UI, IMPORT, SYSTEM = 'ui', 'import', 'system'


class ProjectData:
    def __init__(self, conns: ProjectConns, gate: Gate):
        self.conns = conns
        self.gate = gate
        self.undo_lists = UndoLists()
        self._switching = threading.Lock()   # one undo or redo at a time
        self._groups: weakref.WeakSet[WriteGroup] = weakref.WeakSet()   # the units that wrote here

    @contextmanager
    def reader(self) -> Iterator[Reader]:
        """The reads of data.db, all in one snapshot."""
        with self.conns.data() as conn:
            reader = Reader(conn)
            with reader.snapshot():
                yield reader

    @contextmanager
    def _writer(self) -> Iterator[Writer]:
        try:
            with self.gate.write(), self.conns.data() as conn:
                yield Writer(conn)
        finally:
            self.conns.data_follower.check()

    @contextmanager
    def coalesce_changes(self) -> Iterator[None]:
        """Tell the subscribers of data.db once, when the block ends, for all its commits. For a
        unit whose intermediate commits are not a state to show, such as a batched deletion."""
        with self.conns.data_follower.defer():
            yield

    # --- Commits

    def commit(self, source: str, changes: Iterable[Any], author: str | None = None,
               undoable: bool = True) -> list[Commit]:
        """Write `changes`, of any kinds: the restores, the writes, then the deletes, as commits of one
        group. Inside a unit (`write_group`), they join it, and its author and `undoable` count.

        Outside a unit it is all or nothing: when a commit is refused, those before it are switched off."""
        changes = list(changes)
        restores = [c for c in changes if isinstance(c, Restore)]
        deletes = [c for c in changes if isinstance(c, Delete)]
        writes = [c for c in changes if not isinstance(c, (Restore, Delete))]
        unit = current_group()
        group = unit or WriteGroup(author, undoable)
        self._groups.add(group)
        done: list[Commit] = []
        with self._writer() as writer:
            try:
                for part in (restores, writes, deletes):
                    commit = self._commit_in(writer, group, source, part) if part else None
                    if commit is not None:
                        done.append(commit)
                        self.undo_lists.add(group, source, commit.timestamp, len(part))
            except (WriteError, ValueTypeError):
                if done and unit is None:
                    self.undo_lists.forget(c.id for c in done)
                    writer.set_commit_active(done[0].id, False)
                raise
        return done

    @staticmethod
    def _commit_in(writer: Writer, group: WriteGroup, source: str, changes: list) -> Commit | None:
        if group.commit_id is None:
            with group.lock:
                if group.commit_id is None:
                    commit = writer.commit(source, group.author, changes)
                    group.commit_id = commit.id if commit else None
                    return commit
        return writer.commit(source, group.author, changes, group_id=group.commit_id)

    def user_commit(self, payload: dict, author: str | None, source: str = UI) -> dict:
        """The change of a user, all or nothing (`UserCommit` for the payload). `{commit_id, sequence, ids}`:
        `commit_id` null when there was nothing to write; `ids`, the id given to each new object, by part."""
        with self.reader() as reader:
            plan = UserCommit(reader, self.reserve)
            changes = plan.build(payload)
        done = self.commit(source, changes, author)
        with self.reader() as reader:
            sequence = reader.sequence()
        return {'commit_id': done[0].id if done else None, 'sequence': sequence, 'ids': plan.ids}

    def reserve(self, table: str, n: int = 1) -> range:
        """`n` new ids for objects of `table`, never given again."""
        with self._writer() as writer:
            return writer.reserve_ids(table, n)

    def register_contents(self, hashes: Iterable[bytes]) -> dict[bytes, int]:
        with self._writer() as writer:
            return writer.register_contents(hashes)

    # --- Undo and history

    def undo(self, user_id: str) -> dict | None:
        """Undo the last change of a user, None when there is none."""
        return self._step(user_id, redo=False)

    def redo(self, user_id: str) -> dict | None:
        return self._step(user_id, redo=True)

    def _step(self, user_id: str, redo: bool) -> dict | None:
        with self._switching:
            while (entry := self.undo_lists.last(user_id, redo)) is not None:
                if entry.group.open:
                    raise BusyError('Your last change is still being written: wait for its end, or stop it')
                with self._writer() as writer:
                    switched = writer.set_commit_active(entry.commit_id, redo)
                if switched:
                    self.undo_lists.move(user_id, entry, redo)
                    return entry.view()
                self.undo_lists.forget([entry.commit_id])   # compacted or erased since
            return None

    def set_commit_active(self, commit_id: int, active: bool) -> list[int]:
        """Switch any commit of the history, with its group; returns the ids switched. It leaves the undo
        lists."""
        with self._switching:
            self._check_not_open(commit_id)
            with self._writer() as writer:
                switched = [c.id for c in writer.set_commit_active(commit_id, active)]
            if not switched and not self._commit(commit_id)['switchable']:
                raise WriteError(f'commit {commit_id} is compacted: it can no longer be switched')
            self.undo_lists.forget(switched)
        return switched

    def forget_compacted(self) -> None:
        """Take off the undo lists what a compaction or an erase made final."""
        listed = self.undo_lists.commit_ids()
        with self.reader() as reader:
            final = {i for i in listed
                     if not any(c['id'] == i and c['switchable'] for c in reader.commits(before=i + 1, limit=1))}
        self.undo_lists.forget(final)

    def _check_not_open(self, commit_id: int) -> None:
        group_id = self._commit(commit_id)['group_id']
        if self.open_groups() & {commit_id, group_id}:
            raise BusyError(f'commit {commit_id} is of an action still being written')

    def open_groups(self) -> set[int]:
        """The first commit of each unit that something still writes."""
        return {g.commit_id for g in list(self._groups) if g.open and g.commit_id is not None}

    def _commit(self, commit_id: int) -> dict:
        """Raises `NotFoundError` for a commit that is not in the history."""
        with self.reader() as reader:
            found = reader.commits(before=commit_id + 1, limit=1)
        if not found or found[0]['id'] != commit_id:
            raise NotFoundError('commit', [commit_id])
        return found[0]

    def require_commit(self, commit_id: int) -> None:
        self._commit(commit_id)
