"""Build a current-layout data.db from a `migrate_source.Source`.

Everything is written in one write transaction of a fresh file (`schema.open_data_db`):

1. **Commits** keep their ids; timestamps are UTC ms; `undoable` 1; `group_id` is kept only
   for a real group (two commits or more; v2 gave every commit its own id). Row 0 is the
   baseline made with the file; `baseline.horizon` = the first remaining commit - 1 (a v2
   compaction deleted the commits below it).
2. **Structure** has no v2 history: one commit-0 op 1 row per entity, in the `changes` shape of
   the writer. One file source per root folder (`root_url` = the root's path,
   root folder named ''), folders by name below it, files with `created_at` (local naive →
   UTC ms), instances with `key = str(id)`. Images (0x01 + sha1) are not logged;
   `contents.size`, `files.size` and `files.mtime` come from the file on disk when it can be
   read (observed state).
3. **Schema**: properties, groups and tags keep their history, op 1 / 2 / 3 with partial
   changes. A property's dtype and mode are pinned to its final ones (layout 3 cannot change
   them in history); its mode is layout 3's (`image` / `instance`; file mode becomes
   instance); `tag_list_id` = its id for a tag property. One tag list per tag property,
   id = property id, created in the baseline. A reference to a dead group becomes NULL.
   `tags.parents` is folded from v2's add / remove deltas into the whole list after each op.
4. **Values**: keys become integers (sha1 → image id), values native (`{"value": x}` → x),
   a set is op 1, a delete op 3; `null` is no value (op 3). Mono `tag` cells,
   junction rows in v2, become one value row per cell and commit, elected by v2's rule (the
   tag asserted by the newest enabled commit, then the highest tag id). `multi_tags` rows map
   to tables 4 / 5. File values are copied, with their history, to every instance of their
   file. A value the dtype refuses is converted when nothing is lost; a property that
   still holds one that cannot be converted becomes `text`, history included.
5. **Result tables** come from one resolver pass over every key of the new log, so they are
   a replay of it by construction; `sqlite_sequence` is set for every AUTOINCREMENT table.

History approximations (the result of the migration is exact; these only matter for an undo or
redo after it): a mono cell's row and a tag's `parents` at commit c are computed from the
commits active at migration time below c, plus c. v2 kept the OR-set and the election live, so
redoing an undone commit in layout 3 gives the cell or list it set over the state of the
commits active at migration time, not a merge with later commits.
"""
import json
import math
import os
import re
from collections import defaultdict
from dataclasses import dataclass, field

from panoptic.core.databases.layout3 import codec
from panoptic.core.databases.layout3.errors import ConflictError
from panoptic.core.databases.layout3.migrate_source import (
    V2_OP_CREATE, V2_OP_DELETE, Source, timestamp_ms,
)
from panoptic.core.databases.layout3.resolver import Resolver
from panoptic.core.databases.layout3.schema import ensure_dead_rows, log_contents, write_transaction
from panoptic.core.databases.layout3.table_ids import (
    KIND_IMAGE, FILES, FILE_SOURCES, FOLDERS, CONTENT_TAG_VALUES, CONTENT_VALUES, INSTANCES, INSTANCE_TAG_VALUES,
    INSTANCE_VALUES, MODE_FILE, MODE_INSTANCE, OP_CREATE, OP_DELETE, OP_UPDATE, PROPERTIES,
    PROPERTY_GROUPS, RESERVED_MAX_ID, SYSTEM_PROPERTY_IDS, TABLES, TAGS, TAG_LISTS,
)

TAG_DTYPES = frozenset({codec.TAG, codec.MULTI_TAGS})
SYSTEM_DTYPES = frozenset({'id', 'sha1', 'folder'})
KNOWN_DTYPES = codec.VALUE_DTYPES | {codec.MULTI_TAGS} | SYSTEM_DTYPES
# image system values (layout §3 notes): width, height and format live in content_values
IMAGE_SYSTEM_KEYS = ('width', 'height', 'format')

# the AUTOINCREMENT tables of layout §3 and the v2 table holding the same ids
SEQUENCE_TABLES = {
    'contents': None, 'files': 'files', 'instances': 'instances',
    'file_sources': 'file_sources', 'folders': 'folders',
    'property_groups': 'property_groups', 'properties': 'properties', 'tag_lists': None,
    'tags': 'tags', 'commits': 'commits',
}

_BATCH = 50_000
_REFUSED = object()   # a value its dtype refuses and no lossless conversion fixes


class MigrationError(Exception):
    """The migration cannot be done, or its result failed a check. Nothing was swapped."""


