"""Writer of project.db. Each method is one transaction: it writes everything or nothing.

Values are checked, never converted. An error never shows a value: it can be a secret."""
import json
import time
from typing import Any, Iterable, Mapping

from panoptic.panoptic_databases.project.errors import WriteError
from panoptic.panoptic_databases.project.reader import SourceAccess, is_whole_number
from panoptic.panoptic_databases.sqlite import write_transaction

__all__ = ['Writer', 'WriteError']


class Writer:
    """Writes project.db on one connection opened by `schema.open_project_db`."""

    def __init__(self, conn):
        self.conn = conn

    def set_project(self, name: str, description: str) -> None:
        check_project(name, description)
        with write_transaction(self.conn) as tx:
            tx.execute("UPDATE project SET name = ?, description = ?", (name, description))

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

    # Tabs

    def put_tab(self, tab_id: str, user_id: str, state: Any) -> None:
        """Write a tab, new or not. Its selection stays. The tab of another user is refused."""
        _check_text(tab_id, 'tab')
        _check_text(user_id, 'user')
        text = _json(state, 'state')
        with write_transaction(self.conn) as tx:
            row = tx.execute("SELECT user_id FROM tabs WHERE id = ?", (tab_id,)).fetchone()
            if row is not None and row[0] != user_id:
                raise WriteError(f"tab {tab_id} belongs to another user")
            tx.execute("INSERT INTO tabs (id, user_id, state) VALUES (?, ?, ?) "
                       "ON CONFLICT (id) DO UPDATE SET state = excluded.state", (tab_id, user_id, text))

    def set_selection(self, tab_id: str, selection: Any) -> None:
        """Set the selection of a tab. None removes it."""
        _check_text(tab_id, 'tab')
        text = None if selection is None else _json(selection, 'selection')
        with write_transaction(self.conn) as tx:
            if tx.execute("SELECT 1 FROM tabs WHERE id = ?", (tab_id,)).fetchone() is None:
                raise WriteError(f"no such tab: {tab_id}")
            if text is None:
                tx.execute("DELETE FROM selections WHERE tab_id = ?", (tab_id,))
            else:
                tx.execute("INSERT INTO selections (tab_id, selection) VALUES (?, ?) "
                           "ON CONFLICT (tab_id) DO UPDATE SET selection = excluded.selection", (tab_id, text))

    def delete_tab(self, tab_id: str) -> None:
        """Delete a tab and its selection. Accepted when it is already deleted."""
        _check_text(tab_id, 'tab')
        with write_transaction(self.conn) as tx:
            tx.execute("DELETE FROM selections WHERE tab_id = ?", (tab_id,))
            tx.execute("DELETE FROM tabs WHERE id = ?", (tab_id,))

    # Sources

    def set_source_access(self, source_id: int, access: SourceAccess) -> None:
        """Set how to reach a source, whole: what is None is emptied."""
        _check_id(source_id, 'source')
        _check_text(access.host, 'host')
        parts = [None if value is None else _json_object(value, what) for what, value in
                 (('auth', access.auth), ('headers', access.headers), ('settings', access.settings))]
        with write_transaction(self.conn) as tx:
            tx.execute("INSERT INTO source_access (source_id, host, auth, headers, settings) "
                       "VALUES (?, ?, ?, ?, ?) ON CONFLICT (source_id) DO UPDATE SET "
                       "host = excluded.host, auth = excluded.auth, headers = excluded.headers, "
                       "settings = excluded.settings", (source_id, access.host, *parts))
            _rewrite_access(tx)

    def start_scan(self, source_id: int) -> int:
        """A new scan, started now; returns its id."""
        _check_id(source_id, 'source')
        with write_transaction(self.conn) as tx:
            return tx.execute("INSERT INTO scans (source_id, started_at) VALUES (?, ?)",
                              (source_id, _now_ms())).lastrowid

    def finish_scan(self, scan_id: int, missing: Iterable[int], found: Iterable[int], result: dict) -> None:
        """End a scan: flag its missing files, and remove the flag of those found. A file already
        flagged, or found and not flagged, is accepted."""
        _check_id(scan_id, 'scan')
        missing, found = _file_ids(missing), _file_ids(found)
        if not set(missing).isdisjoint(found):
            raise WriteError("a file cannot be both missing and found")
        text = _json_object(result, 'result')
        with write_transaction(self.conn) as tx:
            source_id = _running_source(tx, scan_id)
            tx.executemany("INSERT INTO missing_files (source_id, file_id) VALUES (?, ?) ON CONFLICT DO NOTHING",
                           ((source_id, f) for f in missing))
            tx.executemany("DELETE FROM missing_files WHERE source_id = ? AND file_id = ?",
                           ((source_id, f) for f in found))
            tx.execute("UPDATE scans SET finished_at = ?, result = ? WHERE id = ?", (_now_ms(), text, scan_id))

    def fail_scan(self, scan_id: int, error: str) -> None:
        """End a scan with an error. No flag changes."""
        _check_id(scan_id, 'scan')
        _check_text(error, 'error')
        with write_transaction(self.conn) as tx:
            _running_source(tx, scan_id)
            tx.execute("UPDATE scans SET finished_at = ?, error = ? WHERE id = ?", (_now_ms(), error, scan_id))

    def remove_files(self, files: Iterable[int]) -> None:
        """Remove the flags of files, in any source. Accepted when they have none. Reads all the flags:
        give all the files in one call."""
        ids = json.dumps(_file_ids(files))
        with write_transaction(self.conn) as tx:
            tx.execute("DELETE FROM missing_files WHERE file_id IN (SELECT value FROM json_each(?))", (ids,))

    def remove_source(self, source_id: int) -> None:
        """Remove the access, the scans and the missing files of a source. Accepted when it has none."""
        _check_id(source_id, 'source')
        with write_transaction(self.conn) as tx:
            if tx.execute("DELETE FROM source_access WHERE source_id = ?", (source_id,)).rowcount:
                _rewrite_access(tx)
            tx.execute("DELETE FROM missing_files WHERE source_id = ?", (source_id,))
            tx.execute("DELETE FROM scans WHERE source_id = ?", (source_id,))


