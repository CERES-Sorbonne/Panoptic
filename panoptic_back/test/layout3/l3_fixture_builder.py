"""Test-only: a layout 3 data.db holding the same *state* as a step 1 v2 fixture, for the
adapter shape tests (layout3_plan.md step 5).

Not a migration (step 6): no history is carried over. Schema and values go through the step 3
writer (two commits), structure through plain SQL by the 01 §3 DDL (step 4 has no writer yet).
The state comes from the fixture's `expected.json` (what v2 served) and, for the structure,
from its `data.db`, opened read-only.

Rules used, from the plan: one file source per imported root (D21: root folder named '',
`root_url` = the root's path), file-mode properties become instance-mode (D7), `key = str(id)`
(D8), image hash `0x01` + digest (D9), one tag list per tag property with id = property id
(D15). A value layout 3 refuses (mistyped, invalid date, a hash that is not a sha1) is left
out and listed in `Built.skipped`.
"""
import json
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from panoptic.core.databases.data.system_properties import SYSTEM_PROPERTY_MAP
from panoptic.core.databases.layout3 import codec
from panoptic.core.databases.layout3.schema import create_set_properties, open_data_db, write_transaction
from panoptic.core.databases.layout3.table_ids import PROPERTIES, PROPERTY_GROUPS, TAGS, TAG_LISTS
from panoptic.core.databases.layout3.writer import Create, Update, Value, Writer

FIXTURES = Path(__file__).resolve().parents[1] / 'data' / 'layout3' / 'v2'
TAG_DTYPES = {'tag', 'multi_tags'}
IMAGE_SYSTEM = ('width', 'height', 'format')


@dataclass
class Built:
    conn: sqlite3.Connection
    expected: dict
    skipped: set = field(default_factory=set)      # (instance id, property id) not written
    file_props: set = field(default_factory=set)   # v2 file-mode user properties (now instance)
    split_sources: dict = field(default_factory=dict)  # root folder id -> new source id
    dangling_groups: set = field(default_factory=set)  # properties whose v2 group is deleted


def expected(name: str) -> dict:
    return json.loads((FIXTURES / name / 'expected.json').read_text())


def _l3_mode(p: dict) -> str:
    if p['system_key']:
        return 'file' if p['system_key'] in IMAGE_SYSTEM else 'instance'
    return 'file' if p['mode'] == 'sha1' else 'instance'


def _sha1_ok(s) -> bool:
    try:
        codec.hash_from_hex(s)
        return True
    except codec.ValueTypeError:
        return False


def _ms_from_local(text):
    """v2 `files.created_at` (local naive) → UTC ms (D18); 0 when unknown."""
    if not text:
        return 0
    return round(datetime.fromisoformat(text).timestamp() * 1000)


def _native_ok(dtype, value) -> bool:
    try:
        codec.encode_value(dtype, value)
        return True
    except (codec.ValueTypeError, ValueError):
        return False


def build(name: str, path) -> Built:
    exp = expected(name)
    v2 = sqlite3.connect(f"file:{FIXTURES / name / 'data.db'}?mode=ro&immutable=1", uri=True)
    conn = open_data_db(path, sets=False)   # v2 ids first, the set properties above them
    w = Writer(conn)
    built = Built(conn, exp)
    init = exp['init_state']
    props = init['properties']
    built.file_props = {p['id'] for p in props if p['mode'] == 'file' and not p['system_key']}

    # ids: reserve up to the largest v2 id (deleted rows included), then write with explicit ids
    max_of = lambda table: v2.execute(f"SELECT COALESCE(MAX(id), 0) FROM {table}").fetchone()[0]
    w.reserve_ids('properties', max_of('properties'))
    w.reserve_ids('tag_lists', max_of('properties'))
    w.reserve_ids('tags', max_of('tags'))
    w.reserve_ids('property_groups', max_of('property_groups'))

    rows = [Update(PROPERTY_GROUPS, g['id'], {'name': g['name']}) for g in init['property_groups']]
    alive_groups = {g['id'] for g in init['property_groups']}
    for p in props:
        # v2 keeps a reference to a deleted group; the writer refuses a dangling reference
        group = p['property_group_id'] if p['property_group_id'] in alive_groups else None
        if group != p['property_group_id']:
            built.dangling_groups.add(p['id'])
        is_tag = p['dtype'] in TAG_DTYPES and not p['system_key']
        if is_tag:
            rows.append(Update(TAG_LISTS, p['id'], {'name': p['name']}))
        rows.append(Update(PROPERTIES, p['id'], {
            'dtype': p['dtype'], 'mode': _l3_mode(p), 'name': p['name'], 'access': p['access'],
            'system_key': p['system_key'], 'property_group_id': group,
            'tag_list_id': p['id'] if is_tag else None}))
    for t in init['tags']:
        rows.append(Update(TAGS, t['id'], {'list_id': t['list_id'], 'parents': t['parents'],
                                        'value': t['value'], 'color': t['color']}))
    if rows:
        w.commit('system', None, rows)
    conn.execute("BEGIN IMMEDIATE")
    create_set_properties(conn)
    conn.execute("COMMIT")

    images = _write_structure(conn, v2, built)
    _write_values(w, v2, built, props, images)
    v2.close()
    return built


