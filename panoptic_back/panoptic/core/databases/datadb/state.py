"""What a client reads of data.db: the state once, then what changed.

`project_state` is the structure of the project (sources, folders, properties, groups, tags) at one
sequence; the rows and values are read by level (`levels.py`). `delta` is everything that differs
from what a client at `since` holds. A client applies one in this order and is then where a fresh
load at `sequence` would be:

1. drop the `deleted` rows. A deleted row takes its values with it, a deleted property its
   columns; nothing else follows from a delete: the server sends every other row and cell that changes;
2. set the rows sent, whole, and the cells (null: empty).

A property the client does not hold (new, or back after an undo) has its columns read as after a
load: the delta gives the cells written since, not the ones it already had. `{"reset": true}`: the
project went back or lost the history needed, load again.
"""
from __future__ import annotations

import json

from panoptic.core.databases.datadb import levels as level_reads
from panoptic.core.databases.datadb.api import Adapter
from panoptic.core.file_source.iiif_config import masked_metadata
from panoptic_datadb import codec
from panoptic_datadb.table_ids import (
    FILES, FILE_SOURCES, FOLDERS, PROPERTIES, PROPERTY_GROUPS, TAGS, TAG_LISTS,
)


def _row(obj) -> dict:
    """An API struct as a JSON object, without the fields of a commit."""
    # `__struct_fields__`, not `msgspec.structs.fields`: that one evaluates the class's
    # annotations on every call (1 s for the 37k tags of a large project)
    return {name: getattr(obj, name) for name in type(obj).__struct_fields__
            if name not in ('commit_id', 'operation')}


def _source_row(source) -> dict:
    """A file source without its secrets (tokens, passwords, header values)."""
    return {**_row(source), 'metadata': masked_metadata(source.metadata)}


def project_state(a: Adapter) -> dict:
    """`{sequence, file_sources, folders, property_groups, properties, tags}`, in one snapshot."""
    with a.snapshot() as sequence:
        return {'sequence': sequence,
                'file_sources': [_source_row(s) for s in a.get_file_sources()],
                'folders': [_row(f) for f in a.get_folders()],
                'property_groups': [_row(g) for g in a.get_property_groups()],
                'properties': [_row(p) for p in a.get_properties()],
                'tags': [_row(t) for t in a.get_tags()]}


def delta(a: Adapter, since: int, levels=(), prop_ids=None) -> dict:
    """`{sequence, <the rows of each part of the structure>, deleted: {part: ids}, levels: {level:
    levels.level_delta}}`, or `{reset: True}`. `prop_ids`: the only properties whose values are sent."""
    with a.snapshot():
        if a.reader.stale(since):
            return {'reset': True}
        ch = a.reader.changes_since(since)
        dead = {t: [] for t in (FILES, FILE_SOURCES, FOLDERS, PROPERTIES, PROPERTY_GROUPS, TAGS, TAG_LISTS)}
        for table_id, row_id, *_ in ch.dead_rows:
            if table_id in dead:
                dead[table_id].append(row_id)
        dead = {t: list(dict.fromkeys(ids)) for t, ids in dead.items()}
        out = {'sequence': ch.sequence, 'deleted': {}}
        schema = a.schema()
        out['folders'], out['file_sources'] = places = _changed_places(a, ch)
        out['properties'], out['deleted']['properties'] = _properties(a, schema, since, dead)
        out['property_groups'] = [_row(g) for g in a.get_property_groups()
                                  if schema.groups[g.id]['sequence'] > since]
        out['tags'], out['deleted']['tags'] = _tags(a, schema, since, dead)
        for part, table_id, alive in (('property_groups', PROPERTY_GROUPS, schema.groups),
                                      ('folders', FOLDERS, ()), ('file_sources', FILE_SOURCES, ())):
            out['deleted'][part] = sorted(i for i in dead[table_id] if i not in alive)
        moved = _moved_contents(a, ch, dead[FILES], [f['id'] for f in places[0]])
        gone_tags = set(out['deleted']['tags'])
        out['levels'] = {level: level_reads.level_delta(a, level, ch, gone_tags, moved, prop_ids)
                         for level in levels}
        return out


