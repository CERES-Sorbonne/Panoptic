import logging
import uuid
from pathlib import Path
from typing import Union, List, TypeVar, Optional

# From your provided snippets
from panoptic.core.databases.project.create import (
    project_db_desc,
    ID_REGISTRY_SHEMA,  # The KeyValueSchema instance
    TAB_DATA_SCHEMA,
    PLUGIN_DATA_SCHEMA,
    USER_DEFAULTS_SCHEMA, PROJECT_CONFIG_SHEMA, PROJECT_FLAGS_SCHEMA
)
from panoptic.core.databases.project import scans
from panoptic.core.databases.project.models import TabData, PluginData, UserDefaults, ProjectConfig, ProjectFlags
from panoptic.core.databases.sqlite_db import SQLiteWriter
from panoptic.models.models import Tag, Property, Instance
from panoptic.core.databases.data.models import File, Folder, FileSource
from panoptic.core.databases.media.models import ImageType, VectorType, Map

T = TypeVar("T")


class ProjectDB(SQLiteWriter):
    def __init__(self, path: str | Path):
        super().__init__(path, description=project_db_desc)
        self.config: ProjectConfig = ProjectConfig()

    def start(self, name: str = None):
        super().start()
        with self.transaction() as tx:
            ID_REGISTRY_SHEMA.ensure_keys(tx)
            PROJECT_CONFIG_SHEMA.ensure_keys(tx)
            PROJECT_FLAGS_SCHEMA.ensure_keys(tx)

        self.config = PROJECT_CONFIG_SHEMA.get(self.conn)
        if not self.config.id:
            self.config = ProjectConfig(id=str(uuid.uuid4()), name=name or self.db_path.parent.name, description=None)
            with self.transaction() as tx:
                PROJECT_CONFIG_SHEMA.set(tx, self.config)
            logging.info(f"Created new project with id: {self.config.id}")

        logging.info("ProjectDB registry initialized.")

    def set_name(self, name: str):
        self.config = ProjectConfig(id=self.config.id, name=name, description=self.config.description)
        with self.transaction() as tx:
            PROJECT_CONFIG_SHEMA.set(tx, self.config)


    # --- Flags ---

    def get_flags(self) -> ProjectFlags:
        return PROJECT_FLAGS_SCHEMA.get(self.conn)

    def get_flag(self, key: str):
        if key not in PROJECT_FLAGS_SCHEMA._field_names:
            raise ValueError(f"Key '{key}' is not a valid project flag.")
        with self.transaction() as tx:
            return PROJECT_FLAGS_SCHEMA.get_key(tx, key)

    def set_flag(self, key: str, value) -> None:
        if key not in PROJECT_FLAGS_SCHEMA._field_names:
            raise ValueError(f"Key '{key}' is not a valid project flag.")
        with self.transaction() as tx:
            PROJECT_FLAGS_SCHEMA.set_key(tx, key, value)

    def allocate(self, key: str, number: int = 1) -> Union[int, range]:
        """
        Generic allocation logic using ID_REGISTRY_SHEMA.
        Returns a single int if number=1, or a range if number > 1.
        """
        # ID_REGISTRY_SHEMA._field_names contains ['files', 'folders', etc.]
        if key not in ID_REGISTRY_SHEMA._field_names:
            raise ValueError(f"Key '{key}' is not a valid registry key.")

        with self.transaction() as tx:
            # 1. Get current ID (KeyValueSchema handles JSON loads and defaults)
            current_id = ID_REGISTRY_SHEMA.get_key(tx, key)

            # 2. Calculate next boundary
            next_id = current_id + number

            # 3. Save back (KeyValueSchema handles JSON dumps and upsert)
            ID_REGISTRY_SHEMA.set_key(tx, key, next_id)

            if number > 1:
                return range(current_id, next_id)
            return current_id

    def _handle_allocation(self, key: str, items_or_n: Union[List[T], int]) -> Union[int, range, List[T]]:
        """Polymorphic helper to support Registry-style (int) or List-style (objects)."""
        if isinstance(items_or_n, int):
            return self.allocate(key, items_or_n)

        n = len(items_or_n)
        if n == 0:
            return items_or_n

        ids = self.allocate(key, n)
        # Ensure we have an iterable for zip (range is already iterable)
        id_iter = ids if isinstance(ids, range) else [ids]

        for obj, id_val in zip(items_or_n, id_iter):
            obj.id = id_val

        return items_or_n

    # --- Allocation Wrappers ---

    def allocate_file_sources(self, val: Union[List[FileSource], int] = 1):
        return self._handle_allocation('file_sources', val)

    def allocate_folders(self, val: Union[List[Folder], int] = 1):
        return self._handle_allocation('folders', val)

    def allocate_files(self, val: Union[List[File], int] = 1):
        return self._handle_allocation('files', val)

    def allocate_instances(self, val: Union[List[Instance], int] = 1):
        return self._handle_allocation('instances', val)

    def allocate_properties(self, val: Union[List[Property], int] = 1):
        return self._handle_allocation('properties', val)

    def allocate_tags(self, val: Union[List[Tag], int] = 1):
        return self._handle_allocation('tags', val)

    def allocate_property_groups(self, val: Union[List, int] = 1):
        return self._handle_allocation('property_groups', val)

    def allocate_maps(self, val: Union[List[Map], int] = 1):
        return self._handle_allocation('maps', val)

    def allocate_vector_types(self, val: Union[List[VectorType], int] = 1):
        return self._handle_allocation('vector_types', val)

    def allocate_image_types(self, val: Union[List[ImageType], int] = 1):
        return self._handle_allocation('image_types', val)

    # --- Data Access Methods ---

    def set_tab_data(self, tab: TabData):
        with self.transaction() as tx:
            TAB_DATA_SCHEMA.upsert(tx, tab)

    def get_tab_data(self, tab_id: str) -> Optional[TabData]:
        rows = TAB_DATA_SCHEMA.get(self.conn, id=tab_id)
        return rows[0] if rows else None

    def get_user_tabs(self, user_id: str) -> List[TabData]:
        return TAB_DATA_SCHEMA.get(self.conn, user_id=user_id)

    def delete_tab_data(self, tab_id: str):
        with self.transaction() as tx:
            TAB_DATA_SCHEMA.delete(tx, id=tab_id)

    def set_plugin_data(self, data: PluginData):
        with self.transaction() as tx:
            PLUGIN_DATA_SCHEMA.upsert(tx, data)

    def get_plugin_data(self, plugin_id: int, key: str) -> Optional[PluginData]:
        rows = PLUGIN_DATA_SCHEMA.get(self.conn, plugin_id=plugin_id, key=key)
        return rows[0] if rows else None

    def set_user_defaults(self, defaults: UserDefaults):
        with self.transaction() as tx:
            USER_DEFAULTS_SCHEMA.upsert(tx, defaults)

    def set_user_defaults_bulk(self, items: list[UserDefaults]):
        with self.transaction() as tx:
            for item in items:
                USER_DEFAULTS_SCHEMA.upsert(tx, item)

    def get_user_defaults(self, user_id: str, key: str) -> Optional[UserDefaults]:
        rows = USER_DEFAULTS_SCHEMA.get(self.conn, user_id=user_id, key=key)
        return rows[0] if rows else None

    def get_all_user_defaults(self, user_id: str) -> list[UserDefaults]:
        return USER_DEFAULTS_SCHEMA.get(self.conn, user_id=user_id)

    # --- Scans (note 04): one transaction per call ---

    def start_scan(self, source_id: int, mode: int, folder_id: int | None = None,
                   started_at: int | None = None) -> int:
        with self.transaction() as tx:
            return scans.start_scan(tx, source_id, mode, folder_id, started_at)

    def finish_scan(self, scan_id: int, finished_at: int | None = None, new_count=None,
                    missing_count=None, changed_count=None, back_count=None) -> None:
        with self.transaction() as tx:
            scans.finish_scan(tx, scan_id, finished_at, new_count, missing_count,
                              changed_count, back_count)

    def replace_pending_changes(self, scan_id: int, scope_path_ids, changes) -> None:
        with self.transaction() as tx:
            scans.replace_pending_changes(tx, scan_id, scope_path_ids, changes)

    def decide_pending_change(self, change_id: int, decision: int | None) -> None:
        with self.transaction() as tx:
            scans.decide_pending_change(tx, change_id, decision)

    def set_path_scans(self, paths: dict) -> None:
        with self.transaction() as tx:
            scans.set_path_scans(tx, paths)

    def set_folder_scans(self, folders: dict) -> None:
        with self.transaction() as tx:
            scans.set_folder_scans(tx, folders)

    def get_scans(self) -> list[dict]:
        return scans.scans(self.conn)

    def get_pending_changes(self, open_only: bool = False) -> list[dict]:
        return scans.pending_changes(self.conn, open_only)

    def get_pending_old_file_ids(self) -> set[int]:
        return scans.pending_old_file_ids(self.conn)

    def get_path_scans(self) -> dict[int, dict]:
        return scans.path_scans(self.conn)

    def get_paths_added_by(self, scan_id: int) -> list[int]:
        return scans.paths_added_by(self.conn, scan_id)

    def get_folder_scans(self) -> dict[int, int | None]:
        return scans.folder_scans(self.conn)
