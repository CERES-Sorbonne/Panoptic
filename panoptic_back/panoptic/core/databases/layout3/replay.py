"""From-scratch resolution of the whole `entity_log`, to check the result tables against it.

`replay(conn)` folds every logged entity over the enabled commits and applies the dead-owner
rules of layout §3 in one plain pass, without the incremental machinery of `resolver.Resolver`.
`result_rows(conn)` reads the result tables in the same shape. After any sequence of commits,
undos, redos and deletes the two must be equal (tests; the migration check).

Replay order (layout §3 notes): a folder shows when its chain of parents reaches its source's root,
a file when its folder shows and its content is alive, an instance's list leaves out contents
not alive, and tag parent links follow the cycle rule (`refused_links`, the one piece shared with
the resolver).

Covers every logged table. Rows are tuples of the key columns and the logged columns, in the
order of `TableInfo`, without `sequence` and without the observed columns of files and
folders (layout §3: never logged). An instance's row is `(id, key, images)`, `images` the JSON text
of its `instance_files` list in position order; a tag row is `(..., weight)`. Contents fold like
any row; their rows are `(id, hash, size)`, `hash` None for a subcontent, which is alive only
while its parent is (its zone, a register, is read from `content_zones`).
"""
import json
from itertools import groupby

from panoptic.core.databases.layout3 import codec
from panoptic.core.databases.layout3.resolver import (
    RESOLVE_ORDER, ROW_OWNER, drop_contents, fold, kind_matches, normalize_weight, read_stored,
    refused_links, to_stored,
)
from panoptic.core.databases.layout3.table_ids import (
    FILES, FILE_SOURCES, CONTENTS, FOLDERS, INSTANCES, PROPERTIES, TABLES, TAGS,
    TAG_LISTS, TAG_TABLE_IDS, VALUE_TABLE_IDS, hidden_cells,
)

REPLAYED = RESOLVE_ORDER


def replay(conn, active: set[int] | None = None, hidden: bool = False) -> dict[str, set[tuple]]:
    """Result rows of each replayed table, resolved from the log alone.

    `active` replaces the set of enabled commit ids (default: `commits.active`), to ask what
    the state would be with some commits flipped. `hidden=True` also keeps the rows and `tag`
    cells of dead tags, which the result tables hold hidden (layout §3, hidden rows), except
    those of the tags `vacuum` removed: compare with `result_rows(conn, hidden=True)`.
    """
    if active is None:
        active = {r[0] for r in conn.execute("SELECT id FROM commits WHERE active = 1")}
    states: dict[int, dict[tuple, object]] = {t: {} for t in REPLAYED}
    rows = conn.execute("SELECT table_id, k1, k2, k3, commit_id, op, value, changes "
                        "FROM entity_log ORDER BY table_id, k1, k2, k3, commit_id")
    for (table_id, k1, k2, k3), group in groupby(rows, key=lambda r: r[:4]):
        if table_id not in states:
            continue
        state = fold(TABLES[table_id], [(op, v, c) for _, _, _, _, cid, op, v, c in group
                                        if cid in active])
        if state is not None:
            states[table_id][(k1, k2, k3)] = state

    zone_parents = dict(conn.execute("SELECT content_id, parent_id FROM content_zones"))
    logged_contents = {k[0] for k in states[CONTENTS]}

    def content_alive(i, seen=()) -> bool:
        if i not in logged_contents or i in seen:
            return False
        return i not in zone_parents or content_alive(zone_parents[i], (*seen, i))

    content_rows = {k[0]: (k[0], None if s.get('hash') is None else bytes.fromhex(s['hash']),
                           s.get('size') or 0)
                    for k, s in states[CONTENTS].items() if content_alive(k[0])}
    contents = set(content_rows)
    lists = {k[0] for k in states[TAG_LISTS]}
    tags = {k[0] for k, s in states[TAGS].items() if s['list_id'] is None or s['list_id'] in lists}
    parents = _tag_parents({k[0]: s for k, s in states[TAGS].items() if k[0] in tags})
    folders = _shown_folders({k[0]: s for k, s in states[FOLDERS].items()},
                             {k[0] for k in states[FILE_SOURCES]})
    props = {k[0]: s for k, s in states[PROPERTIES].items()}
    owners = {INSTANCES: {k[0] for k in states[INSTANCES]}, CONTENTS: contents}

    def value_alive(table_id, key, value):
        p = props.get(key[0])
        if p is None or not kind_matches(table_id, p['dtype'], p['mode']):
            return False
        if key[1] not in owners[ROW_OWNER[table_id]]:
            return False
        if table_id in TAG_TABLE_IDS:
            return key[2] in shown
        return p['dtype'] != codec.TAG or value in shown

    # the tags whose rows a reader sees, or (hidden) whose rows the tables hold
    shown = tags
    if hidden:
        vacuumed = {r[0] for r in conn.execute("SELECT tag_id FROM vacuumed_tags")}
        shown = _AllBut(vacuumed - tags)

    def adjust_instance(state):
        # a file hint is kept as it is
        state = {**state, 'contents': state.get('contents') or []}
        return drop_contents(state, lambda i: i not in contents)

    out = {'contents': set(content_rows.values())}
    for table_id in REPLAYED:
        if table_id == CONTENTS:
            continue
        info = TABLES[table_id]
        rows = set()
        for key, s in states[table_id].items():
            if table_id == TAGS:
                if key[0] not in tags:
                    continue
                s = {**s, 'parents': parents[key[0]]}
            if table_id == FOLDERS and key[0] not in folders:
                continue
            if table_id == FILES and (s['folder_id'] not in folders or s['content_id'] not in contents):
                continue
            if (table_id in VALUE_TABLE_IDS or table_id in TAG_TABLE_IDS) and not value_alive(table_id, key, s):
                continue
            if table_id == INSTANCES:
                s = adjust_instance(s)
            if table_id in TAG_TABLE_IDS:
                s = normalize_weight(props[key[0]]['dtype'], s)
            rows.add((*key[:len(info.keys)], *to_stored(info, s)))
        out[info.table] = rows
    return out


