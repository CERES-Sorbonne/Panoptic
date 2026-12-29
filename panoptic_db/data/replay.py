"""Rebuild the tables from the log alone, to check the stored ones.

`replay` resolves all the active commits in one pass, without the incremental work of
`resolver.Resolver`. `result_rows` reads the stored tables in the same shape. The two must always
be equal."""
import json
from itertools import groupby

from panoptic_db.data import codec
from panoptic_db.data.resolver import (
    RESOLVE_ORDER, ROW_OWNER, drop_contents, fold, kind_matches, read_stored,
    refused_links, to_stored,
)
from panoptic_db.data.table_ids import (
    FILES, FILE_SOURCES, CONTENTS, FOLDERS, INSTANCES, PROPERTIES, TABLES, TAGS,
    TAG_LISTS, TAG_TABLE_IDS, VALUE_TABLE_IDS, hidden_cells,
)


def replay(conn, active: set[int] | None = None, hidden: bool = False) -> dict[str, set[tuple]]:
    """The rows of each table, resolved from the log: key columns, then logged columns.

    `active` replaces the set of active commit ids. `hidden=True` also keeps the cells of dead properties and tags,
    except those of vacuumed tags: compare with `result_rows(conn, hidden=True)`."""
    if active is None:
        active = {r[0] for r in conn.execute("SELECT id FROM commits WHERE active = 1")}
    states: dict[int, dict[tuple, object]] = {t: {} for t in RESOLVE_ORDER}
    rows = conn.execute("SELECT table_id, k1, k2, k3, commit_id, op, value, changes "
                        "FROM entity_log ORDER BY table_id, k1, k2, k3, commit_id")
    last_set = {}   # cell of tags -> the last active commit that set it as a whole; its rows come first (k3 = 0)
    kinds = {}   # property -> its fields that never change, deleted or not
    for (table_id, k1, k2, k3), group in groupby(rows, key=lambda r: r[:4]):
        if table_id == PROPERTIES:
            group = list(group)
            kinds[k1] = next(c for c in (json.loads(r[7]) for r in group if r[7]) if 'dtype' in c)
        if table_id not in states:
            continue
        if table_id in TAG_TABLE_IDS and k3 == 0:
            last_set[(table_id, k1, k2)] = max((r[4] for r in group if r[4] in active), default=0)
            continue
        since = last_set.get((table_id, k1, k2), 0)
        state = fold(TABLES[table_id], [(op, v, c) for _, _, _, _, cid, op, v, c in group
                                        if cid in active and cid >= since])
        if state is not None:
            states[table_id][(k1, k2, k3)] = state

    zone_parents = dict(conn.execute("SELECT content_id, parent_id FROM content_zones"))
    logged_contents = {k[0] for k in states[CONTENTS]}

    def content_alive(i) -> bool:
        return i in logged_contents and (i not in zone_parents or zone_parents[i] in logged_contents)

    content_rows = {k[0]: (k[0], None if s.get('hash') is None else bytes.fromhex(s['hash']))
                    for k, s in states[CONTENTS].items() if content_alive(k[0])}
    contents = set(content_rows)
    lists = {k[0] for k in states[TAG_LISTS]}
    tags = {k[0] for k, s in states[TAGS].items() if s['list_id'] in lists}
    parents = _tag_parents({k[0]: s for k, s in states[TAGS].items() if k[0] in tags})
    folders = _shown_folders({k[0]: s for k, s in states[FOLDERS].items()},
                             {k[0] for k in states[FILE_SOURCES]})
    props = {k[0]: s for k, s in states[PROPERTIES].items()
             if s['tag_list_id'] is None or s['tag_list_id'] in lists}
    owners = {INSTANCES: {k[0] for k in states[INSTANCES]}, CONTENTS: contents}

    def value_alive(table_id, key, value):
        p = kinds.get(key[0]) if hidden else props.get(key[0])
        if p is None or not kind_matches(table_id, p['dtype'], p['mode']):
            return False
        if key[1] not in owners[ROW_OWNER[table_id]]:
            return False
        if table_id in TAG_TABLE_IDS:
            return key[2] in shown
        return p['dtype'] != codec.TAG or value in shown

    # the tags whose cells are kept
    shown = tags
    if hidden:
        vacuumed = {r[0] for r in conn.execute("SELECT tag_id FROM vacuumed_tags")}
        shown = _AllBut(vacuumed - tags)

    def adjust_instance(state):
        return drop_contents(state, lambda i: i not in contents)

    out = {'contents': set(content_rows.values())}
    for table_id in RESOLVE_ORDER:
        if table_id == CONTENTS:
            continue
        info = TABLES[table_id]
        rows = set()
        for key, s in states[table_id].items():
            if table_id == TAGS:
                if key[0] not in tags:
                    continue
                s = {**s, 'parents': parents[key[0]]}
            if table_id == PROPERTIES and key[0] not in props:
                continue
            if table_id == FOLDERS and key[0] not in folders:
                continue
            if table_id == FILES and (s['folder_id'] not in folders or s['content_id'] not in contents):
                continue
            if (table_id in VALUE_TABLE_IDS or table_id in TAG_TABLE_IDS) and not value_alive(table_id, key, s):
                continue
            if table_id == INSTANCES:
                s = adjust_instance(s)
            rows.add((*key[:len(info.keys)], *to_stored(info, s)))
        out[info.table] = rows
    out['zone_labels'] = {(pid, row_id, position, tag_id, weight) for pid, row_id, value in out['content_values']
                          if kinds[pid]['dtype'] == codec.ZONES
                          for position, z in enumerate(codec.decode_value(codec.ZONES, value)) for tag_id, weight in z[5]}
    return out


