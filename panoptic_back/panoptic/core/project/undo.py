"""What each user can undo and redo, in memory: it is lost when the project closes.

data.db stores nothing for it. An entry is one unit (`WriteGroup`), named by its first commit; undoing it
switches its whole group off."""
import threading
from dataclasses import dataclass

from panoptic.core.project.write_group import WriteGroup

#: entries kept for each user
MAX_ENTRIES = 500


@dataclass
class Entry:
    group: WriteGroup
    source: str
    timestamp: int
    changes: int = 0   # objects and cells written

    @property
    def commit_id(self) -> int:
        return self.group.commit_id

    def view(self) -> dict:
        return {'id': self.commit_id, 'source': self.source, 'timestamp': self.timestamp, 'changes': self.changes}


class UndoLists:
    def __init__(self):
        self._undo: dict[str, list[Entry]] = {}
        self._redo: dict[str, list[Entry]] = {}
        self._lock = threading.Lock()

    def add(self, group: WriteGroup, source: str, timestamp: int, changes: int) -> None:
        """A commit was written in `group`. A new unit ends what its author could redo."""
        if group.author is None or not group.undoable:
            return
        with self._lock:
            entries = self._undo.setdefault(group.author, [])
            entry = next((e for e in reversed(entries) if e.group is group), None)
            if entry is None:
                entry = Entry(group, source, timestamp)
                entries.append(entry)
                del entries[:-MAX_ENTRIES]
                self._redo.pop(group.author, None)
            entry.changes += changes

    def last(self, user_id: str, redo: bool = False) -> Entry | None:
        with self._lock:
            entries = (self._redo if redo else self._undo).get(user_id)
            return entries[-1] if entries else None

    def move(self, user_id: str, entry: Entry, redo: bool) -> None:
        """`entry` was undone, or redone (`redo`): it goes on the other list."""
        source, target = (self._redo, self._undo) if redo else (self._undo, self._redo)
        with self._lock:
            if entry in source.get(user_id, ()):
                source[user_id].remove(entry)
                target.setdefault(user_id, []).append(entry)

    def forget(self, commit_ids) -> None:
        """These commits were switched some other way, or can no longer be: nobody undoes them."""
        commit_ids = set(commit_ids)
        with self._lock:
            for lists in (self._undo, self._redo):
                for user_id, entries in lists.items():
                    lists[user_id] = [e for e in entries if e.commit_id not in commit_ids]

    def commit_ids(self) -> set[int]:
        with self._lock:
            return {e.commit_id for lists in (self._undo, self._redo) for entries in lists.values() for e in entries}

    def view(self, user_id: str) -> dict:
        """`{undo, redo}`, the next one to switch last."""
        with self._lock:
            return {'undo': [e.view() for e in self._undo.get(user_id, ())],
                    'redo': [e.view() for e in self._redo.get(user_id, ())]}
