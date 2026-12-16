# Copied from panoptic_back/panoptic/core/databases/layout3/table_ids.py by tools/sync_layout3.py.
# Do not edit: change the backend module, then run the tool.
"""Table ids of data.db (layout 5; module name kept from layout 3) and what is known about each table (01 §3).

A table id names a table in `tombstones` and in `entity_log`, which store its key in k1..k3 in
the order of `TableInfo.keys`, with 0 for an unused part. The numbers are part of the file
format: never renumber or reuse one, only append. 0, 3 and 15 are never used.
"""
from dataclasses import dataclass
from enum import Enum
from typing import NamedTuple

INSTANCE_VALUES = 1
FILE_VALUES = 2
INSTANCE_TAG_VALUES = 4
FILE_TAG_VALUES = 5
SUBIMAGE_VALUES = 6
SUBIMAGE_TAG_VALUES = 7
SUBIMAGES = 8
INSTANCES = 10
FILE_PATHS = 11
FOLDERS = 12
FILE_SOURCES = 13
FILES = 14
PROPERTIES = 20
PROPERTY_GROUPS = 21
TAGS = 22
TAG_LISTS = 23

UNUSED_TABLE_IDS = frozenset({0, 3, 15})  # 15 is retired

# entity_log.op
OP_CREATE = 1
OP_UPDATE = 2
OP_DELETE = 3


class LogKind(Enum):
    """What `entity_log` records for an entity of the table (01 §3, history table)."""
    VALUE = 'value'        # the value, natively, in `entity_log.value` (tables 1, 2, 6)
    CHANGES = 'changes'    # a JSON object of the fields set, in `entity_log.changes`
    # tag rows (tables 4, 5, 7): op 1 adds the row, op 2 changes its weight, op 3 removes it.
    # `entity_log.value` holds the weight (REAL 0..1) of a `weighted_multi_tags` row, NULL for
    # `multi_tags` (and sets). See `TableInfo.weighted`.
    TAG_ROW = 'tag_row'
    PRESENCE = 'tag_row'   # alias of TAG_ROW (its layout 3 name), kept for existing callers
    PURGE = 'purge'        # files: only a purge is logged, op 3 with `kind`, `hash` (hex) and `size`


@dataclass(frozen=True)
class TableInfo:
    id: int
    table: str
    keys: tuple[str, ...]          # key columns, in k1, k2, k3 order
    log: LogKind
    fields: tuple[str, ...] = ()   # the fields of `changes` (LogKind.CHANGES and PURGE)

    @property
    def weighted(self) -> bool:
        """`entity_log.value` may hold a weight (tag rows of `weighted_multi_tags`, 01 §3)."""
        return self.log is LogKind.TAG_ROW

    def key_parts(self, row) -> tuple[int, int, int]:
        """(k1, k2, k3) of a row given as a mapping of its columns; unused parts are 0."""
        parts = [row[name] for name in self.keys]
        return tuple(parts + [0] * (3 - len(parts)))


# The logged fields of `changes`. The key columns are not repeated: they are k1..k3.
# 01 §3 says "every column but `sequence`" for the schema entities 20-23; `id` is left out
# too, since it is k1 (confirmed by the step 3 writer).
# A subimage's file_id is k1 of its key, so only the coordinates are logged (01 §3, history).
_SUBIMAGE_FIELDS = ('x0', 'y0', 'x1', 'y1')

