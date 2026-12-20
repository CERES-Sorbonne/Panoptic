"""Checks of a migrated data.db.

- `check_replay(conn)`: the result tables equal a from-scratch replay of the new log
  (`replay.replay == replay.result_rows`).
- `check_state(builder)`: the new result tables hold what the v2 file's result tables held
  (what the v2 reader served), after the migration's own decisions: modes, conversions and
  text properties, no value for null, dead group references dropped, file values
  on their instances, the mono tag cell's one tag, only alive tags. It reads the v2 result
  tables, not the v2 log, so it checks the log rewrite and the resolution from the other side.
"""
from collections import defaultdict

from panoptic.core.databases.layout3 import codec
from panoptic.core.databases.layout3.migrate_build import (
    _REFUSED, Builder, IMAGE_SYSTEM_KEYS, MigrationError, TAG_DTYPES, convert, text_form, user_id,
    valid_sha1,
)
from panoptic.core.databases.layout3.migrate_source import load_json
from panoptic.core.databases.layout3.replay import replay, result_rows
from panoptic.core.databases.layout3.resolver import same_row
from panoptic.core.databases.layout3.schema import ids_without_row, key_rule_violations
from panoptic.core.databases.layout3.table_ids import (
    CONTENT_TAG_VALUES, CONTENT_VALUES, INSTANCE_TAG_VALUES, INSTANCE_VALUES, MODE_FILE, MODE_INSTANCE,
    SYSTEM_PROPERTY_ROWS,
)

MAX_LISTED = 20


def check_replay(conn) -> dict:
    """Result tables against the replay of the log, per table. Raises MigrationError."""
    want, have = replay(conn), result_rows(conn)
    bad = {t: {'missing': len(want[t] - have[t]), 'extra': len(have[t] - want[t])}
           for t in want if want[t] != have[t]}
    if bad:
        raise MigrationError(f"the result tables are not a replay of the log: {bad}")
    lost = ids_without_row(conn)
    if lost:
        raise MigrationError(f"{len(lost)} logged ids have no base row, e.g. {lost[:5]}")
    keys = key_rule_violations(conn)
    if keys:
        raise MigrationError(f"the unique keys break the key rule: {keys[:5]}")
    return {'tables': len(want), 'rows': sum(len(r) for r in have.values())}


