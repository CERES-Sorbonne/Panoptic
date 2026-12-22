import logging
import uuid
from pathlib import Path

from panoptic.core.databases.panoptic.create import (
    panoptic_db_desc,
    PANOPTIC_CONFIG_SCHEMA,
    USERS_SCHEMA,
    PROJECTS_SCHEMA,
    PLUGINS_SCHEMA,
    LEGACY_MIGRATIONS_SCHEMA,
    USER_DATA_SCHEMA,
)
from panoptic.core.databases.panoptic.models import (
    PanopticConfig, User, UserData, ProjectKey, PluginKey, LegacyMigration,
)
from panoptic.core.databases.sqlite_db import DbHelper
from panoptic_datadb.sqlite_file import CREATE, open_conn, write_transaction

DEFAULT_USER_ID = "default"

def prepare_panoptic_db(conn) -> None:
    """Seed a just opened panoptic.db: its config keys, the instance id of a new file, the
    default user."""
    with write_transaction(conn) as tx:
        PANOPTIC_CONFIG_SCHEMA.ensure_keys(tx)
    config = PANOPTIC_CONFIG_SCHEMA.get(conn)
    if not config.id:
        config = PanopticConfig(id=str(uuid.uuid4()), name=config.name, description=config.description)
        with write_transaction(conn) as tx:
            PANOPTIC_CONFIG_SCHEMA.set(tx, config)
        logging.info(f"Created new Panoptic instance with id: {config.id}")
    with write_transaction(conn) as tx:
        if not USERS_SCHEMA.get(tx, id=DEFAULT_USER_ID):
            USERS_SCHEMA.upsert(tx, User(id=DEFAULT_USER_ID, name="default",
                                         description="default user", password_hash=None))


def open_panoptic_db(path: str | Path):
    """A connection to panoptic.db, made or upgraded when needed, then seeded
    (`prepare_panoptic_db`). Its owner closes it."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = open_conn(panoptic_db_desc.file, path, CREATE)
    try:
        prepare_panoptic_db(conn)
    except BaseException:
        conn.close()
        raise
    return conn


class PanopticDB(DbHelper):
    """panoptic.db (projects, users, plugins, config) over a connection opened by
    `open_panoptic_db`."""

    def __init__(self, conn):
        super().__init__(conn)
        self.config: PanopticConfig = PANOPTIC_CONFIG_SCHEMA.get(conn)

    # ------------------------------------------------------------------
    # Projects
    # ------------------------------------------------------------------

    def get_projects(self) -> list[ProjectKey]:
        return PROJECTS_SCHEMA.get(self.conn)

    def add_project(self, id_: str, path: str, name: str = None, excluded_plugins: list[str] = None) -> ProjectKey:
        from pathlib import Path as _Path
        project = ProjectKey(
            id=id_,
            path=path,
            name=name or _Path(path).name,
            excluded_plugins=excluded_plugins or [],
        )
        with write_transaction(self.conn) as tx:
            PROJECTS_SCHEMA.upsert(tx, project)
        return project

    def update_project(self, project: ProjectKey) -> ProjectKey:
        with write_transaction(self.conn) as tx:
            PROJECTS_SCHEMA.upsert(tx, project)
        return project

    def delete_project(self, id_: str) -> None:
        with write_transaction(self.conn) as tx:
            PROJECTS_SCHEMA.delete(tx, id=id_)

    # ------------------------------------------------------------------
    # Users
    # ------------------------------------------------------------------

    def get_users(self) -> list[User]:
        return USERS_SCHEMA.get(self.conn)

    def add_user(self, id_: str, name: str, description: str, password_hash: str = None) -> User:
        user = User(
            id=id_,
            name=name,
            description=description,
            password_hash=password_hash,
        )
        with write_transaction(self.conn) as tx:
            USERS_SCHEMA.upsert(tx, user)
        return user

    def update_user(self, user: User) -> None:
        with write_transaction(self.conn) as tx:
            USERS_SCHEMA.upsert(tx, user)

    def delete_user(self, user_id: str) -> None:
        with write_transaction(self.conn) as tx:
            USERS_SCHEMA.delete(tx, id=user_id)
            USER_DATA_SCHEMA.delete(tx, user_id=user_id)

    # ------------------------------------------------------------------
    # User data  (per-user key/value store, shared by all projects)
    # ------------------------------------------------------------------

    def get_user_data(self, user_id: str, key: str) -> UserData | None:
        rows = USER_DATA_SCHEMA.get(self.conn, user_id=user_id, key=key)
        return rows[0] if rows else None

    def set_user_data(self, data: UserData) -> None:
        """Store the item; with data None it is forgotten."""
        with write_transaction(self.conn) as tx:
            if data.data is None:
                USER_DATA_SCHEMA.delete(tx, user_id=data.user_id, key=data.key)
            else:
                USER_DATA_SCHEMA.upsert(tx, data)

    # ------------------------------------------------------------------
    # Plugins
    # ------------------------------------------------------------------

    def get_plugins(self) -> list[PluginKey]:
        return PLUGINS_SCHEMA.get(self.conn)

    def add_plugin(self, id_: str, install_path: str, source_type: str, source_path: str) -> PluginKey:
        plugin = PluginKey(
            id=id_,
            install_path=install_path,
            source_type=source_type,
            source_path=source_path,
        )
        with write_transaction(self.conn) as tx:
            PLUGINS_SCHEMA.upsert(tx, plugin)
        return plugin

    def update_plugin(self, plugin: PluginKey) -> None:
        with write_transaction(self.conn) as tx:
            PLUGINS_SCHEMA.upsert(tx, plugin)

    def delete_plugin(self, plugin_id: str) -> None:
        with write_transaction(self.conn) as tx:
            PLUGINS_SCHEMA.delete(tx, id=plugin_id)

    # ------------------------------------------------------------------
    # Config
    # ------------------------------------------------------------------

    def set_config_key(self, key: str, value) -> PanopticConfig:
        with write_transaction(self.conn) as tx:
            PANOPTIC_CONFIG_SCHEMA.set_key(tx, key, value)
        self.config = PANOPTIC_CONFIG_SCHEMA.get(self.conn)
        return self.config

    # ------------------------------------------------------------------
    # Legacy migrations  (old 0.x projects already migrated or dismissed)
    # ------------------------------------------------------------------

    def get_legacy_migrations(self) -> list[LegacyMigration]:
        return LEGACY_MIGRATIONS_SCHEMA.get(self.conn)

    def get_legacy_migration(self, legacy_path: str) -> LegacyMigration | None:
        rows = LEGACY_MIGRATIONS_SCHEMA.get(self.conn, legacy_path=legacy_path)
        return rows[0] if rows else None

    def set_legacy_migration(self, migration: LegacyMigration) -> LegacyMigration:
        with write_transaction(self.conn) as tx:
            LEGACY_MIGRATIONS_SCHEMA.upsert(tx, migration)
        return migration

    def delete_legacy_migration(self, legacy_path: str) -> None:
        with write_transaction(self.conn) as tx:
            LEGACY_MIGRATIONS_SCHEMA.delete(tx, legacy_path=legacy_path)
