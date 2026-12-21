"""Read helpers over data.db / media.db / vectors.db / project.db, restricted to what plugins need.

data.db (layout 3) is read through the backend's own read adapter (`layout3.adapter.Adapter`,
copied by tools/sync_layout3.py), which serves the v2 shapes plugins know: hex sha1s, modes
`id` / `sha1`, a tag's `list_id` = its property, `tag` cells as lists, files with width /
height / format. media.db, vectors.db and project.db are read with plain SQL.
"""
from __future__ import annotations

from contextlib import contextmanager
from typing import Any

from .. import models as m
from . import schema as s
from .connection import ConnectionPool
from .layout3 import plugin_api as l5
from .layout3.adapter import Adapter
from .layout3.reader import Reader

def _parse_filters(filters: dict) -> tuple[str | None, list | None, dict, dict]:
    lists, scalars = {}, {}
    for col, val in filters.items():
        if isinstance(val, (list, tuple, set, frozenset)):
            lists[col] = list(val)
        else:
            scalars[col] = val
    if not lists:
        return None, None, {}, scalars
    big = max(lists, key=lambda k: len(lists[k]))
    return big, lists.pop(big), lists, scalars


def _col_ref(col: str, vals: list) -> str:
    # Keep `operation = 1` lookups off the operation index (entity_schema._col_ref)
    if col == 'operation' and s.OP_DELETE not in vals:
        return '+operation'
    return col


def select_rows(conn, table: s.Table | str, columns, **filters) -> list[tuple]:
    """Chunked `SELECT columns FROM table WHERE ...` — scalar filters are `=`, lists are `IN`
    (port of EntitySchema._execute_chunked)."""
    name = table.name if isinstance(table, s.Table) else table
    col_clause = ', '.join(columns)
    big_col, big_vals, small, scalars = _parse_filters(filters)
    parts, params = [], []
    for col, vals in small.items():
        if not vals:
            return []
        parts.append(f"{_col_ref(col, vals)} IN ({', '.join(['?'] * len(vals))})")
        params.extend(vals)
    for col, val in scalars.items():
        if val is None:
            parts.append(f"{col} IS NULL")
        else:
            parts.append(f"{_col_ref(col, [val])} = ?")
            params.append(val)
    fixed = ' AND '.join(parts)
    if big_col is None:
        sql = f"SELECT {col_clause} FROM {name}" + (f" WHERE {fixed}" if fixed else '')
        return conn.execute(sql, params).fetchall()
    room = s.MAX_VARS - len(params)
    if room < 1:
        raise ValueError(f"Too many filter values besides {big_col!r}")
    out: list[tuple] = []
    for i in range(0, len(big_vals), room):
        chunk = big_vals[i:i + room]
        where = [f"{_col_ref(big_col, chunk)} IN ({', '.join(['?'] * len(chunk))})"]
        if fixed:
            where.append(fixed)
        sql = f"SELECT {col_clause} FROM {name} WHERE {' AND '.join(where)}"
        out.extend(conn.execute(sql, chunk + params).fetchall())
    return out


def get_entities(conn, table: s.Table, state: int = 1, **filters) -> list:
    """Port of EntitySchema.get: on logged tables state=1 keeps live rows (create/update),
    state=-1 deleted rows, state=0 everything."""
    if table.logged and 'operation' not in filters:
        if state == 1:
            filters['operation'] = [s.OP_CREATE, s.OP_UPDATE]
        elif state == -1:
            filters['operation'] = s.OP_DELETE
    return [table.decode(r) for r in select_rows(conn, table, table.model_columns, **filters)]


