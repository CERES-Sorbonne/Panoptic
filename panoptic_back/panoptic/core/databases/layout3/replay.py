"""From-scratch resolution of the whole `entity_log`, to check the result tables against it.

`replay(conn)` folds every logged entity over the enabled commits and applies the dead-owner
rules of 01 §3 in one plain pass, without the incremental machinery of `resolver.Resolver`.
`result_rows(conn)` reads the result tables in the same shape. After any sequence of commits,
undos, redos and deletes the two must be equal (tests; the step 6 migration check).

Covers every logged table. Rows are tuples of the key columns and the logged columns, in the
order of `TableInfo`, without `sequence` and without the observed columns of files and
folders (01 §3: never logged). An instance's row is `(id, key, images)`, `images` the JSON text
of its `instance_images` list in position order; a tag row is `(..., weight)`. Images are logged only when purged (op 3) or brought back
(op 1): an image is alive when it has a row or log rows, and its last active log row is not a
purge; `images` rows are `(id, hash, size)`.
"""
import json
from itertools import groupby

from panoptic.core.databases.layout3 import codec
from panoptic.core.databases.layout3.resolver import (
    RESOLVE_ORDER, ROW_OWNER, drop_gone_images, fold, kind_matches, normalize_weight, read_stored,
    to_stored,
)
from panoptic.core.databases.layout3.table_ids import (
    SUBIMAGES, IMAGES, INSTANCES, PROPERTIES, TABLES, TAGS, TAG_LISTS, TAG_TABLE_IDS,
    VALUE_TABLE_IDS,
)

REPLAYED = RESOLVE_ORDER


def replay(conn, active: set[int] | None = None) -> dict[str, set[tuple]]:
    """Result rows of each replayed table, resolved from the log alone.

    `active` replaces the set of enabled commit ids (default: `commits.active`), to ask what
    the state would be with some commits flipped.
    """
    if active is None:
        active = {r[0] for r in conn.execute("SELECT id FROM commits WHERE active = 1")}
    states: dict[int, dict[tuple, object]] = {t: {} for t in REPLAYED if t != IMAGES}
    purged: dict[int, tuple] = {}   # image id -> (dead now, hash, size), from its purge rows
    rows = conn.execute("SELECT table_id, k1, k2, k3, commit_id, op, value, changes "
                        "FROM entity_log ORDER BY table_id, k1, k2, k3, commit_id")
    for (table_id, k1, k2, k3), group in groupby(rows, key=lambda r: r[:4]):
        if table_id == IMAGES:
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

    image_rows = {r[0]: r for r in conn.execute("SELECT id, hash, size FROM images")}
    for image_id, (dead, h, size) in purged.items():
        if dead:
            image_rows.pop(image_id, None)
        else:
            image_rows.setdefault(image_id, (image_id, h, size))
    images = set(image_rows)
    # an image removed for good (by compaction) has neither log rows nor a row (rows written by
    # plain SQL have no log rows); a file hint is kept as it is
    known_images = images | set(purged)
    lists = {k[0] for k in states[TAG_LISTS]}
    tags = {k[0] for k, s in states[TAGS].items() if s['list_id'] is None or s['list_id'] in lists}
    props = {k[0]: s for k, s in states[PROPERTIES].items()}
    subimages = {k for k in states[SUBIMAGES] if k[0] in images}
    owners = {INSTANCES: {k[0] for k in states[INSTANCES]}, IMAGES: images,
              SUBIMAGES: {k[1] for k in subimages}}

    def value_alive(table_id, key, value):
        p = props.get(key[0])
        if p is None or not kind_matches(table_id, p['dtype'], p['mode']):
            return False
        if key[1] not in owners[ROW_OWNER[table_id]]:
            return False
        if table_id in TAG_TABLE_IDS:
            return key[2] in tags
        return p['dtype'] != codec.TAG or value in tags

    def adjust_instance(state):
        state = {**state, 'images': state.get('images') or []}
        return drop_gone_images(state, lambda i: i not in known_images)

    out = {'images': set(image_rows.values())}
    for table_id in REPLAYED:
        if table_id == IMAGES:
            continue
        info = TABLES[table_id]
        rows = set()
        for key, s in states[table_id].items():
            if table_id == TAGS and key[0] not in tags:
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


def result_rows(conn) -> dict[str, set[tuple]]:
    """The rows of each replayed table, in the shape of `replay`."""
    out = {'images': {(i, bytes(h), size) for i, h, size in conn.execute("SELECT id, hash, size FROM images")}}
    for table_id in REPLAYED:
        if table_id == IMAGES:
            continue
        info = TABLES[table_id]
        n = len(info.keys)
        out[info.table] = {(*k[:n], *v) for k, v in read_stored(conn, info, "1", ()).items()}
    return out