@dataclass
class MigrationReport:
    """What the migration did, written as JSON next to the backup."""
    source: str = ''
    source_kind: str = ''
    source_version: int | None = None
    started_at: str = ''
    seconds: float = 0.0
    backup: str | None = None
    counts_before: dict = field(default_factory=dict)
    counts_after: dict = field(default_factory=dict)
    changes: dict = field(default_factory=dict)     # each kind of change, see `note`
    notes: list = field(default_factory=list)
    verification: dict = field(default_factory=dict)
    size_before: int = 0
    size_after: int = 0
    property_ids: dict = field(default_factory=dict)   # v2 property id -> new id
    moved_files: list = field(default_factory=list)    # project files whose ids were moved

    def count(self, kind: str, n: int = 1) -> None:
        self.changes[kind] = self.changes.get(kind, 0) + n

    def item(self, kind: str, value) -> None:
        self.changes.setdefault(kind, []).append(value)

    def per_property(self, kind: str, pid: int, sub: str, n: int = 1) -> None:
        bucket = self.changes.setdefault(kind, {}).setdefault(str(pid), {})
        bucket[sub] = bucket.get(sub, 0) + n

    def to_json(self) -> dict:
        return {
            'source': self.source, 'source_kind': self.source_kind,
            'source_version': self.source_version, 'started_at': self.started_at,
            'seconds': round(self.seconds, 3), 'backup': self.backup,
            'size_before': self.size_before, 'size_after': self.size_after,
            'counts_before': self.counts_before, 'counts_after': self.counts_after,
            'changes': self.changes, 'notes': self.notes, 'verification': self.verification,
            'property_ids': {str(k): v for k, v in self.property_ids.items()},
            'moved_files': self.moved_files,
        }


def user_id(v2_id: int) -> int:
    """The id of a v2 user property or tag list: shifted above the reserved system ids
    (layout §3 notes, reserved system ids). The same shift for both keeps a tag property's list on
    the property's id."""
    return v2_id + RESERVED_MAX_ID


@dataclass
class _Prop:
    id: int               # the new id: a fixed system id or `user_id(v2_id)`
    v2_id: int
    rows: list
    dtype: str            # the stored dtype (pinned; text when a value does not fit the dtype)
    v2_dtype: str | None
    mode: str             # layout 3 mode
    v2_mode: str | None
    system_key: str | None
    name: str | None
    alive: bool

    @property
    def system(self) -> bool:
        return self.system_key is not None

    @property
    def file_mode(self) -> bool:
        return not self.system and self.v2_mode == 'file'

    @property
    def tag(self) -> bool:
        return not self.system and self.dtype in TAG_DTYPES


# ---------------------------------------------------------------------------------------------
# value conversions

_INT_RE = re.compile(r'-?\d+')
_FLOAT_RE = re.compile(r'-?\d+\.\d+([eE][-+]?\d+)?|-?\d+[eE][-+]?\d+')
# dates `codec.parse_date` refuses but that convert without loss: sub-ms digits that are all zero, a +00:00 zone
_LONG_DATE_RE = re.compile(
    r'(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2})(?:\.(\d{1,9}))?(Z|[+-]00:?00)?', re.ASCII)


def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _int64(v) -> bool:
    return codec.INT64_MIN <= v <= codec.INT64_MAX


def _date(v):
    try:
        return codec.parse_date(v)
    except codec.ValueTypeError:
        pass
    m = _LONG_DATE_RE.fullmatch(v)
    if m is None:
        return _REFUSED
    base, frac, _zone = m.groups()
    frac = frac or ''
    if len(frac) > 3 and set(frac[3:]) != {'0'}:
        return _REFUSED      # sub-millisecond digits would be lost
    text = base + ('.' + frac[:3].ljust(3, '0') if frac else '')
    try:
        return codec.parse_date(text)
    except codec.ValueTypeError:
        return _REFUSED


def convert(dtype: str, v):
    """A v2 value (decoded JSON) → the native layout 3 value, or `_REFUSED`. None is no value.
    Converts only when nothing is lost."""
    if v is None:
        return None
    if isinstance(v, float) and v.is_integer() and _int64(v):
        # v2's result tables (a NUMERIC column) stored 2549.0 as 2549, and served that
        v = int(v)
    if dtype == codec.NUMBER:
        if _is_int(v):
            return v if _int64(v) else _REFUSED
        if isinstance(v, float):
            return v if math.isfinite(v) else _REFUSED
        if isinstance(v, str):
            if _INT_RE.fullmatch(v):
                n = int(v)
                return n if _int64(n) else _REFUSED
            if _FLOAT_RE.fullmatch(v):
                f = float(v)
                return f if math.isfinite(f) else _REFUSED
        return _REFUSED
    if dtype == codec.CHECKBOX:
        if isinstance(v, bool):
            return 1 if v else 0
        if _is_int(v) and v in (0, 1):
            return v
        if v in ('true', 'false'):
            return 1 if v == 'true' else 0
        return _REFUSED
    if dtype == codec.DATE:
        return _date(v) if isinstance(v, str) else _REFUSED
    if dtype == codec.COLOR:
        if _is_int(v):
            return v if _int64(v) else _REFUSED
        if isinstance(v, float) and v.is_integer() and math.isfinite(v):
            return int(v)
        if isinstance(v, str) and _INT_RE.fullmatch(v):
            n = int(v)
            return n if _int64(n) else _REFUSED
        return _REFUSED
    if dtype in codec.TEXT_DTYPES:
        return text_form(v)
    if dtype == codec.TAG:
        # a file-mode `tag` cell, a list in v2: the highest tag id
        tags = v if isinstance(v, list) else [v]
        tags = [t for t in tags if _is_int(t) and t >= 1]
        if len(tags) != (len(v) if isinstance(v, list) else 1):
            return _REFUSED
        return max(tags) if tags else None
    return _REFUSED


def text_form(v) -> str:
    """A value as text: strings as they are, numbers in their decimal form, booleans as
    `true` / `false`, anything else as JSON."""
    if isinstance(v, str):
        return v
    if isinstance(v, bool):
        return 'true' if v else 'false'
    return json.dumps(v, ensure_ascii=False)


