# Copied from panoptic_back/panoptic/core/databases/layout3/table_ids.py by tools/sync_layout3.py.
# Do not edit: change the backend module, then run the tool.
"""Table ids of data.db and what is known about each table (layout §3).

A table id names a table in `entity_log` and in the readers' delete tuples (`reader.dead_rows`), which store its key in k1..k3 in
the order of `TableInfo.keys`, with 0 for an unused part. The numbers are part of the file
format: never renumber or reuse one, only append. 0 and 3 are never used; 6, 7, 8 and 15 are
retired (tables of older layouts).
"""
from dataclasses import dataclass
from enum import Enum
from typing import NamedTuple

INSTANCE_VALUES = 1
CONTENT_VALUES = 2
INSTANCE_TAG_VALUES = 4
CONTENT_TAG_VALUES = 5
INSTANCES = 10
FILES = 11
FOLDERS = 12
FILE_SOURCES = 13
CONTENTS = 14
PROPERTIES = 20
PROPERTY_GROUPS = 21
TAGS = 22
TAG_LISTS = 23

UNUSED_TABLE_IDS = frozenset({0, 3, 6, 7, 8, 15})  # 6, 7, 8 and 15 are retired

# entity_log.op
OP_CREATE = 1
OP_UPDATE = 2
OP_DELETE = 3


class LogKind(Enum):
    """What `entity_log` records for an entity of the table (layout §3, history table)."""
    VALUE = 'value'        # the value, natively, in `entity_log.value` (tables 1, 2)
    CHANGES = 'changes'    # a JSON object of the fields set, in `entity_log.changes`
    # tag rows (tables 4, 5): op 1 adds the row, op 2 changes its weight, op 3 removes it.
    # `entity_log.value` holds the weight (REAL 0..1) of a `weighted_multi_tags` row, NULL for
    # `multi_tags`. See `TableInfo.weighted`.
    TAG_ROW = 'tag_row'


@dataclass(frozen=True)
class TableInfo:
    id: int
    table: str
    keys: tuple[str, ...]          # key columns, in k1, k2, k3 order
    log: LogKind
    fields: tuple[str, ...] = ()   # the fields of `changes` (LogKind.CHANGES)

    @property
    def weighted(self) -> bool:
        """`entity_log.value` may hold a weight (tag rows of `weighted_multi_tags`, layout §3)."""
        return self.log is LogKind.TAG_ROW

    def key_parts(self, row) -> tuple[int, int, int]:
        """(k1, k2, k3) of a row given as a mapping of its columns; unused parts are 0."""
        parts = [row[name] for name in self.keys]
        return tuple(parts + [0] * (3 - len(parts)))


# The logged fields of `changes`. The key columns are not repeated: they are k1..k3.
# layout §3 says "every column but `sequence`" for the schema entities 20-23; `id` is left out
# too, since it is k1.

TABLES: dict[int, TableInfo] = {t.id: t for t in (
    TableInfo(INSTANCE_VALUES, 'instance_values', ('property_id', 'instance_id'), LogKind.VALUE),
    TableInfo(CONTENT_VALUES, 'content_values', ('property_id', 'content_id'), LogKind.VALUE),
    TableInfo(INSTANCE_TAG_VALUES, 'instance_tag_values', ('property_id', 'instance_id', 'tag_id'),
              LogKind.TAG_ROW),
    TableInfo(CONTENT_TAG_VALUES, 'content_tag_values', ('property_id', 'content_id', 'tag_id'),
              LogKind.TAG_ROW),
    # `contents`: the whole ordered list as [content_id, file_id] pairs (layout §3, history); the rows
    # are in `instance_files`, written whole with the instance
    TableInfo(INSTANCES, 'instances', ('id',), LogKind.CHANGES, ('key', 'contents')),
    # `created_at` is logged too (01 lists folder_id, content_id, name): it is set once, when the
    # file is added, and an undone then redone delete must restore it
    TableInfo(FILES, 'files', ('id',), LogKind.CHANGES, ('folder_id', 'content_id', 'name', 'created_at')),
    TableInfo(FOLDERS, 'folders', ('id',), LogKind.CHANGES, ('source_id', 'parent', 'name')),
    TableInfo(FILE_SOURCES, 'file_sources', ('id',), LogKind.CHANGES,
              ('dtype', 'name', 'root_url', 'metadata')),
    # a subcontent logs `hash` null and size 0: its zone is in the register `content_zones`
    TableInfo(CONTENTS, 'contents', ('id',), LogKind.CHANGES, ('kind', 'hash', 'size')),
    TableInfo(PROPERTIES, 'properties', ('id',), LogKind.CHANGES,
              ('dtype', 'mode', 'name', 'access', 'tag_list_id', 'system_key', 'property_group_id')),
    TableInfo(PROPERTY_GROUPS, 'property_groups', ('id',), LogKind.CHANGES, ('name',)),
    TableInfo(TAGS, 'tags', ('id',), LogKind.CHANGES, ('list_id', 'parents', 'value', 'color')),
    TableInfo(TAG_LISTS, 'tag_lists', ('id',), LogKind.CHANGES, ('name',)),
)}