def _rewrite_access(tx) -> None:
    """Write the whole table again, so that no old secret stays in it: when SQLite moves rows between
    pages, it can leave a copy that `secure_delete` does not overwrite. Emptying the table clears its pages."""
    rows = tx.execute("SELECT source_id, host, auth, headers, settings FROM source_access ORDER BY source_id").fetchall()
    tx.execute("DELETE FROM source_access")
    tx.executemany("INSERT INTO source_access (source_id, host, auth, headers, settings) VALUES (?, ?, ?, ?, ?)", rows)


def check_project(name, description) -> None:
    """The name has at least one character that is not a space. The description can be empty."""
    _check_text(name, 'name')
    if not name.strip():
        raise WriteError("name: it is blank")
    if not isinstance(description, str):
        raise WriteError("description: expected a text")
    _check_characters(description, 'description')


def _running_source(tx, scan_id: int) -> int:
    """The source of a scan that is not finished."""
    row = tx.execute("SELECT source_id FROM scans WHERE id = ? AND finished_at IS NULL", (scan_id,)).fetchone()
    if row is None:
        raise WriteError(f"scan {scan_id}: it does not exist, or is already finished")
    return row[0]


def _file_ids(files: Iterable[int]) -> list[int]:
    """The ids in order, each one once."""
    files = list(files)
    for f in files:
        _check_id(f, 'file')
    return sorted(set(files))


def _now_ms() -> int:
    return time.time_ns() // 1_000_000


def _json(value, what: str) -> str:
    """`value` as JSON. Refused when it would not come back the same."""
    same = None
    try:
        text = json.dumps(value, allow_nan=False, ensure_ascii=False)
        same = json.loads(text) == value
    except (TypeError, ValueError, RecursionError):
        pass
    if same is None:   # raised here: an error raised in the `except` would keep the value in its context
        raise WriteError(f"{what}: not a JSON value")
    if not same:
        raise WriteError(f"{what}: JSON would change it (a tuple, or a key that is not a text)")
    _check_characters(text, what)
    return text


def _json_object(value, what: str) -> str:
    if not isinstance(value, dict):
        raise WriteError(f"{what}: expected a dict")
    return _json(value, what)


def _check_text(value, what: str) -> None:
    if not isinstance(value, str) or not value:
        raise WriteError(f"{what}: expected a text that is not empty")
    _check_characters(value, what)


def _check_characters(text: str, what: str) -> None:
    try:
        text.encode()
        return
    except UnicodeEncodeError:
        pass   # raised below: the context of an error raised here would hold the text, perhaps a secret
    raise WriteError(f"{what}: it has characters that cannot be stored")


def _check_id(value, what: str) -> None:
    if not is_whole_number(value):
        raise WriteError(f"{what}: expected a whole number from 1")
