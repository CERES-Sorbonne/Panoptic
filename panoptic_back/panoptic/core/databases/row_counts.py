"""Number of rows per type of a big table keyed (type_id, content_id), kept by triggers.

`COUNT(*) ... GROUP BY type_id` walks a whole index, spread over a file that can be 100+ GB:
about 10 s for 2.9M thumbnails. The count table answers at once. Triggers keep it exact whoever
writes the file (plugins write vectors.db directly)."""


def count_table_sql(counts: str, table: str) -> str:
    """Script that creates `counts` (type_id, count) for `table`, fills it from the rows already
    there (one scan, on the first open of an existing file) and adds its triggers. It holds no
    transaction control: the opener runs it in one write transaction.

    INSERT OR REPLACE runs no delete trigger for the row it replaces, so the replaced row is
    taken off before the insert. The trigger bodies have no conflict clause: SQLite would use the
    one of the statement that fires them. Writers must not use INSERT OR IGNORE on `table`: an
    ignored row that exists would be taken off."""
    return f"""
CREATE TABLE IF NOT EXISTS {counts} (
    type_id INTEGER PRIMARY KEY NOT NULL,
    count INTEGER NOT NULL
);
INSERT OR REPLACE INTO {counts} SELECT type_id, COUNT(*) FROM {table} GROUP BY type_id;
CREATE TRIGGER IF NOT EXISTS {counts}_replace BEFORE INSERT ON {table}
WHEN EXISTS (SELECT 1 FROM {table} WHERE type_id = NEW.type_id AND content_id = NEW.content_id)
BEGIN
    UPDATE {counts} SET count = count - 1 WHERE type_id = NEW.type_id;
END;
CREATE TRIGGER IF NOT EXISTS {counts}_insert AFTER INSERT ON {table}
BEGIN
    INSERT INTO {counts} SELECT NEW.type_id, 0
        WHERE NOT EXISTS (SELECT 1 FROM {counts} WHERE type_id = NEW.type_id);
    UPDATE {counts} SET count = count + 1 WHERE type_id = NEW.type_id;
END;
CREATE TRIGGER IF NOT EXISTS {counts}_delete AFTER DELETE ON {table}
BEGIN
    UPDATE {counts} SET count = count - 1 WHERE type_id = OLD.type_id;
END;
"""


def read_counts(conn, counts: str) -> dict[int, int]:
    """Rows of each type that has some."""
    return dict(conn.execute(f"SELECT type_id, count FROM {counts} WHERE count > 0"))
