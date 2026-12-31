"""Writer of panoptic.db. Each method is one transaction: it writes everything or nothing.

Values are checked, never converted. Adding never replaces, changing never adds."""
import json
from typing import Any, Mapping

from panoptic.panoptic_databases.panoptic.errors import WriteError
from panoptic.panoptic_databases.sqlite import write_transaction

__all__ = ['Writer', 'WriteError']


class Writer:
    """Writes panoptic.db on one connection opened by `schema.open_panoptic_db`."""

    def __init__(self, conn):
        self.conn = conn

    # Users

    def add_user(self, user_id: str, name: str, description: str) -> None:
        """Add a user, without a password."""
        _check_user(user_id, name, description)
        with write_transaction(self.conn) as tx:
            _check_new(tx, 'users', 'id', user_id)
            _check_free(tx, 'users', 'name', name, user_id)
            tx.execute("INSERT INTO users (id, name, description) VALUES (?, ?, ?)", (user_id, name, description))

    def set_user(self, user_id: str, name: str, description: str) -> None:
        """Set the name and the description of a user. Their password stays."""
        _check_user(user_id, name, description)
        with write_transaction(self.conn) as tx:
            _check_known(tx, 'users', 'id', user_id)
            _check_free(tx, 'users', 'name', name, user_id)
            tx.execute("UPDATE users SET name = ?, description = ? WHERE id = ?", (name, description, user_id))

    def set_password(self, user_id: str, password_hash: str | None) -> None:
        """Set the password hash of a user. None removes it."""
        _check_text(user_id, 'user')
        if password_hash is not None:
            _check_text(password_hash, 'password hash')
        with write_transaction(self.conn) as tx:
            _check_known(tx, 'users', 'id', user_id)
            _write_password(tx, user_id, password_hash)

    def remove_user(self, user_id: str) -> None:
        """Remove a user, their password and the settings they own. Accepted when it is already removed:
        settings of that owner are then left."""
        _check_text(user_id, 'user')
        with write_transaction(self.conn) as tx:
            if tx.execute("DELETE FROM users WHERE id = ?", (user_id,)).rowcount:
                _write_password(tx, user_id, None)
                tx.execute("DELETE FROM settings WHERE owner = ?", (user_id,))

    # Projects

    def add_project(self, project_id: str, folder: str, name: str, excluded_plugins: list[str]) -> None:
        excluded = _check_project(project_id, folder, name, excluded_plugins)
        with write_transaction(self.conn) as tx:
            _check_new(tx, 'projects', 'id', project_id)
            _check_free(tx, 'projects', 'folder', folder, project_id)
            tx.execute("INSERT INTO projects (id, folder, name, excluded_plugins) VALUES (?, ?, ?, ?)",
                       (project_id, folder, name, excluded))

    def set_project(self, project_id: str, folder: str, name: str, excluded_plugins: list[str]) -> None:
        """Set everything of a project but its id."""
        excluded = _check_project(project_id, folder, name, excluded_plugins)
        with write_transaction(self.conn) as tx:
            _check_known(tx, 'projects', 'id', project_id)
            _check_free(tx, 'projects', 'folder', folder, project_id)
            tx.execute("UPDATE projects SET folder = ?, name = ?, excluded_plugins = ? WHERE id = ?",
                       (folder, name, excluded, project_id))

    def remove_project(self, project_id: str) -> None:
        """Remove a project from the list, not its files. Accepted when it is already removed."""
        _check_text(project_id, 'project')
        with write_transaction(self.conn) as tx:
            tx.execute("DELETE FROM projects WHERE id = ?", (project_id,))

    # Plugins

    def add_plugin(self, name: str, folder: str, kind: str, location: str) -> None:
        _check_plugin(name, folder, kind, location)
        with write_transaction(self.conn) as tx:
            _check_new(tx, 'plugins', 'name', name)
            tx.execute("INSERT INTO plugins (name, folder, kind, location) VALUES (?, ?, ?, ?)",
                       (name, folder, kind, location))

    def set_plugin(self, name: str, folder: str, kind: str, location: str) -> None:
        """Set everything of a plugin but its name."""
        _check_plugin(name, folder, kind, location)
        with write_transaction(self.conn) as tx:
            _check_known(tx, 'plugins', 'name', name)
            tx.execute("UPDATE plugins SET folder = ?, kind = ?, location = ? WHERE name = ?",
                       (folder, kind, location, name))

    def remove_plugin(self, name: str) -> None:
        """Remove a plugin from the list, not its files. Accepted when it is already removed."""
        _check_text(name, 'plugin')
        with write_transaction(self.conn) as tx:
            tx.execute("DELETE FROM plugins WHERE name = ?", (name,))

    # Settings

    def set_settings(self, owner: str, values: Mapping[str, Any]) -> None:
        """Set some values of an owner and leave the others. None removes a value."""
        _check_text(owner, 'owner')
        removed, rows = [], []
        for key, value in values.items():
            _check_text(key, 'key')
            if value is None:
                removed.append((owner, key))
            else:
                rows.append((owner, key, _json(value, f"setting {key}")))
        with write_transaction(self.conn) as tx:
            tx.executemany("DELETE FROM settings WHERE owner = ? AND key = ?", removed)
            tx.executemany("INSERT INTO settings (owner, key, value) VALUES (?, ?, ?) "
                           "ON CONFLICT (owner, key) DO UPDATE SET value = excluded.value", rows)


