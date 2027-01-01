"""The actions of the backend: everything long a project can be asked to do, and how it runs.

A client starts them with `POST /jobs`; none has a route of its own. The parameters of a function,
with their types, are the inputs it takes (`panel.CoreAction` checks them). Each function checks
what the client may ask, then calls the project, which does the work. The actions of plugins are
added by `APlugin.add_action_easy`."""
from __future__ import annotations

import os
import subprocess
import sys
from collections import Counter
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field

from panoptic.config import require_allowed_path
from panoptic.core.actions.results import ActionError, Binary, Counts, Exported, Maintenance, Value
from panoptic.core.dendro.cache import tree_response
from panoptic.core.errors import NotFoundError
from panoptic.core.file_source.iiif_config import IIIFSourceConfig
from panoptic.core.file_source.iiif_reader import IIIFFileSourceReader
from panoptic.core.file_source.local_reader import LocalFileSourceReader
from panoptic.core.project import data_queries
from panoptic.core.task.delete_source_task import DeleteSourceTask
from panoptic.core.task.generate_thumbnails_task import GenerateThumbnailsTask
from panoptic.models.action_models import ActionContext
from panoptic.panoptic_databases.integrity import check_integrity

if TYPE_CHECKING:
    from panoptic.core.actions.panel import ActionPanel
    from panoptic.core.project.project import Project

Level = Literal['instance', 'content', 'subcontent']

#: the steps of a dendro tree build, in order (the client translates the keys)
DENDRO_STEPS = ('vectors', 'cache', 'load', 'pca', 'kmeans', 'tree', 'order', 'coords', 'save')
#: the header of a tree that names it for `/dendro/score`
DENDRO_KEY_HEADER = 'X-Dendro-Key'


def add_core_actions(panel: ActionPanel, project: Project) -> None:
    core = CoreActions(project)

    # Imports and generated images: queued.
    panel.add_core('import.folder', core.import_folder, label='Import folder', run='queued',
                   unique=True, makes_task=True)
    panel.add_core('import.iiif', core.import_iiif, label='Import IIIF', run='queued',
                   unique=True, makes_task=True)
    panel.add_core('import.resync', core.resync, label='Resync', run='queued',
                   unique=True, makes_task=True)
    panel.add_core('source.delete', core.delete_source, label='Delete source', run='queued',
                   unique=True, stoppable=False, makes_task=True)
    panel.add_core('source.purge', core.purge_source, label='Purge source', exclusive='data',
                   stoppable=False)
    panel.add_core('import.csv', core.import_csv, label='Import CSV', run='queued', makes_task=True)
    panel.add_core('thumbnails.generate', core.generate_thumbnails, label='Generate thumbnails',
                   run='queued', unique=True, makes_task=True)

    panel.add_core('import.check', core.check_csv, label='Check CSV')
    panel.add_core('import.tags', core.import_tags, label='Import tags')
    panel.add_core('iiif.test', core.test_iiif, label='Test IIIF')

    # Counts: one run for everyone, reused until data.db changes. The images and vectors live in
    # other files, whose changes data.db does not see: their counts are only shared while running.
    for name in ('rows', 'tags', 'folders'):
        panel.add_core(f'count.{name}', getattr(core, f'count_{name}'), label=f'Count {name}',
                       unique=True, version=data_version)
    panel.add_core('count.images', core.count_images, label='Count images', unique=True)
    panel.add_core('count.vectors', core.count_vectors, label='Count vectors', unique=True)

    panel.add_core('export.data', core.export, label='Export')
    panel.add_core('dendro.tree', core.dendro_tree, label='Dendrogram')

    # Settings > Data, one at a time. The ones that write cannot be stopped half way.
    for name, run, label, stoppable in (
            ('compact', core.compact, 'Compact history', False),
            ('eraseDeleted', core.erase_deleted, 'Erase deleted data', False),
            ('clean', core.clean, 'Free disk space', False),
            ('integrity', core.check_integrity, 'Integrity check', True)):
        panel.add_core(f'data.{name}', run, label=label, exclusive='data', stoppable=stoppable)


