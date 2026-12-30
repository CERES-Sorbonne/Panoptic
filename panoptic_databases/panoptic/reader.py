"""Reads of panoptic.db."""
import json
from dataclasses import dataclass
from typing import Any


@dataclass(frozen=True)
class User:
    """The password hash is read apart: `Reader.password_hash`."""
    id: str
    name: str
    description: str


@dataclass(frozen=True)
class Project:
    id: str
    folder: str
    name: str
    excluded_plugins: list[str]


@dataclass(frozen=True)
class Plugin:
    name: str
    folder: str
    kind: str
    location: str


def _check_text(value, what: str) -> None:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{what}: expected a text that is not empty, got {value!r}")


_USERS = "SELECT id, name, description FROM users"
_PROJECTS = "SELECT id, folder, name, excluded_plugins FROM projects"
_PLUGINS = "SELECT name, folder, kind, location FROM plugins"


def _project(row) -> Project:
    return Project(*row[:3], json.loads(row[3]))


class Reader:
    """Reads on one connection from `schema.open_panoptic_db`. An invalid text raises `ValueError`.

    The lists are in the order of the adds. One that does not exist is None."""

    def __init__(self, conn):
        self.conn = conn

    def users(self) -> list[User]:
        return [User(*row) for row in self.conn.execute(f"{_USERS} ORDER BY number")]

    def user(self, user_id: str) -> User | None:
        row = self._one(f"{_USERS} WHERE id = ?", user_id, 'user')
        return None if row is None else User(*row)

    def password_hash(self, user_id: str) -> str | None:
        """None: no password, or no such user."""
        row = self._one("SELECT hash FROM passwords WHERE user_id = ?", user_id, 'user')
        return None if row is None else row[0]

    def projects(self) -> list[Project]:
        return [_project(row) for row in self.conn.execute(f"{_PROJECTS} ORDER BY number")]

    def project(self, project_id: str) -> Project | None:
        row = self._one(f"{_PROJECTS} WHERE id = ?", project_id, 'project')
        return None if row is None else _project(row)

    def plugins(self) -> list[Plugin]:
        return [Plugin(*row) for row in self.conn.execute(f"{_PLUGINS} ORDER BY number")]

    def plugin(self, name: str) -> Plugin | None:
        row = self._one(f"{_PLUGINS} WHERE name = ?", name, 'plugin')
        return None if row is None else Plugin(*row)

    def settings(self, owner: str) -> dict[str, Any]:
        """Every value of an owner, by key."""
        _check_text(owner, 'owner')
        return {key: json.loads(value) for key, value in self.conn.execute(
            "SELECT key, value FROM settings WHERE owner = ? ORDER BY key", (owner,))}

    def _one(self, sql: str, value: str, what: str):
        _check_text(value, what)
        return self.conn.execute(sql, (value,)).fetchone()
