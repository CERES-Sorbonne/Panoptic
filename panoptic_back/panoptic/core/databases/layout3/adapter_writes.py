"""API adapter of data.db layout 3, write side: today's write payloads translated into step 3
commits (`writer.Create` / `Update` / `Image` / `Value` / `Delete`), D2, D14, D15, D16.

Inputs are what the routes and plugins hand over today:

- the `/commit/upsert` and `/commit/delete` request bodies, as plain dicts (`upsert`,
  `delete`), with the front's negative ids for new properties and tags;
- the v2 structs `DataCommit`, `UpsertCommit`, `DeleteCommit` (`apply_commit`,
  `apply_upsert_commit`, `apply_delete_commit`), used by plugins, the importer and the tag
  merge route.

Translation rules:

- a v2 row with `operation` 0 is an update (refused when the row is not alive); any other row
  (`operation` 1 also marks the alive rows v2 reads return, and structural rows and the
  front's body have none) is created when its id is a placeholder or not alive, else updated.
  The writer refuses a create of an id ever used, deleted ones included;
- negative ids are placeholders, valid across the commit (a tag's parents and a value may name
  a tag or a property created by the same commit): `placeholders.resolve` gives them real ids
  before the writer sees the commit;
- an image is named by its hex sha1: it is looked up in `images` (unknown sha1 → refused);
- API modes `'sha1'` / `'id'` become `image` / `instance`; a system property keeps its layout 3
  mode (width, height, format: image; the others: instance) whatever mode it is sent with;
- a tag's list is named by its property id (v2): it maps to the property's `tag_list_id`; a
  new `tag` / `multi_tags` property gets a new tag list in the same commit (D15);
- a `tag` cell given several tags keeps the highest id (D16); new tags of the commit count as
  above every existing id, the last created highest (they take ids in payload order);
- `None` deletes a cell; `''` and `false` are stored as values (05 §3.2: they are not "no
  value"; v2 stored them too, and the front's own inputs already send null to clear);
- deleting a `tag` / `multi_tags` property also deletes its tag list, as v2 deleted the tags
  of its list (step 3: a property does not own its list);
- `/allocate/*` reserves ids in data.db (`allocate`, 01 §7 rule 4, D14).

Structure (step 4, D5, D8, D21): file sources, folders, files and instances are logged rows
of the same commit as the rest of the payload (an import is one commit, or one group with
`group_id`). From the v2 structs:

- a file source without `root_url` (v2's local source) is stored with `''` until its root
  folder comes: the root folder's path becomes the source's `root_url` (D21: one source per
  root; a second root folder in one source is refused by `folders_root`);
- a root folder (`parent` None) is stored with `name = ''`; other folders keep their name, made
  unique among siblings with ` (2)`, ` (3)` … (IIIF labels may repeat);
- a file names its image by sha1: an `Image` write (found or inserted, size 0 when unknown);
  its `created_at` (v2: the file's mtime, naive local time) is stored as unix ms in
  `created_at` (logged) and `mtime` (observed); width, height and format become image system
  values in the same commit;
- an instance gets `key = str(id)` unless one is given (D8); v2's `file_id = 0` is None.

Deletes are undoable commits (D23, D24, `Writer.remove`): deleting files or folders also
deletes the instances of those files; deleting a source deletes its folders, files and their
instances; deleting instances deletes their values. The images left with no file and no
instance are purged in the same commit, so one undo brings everything back. Each returns
v2's `{'orphan_sha1s', 'orphan_file_ids'}` plus `commit_id`: `orphan_sha1s` are the hex sha1s
of the images purged. Their media stays until `erase_deleted` erases the purge.

Refused, before anything is written: file-mode properties and file values (D7,
`FileModeError`), values of the computed system properties, values sent in the wrong mode,
instances in a `/commit/upsert` body (the front never sends them). Without `show_hidden` (the
front), any write that names what `adapter.front_hidden` hides, or creates a
`weighted_multi_tags` property, is refused (`HiddenPropertyError`).
"""
import json
import numbers
from datetime import date, datetime