def get_by_pk(conn, table: s.Table, pks: list) -> list:
    """Rows (deleted rows included) for a list of pks (scalars or tuples)."""
    if not pks:
        return []
    n = len(table.pk)
    per = max(1, s.MAX_VARS // n)
    out = []
    cols = ', '.join(table.model_columns)
    pk_cols = ', '.join(table.pk)
    for i in range(0, len(pks), per):
        chunk = pks[i:i + per]
        if n == 1:
            sql = f"SELECT {cols} FROM {table.name} WHERE {table.pk[0]} IN ({', '.join(['?'] * len(chunk))})"
            params = list(chunk)
        else:
            ph = ', '.join(['(' + ','.join(['?'] * n) + ')'] * len(chunk))
            sql = f"SELECT {cols} FROM {table.name} WHERE ({pk_cols}) IN (VALUES {ph})"
            params = [v for pk in chunk for v in pk]
        out.extend(conn.execute(sql, params).fetchall())
    return [table.decode(r) for r in out]


class ProjectReader:
    """Read-only access to a project's databases.

    Each data.db read is one snapshot; ``with reader.snapshot():`` makes several reads of one
    thread share one (layout §7 readers rule 1). Inside a write unit (``ProjectData.write_unit``)
    ``property`` / ``find_property`` / ``get_tags(id=...)`` also answer from the unit's buffer
    (09 §5.3); the other reads show the file as it is.
    """

    def __init__(self, pool: ConnectionPool):
        self._pool = pool

    def _data(self):
        return self._pool.read('data')

    def _adapter(self) -> Adapter:
        return Adapter(self._pool.read('data'), show_hidden=True)   # plugins see everything

    def _media(self):
        return self._pool.read('media')

    def _vectors(self):
        return self._pool.read('vectors')

    def _project(self):
        return self._pool.read('project')

    def _unit_overlay(self):
        """The buffer of the write unit open on this thread (None here, see ProjectData)."""
        return None

    @contextmanager
    def snapshot(self):
        """One read snapshot of data.db for the reads of this thread in the block; yields the
        sequence it reflects."""
        with self._adapter().snapshot() as seq:
            yield seq

    # ------------------------------------------------------------------
    # data.db — entities  (old PluginProjectInterface names kept)
    # ------------------------------------------------------------------

    def _get(self, name: str, filters: dict) -> list:
        # v2 `state`: 1 alive rows (all layout 3 rows are), -1 deleted rows (not served), 0 all
        state = filters.pop('state', 1)
        if state == -1:
            return []
        return getattr(self._adapter(), name)(**filters)

    def get_file_sources(self, **filters) -> list[m.FileSource]:
        return self._get('get_file_sources', filters)

    def get_folders(self, **filters) -> list[m.Folder]:
        return self._get('get_folders', filters)

    def get_files(self, **filters) -> list[m.File]:
        return self._get('get_files', filters)

    def get_instances(self, **filters) -> list[m.Instance]:
        return self._get('get_instances', filters)

    def get_properties(self, **filters) -> list[m.Property]:
        return self._get('get_properties', filters)

    def get_property_groups(self, **filters) -> list[m.PropertyGroup]:
        return self._get('get_property_groups', filters)

    def get_tags(self, **filters) -> list[m.Tag]:
        overlay = self._unit_overlay()
        wanted = filters.get('id')
        if overlay is not None and wanted is not None and len(filters) == 1:
            ids = list(wanted) if isinstance(wanted, (list, tuple, set, frozenset)) else [wanted]
            found = {t.id: t for t in self._get('get_tags', {'id': ids})}
            found.update({i: overlay.tags[i] for i in ids if i in overlay.tags})
            return [found[i] for i in ids if found.get(i) is not None]
        return self._get('get_tags', filters)

    def get_instance_values(self, **filters) -> list[m.InstanceValue]:
        return self._get('get_instance_values', filters)

    def get_sha1_values(self, **filters) -> list[m.Sha1Value]:
        return self._get('get_sha1_values', filters)

    def get_file_values(self, **filters) -> list[m.FileValue]:
        """Always empty: file-mode properties no longer exist (layout 3)."""
        return []

    def get_instance_tag_values(self, **filters) -> list[m.InstanceTagValue]:
        return self._get('get_instance_tag_values', filters)

    def get_sha1_tag_values(self, **filters) -> list[m.Sha1TagValue]:
        return self._get('get_sha1_tag_values', filters)

    # Short names
    def instances(self, ids: list[int] | None = None, sha1s: list[str] | None = None,
                  file_ids: list[int] | None = None) -> list[m.Instance]:
        f = {}
        if ids is not None:
            f['id'] = list(ids)
        if sha1s is not None:
            f['sha1'] = list(sha1s)
        if file_ids is not None:
            f['file_id'] = list(file_ids)
        return self.get_instances(**f)

    def property(self, property_id: int) -> m.Property | None:
        overlay = self._unit_overlay()
        if overlay is not None and property_id in overlay.properties:
            return overlay.properties[property_id]
        rows = self.get_properties(id=property_id)
        return rows[0] if rows else None

    def find_property(self, name: str, dtype: str | None = None, mode: str | None = None) -> m.Property | None:
        overlay = self._unit_overlay()
        candidates = list(overlay.properties.values()) if overlay is not None else []
        buffered = {p.id for p in candidates}
        candidates += [p for p in self.get_properties(name=name) if p.id not in buffered]
        for p in candidates:
            if p is not None and p.name == name and (dtype is None or p.dtype == dtype) \
                    and (mode is None or p.mode == mode):
                return p
        return None

    def folder_subtree(self, root_folder_id: int) -> list[int]:
        """Ids of a folder and all its descendants."""
        children: dict[int, list[int]] = {}
        for fid, parent in self._data().execute("SELECT id, parent FROM folders WHERE deleted = 0").fetchall():
            if parent is not None:
                children.setdefault(parent, []).append(fid)
        out, frontier = [root_folder_id], [root_folder_id]
        while frontier:
            frontier = [c for p in frontier for c in children.get(p, [])]
            out.extend(frontier)
        return out

    def instances_under_folder(self, root_folder_id: int | None) -> list[m.Instance]:
        """Instances of a folder subtree (folders -> files -> instances); all when None."""
        if root_folder_id is None:
            return self.get_instances()
        with self.snapshot():
            files = self.get_files(folder_id=self.folder_subtree(root_folder_id))
            if not files:
                return []
            return self.get_instances(file_id=[f.id for f in files])

    # ------------------------------------------------------------------
    # data.db — property values
    # ------------------------------------------------------------------

    def values(self, property_id: int, instance_ids: list[int] | None = None) -> dict[int, Any]:
        """{instance_id: value} of a property, for the given instances or all of them.

        Image (``sha1``) values are given to every instance of their image; a tag property's
        value is the list of its tag ids; system properties are computed from the files and
        instances.
        """
        prop = self.property(property_id)
        if prop is None:
            raise KeyError(f"Property {property_id} not found")
        adapter = self._adapter()
        if instance_ids is not None:
            return adapter.get_values_for_instances(list(instance_ids), prop.id, prop.mode, prop.system_key)
        ids, vals = adapter.get_full_column(prop.id, prop.mode, prop.system_key)
        return dict(zip(ids, vals))

    # ------------------------------------------------------------------
    # data.db — layout 7: subcontents, cells by row id (09 §5.1, `layout3.plugin_api`)
    # Rows are named by id; ``level`` is 'instance' | 'file' | 'subcontent' (None: any content
    # of a 'file' property; 'image' is accepted for 'file', 'subimage' for 'subcontent');
    # subcontent coordinates are fractions 0..1 of the root content's frame.
    # ------------------------------------------------------------------

    def _reader(self) -> Reader:
        return Reader(self._data())

    def subcontents(self, parent_ids: list[int] | None = None, ids: list[int] | None = None,
                    root_ids: list[int] | None = None) -> list[dict]:
        """Subcontent rows {id, parent_id, root_id, label, x0, y0, x1, y1, polygon}
        (fractions 0..1 of the root's frame), by id."""
        return l5.read_subcontents(self._reader(), None if parent_ids is None else list(parent_ids),
                                   None if ids is None else list(ids),
                                   None if root_ids is None else list(root_ids))

    def subimages(self, file_ids: list[int] | None = None, ids: list[int] | None = None, *,
                  image_ids: list[int] | None = None) -> list[dict]:
        """`subcontents` under the root contents `file_ids`, at any depth (the layout 6 name;
        `file_id` and `image_id` repeat `root_id`, `image_ids=` is accepted for `file_ids=`)."""
        if file_ids is None:
            file_ids = image_ids
        return l5.read_subimages(self._reader(), None if file_ids is None else list(file_ids),
                                 None if ids is None else list(ids))

    # ------------------------------------------------------------------
    # data.db — files: the content, one per hash (`contents.id`). A scan makes files and no
    # instance, so a compute over the project's images walks files. Same names as the
    # backend's plugin interface.
    # ------------------------------------------------------------------

    def list_files(self, ids: list[int] | None = None, folder_id: int | None = None) -> list[dict]:
        """Files by id: {file_id, sha1, kind, size, path_ids, paths} (hex sha1, full paths,
        present ones first). `ids`: only these files; `folder_id`: files with a path in that
        folder or under it. Files with no instance are listed."""
        return l5.read_contents(self._reader(), None if ids is None else list(ids), folder_id)

    def file_sha1s(self, file_ids: list[int] | None = None) -> dict[int, str]:
        """{file id: hex sha1} (all files when None)."""
        return self._reader().content_hashes(None if file_ids is None else list(file_ids))

    def file_ids_of(self, sha1s: list[str]) -> dict[str, int]:
        """{hex sha1: file id} for the hashes that have a file."""
        return self._reader().content_ids(list(sha1s))

    def files_of(self, ctx) -> list[int]:
        """File ids an action was called on: `ctx.file_ids`, else the cover files of
        `ctx.instance_ids` (selection order, distinct), else every file."""
        if ctx.file_ids:
            return list(dict.fromkeys(ctx.file_ids))
        r = self._reader()
        if ctx.instance_ids:
            return l5.cover_contents(r, list(dict.fromkeys(ctx.instance_ids)))
        return [fid for (fid,) in r.conn.execute("SELECT id FROM contents WHERE deleted = 0 ORDER BY id")]

    def sha1s_of(self, ctx) -> list[str]:
        """Hex sha1s of files_of(ctx), distinct, in that order."""
        ids = self.files_of(ctx)
        hashes = self.file_sha1s(ids)
        return list(dict.fromkeys(hashes[f] for f in ids if f in hashes))

    def file_values(self, property_id: int, file_ids: list[int] | None = None) -> dict:
        """{file id: value} of a file (mode 'sha1') property; a tag cell is a list of tag ids.
        Same as cell_values(property_id, 'file', file_ids)."""
        return self.cell_values(property_id, 'file', file_ids)

    def cell_values(self, property_id: int, level: str | None = None, ids: list[int] | None = None) -> dict:
        """{row id: value} of one property at one level. Weighted cells are lists of
        (tag id, weight), multi_tags cells lists of tag ids."""
        return l5.read_values(self._reader(), property_id, level, ids)

    # ------------------------------------------------------------------
    # data.db — files on disk
    # ------------------------------------------------------------------

    def resolve_image_ref(self, content_id: int) -> dict | None:
        """{'kind': 'local', 'path'} or {'kind': 'iiif', 'url', 'source_id'} of a content."""
        return self._adapter().resolve_image_ref(content_id)

    def file_path(self, content_id: int) -> str | None:
        """Local filesystem path of the first local file of a content (None for IIIF)."""
        return self._adapter().get_file_path(content_id)

    def local_paths(self) -> dict[int, str]:
        """{content id: local path} for every content with a local file (first file wins)."""
        return self._adapter().get_local_paths()

    # ------------------------------------------------------------------
    # data.db — sync state
    # ------------------------------------------------------------------

    def sequence(self) -> int:
        """One more than the last data.db sequence handed out (the v2 meaning)."""
        return self._adapter().get_next_sequence()

    def max_commit_id(self) -> int:
        return self._adapter().get_max_commit_id()

    def get_commits(self, source: str | None = None) -> list[m.Commit]:
        commits = self._adapter().get_commits()
        return sorted((c for c in commits if source is None or c.source == source), key=lambda c: c.id)

    # ------------------------------------------------------------------
    # vectors.db
    # ------------------------------------------------------------------

    def get_vector_types(self, source: str | None = None, **filters) -> list[m.VectorType]:
        if source is not None:
            filters['source'] = source
        return get_entities(self._vectors(), s.VECTOR_TYPES, **filters)

    def vector_type(self, type_id: int) -> m.VectorType | None:
        rows = self.get_vector_types(id=type_id)
        return rows[0] if rows else None

    def get_vectors(self, type_id: int, content_ids: list[int] | None = None) -> list[m.Vector]:
        f: dict = {'type_id': type_id}
        if content_ids is not None:
            f['content_id'] = list(content_ids)
        return get_entities(self._vectors(), s.VECTORS, **f)

    def vector_content_ids(self, type_id: int) -> set[int]:
        return {r[0] for r in self._vectors().execute(
            "SELECT content_id FROM vectors WHERE type_id = ?", (type_id,)).fetchall()}

    def vector_exist(self, type_id: int, content_id: int) -> bool:
        return self._vectors().execute("SELECT 1 FROM vectors WHERE type_id = ? AND content_id = ?",
                                     (type_id, content_id)).fetchone() is not None

    def get_maps(self, **filters) -> list[m.Map]:
        return get_entities(self._vectors(), s.MAPS, **filters)

    # ------------------------------------------------------------------
    # media.db
    # ------------------------------------------------------------------

    def get_image_types(self, **filters) -> list[m.ImageType]:
        return get_entities(self._media(), s.IMAGE_TYPES, **filters)

    def get_images(self, type_id: int, content_ids: list[int]) -> dict[int, bytes]:
        """{content id: encoded image bytes} of a stored rendition (thumbnails in media.db)."""
        rows = select_rows(self._media(), 'images', ['content_id', 'data'], type_id=type_id,
                           content_id=list(content_ids))
        return {r[0]: r[1] for r in rows}

    def get_image(self, content_id: int, type_id: int) -> bytes | None:
        return self.get_images(type_id, [content_id]).get(content_id)

    # ------------------------------------------------------------------
    # project.db
    # ------------------------------------------------------------------

    def stored_params(self, plugin_name: str) -> dict | None:
        row = self._project().execute(
            "SELECT data FROM user_defaults WHERE user_id = ? AND key = 'params'",
            (s.plugin_params_user_id(plugin_name),)).fetchone()
        return s.json_load(row[0]) if row and row[0] is not None else None

    def project_config(self) -> dict:
        rows = self._project().execute("SELECT key, value FROM project_config").fetchall()
        return {k: s.json_load(v) for k, v in rows}