def _shown_folders(folders: dict, sources: set) -> set:
    """The folders whose parents reach the root of their source, all alive."""
    shown: dict = {}

    def walk(f, seen) -> bool:
        if f in shown:
            return shown[f]
        s = folders.get(f)
        if s is None or f in seen or s['source_id'] not in sources:
            return False
        p = s['parent']
        ok = p is None or walk(p, seen | {f})
        shown[f] = ok
        return ok

    return {f for f in folders if walk(f, frozenset())}


def _tag_parents(tags: dict) -> dict:
    """Each alive tag's parents, without the links that close a loop."""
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
    """The stored rows a reader sees, in the shape of `replay`.

    `hidden=True` keeps the cells of dead properties and tags too, except those of vacuumed tags: such a cell can come
    back while its tag is dead, and stays until the next vacuum."""
    out = {'contents': {(i, None if h is None else bytes(h))
                        for i, h in conn.execute("SELECT id, hash FROM contents WHERE deleted = 0")}}
    for table_id in RESOLVE_ORDER:
        if table_id == CONTENTS:
            continue
        info = TABLES[table_id]
        n = len(info.keys)
        out[info.table] = {(*k[:n], *v) for k, v in read_stored(conn, info, "1", ()).items()}
    out['zone_labels'] = set(conn.execute("SELECT property_id, content_id, position, tag_id, weight FROM zone_labels"))
    dead = {r[0] for r in conn.execute("SELECT id FROM properties WHERE deleted = 1")}
    # the cells to leave out
    tag_pids = json.dumps([r[0] for r in conn.execute("SELECT id FROM properties WHERE dtype = ?  -- any row",
                                                      (codec.TAG,))])
    vacuumed = " AND {col} IN (SELECT tag_id FROM vacuumed_tags)" if hidden else ""
    for table_id in TAG_TABLE_IDS | VALUE_TABLE_IDS:
        info = TABLES[table_id]
        tag_table = table_id in TAG_TABLE_IDS
        cond = hidden_cells(table_id, None if tag_table else codec.TAG)
        if not tag_table:
            cond += " AND property_id IN (SELECT value FROM json_each(?))"
        drop = {tuple(r) for r in conn.execute(
            f"SELECT {', '.join(info.keys)} FROM {info.table} WHERE {cond}"
            + " AND deleted = 0" + vacuumed.format(col='tag_id' if tag_table else 'value'),
            () if tag_table else (tag_pids,))}
        n = len(info.keys)
        out[info.table] = {r for r in out[info.table] if r[:n] not in drop and (hidden or r[0] not in dead)}
    if not hidden:
        out['zone_labels'] = {r for r in out['zone_labels'] if r[0] not in dead}
    return out
