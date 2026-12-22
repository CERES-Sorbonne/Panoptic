import logging
import uuid
from pathlib import Path
from contextlib import contextmanager
from typing import Iterator, List, Optional

from panoptic.core.databases.project.create import (
    project_db_desc,
    TAB_DATA_SCHEMA,
    USER_DEFAULTS_SCHEMA, PROJECT_CONFIG_SHEMA, PROJECT_FLAGS_SCHEMA
)
from panoptic.core.databases.project import scans
from panoptic.core.databases.project.models import TabData, UserDefaults, ProjectConfig, ProjectFlags
from panoptic.core.databases.sqlite_db import DbHelper
from panoptic_datadb.sqlite_file import CREATE, close_conn, open_conn, write_transaction


def prepare_project_db(conn, name: str) -> None:
    """Seed a just opened project.db: the config and flag keys it lacks (a new file, or a newer
    version added a key) and, in a new file, the project id and `name`."""
    def lacks_keys(schema) -> bool:
        have = {r[0] for r in conn.execute(f"SELECT key FROM {schema.table}")}
        return not schema._field_names <= have

    if lacks_keys(PROJECT_CONFIG_SHEMA) or lacks_keys(PROJECT_FLAGS_SCHEMA):
        with write_transaction(conn) as tx:
            PROJECT_CONFIG_SHEMA.ensure_keys(tx)
            PROJECT_FLAGS_SCHEMA.ensure_keys(tx)
    config = PROJECT_CONFIG_SHEMA.get(conn)
    if not config.id:
        config = ProjectConfig(id=str(uuid.uuid4()), name=name, description=None)
        with write_transaction(conn) as tx:
            PROJECT_CONFIG_SHEMA.set(tx, config)
        logging.info(f"Created new project with id: {config.id}")


def open_project_db(path: str | Path, mode: str = CREATE, name: str | None = None):
    """A connection to project.db, made or upgraded as `mode` allows, then seeded
    (`prepare_project_db`; `name` defaults to the project folder's name)."""
    path = Path(path)
    if mode == CREATE:
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = open_conn(project_db_desc.file, path, mode)
    try:
        prepare_project_db(conn, name or path.parent.name)
    except BaseException:
        conn.close()
        raise
    return conn


@contextmanager
def project_db(path: str | Path, mode: str = CREATE) -> Iterator['ProjectDB']:
    """`with project_db(path) as db`: project.db for the block only (a project not open)."""
    conn = open_project_db(path, mode)
    try:
        yield ProjectDB(conn)
    finally:
        close_conn(conn)