TABLE_IDS: dict[str, int] = {t.table: t.id for t in TABLES.values()}

# Observed state of the structural tables (layout §3 notes): sequenced, never logged, never
# restored by an undo. A row the resolver (re)inserts gets these "unknown" values.
OBSERVED_DEFAULTS: dict[int, dict] = {
    FILES: {'size': 0, 'mtime': 0, 'status': 0},
    FOLDERS: {'status': 0},
}

VALUE_TABLE_IDS = frozenset({INSTANCE_VALUES, CONTENT_VALUES})
TAG_TABLE_IDS = frozenset({INSTANCE_TAG_VALUES, CONTENT_TAG_VALUES})
LOGGED_TABLE_IDS = frozenset(TABLES)   # every table


@dataclass(frozen=True)
class Owned:
    """Rows of `table_id` owned by a row of the owner table: their `column` holds the owner's id.
    `only` narrows the rule; see `OWNS`."""
    table_id: int
    column: str
    only: str | None = None


# layout §3, "One rule for owned rows": a row's death (its dead row) stands for every row it owns. Ownership
# is transitive. A content's subcontents die with it, but they are contents themselves, found
# through the register `content_zones` and given their own dead rows (layout §3 notes, subcontents).
OWNS: dict[int, tuple[Owned, ...]] = {
    CONTENTS: (
        Owned(CONTENT_VALUES, 'content_id'),
        Owned(CONTENT_TAG_VALUES, 'content_id'),
    ),
    INSTANCES: (
        Owned(INSTANCE_VALUES, 'instance_id'),
        Owned(INSTANCE_TAG_VALUES, 'instance_id'),
        # `instance_files` has no table id: it is part of its instance (layout §3, table ids)
    ),
    PROPERTIES: (
        Owned(INSTANCE_VALUES, 'property_id'),
        Owned(CONTENT_VALUES, 'property_id'),
        Owned(INSTANCE_TAG_VALUES, 'property_id'),
        Owned(CONTENT_TAG_VALUES, 'property_id'),
    ),
    TAGS: (
        Owned(INSTANCE_TAG_VALUES, 'tag_id'),
        Owned(CONTENT_TAG_VALUES, 'tag_id'),
        # the `tag` cells holding it: `value` = the tag id, in the `tag` properties of its list
        Owned(INSTANCE_VALUES, 'value', only='tag cell'),
        Owned(CONTENT_VALUES, 'value', only='tag cell'),
    ),
    TAG_LISTS: (
        Owned(TAGS, 'list_id'),
    ),
}

# Property modes (layout §3, `properties.mode`). A 'file' property applies to every content, root
# contents and subcontents alike: one definition, the content value tables (layout §3 notes,
# subcontents).
MODE_FILE = 'file'
MODE_IMAGE_V5 = 'image'   # the 'file' mode before the user_version 6 rename (schema.upgrade_5_to_6)
MODE_INSTANCE = 'instance'
MODES = frozenset({MODE_FILE, MODE_INSTANCE})

# files.kind (layout §3): 1 image. Appended, never renumbered.
KIND_IMAGE = 1