def valid_sha1(value) -> str | None:
    """A v2 sha1 as layout 3 takes it: 40 hex digits, lowercased. None otherwise."""
    if isinstance(value, str) and len(value) == 40:
        try:
            bytes.fromhex(value)
        except ValueError:
            return None
        return value.lower()
    return None


def _v2_fold(rows, enabled):
    """v2's resolve (`data/resolver.py`) over the enabled rows: `(alive, scalars, parents)`.
    An update of an entity that is not alive is ignored; set fields are OR-sets that persist
    across a delete, as in v2."""
    alive, scalars, parents = False, {}, {}
    for c, op, ch in rows:
        if not enabled(c):
            continue
        if op == V2_OP_DELETE:
            alive = False
            continue
        if op == V2_OP_CREATE:
            alive = True
        elif not alive:
            continue
        for k, v in (ch or {}).items():
            if k == 'parents' and isinstance(v, dict):
                for x in v.get('remove', ()):
                    parents[x] = False
                for x in v.get('add', ()):
                    parents[x] = True
            else:
                scalars[k] = v
    return alive, scalars, sorted(x for x, present in parents.items() if present)


def _value_fold(rows, enabled):
    """`(alive, value)` of a v2 value entity over the enabled rows. v2 may hold an alive
    `null` (no value in layout 3)."""
    value, alive = None, False
    for c, op, ch in rows:
        if not enabled(c):
            continue
        if op == V2_OP_DELETE:
            value, alive = None, False
        elif op == V2_OP_CREATE or alive:
            value, alive = (ch or {}).get('value'), True
    return alive, value


# ---------------------------------------------------------------------------------------------

