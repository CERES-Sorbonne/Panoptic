"""Writer of project.db. Each method is one transaction: it writes everything or nothing.

Values are checked, never converted."""
import json
import time
from typing import Any, Mapping

from panoptic_db.project.errors import WriteError
from panoptic_db.project.reader import SourceAccess
from panoptic_db.sqlite import write_transaction

__all__ = ['FLAGS', 'Writer', 'WriteError']

FLAGS = frozenset({
    'thumbnails_missing',   # contents lack images in media.db
    'erase_pending',        # an erase of data.db is not finished in media.db and vectors.db
})


class Writer:
    """Writes project.db on one connection opened by `schema.open_project_db`."""

    def __init__(self, conn):
        self.conn = conn

    def set_project(self, name: str | None, description: str | None) -> None:
        for what, value in (('name', name), ('description', description)):
            if value is not None and not isinstance(value, str):
                raise WriteError(f"{what}: expected text or None, got {value!r}")
        with write_transaction(self.conn) as tx:
            tx.execute("UPDATE project SET name = ?, description = ?", (name, description))

    def set_flag(self, name: str, on: bool) -> None:
        if name not in FLAGS:
            raise WriteError(f"no such flag: {name!r}")
        if not isinstance(on, bool):
            raise WriteError(f"flag {name}: expected true or false, got {on!r}")
        with write_transaction(self.conn) as tx:
            tx.execute("INSERT INTO flags (name) VALUES (?) ON CONFLICT DO NOTHING" if on
                       else "DELETE FROM flags WHERE name = ?", (name,))

    # Tabs

    def put_tab(self, tab_id: str, user_id: str, state: Any, selection: Any) -> None:
        """Write a tab, new or not. The tab of another user is refused."""
        _check_text(tab_id, 'tab')
        _check_text(user_id, 'user')
        state = _json(state, 'state')
        selection = None if selection is None else _json(selection, 'selection')
        with write_transaction(self.conn) as tx:
            row = tx.execute("SELECT user_id FROM tabs WHERE id = ?", (tab_id,)).fetchone()
            if row is not None and row[0] != user_id:
                raise WriteError(f"tab {tab_id} belongs to another user")
            tx.execute("INSERT INTO tabs (id, user_id, state, selection) VALUES (?, ?, ?, ?) "
                       "ON CONFLICT (id) DO UPDATE SET state = excluded.state, "
                       "selection = excluded.selection", (tab_id, user_id, state, selection))

    def delete_tab(self, tab_id: str) -> None:
        """Accepted when it is already deleted."""
        _check_text(tab_id, 'tab')
        with write_transaction(self.conn) as tx:
            tx.execute("DELETE FROM tabs WHERE id = ?", (tab_id,))

    # Settings

    def set_settings(self, owner: str, values: Mapping[str, Any]) -> None:
        """Set some values of an owner and leave the others. None removes a value."""
        _check_text(owner, 'owner')
        rows = []
        for key, value in values.items():
            _check_text(key, 'key')
            rows.append((owner, key, None if value is None else _json(value, key)))
        with write_transaction(self.conn) as tx:
            tx.executemany("DELETE FROM settings WHERE owner = ? AND key = ?",
                           (r[:2] for r in rows if r[2] is None))
            tx.executemany("INSERT INTO settings (owner, key, value) VALUES (?, ?, ?) "
                           "ON CONFLICT (owner, key) DO UPDATE SET value = excluded.value",
                           (r for r in rows if r[2] is not None))

    # Sources

    def set_source_access(self, source_id: int, access: SourceAccess) -> None:
        """Set how to reach a source, whole: what is None is emptied."""
        _check_int(source_id, 'source', 1)
        _check_text(access.host, 'host')
        parts = []
        for what in ('auth', 'headers', 'settings'):
            value = getattr(access, what)
            if value is not None and not isinstance(value, dict):
                raise WriteError(f"{what}: expected a dict or None")   # not shown: it can be a secret
            parts.append(None if value is None else _json(value, what))
        with write_transaction(self.conn) as tx:
            tx.execute("INSERT INTO source_access (source_id, host, auth, headers, settings) "
                       "VALUES (?, ?, ?, ?, ?) ON CONFLICT (source_id) DO UPDATE SET "
                       "host = excluded.host, auth = excluded.auth, headers = excluded.headers, "
                       "settings = excluded.settings", (source_id, access.host, *parts))

    def remove_source(self, source_id: int) -> None:
        """Remove the access and the scans of a source. Accepted when it has none."""
        _check_int(source_id, 'source', 1)
        with write_transaction(self.conn) as tx:
            tx.execute("DELETE FROM source_access WHERE source_id = ?", (source_id,))
            tx.execute("DELETE FROM scans WHERE source_id = ?", (source_id,))

    # Scans

    def start_scan(self, source_id: int) -> int:
        """A new scan, started now; returns its id."""
        _check_int(source_id, 'source', 1)
        with write_transaction(self.conn) as tx:
            return tx.execute("INSERT INTO scans (source_id, started_at) VALUES (?, ?)",
                              (source_id, _now_ms())).lastrowid

    def finish_scan(self, scan_id: int, *, error: str | None = None, found: int | None = None,
                    imported: int | None = None, failed: int | None = None, missing: int | None = None,
                    skipped: int | None = None, unread_folders: int | None = None) -> None:
        """Write the result of a scan, once."""
        _check_int(scan_id, 'scan', 1)
        if error is not None:
            _check_text(error, 'error')
        counts = {'found': found, 'imported': imported, 'failed': failed, 'missing': missing,
                  'skipped': skipped, 'unread_folders': unread_folders}
        for what, value in counts.items():
            if value is not None:
                _check_int(value, what, 0)
        with write_transaction(self.conn) as tx:
            if not tx.execute(
                    "UPDATE scans SET finished_at = ?, error = ?, found = ?, imported = ?, failed = ?, "
                    "missing = ?, skipped = ?, unread_folders = ? WHERE id = ? AND finished_at IS NULL",
                    (_now_ms(), error, *counts.values(), scan_id)).rowcount:
                raise WriteError(f"scan {scan_id}: it does not exist, or is already finished")


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _json(value, what: str) -> str:
    """`value` as JSON. Refused when it would not come back the same. The error never shows the
    value: it can be a secret."""
    try:
        text = json.dumps(value, allow_nan=False, ensure_ascii=False)
    except (TypeError, ValueError):
        raise WriteError(f"{what}: not a JSON value") from None
    if json.loads(text) != value:
        raise WriteError(f"{what}: JSON would change it (a tuple, or a key that is not a text)")
    return text


def _check_text(value, what: str) -> None:
    if not isinstance(value, str) or not value:
        raise WriteError(f"{what}: expected a text that is not empty, got {value!r}")


def _check_int(value, what: str, least: int) -> None:
    if type(value) is not int or not least <= value < 2 ** 63:
        raise WriteError(f"{what}: expected a whole number from {least}, got {value!r}")