TABLES: dict[int, TableInfo] = {t.id: t for t in (
    TableInfo(INSTANCE_VALUES, 'instance_values', ('property_id', 'instance_id'), LogKind.VALUE),
    TableInfo(FILE_VALUES, 'file_values', ('property_id', 'file_id'), LogKind.VALUE),
    TableInfo(INSTANCE_TAG_VALUES, 'instance_tag_values', ('property_id', 'instance_id', 'tag_id'),
              LogKind.TAG_ROW),
    TableInfo(FILE_TAG_VALUES, 'file_tag_values', ('property_id', 'file_id', 'tag_id'),
              LogKind.TAG_ROW),
    TableInfo(SUBIMAGE_VALUES, 'subimage_values', ('property_id', 'subimage_id'), LogKind.VALUE),
    TableInfo(SUBIMAGE_TAG_VALUES, 'subimage_tag_values', ('property_id', 'subimage_id', 'tag_id'),
              LogKind.TAG_ROW),
    TableInfo(SUBIMAGES, 'subimages', ('file_id', 'id'), LogKind.CHANGES, _SUBIMAGE_FIELDS),
    # `files`: the whole ordered list as [file_id, path_id] pairs (01 §3, history); the rows
    # are in `instance_files`, written whole with the instance
    TableInfo(INSTANCES, 'instances', ('id',), LogKind.CHANGES, ('key', 'files')),
    # `created_at` is logged too (01 lists folder_id, file_id, name): it is set once, when the
    # file is added, and an undone then redone delete must restore it (layout3_plan.md step 4)
    TableInfo(FILE_PATHS, 'file_paths', ('id',), LogKind.CHANGES, ('folder_id', 'file_id', 'name', 'created_at')),
    TableInfo(FOLDERS, 'folders', ('id',), LogKind.CHANGES, ('source_id', 'parent', 'name')),
    TableInfo(FILE_SOURCES, 'file_sources', ('id',), LogKind.CHANGES,
              ('dtype', 'name', 'root_url', 'excludes', 'metadata')),
    TableInfo(FILES, 'files', ('id',), LogKind.PURGE, ('kind', 'hash', 'size')),
    TableInfo(PROPERTIES, 'properties', ('id',), LogKind.CHANGES,
              ('dtype', 'mode', 'name', 'access', 'tag_list_id', 'system_key', 'property_group_id')),
    TableInfo(PROPERTY_GROUPS, 'property_groups', ('id',), LogKind.CHANGES, ('name',)),
    TableInfo(TAGS, 'tags', ('id',), LogKind.CHANGES, ('list_id', 'parents', 'value', 'color')),
    TableInfo(TAG_LISTS, 'tag_lists', ('id',), LogKind.CHANGES, ('name',)),
)}

TABLE_IDS: dict[str, int] = {t.table: t.id for t in TABLES.values()}

# Observed state of the structural tables (01 §3 notes): sequenced, never logged, never
# restored by an undo. A row the resolver (re)inserts gets these "unknown" values.
OBSERVED_DEFAULTS: dict[int, dict] = {
    FILE_PATHS: {'size': 0, 'mtime': 0, 'status': 0, 'status_scan_id': None, 'added_scan_id': None},
    FOLDERS: {'status': 0, 'status_scan_id': None},
}

VALUE_TABLE_IDS = frozenset({INSTANCE_VALUES, FILE_VALUES, SUBIMAGE_VALUES})
TAG_TABLE_IDS = frozenset({INSTANCE_TAG_VALUES, FILE_TAG_VALUES, SUBIMAGE_TAG_VALUES})
LOGGED_TABLE_IDS = frozenset(TABLES)   # every table, files for their purges only


@dataclass(frozen=True)
class Owned:
    """Rows of `table_id` owned by a row of the owner table: their `column` holds the owner's id.
    `only` narrows the rule; see `OWNS`."""
    table_id: int
    column: str
    only: str | None = None