class Builder:
    """One migration: `Builder(source, conn, report, ...).run()` writes the whole new file."""

    def __init__(self, source: Source, conn, report: MigrationReport, registry: dict | None = None,
                 stat_files: bool = True, progress=None):
        self.src = source
        self.progress = progress
        self.conn = conn
        self.report = report
        self.registry = registry or {}
        self.stat_files = stat_files
        self.log: list[tuple] = []
        self.log_rows = 0
        self.active: dict[int, int] = {}
        self.props: dict[int, _Prop] = {}
        self.dead_groups: set = set()
        self.contents: dict[str, int] = {}          # sha1 -> content id
        self.content_size: dict[int, int] = {}
        self.instances: set[int] = set()
        self.file_instances: dict[int, list[int]] = defaultdict(list)   # v2 file id -> instances
        self.observed: dict[int, tuple[int, int]] = {}                  # file id -> (size, mtime)
        self.textified: dict[int, list] = {}
        self.first_files: dict[str, dict] = {}    # sha1 -> its first v2 file (system values)
        self.horizon = 0

    # --- helpers -------------------------------------------------------------------------------

    def _phase(self, i: int, n: int, name: str) -> None:
        if self.progress:
            self.progress(f'build.{name}', i / n)

    def enabled(self, commit_id: int) -> bool:
        return commit_id == 0 or self.active.get(commit_id) == 1

    def _known(self, rows):
        """Rows of commits that exist (commit 0 or a `commits` row): v2 never enables the
        others, so they are dropped."""
        kept = [r for r in rows if r[0] == 0 or r[0] in self.active]
        if len(kept) != len(rows):
            self.report.count('log_rows_of_missing_commits', len(rows) - len(kept))
        return kept

    def emit(self, table_id, k1, k2, k3, commit_id, op, value=None, changes=None) -> None:
        text = None if changes is None else json.dumps(changes, separators=(',', ':'),
                                                       ensure_ascii=False)
        self.log.append((table_id, k1, k2, k3, commit_id, op, value, text))
        if len(self.log) >= _BATCH:
            self._flush()

    def _flush(self) -> None:
        if self.log:
            self.cur.executemany(
                "INSERT INTO entity_log (table_id, k1, k2, k3, commit_id, op, value, changes) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)", self.log)
            self.log_rows += len(self.log)
            self.log = []

    def content_id(self, sha1: str) -> int:
        """The content id of a (valid, lowercase) sha1, registering a new content."""
        content = self.contents.get(sha1)
        if content is None:
            content = self.contents[sha1] = len(self.contents) + 1
        return content

    # --- run -----------------------------------------------------------------------------------

    def run(self) -> None:
        try:
            with write_transaction(self.conn) as (cur, seq):
                self.cur, self.seq = cur, seq
                self._phase(0, 13, 'commits')
                self._commits()
                self._phase(1, 13, 'prepare_schema')
                self._prepare_schema()
                self._phase(2, 13, 'structure')
                self._structure()
                self._phase(3, 13, 'decide_text_properties')
                self._decide_text_properties()
                self._phase(4, 13, 'write_schema')
                self._write_schema()
                self._phase(5, 13, 'write_values')
                self._write_values()
                self._phase(6, 13, 'content_system_values')
                self._content_system_values()
                self._phase(7, 13, 'flush')
                self._flush()
                self._phase(8, 13, 'write_contents')
                self._write_contents()
                self._phase(9, 13, 'log_contents')
                log_contents(self.cur)   # contents are logged entities: their commit-0 creation, the register
                self._phase(10, 13, 'resolve')
                self._resolve()
                self._phase(11, 13, 'write_observed')
                self._write_observed()
                self._phase(12, 13, 'sequences')
                self._sequences()
            # v2 id -> new id, for the project's other files (migrate.move_project_ids)
            self.report.property_ids = {v2: p.id for v2, p in sorted(self.props.items())}
        except ConflictError as e:
            raise MigrationError(f"the migrated structure is not valid: {e}") from None

    # --- 1. commits ----------------------------------------------------------------------------

    def _commits(self) -> None:
        commits = self.src.commits
        self.active = {cid: c.active for cid, c in commits.items()}
        group_sizes = defaultdict(int)
        for c in commits.values():
            if c.group_id is not None:
                group_sizes[c.group_id] += 1
        rows = []
        for cid in sorted(commits):
            c = commits[cid]
            group = c.group_id if c.group_id is not None and group_sizes[c.group_id] > 1 else None
            rows.append((cid, group, c.source, c.timestamp, c.active, c.redoable, 1, c.author))
        self.cur.executemany(
            "INSERT INTO commits (id, group_id, source, timestamp, active, redoable, undoable, "
            "author) VALUES (?, ?, ?, ?, ?, ?, ?, ?)", rows)
        # v2 compaction deleted the commits up to its horizon: the first one left is above it
        self.horizon = (min(commits) - 1) if commits else 0
        self.cur.execute("UPDATE baseline SET horizon = ?", (self.horizon,))
        if self.src.timestamp_errors:
            self.report.count('commit_timestamps_unreadable', self.src.timestamp_errors)

    # --- 2. schema: read and decide ------------------------------------------------------------

    def _prepare_schema(self) -> None:
        rep = self.report
        self.groups = [(key[0], self._known(rows)) for key, rows in self.src.entities('group')]
        alive_groups = {gid for gid, rows in self.groups if _v2_fold(rows, self.enabled)[0]}
        self.alive_groups = alive_groups
        self.tags = [(key[0], self._known(rows)) for key, rows in self.src.entities('tag')]
        for key, rows in self.src.entities('property'):
            pid, rows = key[0], self._known(rows)
            if not rows:
                continue
            alive, scalars, _ = _v2_fold(rows, self.enabled)
            if not alive:   # its last known fields, from every row
                scalars = _v2_fold(rows, lambda c: True)[1]
            dtypes = {ch['dtype'] for _c, op, ch in rows if ch and ch.get('dtype') is not None}
            modes = {ch['mode'] for _c, op, ch in rows if ch and ch.get('mode') is not None}
            dtype, mode = scalars.get('dtype'), scalars.get('mode')
            system_key = scalars.get('system_key')
            if len(dtypes) > 1:
                rep.item('dtype_pinned', {'property': pid, 'dtypes': sorted(map(str, dtypes)),
                                          'kept': dtype})
            if len(modes) > 1:
                rep.item('mode_pinned', {'property': pid, 'modes': sorted(map(str, modes)),
                                         'kept': mode})
            l3_dtype = dtype if dtype in KNOWN_DTYPES else codec.TEXT
            if l3_dtype != dtype:
                rep.item('unknown_dtype_made_text', {'property': pid, 'dtype': dtype})
            if system_key is not None:
                l3_mode = MODE_FILE if system_key in IMAGE_SYSTEM_KEYS else MODE_INSTANCE
            else:
                l3_mode = MODE_FILE if mode == 'sha1' else MODE_INSTANCE
            new_id = SYSTEM_PROPERTY_IDS.get(system_key) if system_key is not None else None
            if new_id is None:
                if system_key is not None:
                    rep.item('unknown_system_key_made_user', {'property': pid, 'system_key': system_key})
                    system_key = None
                new_id = user_id(pid)
            prop = _Prop(new_id, pid, rows, l3_dtype, dtype, l3_mode, mode, system_key,
                         scalars.get('name'), alive)
            self.props[pid] = prop
            if prop.file_mode:
                rep.item('file_mode_properties_made_instance', pid)

    def _group_ref(self, gid):
        """A property's group reference; a dead (or unknown) group becomes None."""
        if gid is None or gid in self.alive_groups:
            return gid
        self.dead_groups.add(gid)
        return None

    # --- 3. structure --------------------------------------------------------------------------

    def _structure(self) -> None:
        src, rep = self.src, self.report
        sources = {s['id']: s for s in src.file_sources}
        folders = {f['id']: f for f in src.folders}

        # effective parents: a missing parent or a cycle makes the folder a root
        parent = {}
        for fid, f in folders.items():
            p = f.get('parent')
            if p is not None and p not in folders:
                rep.count('folders_with_missing_parent_made_root')
                p = None
            parent[fid] = p
        for fid in sorted(folders):
            seen, cur = [], fid
            while cur is not None and cur not in seen:
                seen.append(cur)
                cur = parent[cur]
            if cur is not None:   # a cycle: cut it at its smallest folder
                cut = min(seen[seen.index(cur):])
                parent[cut] = None
                rep.count('folder_cycles_cut')

        def root_of(fid):
            while parent[fid] is not None:
                fid = parent[fid]
            return fid

        roots = sorted(fid for fid in folders if parent[fid] is None)
        roots_of_source = defaultdict(list)
        for r in roots:
            sid = folders[r].get('source_id')
            roots_of_source[sid if sid in sources else None].append(r)

        reg_sources = self.registry.get('file_sources', 0)
        next_source = max([0, reg_sources, *sources])
        source_of_root, source_dtype = {}, {}

        def add_source(sid, dtype, name, root_url, metadata):
            changes = {'dtype': dtype or 'local', 'name': name, 'root_url': root_url or '',
                       'metadata': metadata}
            self.emit(FILE_SOURCES, sid, 0, 0, 0, OP_CREATE,
                      changes={k: v for k, v in changes.items() if v is not None})
            source_dtype[sid] = changes['dtype']

        for sid in sorted(sources):
            s = sources[sid]
            meta = s.get('metadata')
            sync = s.get('sync_status')
            if sync is not None:   # sync_status moves into metadata
                meta = {**(meta if isinstance(meta, dict) else ({} if meta is None else {'value': meta})),
                        'sync_status': sync}
            if not roots_of_source[sid]:
                add_source(sid, s.get('dtype'), s.get('name'), s.get('root_url'), meta)
            for k, r in enumerate(roots_of_source[sid]):
                new_id = sid
                if k > 0:   # one file source per root
                    next_source += 1
                    new_id = next_source
                    rep.item('sources_split', {'root_folder': r, 'from_source': sid, 'new_source': new_id})
                add_source(new_id, s.get('dtype'), s.get('name'),
                           folders[r].get('path') or s.get('root_url'), meta)
                source_of_root[r] = new_id
        for r in roots_of_source[None]:
            next_source += 1
            rep.item('sources_made_for_orphan_roots', {'root_folder': r, 'new_source': next_source})
            add_source(next_source, 'local', None, folders[r].get('path'), None)
            source_of_root[r] = next_source

        # folders: '' for a root, else the path relative to the parent, else the v2 name
        names_of_parent = defaultdict(set)
        folder_source = {}
        for fid in sorted(folders):
            f = folders[fid]
            sid = source_of_root[root_of(fid)]
            folder_source[fid] = sid
            p = parent[fid]
            if p is None:
                self.emit(FOLDERS, fid, 0, 0, 0, OP_CREATE, changes={'source_id': sid, 'name': ''})
                continue
            path, ppath = f.get('path') or '', folders[p].get('path') or ''
            prefix = ppath.rstrip('/') + '/'
            if ppath and path.startswith(prefix) and len(path) > len(prefix):
                name = path[len(prefix):]
            else:
                name = f.get('name') or os.path.basename(path.rstrip('/')) or str(fid)
            if name in names_of_parent[p]:
                n = 2
                while f"{name} ({n})" in names_of_parent[p]:
                    n += 1
                rep.item('folders_renamed', {'folder': fid, 'name': name, 'new_name': f"{name} ({n})"})
                name = f"{name} ({n})"
            names_of_parent[p].add(name)
            self.emit(FOLDERS, fid, 0, 0, 0, OP_CREATE,
                      changes={'source_id': sid, 'parent': p, 'name': name})

        # files
        location, remap, kept_files = {}, {}, set()
        for f in src.files:
            fid, folder_id = f['id'], f.get('folder_id')
            if folder_id not in folders:
                rep.item('files_dropped_no_folder', fid)
                continue
            sha1 = valid_sha1(f.get('sha1'))
            if sha1 is None:
                rep.item('files_dropped_bad_hash', {'file': fid, 'sha1': f.get('sha1')})
                continue
            name = f.get('name')
            name = name if isinstance(name, str) else ('' if name is None else str(name))
            if (folder_id, name) in location:
                remap[fid] = location[(folder_id, name)]
                rep.item('files_merged_same_location', {'file': fid, 'into': remap[fid]})
                continue
            location[(folder_id, name)] = fid
            kept_files.add(fid)
            content = self.content_id(sha1)
            self.first_files.setdefault(sha1, f)
            created = timestamp_ms(f.get('created_at'))
            if created is None and f.get('created_at') is not None:
                rep.count('file_created_at_unreadable')
            created = created or 0
            self.emit(FILES, fid, 0, 0, 0, OP_CREATE, changes={
                'folder_id': folder_id, 'content_id': content, 'name': name, 'created_at': created})
            size, mtime = 0, created
            if self.stat_files and source_dtype.get(folder_source[folder_id]) == 'local' \
                    and folders[folder_id].get('path'):
                try:
                    st = os.stat(os.path.join(folders[folder_id]['path'], name))
                    size, mtime = st.st_size, st.st_mtime_ns // 1_000_000
                    self.report.count('files_found_on_disk')
                except (OSError, ValueError):
                    pass
            self.observed[fid] = (size, mtime)
            if size and not self.content_size.get(content):
                self.content_size[content] = size

        # instances (key = str(id))
        no_image = 0
        for i in src.instances:
            iid = i['id']
            sha1 = valid_sha1(i.get('sha1'))
            file_id = i.get('file_id') or None
            if file_id is not None:
                self.file_instances[file_id].append(iid)
            file_id = remap.get(file_id, file_id)
            changes = {'key': str(iid)}
            if sha1 is not None:
                # one image per migrated instance: position 0, with its file hint
                changes['contents'] = [[self.content_id(sha1),
                                      file_id if file_id in kept_files else None]]
            else:
                no_image += 1
            self.emit(INSTANCES, iid, 0, 0, 0, OP_CREATE, changes=changes)
            self.instances.add(iid)
        if no_image:
            rep.count('instances_without_image', no_image)

    # --- 4. properties made text ----------------------------------------------------------

    def _value_entities(self):
        """`(entity_type, key, rows)` of the scalar value entities the migration writes."""
        for entity_type in ('instance_value', 'sha1_value', 'file_value'):
            for key, rows in self.src.entities(entity_type):
                yield entity_type, key, self._known(rows)

    def _route(self, entity_type, key):
        """The property of a scalar value entity, or None when the value is not written (and
        why, for the report)."""
        prop = self.props.get(key[0])
        if prop is None:
            return None, 'values_dropped_unknown_property'
        if prop.system:
            return None, 'values_dropped_system_property'
        if entity_type == 'file_value':
            return (prop, None) if prop.file_mode else (None, 'values_dropped_wrong_mode')
        if prop.file_mode or prop.dtype == codec.MULTI_TAGS or prop.dtype == codec.TAG:
            return None, ('values_dropped_wrong_mode' if prop.file_mode else 'values_dropped_scalar_in_tag_property')
        if entity_type == 'instance_value':
            if prop.mode != MODE_INSTANCE:
                return None, 'values_dropped_wrong_mode'
            if key[1] not in self.instances:
                return None, 'values_dropped_missing_instance'
        elif prop.mode != MODE_FILE:
            return None, 'values_dropped_wrong_mode'
        elif valid_sha1(key[1]) is None:
            return None, 'values_dropped_bad_hash'
        return prop, None

    def _decide_text_properties(self) -> None:
        """a property whose current value (the fold of a cell over the active commits)
        cannot be converted to its dtype becomes `text`."""
        for entity_type, key, rows in self._value_entities():
            prop, _why = self._route(entity_type, key)
            if prop is None or prop.dtype in TAG_DTYPES or prop.id in self.textified \
                    or prop.dtype in codec.TEXT_DTYPES:
                continue
            if entity_type == 'file_value' and not self.file_instances.get(key[1]):
                continue
            _alive, current = _value_fold(rows, self.enabled)
            if current is not None and convert(prop.dtype, current) is _REFUSED:
                self.textified[prop.id] = [current]
        by_id = {p.id: p for p in self.props.values()}   # textified is keyed by the new id
        for pid, examples in sorted(self.textified.items()):
            prop = by_id[pid]
            self.report.item('properties_made_text', {'property': prop.v2_id, 'name': prop.name,
                                                      'dtype': prop.dtype, 'example': examples[0]})
            prop.dtype = codec.TEXT

    # --- 5. schema rows ------------------------------------------------------------------------

    def _write_schema(self) -> None:
        for gid, rows in self.groups:
            for c, op, ch in rows:
                if op == V2_OP_DELETE:
                    self.emit(PROPERTY_GROUPS, gid, 0, 0, c, OP_DELETE)
                elif op == V2_OP_CREATE:
                    name = (ch or {}).get('name')
                    self.emit(PROPERTY_GROUPS, gid, 0, 0, c, OP_CREATE,
                              changes={} if name is None else {'name': name})
                elif ch and 'name' in ch:
                    self.emit(PROPERTY_GROUPS, gid, 0, 0, c, OP_UPDATE, changes={'name': ch['name']})

        for _v2, prop in sorted(self.props.items()):
            if prop.system:
                continue   # the file's fixed system row (schema.create_system_rows)
            pid = prop.id
            for c, op, ch in prop.rows:
                ch = ch or {}
                if op == V2_OP_DELETE:
                    self.emit(PROPERTIES, pid, 0, 0, c, OP_DELETE)
                elif op == V2_OP_CREATE:
                    fields = {'dtype': prop.dtype, 'mode': prop.mode, 'name': ch.get('name'),
                              'access': ch.get('access'),
                              'property_group_id': self._group_ref(ch.get('property_group_id')),
                              'tag_list_id': pid if prop.tag else None}
                    self.emit(PROPERTIES, pid, 0, 0, c, OP_CREATE,
                              changes={k: v for k, v in fields.items() if v is not None})
                else:
                    fields = {k: ch[k] for k in ('name', 'access') if k in ch}
                    if 'property_group_id' in ch:
                        fields['property_group_id'] = self._group_ref(ch['property_group_id'])
                    if fields:
                        self.emit(PROPERTIES, pid, 0, 0, c, OP_UPDATE, changes=fields)
        affected = sorted(pid for pid, p in self.props.items()
                          if any(ch and ch.get('property_group_id') in self.dead_groups
                                 for _c, _op, ch in p.rows))
        for pid in affected:
            self.report.item('dead_group_references_dropped', pid)

        # one tag list per tag property, id = property id, in the baseline. Tags may also
        # name the id of another property as their list: it gets a list too.
        list_ids = {v2 for v2, p in self.props.items() if p.tag}
        for _tid, rows in self.tags:
            list_ids |= {ch['list_id'] for _c, _op, ch in rows if ch and _is_int(ch.get('list_id'))}
        for lid in sorted(list_ids):
            prop = self.props.get(lid)
            name = prop.name if prop is not None else None
            self.emit(TAG_LISTS, user_id(lid), 0, 0, 0, OP_CREATE,
                      changes={} if name is None else {'name': name})
            if prop is None or not prop.tag:
                self.report.item('tag_lists_for_non_tag_properties', lid)

        for tid, rows in self.tags:
            for i, (c, op, ch) in enumerate(rows):
                ch = ch or {}
                if op == V2_OP_DELETE:
                    self.emit(TAGS, tid, 0, 0, c, OP_DELETE)
                    continue
                fields = {k: ch[k] for k in ('list_id', 'value', 'color') if k in ch}
                if _is_int(fields.get('list_id')):
                    fields['list_id'] = user_id(fields['list_id'])
                if op == V2_OP_CREATE or 'parents' in ch:
                    fields['parents'] = self._parents_after(rows, i)
                if op == V2_OP_CREATE:
                    self.emit(TAGS, tid, 0, 0, c, OP_CREATE,
                              changes={k: v for k, v in fields.items() if v is not None})
                elif fields:
                    self.emit(TAGS, tid, 0, 0, c, OP_UPDATE, changes=fields)

    def _parents_after(self, rows, i: int) -> list:
        """A tag's whole parents list after its row i: v2's OR-set folded over its rows up to
        i, those of commits active now plus row i itself (the history approximation)."""
        c = rows[i][0]
        _alive, _scalars, parents = _v2_fold(rows[:i + 1], lambda rc: rc == c or self.enabled(rc))
        return [p for p in parents if _is_int(p)]

    # --- 6. values -----------------------------------------------------------------------------

    def _value_row(self, prop: _Prop, v):
        """`(op, native)` of a v2 value set on a property."""
        if v is None:
            return OP_DELETE, None
        if prop.id in self.textified:
            return OP_CREATE, text_form(v)
        native = convert(prop.dtype, v)
        if native is _REFUSED:
            # only in history: the current values all convert (else the property is text)
            self.report.per_property('history_values_unconvertible_made_no_value', prop.id,
                                     type(v).__name__)
            return OP_DELETE, None
        if native is None:
            return OP_DELETE, None
        if prop.dtype == codec.DATE:
            if codec.format_date(native) != v:   # read back as ...sssZ
                self.report.per_property('dates_normalized', prop.id, 'date')
        elif prop.dtype == codec.CHECKBOX:
            if not isinstance(v, bool):
                self.report.per_property('values_converted', prop.id, type(v).__name__)
        elif not (type(native) is type(v) and native == v):
            self.report.per_property('values_converted', prop.id, type(v).__name__)
        return OP_CREATE, native

    def _write_values(self) -> None:
        rep = self.report
        null_now = 0
        for entity_type, key, rows in self._value_entities():
            prop, why = self._route(entity_type, key)
            if prop is None:
                rep.count(why, len(rows))
                continue
            pid = prop.id
            alive, current = _value_fold(rows, self.enabled)
            if alive and current is None:
                null_now += 1   # an alive null in v2 is no value
            if entity_type == 'file_value':
                self._file_value(prop, key[1], rows)
                continue
            if entity_type == 'instance_value':
                table, row_id = INSTANCE_VALUES, key[1]
            else:
                table, row_id = CONTENT_VALUES, self.content_id(valid_sha1(key[1]))
            for c, op, ch in rows:
                if op == V2_OP_DELETE:
                    self.emit(table, pid, row_id, 0, c, OP_DELETE)
                else:
                    l3_op, native = self._value_row(prop, (ch or {}).get('value'))
                    self.emit(table, pid, row_id, 0, c, l3_op, native)
        if null_now:
            rep.count('null_cells_now_no_value', null_now)
        self._tag_rows('instance_tag_value', INSTANCE_VALUES, INSTANCE_TAG_VALUES)
        self._tag_rows('sha1_tag_value', CONTENT_VALUES, CONTENT_TAG_VALUES)

    def _file_value(self, prop: _Prop, file_id, rows) -> None:
        """a file value and its history, copied to every instance of the file."""
        instances = self.file_instances.get(file_id, [])
        if not instances:
            self.report.count('file_values_dropped_no_instance', len(rows))
            return
        self.report.count('file_values_copied_to_instances', len(rows) * len(instances))
        pid = prop.id
        if prop.dtype == codec.MULTI_TAGS:
            # every commit asserts the cell's whole tag set: a row per tag ever seen in it
            seen = set()
            for _c, op, ch in rows:
                v = (ch or {}).get('value')
                if op != V2_OP_DELETE and isinstance(v, list):
                    seen |= {t for t in v if _is_int(t) and t >= 1}
            for c, op, ch in rows:
                v = (ch or {}).get('value') if op != V2_OP_DELETE else None
                if v is not None and not isinstance(v, list):
                    self.report.count('file_tag_values_not_a_list')
                    v = None
                now = {t for t in (v or []) if _is_int(t) and t >= 1}
                for iid in instances:
                    for t in sorted(seen):
                        self.emit(INSTANCE_TAG_VALUES, pid, iid, t, c,
                                  OP_CREATE if t in now else OP_DELETE)
            return
        for c, op, ch in rows:
            if op == V2_OP_DELETE:
                l3_op, native = OP_DELETE, None
            else:
                l3_op, native = self._value_row(prop, (ch or {}).get('value'))
            for iid in instances:
                self.emit(INSTANCE_VALUES, pid, iid, 0, c, l3_op, native)

    def _tag_rows(self, entity_type, table_mono, table_multi) -> None:
        """v2 junction rows: `multi_tags` rows as they are (tables 4 / 5); the rows of a mono
        `tag` cell elected into one value row per cell and commit."""
        rep = self.report
        image_mode = entity_type == 'sha1_tag_value'
        cells_seen = set()
        cell_key, cell = None, {}

        def finish():
            if cell_key is not None and cell:
                self._mono_cell(table_mono, cell_key, cell)

        for key, rows in self.src.entities(entity_type):
            rows = self._known(rows)
            anchor, pid, tid = key
            prop = self.props.get(pid)
            if prop is None or not prop.tag or prop.file_mode:
                rep.count('tag_rows_dropped_not_a_tag_property', len(rows))
                continue
            if prop.mode != (MODE_FILE if image_mode else MODE_INSTANCE):
                rep.count('tag_rows_dropped_wrong_mode', len(rows))
                continue
            if not _is_int(tid) or tid < 1:
                rep.count('tag_rows_dropped_bad_tag', len(rows))
                continue
            if image_mode:
                sha1 = valid_sha1(anchor)
                if sha1 is None:
                    rep.count('tag_rows_dropped_bad_hash', len(rows))
                    continue
                row_id = self.content_id(sha1)
            else:
                if anchor not in self.instances:
                    rep.count('tag_rows_dropped_missing_instance', len(rows))
                    continue
                row_id = anchor
            if prop.dtype == codec.MULTI_TAGS:
                for c, op, _ch in rows:
                    self.emit(table_multi, prop.id, row_id, tid, c,
                              OP_DELETE if op == V2_OP_DELETE else OP_CREATE)
                continue
            this = (prop.id, row_id)
            if this != cell_key:
                finish()
                if this in cells_seen:
                    raise MigrationError(f"{entity_type}: the rows of cell {this} are not "
                                         "contiguous in entity_log order")
                cells_seen.add(this)
                cell_key, cell = this, {}
            cell[tid] = rows
        finish()

    def _mono_cell(self, table, cell_key, cell: dict) -> None:
        """One value row per commit touching the cell: the v2 winner after that commit (the
        alive tag whose last enabled op is newest, then the highest tag id), op 3 when none."""
        pid, row_id = cell_key
        commits = sorted({c for rows in cell.values() for c, _op, _ch in rows})
        for c in commits:
            best = None
            for tid, rows in cell.items():
                alive, last = False, None
                for rc, op, _ch in rows:
                    if rc > c:
                        break
                    if rc != c and not self.enabled(rc):
                        continue
                    if op == V2_OP_DELETE:
                        alive = False
                    elif op == V2_OP_CREATE:
                        alive = True
                    last = rc
                if alive and (best is None or (last, tid) > best):
                    best = (last, tid)
            if best is None:
                self.emit(table, pid, row_id, 0, c, OP_DELETE)
            else:
                self.emit(table, pid, row_id, 0, c, OP_CREATE, best[1])
        self.report.count('mono_tag_cells')

    def _content_system_values(self) -> None:
        """width, height and format as image system values (layout §3 notes) from each image's
        first v2 file, in the baseline. An unknown one is no value."""
        system = {p.system_key: p for p in self.props.values() if p.system_key in IMAGE_SYSTEM_KEYS}
        for sha1, f in self.first_files.items():
            content = self.contents[sha1]
            for key, prop in system.items():
                v = f.get(key)
                if v is None:
                    continue
                native = convert(prop.dtype, v)
                if native is _REFUSED or native is None:
                    self.report.count('image_system_values_unconvertible')
                    continue
                self.emit(CONTENT_VALUES, prop.id, content, 0, 0, OP_CREATE, native)

    # --- 7. images, resolution, observed state, ids --------------------------------------------

    def _write_contents(self) -> None:
        self.cur.executemany(
            "INSERT INTO contents (id, kind, hash, size, sequence) VALUES (?, ?, ?, ?, ?)",
            [(i, KIND_IMAGE, codec.hash_from_hex(sha1), self.content_size.get(i, 0), self.seq)
             for sha1, i in self.contents.items()])

    def _resolve(self) -> None:
        resolver = Resolver(self.cur, self.seq)
        resolver.add_commits([0, *sorted(self.src.commits)])
        self.report.verification['resolver'] = dict(resolver.run())
        # entities dead by their log get no row from the resolver: a dead row keeps each id
        self.report.verification['dead_rows'] = ensure_dead_rows(self.cur)

    def _write_observed(self) -> None:
        self.cur.executemany("UPDATE files SET size = ?, mtime = ? WHERE id = ?",
                             [(size, mtime, fid) for fid, (size, mtime) in self.observed.items()])

    def _sequences(self) -> None:
        """`sqlite_sequence` for every AUTOINCREMENT table (layout §7 rule 4): above every id in
        the new tables and log, the v2 tables and the project.db id registry, so an id
        is never handed out twice."""
        table_id = {t.table: t.id for t in TABLES.values()}
        for table, v2_table in SEQUENCE_TABLES.items():
            name = table
            want = self.cur.execute(f"SELECT COALESCE(MAX(id), 0) FROM {name}").fetchone()[0]
            if table in table_id:
                want = max(want, self.cur.execute(
                    "SELECT COALESCE(MAX(k1), 0) FROM entity_log WHERE table_id = ?",
                    (table_id[table],)).fetchone()[0])
            if v2_table is not None:
                want = max(want, self.src.max_id(v2_table))
            # the registry has v2 / API names: its `files` are paths too; contents have none
            registry_name = None if table == 'contents' else table
            if registry_name is not None:
                want = max(want, self.registry.get(registry_name, 0))
            if table == 'commits':
                want = max(want, self.horizon)
            row = self.cur.execute("SELECT seq FROM sqlite_sequence WHERE name = ?", (name,)).fetchone()
            if row is None:
                self.cur.execute("INSERT INTO sqlite_sequence (name, seq) VALUES (?, ?)", (name, want))
            elif row[0] < want:
                self.cur.execute("UPDATE sqlite_sequence SET seq = ? WHERE name = ?", (want, name))
