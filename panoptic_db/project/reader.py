"""Reads of project.db."""
import json
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Project:
    id: str
    name: str | None
    description: str | None


@dataclass(frozen=True)
class Tab:
    id: str
    user_id: str
    state: Any
    selection: Any           # None: no selection


@dataclass(frozen=True)
class SourceAccess:
    """`auth` and `headers` hold secrets: never send them to the interface, nor to a log."""
    host: str
    auth: dict | None = field(default=None, repr=False)
    headers: dict | None = field(default=None, repr=False)
    settings: dict | None = None


@dataclass(frozen=True)
class Scan:
    id: int
    source_id: int
    started_at: int          # unix ms
    finished_at: int | None  # None: running, or interrupted
    error: str | None
    found: int | None        # files; None: not known
    imported: int | None
    failed: int | None
    missing: int | None
    skipped: int | None
    unread_folders: int | None


def _value(text):
    return None if text is None else json.loads(text)


class Reader:
    """Reads on one connection from `schema.open_project_db`."""

    def __init__(self, conn):
        self.conn = conn

    def project(self) -> Project:
        return Project(*self.conn.execute("SELECT id, name, description FROM project").fetchone())

    def flags(self) -> set[str]:
        """The flags that are on."""
        return {r[0] for r in self.conn.execute("SELECT name FROM flags")}

    def tab(self, tab_id: str) -> Tab | None:
        return next(self._tabs("id", tab_id), None)

    def tabs(self, user_id: str) -> list[Tab]:
        """The tabs of a user, in the order they were made."""
        return list(self._tabs("user_id", user_id))

    def _tabs(self, column: str, value: str):
        return (Tab(r[0], r[1], _value(r[2]), _value(r[3])) for r in self.conn.execute(
            f"SELECT id, user_id, state, selection FROM tabs WHERE {column} = ? ORDER BY rowid", (value,)))

    def settings(self, owner: str) -> dict[str, Any]:
        """Every value of an owner, by key."""
        return {k: _value(v) for k, v in self.conn.execute(
            "SELECT key, value FROM settings WHERE owner = ? ORDER BY key", (owner,))}

    def source_access(self, source_id: int) -> SourceAccess | None:
        row = self.conn.execute("SELECT host, auth, headers, settings FROM source_access "
                                "WHERE source_id = ?", (source_id,)).fetchone()
        return None if row is None else SourceAccess(row[0], *map(_value, row[1:]))

    def scans(self, source_id: int) -> list[Scan]:
        """The scans of a source, the last one first."""
        return [Scan(*r) for r in self.conn.execute(
            "SELECT id, source_id, started_at, finished_at, error, found, imported, failed, missing, "
            "skipped, unread_folders FROM scans WHERE source_id = ? ORDER BY id DESC", (source_id,))]