from panoptic.core.databases.data.models import (
    Commit as ApiCommit, DataCommit, DeleteCommit, File, FileSource, Folder, Instance, UpsertCommit,
)
from panoptic.core.databases.data.system_properties import SYSTEM_PROPERTY_MAP
from panoptic.core.databases.layout3 import codec, placeholders
from panoptic.core.databases.layout3.adapter import (
    COMPUTED_SYSTEM_KEYS, IMAGE_SYSTEM_KEYS, L3_MODE, OP_DELETED, TAG_DTYPES, Adapter,
    FileModeError, _Schema,
)
from panoptic.core.databases.layout3.table_ids import (
    FILE_PATHS, FILE_SOURCES, FOLDERS, FILES, INSTANCES, MODE_FILE, MODE_INSTANCE, PROPERTIES,
    PROPERTY_GROUPS, TABLES, TAGS, TAG_LISTS,
)
from panoptic.core.databases.layout3.writer import (
    Create, Delete, Image, Update, Value, WriteError, Writer,
)

OP_UPDATED = 0   # v2 `operation` of an update row

# dtypes whose property has a tag list (weighted ones: plugin path only)
LIST_DTYPES = TAG_DTYPES | {codec.WEIGHTED_MULTI_TAGS}

# The tables the allocation routes, the plugin API and the file sources may reserve ids in (D14):
# API name -> data.db table. The API's `files` are `file_paths` rows (opti/sql-changes.md §6 step 1).
ALLOCATABLE = {**{t: t for t in ('tags', 'property_groups', 'properties', 'tag_lists',
                                 'file_sources', 'folders', 'instances')}, 'files': 'file_paths'}


class StructuralWriteError(WriteError):
    """A structural payload this adapter does not take (instances in `/commit/upsert`)."""


class HiddenPropertyError(WriteError):
    """A front write naming a property or tag the front does not see (sets, weighted tags)."""


def _ms_from_local(value) -> int:
    """A v2 file date (a naive local datetime, or an ISO string) → unix ms; 0 when unknown."""
    if value is None:
        return 0
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return int(value.timestamp() * 1000)


def _api_date(value):
    """A `datetime` / `date` handed by a plugin becomes the API date string (D10): the wall
    clock as written, `…sssZ` (a time zone is dropped, not applied: 01 §4, dates are pure
    data). Other values pass unchanged; the writer checks them against the dtype (rule 9)."""
    if isinstance(value, datetime):
        return value.replace(tzinfo=None).isoformat(timespec='milliseconds') + 'Z'
    if isinstance(value, date):
        return value.isoformat() + 'T00:00:00.000Z'
    return value


def unique_name(name: str, taken: set) -> str:
    """`name`, or `name (2)`, `name (3)` … : the first not in `taken`."""
    if name not in taken:
        return name
    n = 2
    while f"{name} ({n})" in taken:
        n += 1
    return f"{name} ({n})"


def _is_int(v) -> bool:
    return isinstance(v, numbers.Integral) and not isinstance(v, bool)


def _is_placeholder(v) -> bool:
    return _is_int(v) and v < 0


def _create_of(operation) -> bool | None:
    """A v2 row's `operation` as a create flag: 0 is an update; anything else lets existence
    decide (None), as 1 also marks every alive row the v2 reads return, and callers send those
    back (`_ensure_system_properties`)."""
    return False if operation == OP_UPDATED else None


def _system_mode(system_key):
    """The layout 3 mode of a system property, None for a user property."""
    if system_key not in SYSTEM_PROPERTY_MAP:
        return None
    return MODE_FILE if system_key in IMAGE_SYSTEM_KEYS else MODE_INSTANCE