# Row levels: the kind of row a view or a read is about. Not a property mode, and not a
# table: a 'file' property's cells are all in the content tables; the file level is the root
# contents (no `content_zones` row), the subcontent level the others.
LEVEL_INSTANCE = 'instance'
LEVEL_FILE = 'file'
LEVEL_SUBCONTENT = 'subcontent'
LEVEL_SUBIMAGE_ALIAS = 'subimage'   # also accepted for LEVEL_SUBCONTENT (the HTTP and plugin API name)
LEVEL_ALIASES = {LEVEL_SUBIMAGE_ALIAS: LEVEL_SUBCONTENT}


def canonical_level(level):
    """A level with its alias mapped (`subimage` → `subcontent`)."""
    return LEVEL_ALIASES.get(level, level)


# The row table of each level, and the levels of each mode.
LEVEL_ROW_TABLE = {LEVEL_INSTANCE: INSTANCES, LEVEL_FILE: CONTENTS, LEVEL_SUBCONTENT: CONTENTS}
MODE_LEVELS = {MODE_INSTANCE: (LEVEL_INSTANCE,), MODE_FILE: (LEVEL_FILE, LEVEL_SUBCONTENT)}

_VALUE_TABLE = {MODE_INSTANCE: INSTANCE_VALUES, MODE_FILE: CONTENT_VALUES}
_TAG_TABLE = {MODE_INSTANCE: INSTANCE_TAG_VALUES, MODE_FILE: CONTENT_TAG_VALUES}

# The mode of each value / tag table, and the row table that owns its k2.
TABLE_MODE = {**{t: m for m, t in _VALUE_TABLE.items()}, **{t: m for m, t in _TAG_TABLE.items()}}
ROW_OWNER_TABLE = {INSTANCE_VALUES: INSTANCES, INSTANCE_TAG_VALUES: INSTANCES,
                   CONTENT_VALUES: CONTENTS, CONTENT_TAG_VALUES: CONTENTS}

# What a SQL condition on a content id column keeps at each content level (`level_filter`).
_ZONED = "SELECT content_id FROM content_zones"


def level_filter(level, column: str) -> str:
    """An SQL condition (' AND ...', or '') keeping the rows of `column` (a content id) that are
    of the level: root contents for the file level, subcontents for the subcontent level. A
    register row of a dead subcontent matches nothing alive, so it changes nothing."""
    level = canonical_level(level)
    if level == LEVEL_FILE:
        return f" AND {column} NOT IN ({_ZONED})"
    if level == LEVEL_SUBCONTENT:
        return f" AND {column} IN ({_ZONED})"
    return ''

# dtypes whose cells are tag rows (`*_tag_values`), the others are `*_values` cells
DTYPE_MULTI_TAGS = 'multi_tags'
DTYPE_WEIGHTED_MULTI_TAGS = 'weighted_multi_tags'
TAG_ROW_DTYPES = frozenset({DTYPE_MULTI_TAGS, DTYPE_WEIGHTED_MULTI_TAGS})

# Sets of layouts 5 and 6: system multi_tags properties at ids 1-3, each with its tag list at
# the same id. The engine has no sets any more (grouping is app-layer work, with ordinary tag
# properties); the keys stay only for the upgrades of old files.
SYSTEM_KEY_IMAGE_SETS_V5 = 'image_sets'         # id 2 in layout 5
SYSTEM_KEY_FILE_SETS_V6 = 'file_sets'           # id 2 in layout 6
SYSTEM_KEY_SUBIMAGE_SETS_V6 = 'subimage_sets'   # id 3 in layouts 5 and 6
FILE_SETS_ID_V6 = 2


# Reserved system ids (layout §3 notes): ids 1..RESERVED_MAX_ID of `properties` and `tag_lists` are
# system rows, created with the file under commit 0 (schema.create_system_rows) and never
# written by a commit. User rows start at RESERVED_MAX_ID + 1 (sqlite_sequence starts there).
RESERVED_MAX_ID = 1000


class SystemProperty(NamedTuple):
    id: int
    system_key: str
    dtype: str
    mode: str
    name: str
    access: str
    tag_list_id: int | None