def check_state(b: Builder) -> dict:
    """v2 result tables against the layout 3 result tables. Raises MigrationError listing the
    first differences."""
    src, cur = b.src, b.conn
    problems: list[str] = []

    def compare(what, want: dict, have: dict):
        for k in sorted(want.keys() | have.keys(), key=repr):
            w, h = want.get(k), have.get(k)
            if not same_row(None if w is None else (w,), None if h is None else (h,)):
                problems.append(f"{what} {k}: v2 {w!r}, layout 3 {h!r}")

    # --- schema ---------------------------------------------------------------------------
    v2_groups = {r['id']: r.get('name') for r in src.result_rows('property_groups')}
    compare('group', v2_groups, dict(cur.execute("SELECT id, name FROM property_groups WHERE deleted = 0")))

    alive_props = {}
    # the file's fixed system rows (schema.create_system_rows), whatever v2 held
    want_props = {s.id: (s.dtype, s.mode, s.name, s.access, s.system_key, None, s.tag_list_id)
                  for s in SYSTEM_PROPERTY_ROWS}
    for r in src.result_rows('properties'):
        p = b.props.get(r['id'])
        if p is None:
            problems.append(f"property {r['id']}: alive in v2, no log rows")
            continue
        alive_props[p.v2_id] = p   # values name v2 property ids
        if p.system:
            continue
        group = r.get('property_group_id')
        want_props[p.id] = (p.dtype, p.mode, r.get('name'), r.get('access'), None,
                            group if group in b.alive_groups else None, p.id if p.tag else None)
    have_props = {r[0]: tuple(r[1:]) for r in cur.execute(
        "SELECT id, dtype, mode, name, access, system_key, property_group_id, tag_list_id "
        "FROM properties WHERE deleted = 0")}
    compare('property', want_props, have_props)

    v2_tags = {}
    for r in src.result_rows('tags'):
        parents = load_json(r.get('parents')) or []
        list_id = r.get('list_id')
        v2_tags[r['id']] = (user_id(list_id) if isinstance(list_id, int) else list_id, r.get('value'), r.get('color'),
                            tuple(sorted(p for p in parents if isinstance(p, int))))
    have_tags = {}
    for tid, list_id, value, color, parents in cur.execute(
            "SELECT id, list_id, value, color, parents FROM tags WHERE deleted = 0"):
        have_tags[tid] = (list_id, value, color, tuple(sorted(load_json(parents) or [])))
    compare('tag', v2_tags, have_tags)
    alive_tags = set(v2_tags)

    # --- structure ------------------------------------------------------------------------
    hashes = {i: codec.hex_from_hash(h) for i, h in cur.execute("SELECT id, hash FROM contents WHERE deleted = 0")}
    want_inst, have_inst = {}, {}
    for r in src.instances:
        want_inst[r['id']] = valid_sha1(r.get('sha1'))
    for (iid,) in cur.execute("SELECT id FROM instances WHERE deleted = 0"):
        have_inst[iid] = None
    for iid, image in cur.execute("SELECT instance_id, content_id FROM instance_files WHERE position = 0"):
        have_inst[iid] = hashes.get(image)
    compare('instance image', want_inst, have_inst)
    n_folders = cur.execute("SELECT COUNT(*) FROM folders WHERE deleted = 0").fetchone()[0]
    if n_folders != len(src.folders):
        problems.append(f"folders: v2 {len(src.folders)}, layout 3 {n_folders}")

    # --- values ---------------------------------------------------------------------------
    want: dict[tuple, object] = {}

    def scalar(p, v):
        if v is None:
            return None
        if p.id in b.textified:
            return text_form(v)
        native = convert(p.dtype, v)
        return None if native is _REFUSED else native

    def put(key, native):
        if native is not None:
            want[key] = native

    for r in src.result_rows('instance_values'):
        p = alive_props.get(r['property_id'])
        if p is not None and not p.system and not p.file_mode and p.dtype not in TAG_DTYPES \
                and p.mode == MODE_INSTANCE and r['instance_id'] in b.instances:
            put((INSTANCE_VALUES, p.id, r['instance_id']), scalar(p, load_json(r.get('value'))))
    for r in src.result_rows('sha1_values'):
        p = alive_props.get(r['property_id'])
        sha1 = valid_sha1(r.get('sha1'))
        if p is not None and not p.system and p.dtype not in TAG_DTYPES and p.mode == MODE_FILE \
                and sha1 is not None:
            put((CONTENT_VALUES, p.id, b.contents[sha1]), scalar(p, load_json(r.get('value'))))
    for r in src.result_rows('file_values'):
        p = alive_props.get(r['property_id'])
        if p is None or not p.file_mode:
            continue
        v = load_json(r.get('value'))
        for iid in b.file_instances.get(r['file_id'], []):
            if p.dtype == codec.MULTI_TAGS:
                for t in (v if isinstance(v, list) else []):
                    if t in alive_tags:
                        want[(INSTANCE_TAG_VALUES, p.id, iid, t)] = True
            elif p.dtype == codec.TAG:
                native = scalar(p, v)
                if native in alive_tags:
                    want[(INSTANCE_VALUES, p.id, iid)] = native
            else:
                put((INSTANCE_VALUES, p.id, iid), scalar(p, v))
    for table, mono, multi, image_mode in (('instance_tag_values', INSTANCE_VALUES, INSTANCE_TAG_VALUES, False),
                                           ('sha1_tag_values', CONTENT_VALUES, CONTENT_TAG_VALUES, True)):
        mono_cells = defaultdict(list)
        anchor = 'sha1' if image_mode else 'instance_id'
        for r in src.result_rows(table):
            p = alive_props.get(r['property_id'])
            if p is None or not p.tag or p.file_mode or (p.mode == MODE_FILE) != image_mode:
                continue
            if image_mode:
                sha1 = valid_sha1(r.get('sha1'))
                if sha1 is None:
                    continue
                row_id = b.contents[sha1]
            else:
                row_id = r[anchor]
                if row_id not in b.instances:
                    continue
            if p.dtype == codec.MULTI_TAGS:
                if r['tag_id'] in alive_tags:
                    want[(multi, p.id, row_id, r['tag_id'])] = True
            else:
                mono_cells[(p.id, row_id)].append(r['tag_id'])
        for (pid, row_id), tags in mono_cells.items():
            # v2 keeps one alive row per mono cell (its election); readers drop a dead tag
            winner = max(tags)
            if len(tags) > 1:
                problems.append(f"mono tag cell {(pid, row_id)}: v2 holds {sorted(tags)}")
            if winner in alive_tags:
                want[(mono, pid, row_id)] = winner
    system = {p.system_key: p for p in alive_props.values() if p.system_key in IMAGE_SYSTEM_KEYS}
    for sha1, f in b.first_files.items():
        for key, p in system.items():
            native = convert(p.dtype, f.get(key)) if f.get(key) is not None else None
            if native is not None and native is not _REFUSED:
                want[(CONTENT_VALUES, p.id, b.contents[sha1])] = native

    have: dict[tuple, object] = {}
    for table, sql in ((INSTANCE_VALUES, "SELECT property_id, instance_id, value FROM instance_values WHERE deleted = 0"),
                       (CONTENT_VALUES, "SELECT property_id, content_id, value FROM content_values WHERE deleted = 0")):
        for pid, row_id, value in cur.execute(sql):
            have[(table, pid, row_id)] = value
    # a dead tag's cells stay as hidden rows (readers filter them): only alive tags count
    alive = " WHERE deleted = 0 AND tag_id IN (SELECT id FROM tags WHERE deleted = 0)"
    for table, sql in ((INSTANCE_TAG_VALUES, "SELECT property_id, instance_id, tag_id FROM instance_tag_values" + alive),
                       (CONTENT_TAG_VALUES, "SELECT property_id, content_id, tag_id FROM content_tag_values" + alive)):
        for pid, row_id, tid in cur.execute(sql):
            have[(table, pid, row_id, tid)] = True
    compare('value', want, have)

    result = {'values': len(have), 'properties': len(have_props), 'tags': len(have_tags),
              'instances': len(have_inst), 'differences': len(problems)}
    if problems:
        raise MigrationError(f"{len(problems)} differences between the v2 state and the migrated "
                             "state: " + '; '.join(problems[:MAX_LISTED]))
    return result