# 01 §3, "One rule for owned rows": a row's tombstone stands for every row it owns. Ownership
# is transitive (a subimage owned by a file owns its subimage values).
OWNS: dict[int, tuple[Owned, ...]] = {
    FILES: (
        Owned(FILE_VALUES, 'file_id'),
        Owned(FILE_TAG_VALUES, 'file_id'),
        Owned(SUBIMAGES, 'file_id'),
    ),
    INSTANCES: (
        Owned(INSTANCE_VALUES, 'instance_id'),
        Owned(INSTANCE_TAG_VALUES, 'instance_id'),
        # `instance_files` has no table id: it is part of its instance (01 §3, table ids)
    ),
    SUBIMAGES: (
        Owned(SUBIMAGE_VALUES, 'subimage_id'),
        Owned(SUBIMAGE_TAG_VALUES, 'subimage_id'),
    ),
    PROPERTIES: (
        Owned(INSTANCE_VALUES, 'property_id'),
        Owned(FILE_VALUES, 'property_id'),
        Owned(SUBIMAGE_VALUES, 'property_id'),
        Owned(INSTANCE_TAG_VALUES, 'property_id'),
        Owned(FILE_TAG_VALUES, 'property_id'),
        Owned(SUBIMAGE_TAG_VALUES, 'property_id'),
    ),
    TAGS: (
        Owned(INSTANCE_TAG_VALUES, 'tag_id'),
        Owned(FILE_TAG_VALUES, 'tag_id'),
        Owned(SUBIMAGE_TAG_VALUES, 'tag_id'),
        # the `tag` cells holding it: `value` = the tag id, in the `tag` properties of its list
        Owned(INSTANCE_VALUES, 'value', only='tag cell'),
        Owned(FILE_VALUES, 'value', only='tag cell'),
        Owned(SUBIMAGE_VALUES, 'value', only='tag cell'),
    ),
    TAG_LISTS: (
        Owned(TAGS, 'list_id'),
    ),
}

# Property modes (01 §3, `properties.mode`). A 'file' property applies to files and to
# subimages: one definition, two value tables per kind (01 §3 notes, subimages).
MODE_FILE = 'file'
MODE_IMAGE_V5 = 'image'   # the 'file' mode before the user_version 6 rename (schema.upgrade_5_to_6)
MODE_INSTANCE = 'instance'
MODES = frozenset({MODE_FILE, MODE_INSTANCE})

# files.kind (01 §3): 1 image. Appended, never renumbered.
KIND_IMAGE = 1

# Row levels: the kind of row a cell hangs off. Not a property mode: a 'file' property has
# a file level and a subimage level.
LEVEL_INSTANCE = 'instance'
LEVEL_FILE = 'file'
LEVEL_IMAGE_ALIAS = 'image'   # accepted by the plugin API for LEVEL_FILE (its name before user_version 6)
LEVEL_SUBIMAGE = 'subimage'

# The row table of each level, and the levels of each mode.
LEVEL_ROW_TABLE = {LEVEL_INSTANCE: INSTANCES, LEVEL_FILE: FILES, LEVEL_SUBIMAGE: SUBIMAGES}
MODE_LEVELS = {MODE_INSTANCE: (LEVEL_INSTANCE,), MODE_FILE: (LEVEL_FILE, LEVEL_SUBIMAGE)}

_VALUE_TABLE = {LEVEL_INSTANCE: INSTANCE_VALUES, LEVEL_FILE: FILE_VALUES,
                LEVEL_SUBIMAGE: SUBIMAGE_VALUES}
_TAG_TABLE = {LEVEL_INSTANCE: INSTANCE_TAG_VALUES, LEVEL_FILE: FILE_TAG_VALUES,
              LEVEL_SUBIMAGE: SUBIMAGE_TAG_VALUES}

# The level of each value / tag table, and the row table that owns its k2.
TABLE_LEVEL = {**{t: lv for lv, t in _VALUE_TABLE.items()}, **{t: lv for lv, t in _TAG_TABLE.items()}}
ROW_OWNER_TABLE = {t: LEVEL_ROW_TABLE[lv] for t, lv in TABLE_LEVEL.items()}

# dtypes whose cells are tag rows (`*_tag_values`), the others are `*_values` cells
DTYPE_MULTI_TAGS = 'multi_tags'
DTYPE_WEIGHTED_MULTI_TAGS = 'weighted_multi_tags'
TAG_ROW_DTYPES = frozenset({DTYPE_MULTI_TAGS, DTYPE_WEIGHTED_MULTI_TAGS})

