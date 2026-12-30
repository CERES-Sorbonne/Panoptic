"""The tables of data.db: their ids, keys and logged fields, and the rules shared by reads and writes.

A table id names a table in `entity_log` and in `reader.dead_rows`. Files store it: never renumber
or reuse one, only append. 0, 3, 6, 7, 8 and 15 are never given."""
from dataclasses import dataclass
from enum import Enum
from typing import NamedTuple

from panoptic_db.data.codec import ROW_DTYPES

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

# entity_log.op
OP_CREATE = 1
OP_UPDATE = 2
OP_DELETE = 3
OP_ADD = 4   # tag tables: tags are added to the cell, or get another weight
OP_RESTORE = 5   # objects: the deletes of older commits do not count
OP_REMOVE = 6   # tag tables: tags are removed from the cell


class LogKind(Enum):
    """What `entity_log` records for a row of the table."""
    VALUE = 'value'   # the value itself, in `entity_log.value`
    CHANGES = 'changes'   # the fields set, as a JSON object in `entity_log.changes`
    # a change of a multi-tag cell: `entity_log.value` holds the tags set, added or removed (`codec.dump_tags`)
    TAGS = 'tags'


@dataclass(frozen=True)
class TableInfo:
    id: int
    table: str
    keys: tuple[str, ...]   # key columns: k1, k2, then the tag of a multi-tag cell, not in the log
    log: LogKind
    fields: tuple[str, ...] = ()   # the fields of `changes`


TABLES: dict[int, TableInfo] = {t.id: t for t in (
    TableInfo(INSTANCE_VALUES, 'instance_values', ('property_id', 'instance_id'), LogKind.VALUE),
    TableInfo(CONTENT_VALUES, 'content_values', ('property_id', 'content_id'), LogKind.VALUE),
    TableInfo(INSTANCE_TAG_VALUES, 'instance_tag_values', ('property_id', 'instance_id', 'tag_id'),
              LogKind.TAGS),
    TableInfo(CONTENT_TAG_VALUES, 'content_tag_values', ('property_id', 'content_id', 'tag_id'),
              LogKind.TAGS),
    # `contents` is the whole ordered list of content ids, stored in `instance_contents`
    TableInfo(INSTANCES, 'instances', ('id',), LogKind.CHANGES, ('contents',)),
    TableInfo(FILES, 'files', ('id',), LogKind.CHANGES, ('folder_id', 'content_id', 'name', 'created_at')),
    TableInfo(FOLDERS, 'folders', ('id',), LogKind.CHANGES, ('source_id', 'parent', 'name')),
    TableInfo(FILE_SOURCES, 'file_sources', ('id',), LogKind.CHANGES,
              ('dtype', 'name', 'root_url')),
    # a subcontent's zone is in `content_zones`, not logged
    TableInfo(CONTENTS, 'contents', ('id',), LogKind.CHANGES, ('kind', 'hash')),
    TableInfo(PROPERTIES, 'properties', ('id',), LogKind.CHANGES,
              ('dtype', 'mode', 'name', 'writer', 'tag_list_id', 'property_group_id')),
    TableInfo(PROPERTY_GROUPS, 'property_groups', ('id',), LogKind.CHANGES, ('name',)),
    TableInfo(TAGS, 'tags', ('id',), LogKind.CHANGES, ('list_id', 'parents', 'value', 'color')),
    TableInfo(TAG_LISTS, 'tag_lists', ('id',), LogKind.CHANGES, ('name',)),
)}

TABLE_IDS: dict[str, int] = {t.table: t.id for t in TABLES.values()}

VALUE_TABLE_IDS = frozenset({INSTANCE_VALUES, CONTENT_VALUES})
TAG_TABLE_IDS = frozenset({INSTANCE_TAG_VALUES, CONTENT_TAG_VALUES})

# The mode of a property: the kind of row it applies to. 'content' is every content, subcontents included.
MODE_CONTENT = 'content'
MODE_INSTANCE = 'instance'
MODES = frozenset({MODE_CONTENT, MODE_INSTANCE})

# contents.kind. Never renumbered.
KIND_IMAGE = 1
KINDS = (KIND_IMAGE,)

# file_sources.dtype: a folder of a disk, or an IIIF server
SOURCE_TYPES = ('local', 'iiif')

_VALUE_TABLE = {MODE_INSTANCE: INSTANCE_VALUES, MODE_CONTENT: CONTENT_VALUES}
_TAG_TABLE = {MODE_INSTANCE: INSTANCE_TAG_VALUES, MODE_CONTENT: CONTENT_TAG_VALUES}

TABLE_MODE = {**{t: m for m, t in _VALUE_TABLE.items()}, **{t: m for m, t in _TAG_TABLE.items()}}

# Property ids 1..RESERVED_MAX_ID are for the built-ins, which no commit writes.
RESERVED_MAX_ID = 100


class SystemProperty(NamedTuple):
    id: int
    dtype: str
    mode: str
    name: str
    writer: str


SYSTEM_PROPERTY_ROWS = (
    SystemProperty(16, 'text', MODE_CONTENT, 'format', 'system'),
    SystemProperty(17, 'number', MODE_CONTENT, 'width', 'system'),
    SystemProperty(18, 'number', MODE_CONTENT, 'height', 'system'),
    SystemProperty(20, 'number', MODE_CONTENT, 'size', 'system'),
)
SYSTEM_PROPERTY_IDS = {p.name: p.id for p in SYSTEM_PROPERTY_ROWS}


def is_reserved(table_id: int, row_id) -> bool:
    """Whether the row is a system row, or would be."""
    return table_id == PROPERTIES and isinstance(row_id, int) and 0 < row_id <= RESERVED_MAX_ID


def value_table_id(mode: str, dtype: str) -> int:
    """The table that holds the cells of a property."""
    return (_TAG_TABLE if dtype in ROW_DTYPES else _VALUE_TABLE)[mode]


def hidden_cells(table_id: int, dtype: str | None, alias: str = '') -> str | None:
    """SQL condition true on the cells hidden by a dead tag, or None when the table has none.

    A dead tag keeps its cells, so that it can come back with them. `dtype` is the property's type;
    `alias` is the table's alias with its dot. The `+` keeps SQLite on the primary key: readers rely on
    its order."""
    dead = "IN (SELECT id FROM tags WHERE deleted = 1)"
    if table_id in TAG_TABLE_IDS:
        return f"+{alias}tag_id {dead}"
    if dtype == 'tag':   # a value that cannot be a tag id is invalid, not hidden
        return (f"(typeof({alias}value) = 'integer' AND {alias}value >= 1 "
                f"AND +{alias}value {dead})")
    return None


def visible_cells(table_id: int, dtype: str | None, alias: str = '') -> str:
    """SQL (' AND NOT ...', or '') keeping the cells a reader sees."""
    hidden = hidden_cells(table_id, dtype, alias)
    return '' if hidden is None else f" AND NOT {hidden}"