class _Translation:
    """Collects the writes of one commit and turns them into writer changes."""

    def __init__(self, adapter: Adapter):
        self.adapter = adapter
        self.reader = adapter.reader
        self.schema = _Schema(self.reader)   # every property: hidden ones are refused below
        self.show_hidden = adapter.show_hidden
        # (table id, id, fields, create): `create` True / False from the caller, None when the
        # row's existence decides (`_row_writes`)
        self.rows: list[tuple[int, int, dict, bool | None]] = []
        self.deletes: list[Delete] = []
        self.values: list[tuple] = []      # (kind, property id, instance id or sha1, value)
        self.after: dict[int, dict] = {}   # property id -> {dtype, mode, tag_list_id, system_key}
        self.tag_rank: dict[int, int] = {}   # new tag placeholder -> creation order
        self._next_list = 0
        self._deleted_props: set[int] = set()
        self.images: dict[str, bytes] = {}   # hex sha1 -> hash of the images this commit names
        self.image_writes: list[Image] = []
        self.root_urls: dict[int, str] = {}
        self._source_rows = None
        self._siblings: dict[int, dict] = {}
        self.sizes: dict[int, int] = {}      # file id -> bytes on disk (D18), when known

    # --- what the front may not write ------------------------------------------------------

    def _refuse_property(self, pid) -> None:
        if not self.show_hidden and pid in self.schema.hidden_properties:
            raise HiddenPropertyError(f"property {pid} is not writable from this API "
                                      "(a set or weighted_multi_tags property)")

    def _refuse_tag(self, tid) -> None:
        t = self.schema.tags.get(tid)
        if not self.show_hidden and t is not None and t['list_id'] in self.schema.hidden_lists:
            raise HiddenPropertyError(f"tag {tid} is not writable from this API "
                                      "(a set or a tag of a weighted_multi_tags property)")

    # --- properties ------------------------------------------------------------------------

    def _kind(self, pid) -> dict | None:
        if pid in self.after:
            return self.after[pid]
        p = self.schema.properties.get(pid)
        if p is None:
            return None
        return {k: p[k] for k in ('dtype', 'mode', 'tag_list_id', 'system_key')}

    def _new_list(self, name) -> int:
        self._next_list -= 1
        self.rows.append((TAG_LISTS, self._next_list, {'name': name}, True))
        return self._next_list

    def property(self, pid: int, fields: dict, create: bool | None = None) -> None:
        """Create or update a property (`create`: see `rows`). `fields` holds API fields to set
        (`dtype`, `mode`, `name`, `access`, `system_key`, `property_group_id`); a missing field
        is kept."""
        self._refuse_property(pid)
        if not self.show_hidden and fields.get('dtype') == codec.WEIGHTED_MULTI_TAGS:
            raise HiddenPropertyError(f"property {pid}: weighted_multi_tags is not writable from this API")
        current = self.schema.properties.get(pid)
        out = {f: fields[f] for f in ('dtype', 'name', 'access', 'system_key', 'property_group_id')
               if f in fields}
        if current is not None and out.get('property_group_id', 0) is None and self._dead_group_of(pid):
            del out['property_group_id']   # the caller saw no group: the hidden dead one stays
        system_key = out.get('system_key', current['system_key'] if current else None)
        fixed_mode = _system_mode(system_key)
        if fixed_mode is not None:
            out['mode'] = fixed_mode
        elif fields.get('mode') is not None:
            if fields['mode'] == 'file':
                raise FileModeError(f"property {pid}")
            out['mode'] = L3_MODE.get(fields['mode'], fields['mode'])
        kind = self._kind(pid) or {'dtype': None, 'mode': None, 'tag_list_id': None, 'system_key': None}
        kind = {**kind, **{k: out[k] for k in ('dtype', 'mode', 'system_key') if k in out}}
        if kind['dtype'] in LIST_DTYPES and kind['tag_list_id'] is None:
            name = out.get('name', current['name'] if current else None)
            kind['tag_list_id'] = out['tag_list_id'] = self._new_list(name)
        self.after[pid] = kind
        self.rows.append((PROPERTIES, pid, out, create))

    def delete_property(self, pid: int) -> None:
        self._refuse_property(pid)
        self._deleted_props.add(pid)
        self.deletes.append(Delete(PROPERTIES, pid))

    # --- groups and tags -------------------------------------------------------------------

    def group(self, gid: int, name, create: bool | None = None) -> None:
        self.rows.append((PROPERTY_GROUPS, gid, {'name': name}, create))

    def delete_group(self, gid: int) -> None:
        self.deletes.append(Delete(PROPERTY_GROUPS, gid))

    def _list_of(self, api_list_id: int) -> int:
        """The tag list of the property `api_list_id` (the API names a list by its property)."""
        self._refuse_property(api_list_id)
        kind = self._kind(api_list_id)
        if kind is None:
            raise WriteError(f"tag list of property {api_list_id}: no such alive property")
        if kind['dtype'] not in LIST_DTYPES:
            raise WriteError(f"property {api_list_id} ({kind['dtype']}) has no tags")
        if kind['tag_list_id'] is None:
            self.property(api_list_id, {})   # gives it a list
            kind = self.after[api_list_id]
        return kind['tag_list_id']

    def tag(self, tid: int, api_list_id, fields: dict, create: bool | None = None) -> None:
        """Create or update a tag (`create`: see `rows`). `fields`: `parents`, `value`, `color`
        to set."""
        self._refuse_tag(tid)
        out = dict(fields)
        if 'parents' in out and tid in self.schema.tags:
            # the caller never saw the dead parents (readers hide them): they stay
            out['parents'] = list(out['parents']) + [p for p in self._dead_parents_of(tid)
                                                     if p not in out['parents']]
        if api_list_id is not None:
            out['list_id'] = self._list_of(api_list_id)
        elif tid not in self.schema.tags:
            raise WriteError(f"tag {tid}: a new tag needs its property (list)")
        if _is_int(tid) and tid < 0 and tid not in self.tag_rank:
            self.tag_rank[tid] = len(self.tag_rank)
        self.rows.append((TAGS, tid, out, create))

    # A reference to a dead schema row is hidden on read but kept in the row, so an undo of the
    # delete brings the link back (opti/datadb-deletions.md §4 A). An update from a caller that
    # saw the reference hidden must not erase it.

    def _dead_group_of(self, pid: int) -> int | None:
        row = self.reader.conn.execute(
            "SELECT property_group_id FROM properties WHERE id = ? AND property_group_id IS NOT NULL "
            "AND property_group_id NOT IN (SELECT id FROM property_groups)", (pid,)).fetchone()
        return None if row is None else row[0]

    def _dead_parents_of(self, tid: int) -> list[int]:
        return [r[0] for r in self.reader.conn.execute(
            "SELECT p.value FROM tags t, json_each(t.parents) p WHERE t.id = ? "
            "AND p.value NOT IN (SELECT id FROM tags)", (tid,))]

    def delete_tag(self, tid: int) -> None:
        self._refuse_tag(tid)
        self.deletes.append(Delete(TAGS, tid))

    # --- structure (step 4) -----------------------------------------------------------------

    def _sources(self) -> dict:
        if self._source_rows is None:
            self._source_rows = self.reader.file_sources()
        return self._source_rows

    def file_source(self, s: FileSource) -> None:
        metadata = dict(s.metadata) if isinstance(s.metadata, dict) else s.metadata
        if s.sync_status is not None:   # v2's sync_status lives in metadata (D18)
            metadata = {**(metadata or {}), 'sync_status': s.sync_status}
        fields = {'dtype': s.dtype, 'name': s.name, 'metadata': metadata}
        if s.root_url is not None:
            fields['root_url'] = s.root_url
        elif s.id not in self._sources():
            fields['root_url'] = ''   # set by its root folder (D21)
        self.root_urls[s.id] = fields.get('root_url', self._sources().get(s.id, {}).get('root_url'))
        self.rows.append((FILE_SOURCES, s.id, fields, None))

    def folder(self, f: Folder) -> None:
        if f.parent is None:
            name = ''
            root_url = self.root_urls.get(f.source_id, self._sources().get(f.source_id, {}).get('root_url'))
            if not root_url and f.path:
                self.rows.append((FILE_SOURCES, f.source_id, {'root_url': f.path}, None))
                self.root_urls[f.source_id] = f.path
        else:
            if f.parent not in self._siblings:
                self._siblings[f.parent] = {r[0]: r[1] for r in self.reader.conn.execute(
                    "SELECT id, name FROM folders WHERE parent = ?", (f.parent,))}
            siblings = self._siblings[f.parent]
            name = unique_name(f.name or '', {n for i, n in siblings.items() if i != f.id})
            siblings[f.id] = name
        self.rows.append((FOLDERS, f.id, {'source_id': f.source_id, 'parent': f.parent,
                                          'name': name}, None))

    def _image(self, sha1: str, size: int = 0) -> bytes:
        """The hash of the image of this hex sha1, which the writes name it by (found or
        inserted by the writer; `size` is used for a new image row, D9)."""
        if sha1 not in self.images:
            self.images[sha1] = codec.hash_from_hex(sha1)
            self.image_writes.append(Image(self.images[sha1], size or 0))
        return self.images[sha1]

    def file(self, f: File) -> None:
        if not f.sha1:
            raise WriteError(f"file {f.id}: a file needs its image (sha1)")
        size = self.sizes.get(f.id)
        image = self._image(f.sha1, size or 0)
        ms = _ms_from_local(f.created_at)
        fields = {'folder_id': f.folder_id, 'file_id': image, 'name': f.name,
                  'created_at': ms, 'mtime': ms}
        if size is not None:
            fields['size'] = size   # observed state (01 §3 notes), from the file on disk (D18)
        self.rows.append((FILE_PATHS, f.id, fields, None))
        for key in IMAGE_SYSTEM_KEYS:
            value = getattr(f, key, None)
            pid = self.schema.system.get(key)
            if value is not None and pid is not None:
                self.values.append(('image', pid, f.sha1, value))

    def instance(self, i: Instance, key: str | None = None,
                 images: list[tuple[str, int | None]] | None = None) -> None:
        # The API keeps one image per instance: a list of one pair (01 §3 notes, instances).
        # The API's `file_id` is the storage path id. `images` ((sha1, path id) in order)
        # gives an instance several images; the API still shows the first.
        if images:
            fields = {'files': [[self._image(sha1), path_id or None] for sha1, path_id in images]}
        else:
            fields = {'files': [[self._image(i.sha1), i.file_id or None]] if i.sha1 else []}
        if key is not None:
            fields['key'] = key
        self.rows.append((INSTANCES, i.id, fields, None))

    def structure(self, file_sources=(), folders=(), files=(), instances=(),
                  instance_images=None) -> None:
        for s in file_sources:
            self.file_source(s)
        for f in sorted(folders, key=lambda f: f.parent is not None):   # roots first
            self.folder(f)
        for f in files:
            self.file(f)
        images = instance_images or {}
        for i in instances:
            self.instance(i, images=images.get(i.id))

    # --- values ----------------------------------------------------------------------------

    def value(self, kind: str, pid: int, key, value) -> None:
        if kind == 'file':
            raise FileModeError(f"value of property {pid} on file {key}")
        self._refuse_property(pid)
        self.values.append((kind, pid, key, _api_date(value)))

    def _tag_cell(self, value):
        """D16: a `tag` cell holds one tag; several → the highest id (new tags highest)."""
        if value is None:
            return None
        if not isinstance(value, (list, tuple, set, frozenset)):
            return value
        ids = list(value)
        if not ids:
            return None
        new = [t for t in ids if _is_int(t) and t < 0]
        if new:
            return max(new, key=lambda t: self.tag_rank.get(t, -1))
        return max(ids)

    def _value_changes(self) -> list[Value]:
        sha1s = [key for kind, _p, key, _v in self.values if kind == 'image' and key not in self.images]
        images = self.reader.file_ids(sha1s) if sha1s else {}
        images.update(self.images)   # images named by a file of this commit: their hash
        out = []
        for kind, pid, key, value in self.values:
            info = self._kind(pid)
            if info is None:
                raise WriteError(f"property {pid} is not alive")
            if info['system_key'] in COMPUTED_SYSTEM_KEYS:
                raise WriteError(f"property {pid} ({info['system_key']}) is computed from the "
                                 "files and instances: it holds no values")
            want = MODE_FILE if kind == 'image' else MODE_INSTANCE
            if info['mode'] != want:
                raise WriteError(f"property {pid} has mode {info['mode']}: "
                                 f"its values are not written as {kind} values")
            if kind == 'image':
                try:
                    row_id = images[key]
                except KeyError:
                    raise WriteError(f"image {key!r} is not in the project") from None
            else:
                row_id = key
            if info['dtype'] == codec.TAG:
                value = self._tag_cell(value)
            elif info['dtype'] == codec.MULTI_TAGS and _is_int(value):
                value = [value]
            out.append(Value(pid, row_id, value))
        return out

    # --- a v2 DataCommit ----------------------------------------------------------------------

    def data_commit(self, data: DataCommit) -> None:
        """The rows of a v2 `DataCommit`, each with its `operation` (1 create, 0 update, -1
        delete). Several may be added to one translation (the write unit of a plugin call)."""
        for p in data.properties:
            if p.operation == OP_DELETED:
                self.delete_property(p.id)
            elif p.id in self.schema.properties or p.id in self.after:
                # v2 rewrote every field of an update; dtype and mode only when given (a
                # property created earlier in the same unit is updated too)
                fields = {'name': p.name, 'access': p.access, 'system_key': p.system_key,
                          'property_group_id': p.property_group_id}
                if p.dtype is not None:
                    fields['dtype'] = p.dtype
                if p.mode is not None:
                    fields['mode'] = p.mode
                self.property(p.id, fields, _create_of(p.operation))
            else:
                fields = {'dtype': p.dtype or codec.TEXT, 'mode': p.mode or 'sha1'}
                fields.update({f: getattr(p, f) for f in ('name', 'access', 'system_key',
                                                         'property_group_id')
                               if getattr(p, f) is not None})
                self.property(p.id, fields, _create_of(p.operation))
        for g in data.property_groups:
            if g.operation == OP_DELETED:
                self.delete_group(g.id)
            else:
                self.group(g.id, g.name, _create_of(g.operation))
        for tag in data.tags:
            if tag.operation == OP_DELETED:
                self.delete_tag(tag.id)
            else:
                self.tag(tag.id, tag.list_id, {'parents': list(tag.parents or []), 'value': tag.value,
                                            'color': tag.color}, _create_of(tag.operation))
        for v in data.instance_values:
            self.value('instance', v.property_id, v.instance_id, v.value)
        for v in data.sha1_values:
            self.value('image', v.property_id, v.sha1, v.value)
        for v in data.file_values:
            self.value('file', v.property_id, v.file_id, v.value)

    # --- result ----------------------------------------------------------------------------

    def changes(self) -> list:
        # a deleted tag property takes its tag list, unless another alive property uses it
        for pid in self._deleted_props:
            p = self.schema.properties.get(pid)
            if p is None or p['dtype'] not in LIST_DTYPES or p['tag_list_id'] is None:
                continue
            others = [q for qid, q in self.schema.properties.items()
                      if qid not in self._deleted_props and q['tag_list_id'] == p['tag_list_id']]
            if not others:
                self.deletes.append(Delete(TAG_LISTS, p['tag_list_id']))
        return [*self.image_writes, *self._row_writes(), *self.deletes, *self._value_changes()]

    def _row_writes(self) -> list:
        """`rows` as `Create` / `Update`. Undecided: a placeholder or a row that is not alive is
        created (the writer refuses a deleted id), an alive row updated. A later write of a row
        this payload creates joins its create."""
        lookup: dict[int, set] = {}
        for table_id, rid, _f, create in self.rows:
            if create is None and not _is_placeholder(rid):
                lookup.setdefault(table_id, set()).add(rid)
        alive = {t: self._alive_ids(t, ids) for t, ids in lookup.items()}
        made, out = set(), []
        for table_id, rid, fields, create in self.rows:
            if create is None:
                create = _is_placeholder(rid) or rid not in alive[table_id]
            if (table_id, rid) in made:
                create = False
            elif create:
                made.add((table_id, rid))
            out.append((Create if create else Update)(table_id, rid, fields))
        return out

    def _alive_ids(self, table_id: int, ids) -> set:
        table = TABLES[table_id].table
        return {r[0] for r in self.reader.conn.execute(
            f"SELECT id FROM {table} WHERE id IN (SELECT value FROM json_each(?))",
            (json.dumps(sorted(i for i in ids if _is_int(i))),))}