# Sets (01 §3 notes, sets): one system property of dtype 'multi_tags' per kind, each with its
# own tag list, created with the file under commit 0 (schema.create_set_properties).
SYSTEM_KEY_INSTANCE_SETS = 'instance_sets'
SYSTEM_KEY_FILE_SETS = 'file_sets'
SYSTEM_KEY_IMAGE_SETS_V5 = 'image_sets'   # its name before user_version 6
SYSTEM_KEY_SUBIMAGE_SETS = 'subimage_sets'
# system_key -> (mode, the one level it takes cells on)
SET_SYSTEM_KEYS = {
    SYSTEM_KEY_INSTANCE_SETS: (MODE_INSTANCE, LEVEL_INSTANCE),
    SYSTEM_KEY_FILE_SETS: (MODE_FILE, LEVEL_FILE),
    SYSTEM_KEY_SUBIMAGE_SETS: (MODE_FILE, LEVEL_SUBIMAGE),
}


# Reserved system ids (01 §3 notes): ids 1..RESERVED_MAX_ID of `properties` and `tag_lists` are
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
# takes a new id (sets 1-9, other system properties from 10) and is added at project open.
SYSTEM_TAG_LISTS = {1: 'Instance sets', 2: 'Image sets', 3: 'Subimage sets'}
SYSTEM_PROPERTY_ROWS = (
    SystemProperty(1, SYSTEM_KEY_INSTANCE_SETS, DTYPE_MULTI_TAGS, MODE_INSTANCE, 'Instance sets', 'write', 1),
    SystemProperty(2, SYSTEM_KEY_FILE_SETS, DTYPE_MULTI_TAGS, MODE_FILE, 'Image sets', 'write', 2),
    SystemProperty(3, SYSTEM_KEY_SUBIMAGE_SETS, DTYPE_MULTI_TAGS, MODE_FILE, 'Subimage sets', 'write', 3),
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
SET_PROPERTY_IDS = {k: SYSTEM_PROPERTY_IDS[k] for k in SET_SYSTEM_KEYS}
SET_TAG_LIST_IDS = frozenset(p.tag_list_id for p in SYSTEM_PROPERTY_ROWS if p.system_key in SET_SYSTEM_KEYS)
RESERVED_TABLES = frozenset({PROPERTIES, TAG_LISTS})


def is_reserved(table_id: int, row_id) -> bool:
    """A system row id of `properties` / `tag_lists` (1..RESERVED_MAX_ID)."""
    return table_id in RESERVED_TABLES and isinstance(row_id, int) and 0 < row_id <= RESERVED_MAX_ID


def value_table_id(mode: str, dtype: str, level: str | None = None) -> int:
    """The table that holds the cells of a property at one level (01 §4): `*_tag_values` for
    `multi_tags` and `weighted_multi_tags`, `*_values` for every other dtype (a `tag` cell is a
    plain value). `level` defaults to the mode's first level (files for a 'file' property);
    pass `LEVEL_SUBIMAGE` for its subimage cells."""
    levels = MODE_LEVELS.get(mode)
    if levels is None:
        raise ValueError(f"unknown property mode {mode!r}")
    if level is None:
        level = levels[0]
    elif level not in levels:
        raise ValueError(f"a property of mode {mode!r} has no {level!r} cells")
    table = _TAG_TABLE if dtype in TAG_ROW_DTYPES else _VALUE_TABLE
    return table[level]



def hidden_cells(table_id: int, dtype: str | None, alias: str = '') -> str | None:
    """SQL condition true on the hidden cells of a value or tag table, or None when the table
    has none: a dead tag keeps its rows and the `tag` cells holding it, hidden until it comes
    back or `vacuum` removes them (01 §3, hidden rows). `dtype` is the property's; `alias` the
    table's alias with its dot. `+` keeps SQLite on the primary key: readers rely on key order."""
    if table_id in TAG_TABLE_IDS:
        return f"+{alias}tag_id NOT IN (SELECT id FROM tags)"
    if dtype == 'tag':   # a value that is no tag id at all (text, 0) is invalid, not hidden
        return (f"(typeof({alias}value) = 'integer' AND {alias}value >= 1 "
                f"AND +{alias}value NOT IN (SELECT id FROM tags))")
    return None


def visible_cells(table_id: int, dtype: str | None, alias: str = '') -> str:
    """`hidden_cells` as a filter keeping the cells a reader sees: ' AND NOT ...', or ''."""
    hidden = hidden_cells(table_id, dtype, alias)
    return '' if hidden is None else f" AND NOT {hidden}"