def _shown_folders(folders: dict, sources: set) -> set:
    """The folders (id -> logged state) whose chain of parents reaches the root of their alive
    source through alive folders of that source."""
    shown: dict = {}

    def walk(f, seen) -> bool:
        if f in shown:
            return shown[f]
        s = folders.get(f)
        if s is None or f in seen or s['source_id'] not in sources:
            return False
        p = s['parent']
        ok = p is None or (p in folders and folders[p]['source_id'] == s['source_id']
                           and walk(p, seen | {f}))
        shown[f] = ok
        return ok

    return {f for f in folders if walk(f, frozenset())}


def _tag_parents(tags: dict) -> dict:
    """Each alive tag's parents less the links the cycle rule refuses, per list."""
    out = {}
    by_list: dict = {}
    for tid, s in tags.items():
        by_list.setdefault(s['list_id'], {})[tid] = s['parents']
    for members in by_list.values():
        refused = refused_links({t: [p for p in ps or () if p in members] for t, ps in members.items()})
        for tid, ps in members.items():
            out[tid] = None if ps is None else [p for p in ps if (tid, p) not in refused]
    return out


class _AllBut:
    """Every id but these."""

    def __init__(self, ids):
        self.ids = ids

    def __contains__(self, i):
        return i not in self.ids


def result_rows(conn, hidden: bool = False) -> dict[str, set[tuple]]:
    """The rows of each replayed table, in the shape of `replay`: those a reader sees (the cells
    of a dead tag left out), or with `hidden` every row but those of the tags `vacuum` removed
    (a cell of one may come back while its tag is dead: the next vacuum removes it)."""
    # a layout 7 file (upgrade checks) has no `deleted` column: all its rows are live
    live = any(r[1] == 'deleted' for r in conn.execute("PRAGMA table_info(contents)"))
    alive = " WHERE deleted = 0" if live else ""
    out = {'contents': {(i, None if h is None else bytes(h), size)
                        for i, h, size in conn.execute(f"SELECT id, hash, size FROM contents{alive}")}}
    for table_id in REPLAYED:
        if table_id == CONTENTS:
            continue
        info = TABLES[table_id]
        n = len(info.keys)
        out[info.table] = {(*k[:n], *v) for k, v in read_stored(conn, info, "1", (), live=live).items()}
    # the hidden cells (`hidden_cells`, the readers' rule): left out, or with `hidden` only
    # those of vacuumed tags left out
    tag_pids = json.dumps([r[0] for r in conn.execute(f"SELECT id FROM properties WHERE dtype = ?"
                                                      f"{' AND deleted = 0' if live else ''}",
                                                      (codec.TAG,))])
    vacuumed = " AND {col} IN (SELECT tag_id FROM vacuumed_tags)" if hidden else ""
    for table_id in TAG_TABLE_IDS | VALUE_TABLE_IDS:
        info = TABLES[table_id]
        tag_table = table_id in TAG_TABLE_IDS
        cond = hidden_cells(table_id, None if tag_table else codec.TAG, layout7=not live)
        if not tag_table:
            cond += " AND property_id IN (SELECT value FROM json_each(?))"
        drop = {tuple(r) for r in conn.execute(
            f"SELECT {', '.join(info.keys)} FROM {info.table} WHERE {cond}"
            + (" AND deleted = 0" if live else "") + vacuumed.format(col='tag_id' if tag_table else 'value'),
            () if tag_table else (tag_pids,))}
        n = len(info.keys)
        out[info.table] = {r for r in out[info.table] if r[:n] not in drop}
    return out