# The fixed system rows. NEVER renumber or reuse an id: files store them. A new system row
# takes a new id (from 20) and is added at project open. Ids 1-9 are retired: 1-3 held the set
# properties and their tag lists in layouts 5 and 6. An old file may still hold them.
RETIRED_SYSTEM_IDS = frozenset(range(1, 10))
SYSTEM_TAG_LISTS: dict[int, str] = {}
SYSTEM_PROPERTY_ROWS = (
    # computed or importer-written properties (data/system_properties.py), names = keys
    SystemProperty(10, 'id', 'id', MODE_INSTANCE, 'id', 'read', None),
    SystemProperty(11, 'sha1', 'sha1', MODE_INSTANCE, 'sha1', 'read', None),
    SystemProperty(12, 'file_id', 'number', MODE_INSTANCE, 'file_id', 'read', None),
    SystemProperty(13, 'folder', 'folder', MODE_INSTANCE, 'folder', 'read', None),
    SystemProperty(14, 'name', 'text', MODE_INSTANCE, 'name', 'read', None),
    SystemProperty(15, 'path', 'path', MODE_INSTANCE, 'path', 'read', None),
    SystemProperty(16, 'format', 'text', MODE_FILE, 'format', 'read', None),
    SystemProperty(17, 'width', 'number', MODE_FILE, 'width', 'read', None),
    SystemProperty(18, 'height', 'number', MODE_FILE, 'height', 'read', None),
    SystemProperty(19, 'created_at', 'date', MODE_INSTANCE, 'created_at', 'read', None),
)
SYSTEM_PROPERTY_IDS = {p.system_key: p.id for p in SYSTEM_PROPERTY_ROWS}
RESERVED_TABLES = frozenset({PROPERTIES, TAG_LISTS})


def is_reserved(table_id: int, row_id) -> bool:
    """A system row id of `properties` / `tag_lists` (1..RESERVED_MAX_ID)."""
    return table_id in RESERVED_TABLES and isinstance(row_id, int) and 0 < row_id <= RESERVED_MAX_ID


def value_table_id(mode: str, dtype: str, level: str | None = None) -> int:
    """The table that holds the cells of a property (layout §4): `*_tag_values` for `multi_tags`
    and `weighted_multi_tags`, `*_values` for every other dtype (a `tag` cell is a plain value).
    Every level of a mode has its cells in the same table; `level`, when given, must be one of
    the mode's."""
    levels = MODE_LEVELS.get(mode)
    if levels is None:
        raise ValueError(f"unknown property mode {mode!r}")
    if level is not None and canonical_level(level) not in levels:
        raise ValueError(f"a property of mode {mode!r} has no {level!r} cells")
    table = _TAG_TABLE if dtype in TAG_ROW_DTYPES else _VALUE_TABLE
    return table[mode]



def hidden_cells(table_id: int, dtype: str | None, alias: str = '', layout7: bool = False) -> str | None:
    """SQL condition true on the hidden cells of a value or tag table, or None when the table
    has none: a dead tag keeps its rows and the `tag` cells holding it, hidden until it comes
    back or `vacuum` removes them (layout §3, hidden rows). Every tag id a cell holds has a `tags`
    row (rows never leave), so hidden = the tag row is dead (`tags_dead`). `dtype` is the property's; `alias` the
    table's alias with its dot. `+` keeps SQLite on the primary key: readers rely on key order.
    `layout7`: a layout 7 file (upgrade checks), where a dead tag has no row."""
    dead = "NOT IN (SELECT id FROM tags)" if layout7 else "IN (SELECT id FROM tags WHERE deleted = 1)"
    if table_id in TAG_TABLE_IDS:
        return f"+{alias}tag_id {dead}"
    if dtype == 'tag':   # a value that is no tag id at all (text, 0) is invalid, not hidden
        return (f"(typeof({alias}value) = 'integer' AND {alias}value >= 1 "
                f"AND +{alias}value {dead})")
    return None


def visible_cells(table_id: int, dtype: str | None, alias: str = '') -> str:
    """`hidden_cells` as a filter keeping the cells a reader sees: ' AND NOT ...', or ''."""
    hidden = hidden_cells(table_id, dtype, alias)
    return '' if hidden is None else f" AND NOT {hidden}"