def _write_structure(conn, v2, built: Built) -> dict:
    """Structure by plain SQL, one sequence. Returns hex sha1 → image id."""
    sources = v2.execute("SELECT id, dtype, name, root_url, metadata, sync_status FROM file_sources "
                         "ORDER BY id").fetchall()
    folders = v2.execute("SELECT id, source_id, path, name, parent FROM folders ORDER BY id").fetchall()
    files = v2.execute("SELECT id, name, folder_id, sha1, created_at FROM files ORDER BY id").fetchall()
    instances = v2.execute("SELECT id, file_id, sha1 FROM instances ORDER BY id").fetchall()
    images: dict[str, int] = {}
    for sha1 in [f[3] for f in files] + [i[2] for i in instances]:
        if sha1 and _sha1_ok(sha1) and sha1 not in images:
            images[sha1] = len(images) + 1
    next_source = max([s[0] for s in sources], default=0)
    with write_transaction(conn) as (cur, seq):
        cur.executemany("INSERT INTO files (kind, id, hash, size, sequence) VALUES (1, ?, ?, 0, ?)",
                        [(i, codec.hash_from_hex(h), seq) for h, i in images.items()])
        source_of_root = {}
        for sid, dtype, name, root_url, metadata, sync in sources:
            roots = [f for f in folders if f[1] == sid and f[4] is None]
            meta = json.loads(metadata) if metadata else None
            if sync:
                meta = {**(meta or {}), 'sync_status': json.loads(sync)}
            for k, root in enumerate(roots or [None]):
                new_id = sid
                if k > 0:   # D21: one file source per root
                    next_source += 1
                    new_id = next_source
                    built.split_sources[root[0]] = new_id
                url = root[2] if root is not None else (root_url or '')
                cur.execute("INSERT INTO file_sources (id, dtype, name, root_url, excludes, metadata, "
                            "sequence) VALUES (?, ?, ?, ?, NULL, ?, ?)",
                            (new_id, dtype, name, url, None if meta is None else json.dumps(meta), seq))
                if root is not None:
                    source_of_root[root[0]] = new_id
        parent_of = {f[0]: f[4] for f in folders}

        def root_of(fid):
            while parent_of.get(fid) is not None:
                fid = parent_of[fid]
            return fid

        cur.executemany(
            "INSERT INTO folders (id, source_id, parent, name, status, status_scan_id, sequence) "
            "VALUES (?, ?, ?, ?, 0, NULL, ?)",
            [(fid, source_of_root[root_of(fid)], parent, '' if parent is None else fname, seq)
             for fid, _sid, _path, fname, parent in folders])
        cur.executemany(
            "INSERT INTO file_paths (id, folder_id, file_id, name, size, mtime, created_at, status, "
            "status_scan_id, added_scan_id, sequence) VALUES (?, ?, ?, ?, 0, ?, ?, 0, NULL, NULL, ?)",
            [(fid, folder_id, images[sha1], fname, _ms_from_local(created), _ms_from_local(created), seq)
             for fid, fname, folder_id, sha1, created in files if sha1 in images])
        cur.executemany("INSERT INTO instances (id, key, sequence) VALUES (?, ?, ?)",
                        [(iid, str(iid), seq) for iid, _file_id, _sha1 in instances])
        cur.executemany(
            "INSERT INTO instance_files (instance_id, position, file_id, path_id) VALUES (?, 0, ?, ?)",
            [(iid, images[sha1], path_id or None) for iid, path_id, sha1 in instances if sha1 in images])
    return images


def _write_values(w: Writer, v2, built: Built, props: list, images: dict) -> None:
    exp = built.expected
    by_id = {p['id']: p for p in props}
    system = {p['system_key']: p['id'] for p in props if p['system_key']}
    instance_image = {iid: images.get(sha1) for iid, sha1 in
                      v2.execute("SELECT id, sha1 FROM instances").fetchall()}
    values: dict[tuple, object] = {}
    # image system values: from the first file of each image (inventory §2.15)
    for sha1, width, height, fmt in v2.execute(
            "SELECT sha1, width, height, format FROM files ORDER BY id").fetchall():
        file_id = images.get(sha1)
        for key, v in (('width', width), ('height', height), ('format', fmt)):
            if file_id is not None and v is not None and key in system:
                values.setdefault((system[key], file_id), v)
    for iid_text, cells in exp['instance_values'].items():
        iid = int(iid_text)
        for pid_text, v in cells.items():
            p = by_id.get(int(pid_text))
            if p is None or p['system_key'] or v is None:
                continue
            dtype = p['dtype']
            if dtype == 'tag':
                v = max(v)
            if dtype not in TAG_DTYPES and not _native_ok(dtype, v):
                built.skipped.add((iid, p['id']))
                continue
            if _l3_mode(p) == 'file':
                file_id = instance_image.get(iid)
                if file_id is None:
                    built.skipped.add((iid, p['id']))
                    continue
                values[(p['id'], file_id)] = v
            else:
                values[(p['id'], iid)] = v
    if values:
        w.commit('import', None, [Value(pid, row, v) for (pid, row), v in values.items()])
