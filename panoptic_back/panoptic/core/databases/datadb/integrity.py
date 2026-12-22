"""Integrity check of data.db: SQLite's `quick_check`, one table (with its indexes) at a time,
so a caller sees progress and may stop between tables.

Not run at open: in WAL mode a killed process leaves the file consistent (SQLite rolls the
unfinished transaction back). Damage comes from a power cut on a drive that lies about its
flushes, a copy of the file while it is open, or a failing disk. The check runs on demand
(Settings › Data) and in the background after an open that found no clean-close stamp.
"""
import sqlite3
from typing import Callable, Optional

#: report(detail, fraction): the table being checked, and how far along (weighted by rows)
Report = Callable[[Optional[str], Optional[float]], None]

#: problems listed at most per table (quick_check(N) stops after N)
MAX_PROBLEMS = 5


def _weight(conn: sqlite3.Connection, table: str) -> int:
    """Rough size of a table: its largest rowid (cheap, read from the B-tree's end)."""
    try:
        return max(1, conn.execute(f'SELECT MAX(rowid) FROM "{table}"').fetchone()[0] or 1)
    except sqlite3.OperationalError:   # WITHOUT ROWID
        return 1000


def check_integrity(conn: sqlite3.Connection, report: Report | None = None,
                    cancelled: Callable[[], bool] | None = None) -> list[str]:
    """Run quick_check on every table of `conn`; returns the problems found (empty: sound).
    `cancelled()` is asked between tables: when True the check stops and returns what it found.
    Read only: it may run beside the writer (WAL)."""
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