class ApiWriter:
    """Writes today's payloads to a layout 3 connection through the step 3 writer."""

    def __init__(self, conn, show_hidden: bool = False):
        self.conn = conn
        self.writer = Writer(conn)
        self.adapter = Adapter(conn, show_hidden)   # False: the front (see HiddenPropertyError)

    # --- ids -------------------------------------------------------------------------------

    def allocate(self, table: str, n: int = 1) -> list[int]:
        """`/allocate/tags`, `/allocate/property_groups`, plugin ids: reserved in data.db."""
        if table not in ALLOCATABLE:
            raise WriteError(f"no ids to allocate for {table!r}")
        return list(self.writer.reserve_ids(ALLOCATABLE[table], n))

    # --- commits ---------------------------------------------------------------------------

    def _resolved(self, t: _Translation) -> tuple[list, dict]:
        """The translation's writer changes, placeholders resolved (`placeholders.resolve`),
        and the map `{(table_id, placeholder): id}`."""
        return placeholders.resolve(self.conn, self.writer.reserve_ids, t.changes())

    def _commit(self, t: _Translation, source: str, author, group_id=None):
        return self._commit_ids(t, source, author, group_id)[0]

    def _commit_ids(self, t: _Translation, source: str, author, group_id=None):
        """(the writer's `Commit` or None, the placeholder map)."""
        changes, ids = self._resolved(t)
        if not changes:
            return None, ids
        return self.writer.commit(source, author, changes, group_id=group_id), ids

    def _api_commit(self, commit) -> ApiCommit | None:
        return None if commit is None else self.adapter.get_commit_by_id(commit.id)

    def upsert(self, payload: dict, author: str = None, source: str = 'ui') -> dict:
        """`POST /commit/upsert`. Returns today's response `{properties: [{id, dtype, mode,
        name}], tags: [{id, list_id, value, parents, color}], property_groups: [{id, name}]}`
        with the real ids."""
        t = _Translation(self.adapter)
        props = payload.get('properties') or []
        for p in props:
            pid = p.get('id', -1)
            dtype = p.get('type') or p.get('dtype')
            if pid < 0:
                t.property(pid, {'dtype': dtype or codec.TEXT, 'mode': p.get('mode') or 'sha1',
                                 'name': p.get('name') or '', 'access': 'write',
                                 'property_group_id': p.get('property_group_id')})
            else:
                fields = {}
                if dtype:
                    fields['dtype'] = dtype
                if p.get('mode'):
                    fields['mode'] = p['mode']
                if p.get('name') is not None:
                    fields['name'] = p['name']
                if p.get('property_group_id') is not None:
                    fields['property_group_id'] = p['property_group_id']
                t.property(pid, fields)
        for g in payload.get('property_groups') or []:
            t.group(g['id'], g.get('name') or '')
        tags = payload.get('tags') or []
        for tag in tags:
            t.tag(tag.get('id', -1), tag.get('property_id'),
                  {'parents': list(tag.get('parents') or []), 'value': tag.get('value') or '',
                   'color': tag.get('color', -1)})
        for v in payload.get('instance_values') or []:
            t.value('instance', v['property_id'], v['instance_id'], v.get('value'))
        for v in payload.get('image_values') or []:
            t.value('image', v['property_id'], v['sha1'], v.get('value'))
        for v in payload.get('file_values') or []:
            t.value('file', v['property_id'], v['file_id'], v.get('value'))
        if payload.get('instances'):
            raise StructuralWriteError("instances in /commit/upsert are not supported")

        _commit, new_ids = self._commit_ids(t, source, author)

        def real(table_id, i):
            return new_ids.get((table_id, i), i)

        prop_ids = [real(PROPERTIES, p.get('id', -1)) for p in props]
        tag_ids = [real(TAGS, x.get('id', -1)) for x in tags]
        group_ids = [g['id'] for g in payload.get('property_groups') or []]
        with self.adapter.snapshot():
            got_p = {p.id: p for p in self.adapter.get_properties(id=prop_ids)} if prop_ids else {}
            got_t = {x.id: x for x in self.adapter.get_tags(id=tag_ids)} if tag_ids else {}
            got_g = {g.id: g for g in self.adapter.get_property_groups(id=group_ids)} if group_ids else {}
        return {
            'properties': [{'id': p.id, 'dtype': p.dtype, 'mode': p.mode, 'name': p.name}
                           for p in (got_p.get(i) for i in prop_ids) if p is not None],
            'tags': [{'id': x.id, 'list_id': x.list_id, 'value': x.value, 'parents': x.parents,
                      'color': x.color} for x in (got_t.get(i) for i in tag_ids) if x is not None],
            'property_groups': [{'id': g.id, 'name': g.name}
                                for g in (got_g.get(i) for i in group_ids) if g is not None],
        }

    def delete(self, payload: dict, author: str = None, source: str = 'ui') -> dict:
        """`POST /commit/delete`: one undoable commit (`apply_delete_commit`). `empty_*_values`
        are ignored, as today (the front clears a cell by upserting null). The answer asks the
        front to reload after an instance delete: it cannot drop instances from a delta."""
        instances = list(payload.get('empty_instances') or [])
        self.apply_delete_commit(source, DeleteCommit(
            instances=set(instances),
            properties=set(payload.get('empty_properties') or []),
            tags=set(payload.get('empty_tags') or []),
            property_groups=set(payload.get('empty_property_groups') or [])), author=author)
        return {'ok': True, 'reload': bool(instances)}

    def apply_commit(self, source: str, data: DataCommit, group_id: int = None,
                     author: str = None, structure: dict | None = None,
                     sizes: dict | None = None) -> ApiCommit | None:
        """A v2 `DataCommit`: each row carries its `operation` (1 create, 0 update, -1 delete).
        `structure` holds the v2 structural rows written in the same commit; `sizes` maps a
        new file's id to its size in bytes (D18: the file and, when new, its image)."""
        t = _Translation(self.adapter)
        t.sizes = dict(sizes or {})
        if structure:
            t.structure(**structure)
        t.data_commit(data)
        return self._api_commit(self._commit(t, source, author, group_id))

    def apply_upsert_commit(self, source: str, data: UpsertCommit, group_id: int = None,
                            author: str = None, sizes: dict | None = None) -> ApiCommit | None:
        """A v2 `UpsertCommit`: its structural parts and the rest in one commit (D5)."""
        structure = dict(file_sources=list(data.file_sources.values()),
                         folders=list(data.folders.values()), files=list(data.files.values()),
                         instances=list(data.instances.values()),
                         instance_images=data.instance_images)
        return self.apply_commit(source, DataCommit(
            properties=list(data.properties.values()),
            property_groups=list(data.property_groups.values()),
            tags=list(data.tags.values()),
            instance_values=[v for vals in data.instance_values.values() for v in vals],
            sha1_values=[v for vals in data.sha1_values.values() for v in vals],
            file_values=[v for vals in data.file_values.values() for v in vals],
        ), group_id=group_id, author=author, structure=structure, sizes=sizes)

    def apply_delete_commit(self, source: str, data: DeleteCommit, group_id: int = None,
                            author: str = None) -> ApiCommit | None:
        """Every delete of `data` in one undoable commit (`Writer.remove`): the structural
        rows with their cascades (D24) and the schema rows. None when nothing was deleted."""
        t = _Translation(self.adapter)
        for pid in data.properties:
            t.delete_property(pid)
        for tid in data.tags:
            t.delete_tag(tid)
        for gid in data.property_groups:
            t.delete_group(gid)
        result = self.writer.remove(
            instances=sorted(data.instances), files=sorted(data.files),
            folders=sorted(data.folders), sources=sorted(data.file_sources),
            changes=self._resolved(t)[0],
            source=source, author=author, group_id=group_id)
        return self._api_commit(result.commit)

    # --- structure (step 4) -----------------------------------------------------------------

    def add_structural(self, file_sources=(), folders=(), files=(), instances=(), keys=None,
                       source: str = 'import', author: str = None, group_id: int = None):
        """v2 `add_structural`: the rows as one commit (D5; `group_id` chains the commits of
        one import). `keys` maps an instance id to its key (D8: `str(id)` otherwise). New rows
        take ids reserved with `allocate`. Returns the writer's `Commit` (None: no change)."""
        t = _Translation(self.adapter)
        t.structure(file_sources, folders, files, ())
        keys = keys or {}
        for i in instances:
            t.instance(i, keys.get(i.id))
        return self._commit(t, source, author, group_id)

    def _removed(self, result) -> dict:
        """v2's delete answer from a `RemoveResult`; `orphan_sha1s` are the images purged (read
        from the purge rows: their image rows are gone)."""
        sha1s = []
        if result.commit is not None and result.orphan_images:
            sha1s = sorted(codec.hex_from_hash(bytes.fromhex(json.loads(c)['hash'])) for (c,) in self.writer.conn.execute(
                "SELECT changes FROM entity_log WHERE commit_id = ? AND table_id = ?",
                (result.commit.id, FILES)))
        return {'orphan_sha1s': sha1s, 'orphan_file_ids': [],
                'commit_id': result.commit.id if result.commit is not None else None}

    def delete_instances(self, instance_ids, source: str = 'ui', author: str = None,
                         group_id: int = None) -> dict:
        """Delete instances with their values, and purge the images left unused: one undoable
        commit."""
        return self._removed(self.writer.delete_instances(list(instance_ids), source=source,
                                                          author=author, group_id=group_id))

    def delete_files(self, file_ids, source: str = 'ui', author: str = None,
                     group_id: int = None) -> dict:
        """D24: the files, their instances and the images left unused, in one undoable commit.
        The result also names the commit (`commit_id`, None when nothing was deleted)."""
        return self._removed(self.writer.remove_files(path_ids=list(file_ids), source=source,
                                                      author=author, group_id=group_id))

    def delete_folders(self, folder_ids, source: str = 'ui', author: str = None,
                       group_id: int = None) -> dict:
        """D24: the folders, their subfolders and files, the instances of those files and the
        images left unused, in one undoable commit."""
        return self._removed(self.writer.remove_files(folder_ids=list(folder_ids), source=source,
                                                      author=author, group_id=group_id))

    def delete_file_sources(self, source_ids, source: str = 'ui', author: str = None,
                            group_id: int = None) -> dict:
        """Sources with their folders and files, and, as today, the instances of those files:
        one undoable commit."""
        return self._removed(self.writer.delete_file_sources(list(source_ids), source=source,
                                                             author=author, group_id=group_id))

    # --- undo / redo -----------------------------------------------------------------------

    def undo(self, author: str = None) -> ApiCommit | None:
        """Undo the author's newest commit (with its group); returns that commit as v2 did,
        None when there is nothing to undo."""
        flipped = self.writer.undo(author)
        return self._api_commit(max(flipped, key=lambda c: c.id)) if flipped else None

    def redo(self, author: str = None) -> ApiCommit | None:
        flipped = self.writer.redo(author)
        return self._api_commit(min(flipped, key=lambda c: c.id)) if flipped else None

    def set_commit_active(self, commit_id: int, active: bool) -> ApiCommit | None:
        flipped = self.writer.set_commit_active(commit_id, active)
        picked = [c for c in flipped if c.id == commit_id] or flipped
        return self._api_commit(picked[0]) if picked else None