def data_version(project: Project) -> tuple:
    """Moves with every change of data.db, whoever wrote it."""
    with project.data.reader() as reader:
        return reader.sequence(), reader.erasure()


class CoreActions:
    def __init__(self, project: Project):
        self.project = project

    # --- imports, generated images: each makes the task of the queue ---------------------------

    def import_folder(self, ctx: ActionContext, path: str):
        """Import a folder, or scan it again."""
        require_allowed_path(path)
        if not os.path.isdir(path):
            raise ActionError(f'{path!r} is not a folder')
        return self.project.import_task(LocalFileSourceReader(self.project, path))

    def import_iiif(self, ctx: ActionContext, url: str, auth: dict | None = None,
                    headers: dict[str, str] | None = None, auth_hosts: list[str] | None = None,
                    ssl_verify: bool | None = None, custom_ca_path: str | None = None,
                    proxy_url: str | None = None,
                    rate_limit_ms: Annotated[int, Field(ge=0, le=60_000)] | None = None):
        """Import a IIIF collection or manifest, or read it again. `auth`: `{"type": "bearer",
        "token"}`, `{"type": "basic", "username", "password"}`, `{"type": "custom", "token"}`;
        `auth_hosts`: other hosts that get the credentials; `custom_ca_path`: the certificate
        authority of the host, a PEM file; `rate_limit_ms`: least time between two requests. A
        known source keeps the options left out; `{"type": "none"}` removes its credentials."""
        return self.project.import_task(IIIFFileSourceReader(self.project, url, _iiif_config(
            auth=auth, headers=headers, auth_hosts=auth_hosts, ssl_verify=ssl_verify,
            custom_ca_path=custom_ca_path, proxy_url=proxy_url, rate_limit_ms=rate_limit_ms)))

    def test_iiif(self, ctx: ActionContext, url: str, auth: dict | None = None,
                  headers: dict[str, str] | None = None, auth_hosts: list[str] | None = None,
                  ssl_verify: bool | None = None, custom_ca_path: str | None = None,
                  proxy_url: str | None = None,
                  rate_limit_ms: Annotated[int, Field(ge=0, le=60_000)] | None = None) -> Value:
        """Read the first document of a IIIF source, with the options of `import.iiif`:
        `{success, error}` or what it holds."""
        config = _iiif_config(
            auth=auth, headers=headers, auth_hosts=auth_hosts, ssl_verify=ssl_verify,
            custom_ca_path=custom_ca_path, proxy_url=proxy_url, rate_limit_ms=rate_limit_ms)
        if not url.strip():
            return Value({'success': False, 'error': 'URL is required'})
        return Value(IIIFFileSourceReader(self.project, url, config).probe())

    def resync(self, ctx: ActionContext, source_id: int):
        """Read the root of a file source again. Missing files are flagged, not deleted: their contents stay."""
        return self.project.import_task(self.project.source_reader(source_id))

    def delete_source(self, ctx: ActionContext, source_id: int, purge: bool = True):
        """Remove a source and the contents that have files only in it. By default the removal is
        permanent: the source, its folders and files and those contents are erased, not kept for undo.
        `purge=False` only soft-deletes them, and undo brings everything back."""
        with self.project.data.reader() as reader:
            source = reader.file_sources().get(source_id)
        if source is None:
            raise NotFoundError('file source', [source_id])
        return DeleteSourceTask(self.project, {'id': source_id, 'dtype': source['dtype'],
                                               'root': source['root_url']}, purge=purge)

    def purge_source(self, ctx: ActionContext, source_id: int) -> Maintenance:
        """Erase for good a source that is already deleted, with its folders/files and the deleted
        contents that have files only in it. A source that is not deleted is refused; one already
        erased is a no-op."""
        ctx.progress.step('purge')
        erased = self.project.erasure.purge_source(source_id)
        return Maintenance(count=erased.count, reload=bool(erased.count))

    def generate_thumbnails(self, ctx: ActionContext, type_ids: list[int] | None = None):
        """Make the missing images: the small ones, and the large ones of the given types (all of them by default)."""
        if type_ids is not None:
            self.project.media.require_types(type_ids)
        return GenerateThumbnailsTask(self.project, type_ids)

    # --- CSV: a file sent by `POST /uploads` ---------------------------------------------------

    def check_csv(self, ctx: ActionContext, upload_id: str, relative: bool = False,
                  ignore_empty: bool = False, exclude: list[int] | None = None,
                  properties: dict[str, dict] | None = None) -> Value:
        """Map the rows of an uploaded CSV to the project, and say what its import would change.
        `relative`: its paths are relative; `ignore_empty`: an empty cell keeps the value instead
        of clearing it; `exclude`: columns left out; `properties`: `{column: {id, name, dtype,
        mode}}`, where the columns go when not where their name says."""
        return Value(self.project.uploads.get(upload_id, ctx.user_id).check(
            relative=relative, ignore_empty=ignore_empty, exclude=exclude, properties=properties))

    def import_csv(self, ctx: ActionContext, upload_id: str, relative: bool = False, ignore_empty: bool = False,
                   exclude: list[int] | None = None, properties: dict[str, dict] | None = None):
        """Write the values of an uploaded CSV, with the options of `import.check`."""
        task = self.project.uploads.get(upload_id, ctx.user_id).import_task(
            relative=relative, ignore_empty=ignore_empty, exclude=exclude, properties=properties)
        self.project.uploads.take(upload_id)
        return task

    def import_tags(self, ctx: ActionContext, upload_id: str, property_id: int) -> Value:
        """Add the tags of an uploaded CSV (name; color; parents) to a property. The answer of its commit."""
        upload = self.project.uploads.get(upload_id, ctx.user_id)
        done = upload.import_tags(property_id)
        self.project.uploads.take(upload_id)
        upload.delete_file()
        return Value(done)

    # --- counts ------------------------------------------------------------------------------

    def count_rows(self, ctx: ActionContext) -> Counts:
        """`{instances, contents, subcontents, files, contents_with_instance}`."""
        with self.project.data.reader() as reader:
            return Counts(data_queries.counts(reader.conn))

    def count_tags(self, ctx: ActionContext, property_id: int | None = None) -> Counts:
        """`[{property_id, tag_id, count}]`: the cells that hold each tag, of a property or of all of them."""
        with self.project.data.reader() as reader:
            wanted = [property_id] if property_id is not None else [
                p['id'] for p in reader.properties().values() if p['dtype'] in ('tag', 'multi_tags', 'weighted_multi_tags')]
            return Counts([{'property_id': pid, 'tag_id': tag_id, 'count': n}
                           for pid in wanted for tag_id, n in reader.tag_counts(pid).items()])

    def count_folders(self, ctx: ActionContext, level: Level = 'instance') -> Counts:
        """`{folder_id: rows of the level in it or in its subfolders}`. An instance is where its images are."""
        with self.project.data.reader() as reader:
            return Counts(folder_counts(reader, level))

    def count_images(self, ctx: ActionContext) -> Counts:
        """`{contents, small, types: {image type: images}}`."""
        with self.project.media.images() as images:
            types = images.types()
        return Counts({'contents': self._contents(), 'small': len(self.project.media.colors()),
                       'types': {t.id: t.image_count for t in types.values()}})

    def count_vectors(self, ctx: ActionContext) -> Counts:
        """`{contents, types: {vector type: vectors}}`."""
        with self.project.media.vectors() as vectors:
            types = vectors.types()
        return Counts({'contents': self._contents(), 'types': {t.id: t.vector_count for t in types.values()}})

    def _contents(self) -> int:
        with self.project.data.reader() as reader:
            return data_queries.counts(reader.conn)['contents']

    # --- maintenance ---------------------------------------------------------------------------

    def compact(self, ctx: ActionContext, commit_id: int) -> Maintenance:
        """Forget the history up to a commit: it can no longer be undone."""
        ctx.progress.step('compact')
        return Maintenance(count=self.project.erasure.compact(commit_id) or 0)

    def erase_deleted(self, ctx: ActionContext) -> Maintenance:
        """Erase for good everything deleted now."""
        ctx.progress.step('erase')
        count = self.project.erasure.erase_deleted()
        return Maintenance(count=count, reload=bool(count))

    def clean(self, ctx: ActionContext) -> Maintenance:
        """Give the space of the deleted images and vectors back to the disk."""
        ctx.progress.step('clean')
        self.project.erasure.clean()
        return Maintenance()

    def check_integrity(self, ctx: ActionContext) -> Maintenance:
        """Check the files of the project."""
        conns, problems = self.project.conns, []
        ctx.progress.plan('data', 'media', 'vectors', 'project')
        for name, use in (('data', conns.readonly_data), ('media', conns.media), ('vectors', conns.vectors),
                          ('project', conns.project)):
            ctx.progress.step(name)
            with use() as conn:
                problems += [f'{name}.db: {p}' for p in
                             check_integrity(conn, lambda table, done: ctx.progress.update(table, done))]
        return Maintenance(count=len(problems), details={'problems': problems})

    # --- export, dendro ------------------------------------------------------------------------

    def export(self, ctx: ActionContext, name: str | None = None, level: Literal['instance', 'content'] = 'instance',
               ids: list[int] | None = None, properties: list[int] | None = None, copy_images: bool = False,
               key: Literal['id', 'path', 'local_path'] = 'id', content_id_column: bool = False,
               reveal: bool = False) -> Exported:
        """Write a CSV and/or the images in a new folder of the `exports` of the project (`Exporter.export`).
        `reveal`: show it in the file manager of the server's computer."""
        try:
            done = self.project.exporter.export(
                name=name, level=level, ids=ids, properties=properties, copy_images=copy_images, key=key,
                content_id_column=content_id_column, progress=ctx.progress)
        except OSError as e:   # disk full, no permission...
            raise ActionError(f'The export cannot be written: {e}') from e
        if reveal:
            _reveal(done.path)
        return Exported(path=done.path, missing_images=done.missing_images)

    def dendro_tree(self, ctx: ActionContext, vector_type_id: int, content_ids: list[int],
                    force: bool = False) -> Binary:
        """Build, or read from the cache, the tree of the content ids (one per slot group), in the
        format of `dendro.cache.encode_response`; its key is in the header X-Dendro-Key."""
        progress = ctx.progress
        progress.plan(*DENDRO_STEPS)

        def report(key: str | None = None, fraction: float | None = None,
                   detail: str | None = None) -> None:
            """Called often, between batches or iterations: each call stops a cancelled build."""
            if key is not None:
                progress.step(key, detail)
            if fraction is not None or (key is None and detail is not None):
                progress.update(detail, fraction)

        data, key = tree_response(self.project, vector_type_id, content_ids, force, report=report)
        return Binary(data, {DENDRO_KEY_HEADER: str(key)} if key else {})


