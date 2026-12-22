from panoptic.core.databases.entity_schema import EntitySchema
from panoptic.core.databases.db_description import DbDescription
from panoptic.core.databases.key_value_shema import KeyValueSchema
from panoptic.core.databases.project import scans
from panoptic.core.databases.project.models import ProjectConfig, ProjectFlags, TabData, UserDefaults

PROJECT_CONFIG_SHEMA = KeyValueSchema(ProjectConfig, 'project_config')
PROJECT_FLAGS_SCHEMA = KeyValueSchema(ProjectFlags, 'project_flags')
TAB_DATA_SCHEMA = EntitySchema(TabData, 'tab_data')
USER_DEFAULTS_SCHEMA = EntitySchema(UserDefaults, 'user_defaults')

ALL_SCHEMAS = [
    PROJECT_CONFIG_SHEMA,
    PROJECT_FLAGS_SCHEMA,
    TAB_DATA_SCHEMA,
    USER_DEFAULTS_SCHEMA,
]


# Build the tables dictionary dynamically
tables_config = {}
for s in ALL_SCHEMAS:
    tables_config[s.table] = s.create_table_sql()

tables_config.update(scans.TABLES)


def _migrate_1_to_2(conn, owner):
    """v1 -> v2: add the scan bookkeeping (`scans`, `pending_changes`, `path_scans`,
    `folder_scans`), which data.db no longer holds."""
    scans.create_tables(conn)


def _migrate_2_to_3(conn, owner):
    """v2 -> v3: drop `plugin_data` (never written: plugins keep their files in
    plugin_data/<slug>/). `id_registry` is dropped by the project once data.db is current
    (`ProjectDB.drop_id_registry`): migrating an old data.db reads it."""
    conn.execute("DROP TABLE IF EXISTS plugin_data")


project_db_desc = DbDescription(
    version=3,
    tables=tables_config,
    migrations={1: _migrate_1_to_2, 2: _migrate_2_to_3},
    name='project.db',
    # added to version 2 files without a version bump
    added_in_place=frozenset({'project_flags'}),
)