# Checks in the transaction. `table` and `column` are names of this file, never values.

def _exists(tx, table: str, column: str, value: str) -> bool:
    return tx.execute(f"SELECT 1 FROM {table} WHERE {column} = ?", (value,)).fetchone() is not None


def _check_new(tx, table: str, column: str, value: str) -> None:
    if _exists(tx, table, column, value):
        raise WriteError(f"{table}: {value!r} is already there")


def _check_known(tx, table: str, column: str, value: str) -> None:
    if not _exists(tx, table, column, value):
        raise WriteError(f"{table}: {value!r} does not exist")


def _check_free(tx, table: str, column: str, value: str, own_id: str) -> None:
    """No other row has this value."""
    if tx.execute(f"SELECT 1 FROM {table} WHERE {column} = ? AND id <> ?", (value, own_id)).fetchone():
        raise WriteError(f"{table}: the {column} {value!r} is already taken")


def _write_password(tx, user_id: str, password_hash: str | None) -> None:
    """Write the whole table again, so that no old hash stays in it: when SQLite moves rows between
    pages, it can leave a copy that `secure_delete` does not overwrite. Emptying the table clears its pages."""
    rows = dict(tx.execute("SELECT user_id, hash FROM passwords ORDER BY user_id"))
    if rows.pop(user_id, None) is None and password_hash is None:
        return
    if password_hash is not None:
        rows[user_id] = password_hash
    tx.execute("DELETE FROM passwords")
    tx.executemany("INSERT INTO passwords (user_id, hash) VALUES (?, ?)", rows.items())


# Checks of the values

def _check_user(user_id, name, description) -> None:
    _check_text(user_id, 'user')
    _check_name(name)
    if not isinstance(description, str):
        raise WriteError("description: expected a text")
    _check_characters(description, 'description')


def _check_project(project_id, folder, name, excluded_plugins) -> str:
    """The excluded plugins as JSON."""
    _check_text(project_id, 'project')
    _check_text(folder, 'folder')
    _check_name(name)
    if not isinstance(excluded_plugins, list):
        raise WriteError("excluded plugins: expected a list")
    for plugin in excluded_plugins:
        _check_text(plugin, 'excluded plugin')
    return _json(excluded_plugins, 'excluded plugins')


def _check_plugin(name, folder, kind, location) -> None:
    for value, what in ((name, 'plugin'), (folder, 'folder'), (kind, 'kind'), (location, 'location')):
        _check_text(value, what)


def _check_name(name) -> None:
    """At least one character that is not a space."""
    _check_text(name, 'name')
    if not name.strip():
        raise WriteError("name: it is blank")


def _json(value, what: str) -> str:
    """`value` as JSON. Refused when it would not come back the same."""
    try:
        text = json.dumps(value, allow_nan=False, ensure_ascii=False)
        same = json.loads(text) == value
    except (TypeError, ValueError, RecursionError):
        raise WriteError(f"{what}: not a JSON value") from None
    if not same:
        raise WriteError(f"{what}: JSON would change it (a tuple, or a key that is not a text)")
    _check_characters(text, what)
    return text


def _check_text(value, what: str) -> None:
    if not isinstance(value, str) or not value:
        raise WriteError(f"{what}: expected a text that is not empty")
    _check_characters(value, what)


def _check_characters(text: str, what: str) -> None:
    try:
        text.encode()
        return
    except UnicodeEncodeError:
        pass   # raised below: the context of an error raised here would hold the text, perhaps a hash
    raise WriteError(f"{what}: it has characters that cannot be stored")
