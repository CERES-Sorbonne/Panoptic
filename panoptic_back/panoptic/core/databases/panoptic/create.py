from panoptic.core.databases.entity_schema import EntitySchema
from panoptic.core.databases.db_description import DbDescription
from panoptic.core.databases.key_value_shema import KeyValueSchema
from panoptic.core.databases.panoptic.models import PanopticConfig, User, UserData, ProjectKey, PluginKey, LegacyMigration

PANOPTIC_CONFIG_SCHEMA = KeyValueSchema(PanopticConfig, 'panoptic_config')
USERS_SCHEMA           = EntitySchema(User,            'users')
PROJECTS_SCHEMA        = EntitySchema(ProjectKey,         'projects')
PLUGINS_SCHEMA         = EntitySchema(PluginKey,          'plugins')
LEGACY_MIGRATIONS_SCHEMA = EntitySchema(LegacyMigration, 'legacy_migrations')
USER_DATA_SCHEMA       = EntitySchema(UserData,        'user_data')

ALL_SCHEMAS = [
    PANOPTIC_CONFIG_SCHEMA,
    USERS_SCHEMA,
    PROJECTS_SCHEMA,
    PLUGINS_SCHEMA,
    LEGACY_MIGRATIONS_SCHEMA,
    USER_DATA_SCHEMA,
]

tables_config = {}
for s in ALL_SCHEMAS:
    tables_config[s.table] = s.create_table_sql()



def _migrate_1_to_2(conn, owner):
    """v1 -> v2: add `legacy_migrations` (old-project migration bookkeeping).

    The open also creates any table missing from `tables`; this step makes the table
    explicitly, so the version bump does not depend on that.
    """
    conn.executescript(LEGACY_MIGRATIONS_SCHEMA.create_table_sql())


def _migrate_2_to_3(conn, owner):
    """v2 -> v3: add `user_data` (per-user key/value store, outside any project)."""
    conn.executescript(USER_DATA_SCHEMA.create_table_sql())


panoptic_db_desc = DbDescription(
    version=3,
    tables=tables_config,
    migrations={1: _migrate_1_to_2, 2: _migrate_2_to_3},
    name='panoptic.db',
)