"""Reads of project.db."""
import json
from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class Project:
    id: str
    name: str
    description: str


@dataclass(frozen=True)
class Tab:
    """Its selection is read apart: `Reader.selection`."""
    id: str
    user_id: str
    state: Any


@dataclass(frozen=True)
class SourceAccess:
    """`auth` and `headers` hold secrets: a `repr` does not show them."""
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
    result: dict | None      # None: not finished, or failed
    error: str | None        # None: it did not fail


def is_whole_number(value) -> bool:
    """True for an `int` from 1 that SQLite can store. Not for a bool nor a numpy number."""
    return type(value) is int and 1 <= value < 2 ** 63


def _check_id(value) -> None:
    if not is_whole_number(value):
        raise ValueError(f"id: expected a whole number from 1, got {value!r}")


def _check_text(value, what: str) -> None:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{what}: expected a text that is not empty, got {value!r}")


def _value(text: str | None):
    return None if text is None else json.loads(text)


class Reader:
    """Reads on one connection from `schema.open_project_db`. An invalid id or text raises `ValueError`."""

    def __init__(self, conn):
        self.conn = conn

    def project(self) -> Project:
        return Project(*self.conn.execute("SELECT id, name, description FROM project").fetchone())

    def settings(self, owner: str) -> dict[str, Any]:
        """Every value of an owner, by key."""
        _check_text(owner, 'owner')
        return {k: _value(v) for k, v in self.conn.execute(
            "SELECT key, value FROM settings WHERE owner = ? ORDER BY key", (owner,))}

    # Tabs

    def tab(self, tab_id: str) -> Tab | None:
        _check_text(tab_id, 'tab')
        row = self.conn.execute("SELECT id, user_id, state FROM tabs WHERE id = ?", (tab_id,)).fetchone()
        return None if row is None else Tab(row[0], row[1], _value(row[2]))

    def tabs(self, user_id: str) -> list[Tab]:
        """The tabs of a user, in the order they were made."""
        _check_text(user_id, 'user')
        return [Tab(r[0], r[1], _value(r[2])) for r in self.conn.execute(
            "SELECT id, user_id, state FROM tabs WHERE user_id = ? ORDER BY number", (user_id,))]

    def selection(self, tab_id: str) -> Any:
        """The selection of a tab, None when it has none."""
        _check_text(tab_id, 'tab')
        row = self.conn.execute("SELECT selection FROM selections WHERE tab_id = ?", (tab_id,)).fetchone()
        return None if row is None else _value(row[0])

    # Sources

    def source_access(self, source_id: int) -> SourceAccess | None:
        _check_id(source_id)
        row = self.conn.execute("SELECT host, auth, headers, settings FROM source_access "
                                "WHERE source_id = ?", (source_id,)).fetchone()
        return None if row is None else SourceAccess(row[0], *map(_value, row[1:]))

    def scans(self, source_id: int) -> list[Scan]:
        """The scans of a source, the last one first."""
        _check_id(source_id)
        return [Scan(*r[:4], _value(r[4]), r[5]) for r in self.conn.execute(
            "SELECT id, source_id, started_at, finished_at, result, error FROM scans "
            "WHERE source_id = ? ORDER BY id DESC", (source_id,))]

    def missing_files(self, source_id: int) -> list[int]:
        """The files of a source missing now, by id."""
        _check_id(source_id)
        return [row[0] for row in self.conn.execute(
            "SELECT file_id FROM missing_files WHERE source_id = ? ORDER BY file_id", (source_id,))]
