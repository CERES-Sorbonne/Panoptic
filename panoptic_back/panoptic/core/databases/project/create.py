from panoptic.core.databases.entity_schema import EntitySchema
from panoptic.core.databases.db_description import DbDescription
from panoptic.core.databases.key_value_shema import KeyValueSchema
from panoptic.core.databases.project import scans
from panoptic.core.databases.project.models import IdRegistry, ProjectConfig, ProjectFlags, PluginData, TabData, UserDefaults

ID_REGISTRY_SHEMA = KeyValueSchema(IdRegistry, 'id_registry')
PROJECT_CONFIG_SHEMA = KeyValueSchema(ProjectConfig, 'project_config')
PROJECT_FLAGS_SCHEMA = KeyValueSchema(ProjectFlags, 'project_flags')
PLUGIN_DATA_SCHEMA = EntitySchema(PluginData, 'plugin_data')
TAB_DATA_SCHEMA = EntitySchema(TabData, 'tab_data')
USER_DEFAULTS_SCHEMA = EntitySchema(UserDefaults, 'user_defaults')

ALL_SCHEMAS = [
    ID_REGISTRY_SHEMA,
    PROJECT_CONFIG_SHEMA,
    PROJECT_FLAGS_SCHEMA,
    PLUGIN_DATA_SCHEMA,
    TAB_DATA_SCHEMA,
    USER_DEFAULTS_SCHEMA,
]


# Build the tables dictionary dynamically
tables_config = {}
for s in ALL_SCHEMAS:
    tables_config[s.table] = s.create_table_sql()

tables_config.update(scans.TABLES)


def _migrate_1_to_2(db):
    """v1 -> v2: add the scan bookkeeping (`scans`, `pending_changes`, `path_scans`,
    `folder_scans`), which data.db no longer holds."""
    scans.create_tables(db.conn)


project_db_desc = DbDescription(
    version=2,
    tables=tables_config,
    migrations={1: _migrate_1_to_2}
)