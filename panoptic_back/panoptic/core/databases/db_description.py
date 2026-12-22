import sqlite3
from dataclasses import dataclass, field
from functools import cached_property
from typing import Dict, Callable, Any

from panoptic_datadb.sqlite_file import DbFile, VersionTable, table_file


@dataclass
class DbDescription:
    """
    Metadata describing a database's schema and lifecycle.

    version: The current software version for this DB (stored in its `_version` table).
    tables: A dictionary mapping table names to their CREATE TABLE SQL statements
            (`IF NOT EXISTS`, no transaction control).
    migrations: A map of {current_version: step}; `step(conn, owner)` brings the file to the
                next version (`sqlite_file.migrate`; `owner` is what the opener passed).
    page_size: SQLite page size of a new file (None: SQLite's default). An existing file keeps
               the page size it was created with.
    name: the file's name, for messages.
    added_in_place: tables a file at `version` may lack (added without a version bump): open
                    makes them. Any other missing table means the file is damaged.
    detect_types: sqlite3 `detect_types` of the connections (PARSE_DECLTYPES: TIMESTAMP
                  columns read back as datetime).
    """
    version: int
    tables: Dict[str, str]
    migrations: Dict[int, Callable[[Any], None]] = field(default_factory=dict)
    page_size: int | None = None
    name: str = 'database'
    added_in_place: frozenset = frozenset()
    detect_types: int = sqlite3.PARSE_DECLTYPES

    @cached_property
    def file(self) -> DbFile:
        """The `DbFile` this description opens with (`sqlite_file.open_conn`)."""
        return table_file(self.name, VersionTable(self.version, self.migrations), self.tables,
                          page_size=self.page_size, added_in_place=self.added_in_place,
                          detect_types=self.detect_types)
