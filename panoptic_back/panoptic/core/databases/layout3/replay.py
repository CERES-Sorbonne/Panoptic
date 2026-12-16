"""From-scratch resolution of the whole `entity_log`, to check the result tables against it.

`replay(conn)` folds every logged entity over the enabled commits and applies the dead-owner
rules of 01 §3 in one plain pass, without the incremental machinery of `resolver.Resolver`.
`result_rows(conn)` reads the result tables in the same shape. After any sequence of commits,
undos, redos and deletes the two must be equal (tests; the step 6 migration check).

Replay order (01 §3 notes): a folder shows when its chain of parents reaches its source's root,
a file when its folder shows and its image is alive, an instance's list leaves out images not
alive, and tag parent links follow the cycle rule (`refused_links`, the one piece shared with
the resolver).

Covers every logged table. Rows are tuples of the key columns and the logged columns, in the
order of `TableInfo`, without `sequence` and without the observed columns of files and
folders (01 §3: never logged). An instance's row is `(id, key, images)`, `images` the JSON text
of its `instance_files` list in position order; a tag row is `(..., weight)`. Images are logged only when purged (op 3) or brought back
(op 1): an image is alive when it has a row or log rows, and its last active log row is not a
purge; `images` rows are `(id, hash, size)`.
"""
import json
from itertools import groupby

from panoptic.core.databases.layout3 import codec
from panoptic.core.databases.layout3.resolver import (
    RESOLVE_ORDER, ROW_OWNER, drop_images, fold, kind_matches, normalize_weight, read_stored,
    refused_links, to_stored,
)
from panoptic.core.databases.layout3.table_ids import (
    SUBIMAGES, FILE_PATHS, FILE_SOURCES, FILES, FOLDERS, INSTANCES, PROPERTIES, TABLES, TAGS,
    TAG_LISTS, TAG_TABLE_IDS, VALUE_TABLE_IDS, hidden_cells,
)

REPLAYED = RESOLVE_ORDER


def replay(conn, active: set[int] | None = None, hidden: bool = False) -> dict[str, set[tuple]]:
    """Result rows of each replayed table, resolved from the log alone.

    `active` replaces the set of enabled commit ids (default: `commits.active`), to ask what
    the state would be with some commits flipped. `hidden=True` also keeps the rows and `tag`
    cells of dead tags, which the result tables hold hidden (01 §3, hidden rows), except
    those of the tags `vacuum` removed: compare with `result_rows(conn, hidden=True)`.
    """
    if active is None:
        active = {r[0] for r in conn.execute("SELECT id FROM commits WHERE active = 1")}
    states: dict[int, dict[tuple, object]] = {t: {} for t in REPLAYED if t != FILES}
    purged: dict[int, tuple] = {}   # image id -> (dead now, hash, size), from its purge rows
    rows = conn.execute("SELECT table_id, k1, k2, k3, commit_id, op, value, changes "
                        "FROM entity_log ORDER BY table_id, k1, k2, k3, commit_id")
    for (table_id, k1, k2, k3), group in groupby(rows, key=lambda r: r[:4]):
        if table_id == FILES:
            group = list(group)
            data = json.loads(group[-1][7] or '{}')
            ops = [r[5] for r in group if r[4] in active]
            purged[k1] = (bool(ops) and ops[-1] == 3, bytes.fromhex(data['hash']), data['size'])
            continue
        if table_id not in states:
            continue
        state = fold(TABLES[table_id], [(op, v, c) for _, _, _, _, cid, op, v, c in group
                                        if cid in active])
        if state is not None:
            states[table_id][(k1, k2, k3)] = state

    image_rows = {r[0]: r for r in conn.execute("SELECT id, hash, size FROM files")}
    for file_id, (dead, h, size) in purged.items():
        if dead:
            image_rows.pop(file_id, None)
        else:
            image_rows.setdefault(file_id, (file_id, h, size))
    images = set(image_rows)
    lists = {k[0] for k in states[TAG_LISTS]}
    tags = {k[0] for k, s in states[TAGS].items() if s['list_id'] is None or s['list_id'] in lists}
    parents = _tag_parents({k[0]: s for k, s in states[TAGS].items() if k[0] in tags})
    folders = _shown_folders({k[0]: s for k, s in states[FOLDERS].items()},
                             {k[0] for k in states[FILE_SOURCES]})
    props = {k[0]: s for k, s in states[PROPERTIES].items()}
    subimages = {k for k in states[SUBIMAGES] if k[0] in images}
    owners = {INSTANCES: {k[0] for k in states[INSTANCES]}, FILES: images,
              SUBIMAGES: {k[1] for k in subimages}}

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
        state = {**state, 'files': state.get('files') or []}
        return drop_images(state, lambda i: i not in images)

    out = {'files': set(image_rows.values())}
    for table_id in REPLAYED:
        if table_id == FILES:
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
            if table_id == FILE_PATHS and (s['folder_id'] not in folders or s['file_id'] not in images):
                continue
            if table_id == SUBIMAGES and key not in subimages:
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
    out = {'files': {(i, bytes(h), size) for i, h, size in conn.execute("SELECT id, hash, size FROM files")}}
    for table_id in REPLAYED:
        if table_id == FILES:
            continue
        info = TABLES[table_id]
        n = len(info.keys)
        out[info.table] = {(*k[:n], *v) for k, v in read_stored(conn, info, "1", ()).items()}
    # the hidden cells (`hidden_cells`, the readers' rule): left out, or with `hidden` only
    # those of vacuumed tags left out
    tag_pids = json.dumps([r[0] for r in conn.execute("SELECT id FROM properties WHERE dtype = ?",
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
            + vacuumed.format(col='tag_id' if tag_table else 'value'),
            () if tag_table else (tag_pids,))}
        n = len(info.keys)
        out[info.table] = {r for r in out[info.table] if r[:n] not in drop}
    return out