def _properties(a: Adapter, schema, since: int, dead: dict) -> tuple[list, list]:
    """The properties written, or whose group was deleted, came back or was renamed: a reference to
    a dead row is hidden. A deleted one the client was never shown (hidden) is left out."""
    groups_back = {gid for gid, g in schema.groups.items() if g['sequence'] > since}
    ungrouped = _ids(a, "SELECT id FROM properties WHERE deleted = 0 AND property_group_id IN "
                        "(SELECT value FROM json_each(?))", dead[PROPERTY_GROUPS])
    rows = [_row(a.api_property(p)) for pid, p in schema.properties.items()
            if p['sequence'] > since or p['property_group_id'] in groups_back or pid in ungrouped]
    gone = [pid for pid in dead[PROPERTIES] if pid not in schema.properties and pid not in schema.hidden_properties]
    if gone and not a.show_hidden:
        dtypes = a._logged_dtypes(gone)
        gone = [pid for pid in gone if dtypes[pid] != codec.WEIGHTED_MULTI_TAGS]
    return rows, sorted(gone)


def _tags(a: Adapter, schema, since: int, dead: dict) -> tuple[list, list]:
    """The tags written, or whose parent was deleted, came back or was renamed; the deleted ones,
    those of a deleted list included."""
    rows = []
    # no tag written since `since` (an import): the tag table is not read (`schema.tags`)
    if a.conn.execute("SELECT 1 FROM tags WHERE sequence > ? LIMIT 1  -- any row", (since,)).fetchone():
        back = {tid for tid, t in schema.tags.items() if t['sequence'] > since}
        orphans = _ids(a, "SELECT t.id FROM tags t, json_each(t.parents) p WHERE t.deleted = 0 AND t.list_id IN "
                          "(SELECT list_id FROM tags WHERE id IN (SELECT value FROM json_each(?1))) "
                          "AND p.value IN (SELECT value FROM json_each(?1))", dead[TAGS])
        rows = [_row(a.api_tag(t, schema)) for tid, t in schema.tags.items()
                if tid in back or back.intersection(t['parents'] or ()) or tid in orphans]
    lists = [lid for lid in dead[TAG_LISTS] if lid not in schema.lists]
    gone = set(dead[TAGS]) | (a.reader.tags_of_lists(lists) if lists else set())
    if gone and not a.show_hidden:
        gone = {tid for tid in gone if a._last_list(tid) not in schema.hidden_lists}
    return rows, sorted(gone - schema.tags.keys()) if gone else []


def _ids(a: Adapter, sql: str, ids) -> set[int]:
    return {r[0] for r in a.conn.execute(sql, (json.dumps(ids),))} if ids else set()


def _changed_places(a: Adapter, ch) -> tuple[list, list]:
    """(folders, file sources): the rows written, and every folder under one of them, whose path is
    made from theirs."""
    if not ch.folders and 'file_sources' not in ch.small:
        return [], []
    rows = a.reader.file_sources()
    changed_sources = {sid for sid, s in rows.items() if s['sequence'] > ch.since}
    folders = a.reader.folders(rows)
    changed = {f['id'] for f in ch.folders}
    moved: dict[int, bool] = {}
    for folder_id in folders:
        chain, current = [], folder_id
        while current in folders and current not in moved and current not in chain:
            chain.append(current)
            current = folders[current]['parent']
        above = moved.get(current, False)
        for fid in reversed(chain):
            above = moved[fid] = above or fid in changed or (
                folders[fid]['parent'] is None and folders[fid]['source_id'] in changed_sources)
    return ([_row(a._api_folder(folders[fid], rows)) for fid, was in moved.items() if was],
            [_source_row(s) for s in a.get_file_sources() if s.id in changed_sources])


def _moved_contents(a: Adapter, ch, dead_files, moved_folders) -> set[int]:
    """The contents with a path written, deleted, or in a folder whose own path may have changed."""
    out = {f['content_id'] for f in ch.files}
    out |= _ids(a, "SELECT content_id FROM files WHERE id IN (SELECT value FROM json_each(?))", dead_files)
    out |= _ids(a, "SELECT content_id FROM files WHERE deleted = 0 AND folder_id IN "
                   "(SELECT value FROM json_each(?))", moved_folders)
    return out