def folder_counts(reader, level: str) -> dict[int, int]:
    parents = {i: f['parent'] for i, f in reader.folders().items()}
    above: dict[int, set[int]] = {}

    def with_parents(folder_id: int) -> set[int]:
        if folder_id not in above:
            parent = parents.get(folder_id)
            above[folder_id] = {folder_id} | (with_parents(parent) if parent is not None else set())
        return above[folder_id]

    of_content: dict[int, set[int]] = {}
    for folder_id, contents in data_queries.folder_contents(reader.conn).items():
        places = with_parents(folder_id)
        for c in contents:
            of_content[c] = of_content[c] | places if c in of_content else places
    if level == 'content':
        rows = of_content.values()
    elif level == 'subcontent':
        rows = (of_content.get(r['parent_id'], ()) for r in reader.subcontents())
    else:
        zones = {r['id']: r['parent_id'] for r in reader.subcontents()}
        rows = (set().union(*(of_content.get(zones.get(c, c), ()) for c in contents))
                for contents in reader.instance_contents().lists().values())
    return dict(Counter(folder_id for places in rows for folder_id in places))


def _iiif_config(**options: Any):
    if options['custom_ca_path']:
        require_allowed_path(options['custom_ca_path'])
    return IIIFSourceConfig.from_dict({k: v for k, v in options.items() if v is not None})


def _reveal(path: str) -> None:
    command = {'darwin': 'open', 'linux': 'xdg-open'}.get(sys.platform)
    if command:
        try:
            subprocess.Popen([command, path])
        except OSError:   # no file manager
            pass
