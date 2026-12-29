"""Integrity check of a SQLite file, one table at a time so that a caller can show progress and stop."""
import sqlite3
from typing import Callable, Optional

# report(table being checked, fraction done)
Report = Callable[[Optional[str], Optional[float]], None]

# problems reported per table
MAX_PROBLEMS = 5


def _weight(conn: sqlite3.Connection, table: str) -> int:
    """Rough size of a table: its largest rowid, which is cheap to read."""
    try:
        return max(1, conn.execute(f'SELECT MAX(rowid) FROM "{table}"').fetchone()[0] or 1)
    except sqlite3.OperationalError:   # WITHOUT ROWID
        return 1000


def check_integrity(conn: sqlite3.Connection, report: Report | None = None,
                    cancelled: Callable[[], bool] | None = None) -> list[str]:
    """Run `quick_check` on every table; returns the problems found, empty when the file is sound.

    `cancelled()` is asked between tables: when true, the check stops and returns what it found."""
    tables = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_schema WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
        "ORDER BY name")]
    weights = {t: _weight(conn, t) for t in tables}
    total = sum(weights.values()) or 1
    done = 0
    problems: list[str] = []
    for t in tables:
        if cancelled and cancelled():
            break
        if report:
            report(t, done / total)
        rows = [r[0] for r in conn.execute(f'PRAGMA quick_check("{t}")')]
        if rows != ['ok']:
            problems += [f'{t}: {r}' for r in rows[:MAX_PROBLEMS]]
        done += weights[t]
    if report:
        report(None, 1.0)
    return problems
