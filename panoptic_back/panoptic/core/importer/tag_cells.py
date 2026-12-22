"""Tag names in a CSV cell: `red,blue`. A name the separator would cut is quoted, as in a CSV:
`"Paris, France",Lyon` (a quote inside a quoted name is doubled)."""
from __future__ import annotations

import re
from typing import Iterable

# A quoted name with nothing but spaces around it, or anything up to the next comma. A quote
# elsewhere is a plain character: `5" disc`.
_NAME = re.compile(r'\s*"((?:[^"]|"")*)"\s*(?:,|$)|([^,]*)(?:,|$)')


def join_tags(names: Iterable[str]) -> str:
    """The cell holding `names`."""
    return ','.join(_quoted(n) for n in names)


def split_tags(cell: str) -> list[str]:
    """The names of a cell, without the empty ones."""
    if '"' not in cell:
        return [n for part in cell.split(',') if (n := part.strip())]
    names = []
    pos = 0
    while pos < len(cell):
        m = _NAME.match(cell, pos)
        name = m[1].replace('""', '"') if m[1] is not None else m[2].strip()
        if name:
            names.append(name)
        pos = m.end()
    return names


def single_tag(cell: str) -> str | None:
    """The name of a one-tag cell. Its comma needs no quotes: `Paris, France` is one name."""
    names = split_tags(cell)
    return names[0] if len(names) == 1 else cell.strip() or None


def _quoted(name: str) -> str:
    if ',' in name or '"' in name or name != name.strip():
        return '"' + name.replace('"', '""') + '"'
    return name