class ProjectDB(DbHelper):
    """project.db (config, flags, UI state, scans) over a connection opened by
    `open_project_db`."""

    def __init__(self, conn):
        super().__init__(conn)
        self.config: ProjectConfig = PROJECT_CONFIG_SHEMA.get(conn)

    def set_name(self, name: str):
        self.config = ProjectConfig(id=self.config.id, name=name, description=self.config.description)
        with write_transaction(self.conn) as tx:
            PROJECT_CONFIG_SHEMA.set(tx, self.config)

    def drop_id_registry(self) -> None:
        """Drop the id registry of an older project.db. Ids are allocated by the file that holds
        the rows now; only the migration of an old data.db read it, so call this once data.db is
        current."""
        if self._table_exists('id_registry'):
            with write_transaction(self.conn) as tx:
                tx.execute("DROP TABLE id_registry")

    # --- Flags ---

    def get_flags(self) -> ProjectFlags:
        return PROJECT_FLAGS_SCHEMA.get(self.conn)

    def get_flag(self, key: str):
        if key not in PROJECT_FLAGS_SCHEMA._field_names:
            raise ValueError(f"Key '{key}' is not a valid project flag.")
        with write_transaction(self.conn) as tx:
            return PROJECT_FLAGS_SCHEMA.get_key(tx, key)

    def set_flag(self, key: str, value) -> None:
        if key not in PROJECT_FLAGS_SCHEMA._field_names:
            raise ValueError(f"Key '{key}' is not a valid project flag.")
        with write_transaction(self.conn) as tx:
            PROJECT_FLAGS_SCHEMA.set_key(tx, key, value)

    # --- Data Access Methods ---

    def set_tab_data(self, tab: TabData):
        with write_transaction(self.conn) as tx:
            TAB_DATA_SCHEMA.upsert(tx, tab)

    def get_tab_data(self, tab_id: str) -> Optional[TabData]:
        rows = TAB_DATA_SCHEMA.get(self.conn, id=tab_id)
        return rows[0] if rows else None

    def get_user_tabs(self, user_id: str) -> List[TabData]:
        return TAB_DATA_SCHEMA.get(self.conn, user_id=user_id)

    def delete_tab_data(self, tab_id: str):
        with write_transaction(self.conn) as tx:
            TAB_DATA_SCHEMA.delete(tx, id=tab_id)

    def set_user_defaults(self, defaults: UserDefaults):
        self.set_user_defaults_bulk([defaults])

    def set_user_defaults_bulk(self, items: list[UserDefaults]):
        """Store each item; one whose data is None is forgotten."""
        with write_transaction(self.conn) as tx:
            for item in items:
                if item.data is None:
                    USER_DEFAULTS_SCHEMA.delete(tx, user_id=item.user_id, key=item.key)
                else:
                    USER_DEFAULTS_SCHEMA.upsert(tx, item)

    def get_user_defaults(self, user_id: str, key: str) -> Optional[UserDefaults]:
        rows = USER_DEFAULTS_SCHEMA.get(self.conn, user_id=user_id, key=key)
        return rows[0] if rows else None

    def get_all_user_defaults(self, user_id: str) -> list[UserDefaults]:
        return USER_DEFAULTS_SCHEMA.get(self.conn, user_id=user_id)

    # --- Scans: one transaction per call ---

    def start_scan(self, source_id: int, mode: int, folder_id: int | None = None,
                   started_at: int | None = None) -> int:
        with write_transaction(self.conn) as tx:
            return scans.start_scan(tx, source_id, mode, folder_id, started_at)

    def finish_scan(self, scan_id: int, finished_at: int | None = None, new_count=None,
                    missing_count=None, changed_count=None, back_count=None) -> None:
        with write_transaction(self.conn) as tx:
            scans.finish_scan(tx, scan_id, finished_at, new_count, missing_count,
                              changed_count, back_count)

    def replace_pending_changes(self, scan_id: int, scope_file_ids, changes) -> None:
        with write_transaction(self.conn) as tx:
            scans.replace_pending_changes(tx, scan_id, scope_file_ids, changes)

    def decide_pending_change(self, change_id: int, decision: int | None) -> None:
        with write_transaction(self.conn) as tx:
            scans.decide_pending_change(tx, change_id, decision)

    def set_path_scans(self, paths: dict) -> None:
        with write_transaction(self.conn) as tx:
            scans.set_path_scans(tx, paths)

    def set_folder_scans(self, folders: dict) -> None:
        with write_transaction(self.conn) as tx:
            scans.set_folder_scans(tx, folders)

    def get_scans(self) -> list[dict]:
        return scans.scans(self.conn)

    def get_pending_changes(self, open_only: bool = False) -> list[dict]:
        return scans.pending_changes(self.conn, open_only)

    def get_pending_old_content_ids(self) -> set[int]:
        return scans.pending_old_content_ids(self.conn)

    def get_path_scans(self) -> dict[int, dict]:
        return scans.path_scans(self.conn)

    def get_paths_added_by(self, scan_id: int) -> list[int]:
        return scans.paths_added_by(self.conn, scan_id)

    def get_folder_scans(self) -> dict[int, int | None]:
        return scans.folder_scans(self.conn)
