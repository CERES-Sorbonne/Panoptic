"""The actions of the backend: everything long a project can be asked to do, and how it runs.

A client starts them with `POST /jobs`; none has a route of its own. The parameters of a function,
with their types, are the inputs it takes (`panel.CoreAction` checks them). Each function checks
what the client may ask, then calls the project, which does the work. The actions of plugins are
added by `APlugin.add_action_easy`."""
from __future__ import annotations

import os
import subprocess
import sys
from typing import TYPE_CHECKING, Annotated, Any, Literal

from pydantic import Field

from panoptic.config import require_allowed_path
from panoptic.core.actions.results import ActionError, Binary, Counts, Exported, Value
from panoptic.models.action_models import ActionContext
from panoptic_datadb.errors import NotFoundError

if TYPE_CHECKING:
    from panoptic.core.actions.panel import ActionPanel
    from panoptic.core.project.project import Project

Level = Literal['instance', 'file', 'subimage']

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
    panel.add_core('import.csv', core.import_csv, label='Import CSV', run='queued', makes_task=True)
    panel.add_core('atlas.generate', core.generate_atlas, label='Generate atlas', run='queued',
                   unique=True, makes_task=True)
    panel.add_core('thumbnails.generate', core.generate_thumbnails, label='Generate thumbnails',
                   run='queued', unique=True, makes_task=True)

    panel.add_core('import.check', core.check_csv, label='Check CSV')
    panel.add_core('import.tags', core.import_tags, label='Import tags')
    panel.add_core('iiif.test', core.test_iiif, label='Test IIIF')

    # Counts: one run for everyone, reused until data.db changes. The images and vectors live in
    # other files, whose changes data.db does not see: their counts are only shared while running.
    for name in ('levels', 'tags', 'folders'):
        panel.add_core(f'count.{name}', getattr(core, f'count_{name}'), label=f'Count {name}',
                       unique=True, version=data_version)
    panel.add_core('count.images', core.count_images, label='Count images', unique=True)
    panel.add_core('count.vectors', core.count_vectors, label='Count vectors', unique=True)

    panel.add_core('export.data', core.export, label='Export')
    panel.add_core('dendro.tree', core.dendro_tree, label='Dendrogram')

    # Settings > Data, one at a time. The ones that write cannot be stopped half way.
    data = project.data_actions
    for kind, label, stoppable in (
            ('compact', 'Compact history', False), ('eraseDeleted', 'Erase deleted data', False),
            ('vacuum', 'Vacuum', False), ('integrity', 'Integrity check', True),
            ('exportMedia', 'Make media exportable', False)):
        panel.add_core(f'data.{kind}', data.action(kind), label=label, exclusive='data',
                       stoppable=stoppable)


def data_version(project: Project) -> tuple:
    """Moves with every change of data.db, whoever wrote it."""
    with project._data_reader() as a, a.reader.snapshot() as sequence:
        return (sequence, *a.reader.erasure())


class CoreActions:
    def __init__(self, project: Project):
        self.project = project

    # --- imports, generated images: each makes the task of the queue ---------------------------

    def import_folder(self, ctx: ActionContext, path: str):
        """Import a folder, or scan it again."""
        require_allowed_path(path)
        if not os.path.isdir(path):
            raise ActionError(f'{path!r} is not a folder')
        return self.project.folder_import_task(path)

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
        return self.project.iiif_import_task(url, _iiif_config(
            auth=auth, headers=headers, auth_hosts=auth_hosts, ssl_verify=ssl_verify,
            custom_ca_path=custom_ca_path, proxy_url=proxy_url, rate_limit_ms=rate_limit_ms))

    def test_iiif(self, ctx: ActionContext, url: str, auth: dict | None = None,
                  headers: dict[str, str] | None = None, auth_hosts: list[str] | None = None,
                  ssl_verify: bool | None = None, custom_ca_path: str | None = None,
                  proxy_url: str | None = None,
                  rate_limit_ms: Annotated[int, Field(ge=0, le=60_000)] | None = None) -> Value:
        """Read the first document of a IIIF source, with the options of `import.iiif`:
        `{success, error}` or what it holds."""
        from panoptic.core.file_source.iiif_reader import IIIFFileSourceReader
        config = _iiif_config(
            auth=auth, headers=headers, auth_hosts=auth_hosts, ssl_verify=ssl_verify,
            custom_ca_path=custom_ca_path, proxy_url=proxy_url, rate_limit_ms=rate_limit_ms)
        if not url.strip():
            return Value({'success': False, 'error': 'URL is required'})
        return Value(IIIFFileSourceReader(self.project, url, config=config, image_types=[]).probe())

    def resync(self, ctx: ActionContext, source_id: int):
        """Import the root of a file source again."""
        if not self.project.get_file_sources(id=source_id):
            raise NotFoundError('file source', [source_id])
        return self.project.resync_task(source_id)

    def generate_atlas(self, ctx: ActionContext):
        """Rebuild the thumbnail atlas from the small rendition of every image."""
        from panoptic.core.task.generate_atlas_task import GenerateAtlasTask
        return GenerateAtlasTask(self.project)

    def generate_thumbnails(self, ctx: ActionContext, type_ids: list[int] | None = None):
        """Make the missing renditions of the given image types (all of them by default)."""
        from panoptic.core.task.generate_thumbnails_task import GenerateThumbnailsTask
        known = [t.id for t in self.project.get_image_types()]
        unknown = sorted(set(type_ids or ()) - set(known))
        if unknown:
            raise NotFoundError('image type', unknown)
        return GenerateThumbnailsTask(self.project, clear_flag=False,
                                      type_ids=known if type_ids is None else type_ids)

    # --- CSV: a file sent by `POST /uploads` ---------------------------------------------------

    def check_csv(self, ctx: ActionContext, upload_id: str, relative: bool = False,
                  ignore_empty: bool = False, exclude: list[int] | None = None,
                  properties: dict[str, dict] | None = None) -> Value:
        """Map the rows of an uploaded CSV to the project, and say what its import would change.
        `relative`: its paths are relative; `ignore_empty`: an empty cell keeps the value instead
        of clearing it; `exclude`: columns left out; `properties`: `{column: {id, name, dtype,
        mode}}`, where the columns go when not where their name says."""
        return Value(self.project.uploads.get(upload_id, ctx.user_id).verify_mapping(
            relative=relative, ignore_empty=ignore_empty, exclude=exclude, properties=properties))

    def import_csv(self, ctx: ActionContext, upload_id: str, ignore_empty: bool = False,
                   exclude: list[int] | None = None, properties: dict[str, dict] | None = None):
        """Write the values of an uploaded CSV that `import.check` read."""
        task = self.project.uploads.get(upload_id, ctx.user_id).import_task(
            exclude=exclude, properties=properties, ignore_empty=ignore_empty)
        self.project.uploads.drop(upload_id)
        return task

    def import_tags(self, ctx: ActionContext, upload_id: str, property_id: int) -> Value:
        """Add the tags of an uploaded CSV (name; color; parents) to a property. The answer of
        its commit."""
        done = self.project.uploads.get(upload_id, ctx.user_id).import_tags(property_id)
        self.project.uploads.drop(upload_id)
        return Value(done)

    # --- counts ------------------------------------------------------------------------------

    def count_levels(self, ctx: ActionContext) -> Counts:
        """{instances, files, paths, files_with_instance, subimages}."""
        from panoptic.core.databases.datadb import levels
        ctx.progress.step('Counting')
        with self.project._data_reader() as reader:
            return Counts(levels.level_counts(reader))

    def count_tags(self, ctx: ActionContext, property_id: int | None = None,
                   level: Level = 'instance') -> Counts:
        """`[{tag_id, count}]`: rows of the level holding each tag."""
        from panoptic.core.databases.datadb import levels
        ctx.progress.step('Counting')
        with self.project._data_reader() as reader:
            return Counts(levels.tag_counts(reader, level, property_id))

    def count_folders(self, ctx: ActionContext, level: Level = 'instance') -> Counts:
        """`{folder_id: rows under it}` of the level, parents included."""
        from panoptic.core.databases.datadb import levels
        ctx.progress.step('Counting')
        with self.project._data_reader() as reader:
            return Counts(levels.folder_counts(reader, level))

    def count_images(self, ctx: ActionContext) -> Counts:
        """Stored images of each image type, and image files."""
        ctx.progress.step('Counting')
        return Counts(self.project.get_image_stats())

    def count_vectors(self, ctx: ActionContext) -> Counts:
        """Vectors of each vector type, and image files."""
        ctx.progress.step('Counting')
        return Counts(self.project.get_vector_stats())

    # --- export, dendro ------------------------------------------------------------------------

    def export(self, ctx: ActionContext, name: str | None = None, level: Literal['instance', 'file'] = 'instance',
               instance_ids: list[int] | None = None, content_ids: list[int] | None = None,
               properties: list[int] | None = None, copy_images: bool = False,
               key: Literal['id', 'path', 'local_path', 'global_path'] = 'id',
               file_id_column: bool = False, reveal: bool = False) -> Exported:
        """Write a CSV and/or the images in a new folder of the `exports` of the project
        (`Exporter.export_data`). `reveal`: show it in the file manager of the server's computer."""
        try:
            done = self.project.exporter.export(
                path=str(self.project.folder), progress=ctx.progress, name=name, level=level,
                instance_ids=instance_ids, content_ids=content_ids, properties=properties,
                copy_images=copy_images, key=key, file_id_column=file_id_column)
        except OSError as e:   # disk full, no permission...
            raise ActionError(f'The export cannot be written: {e}') from e
        if reveal:
            _reveal(done.path)
        return Exported(path=done.path, missing_images=done.missing_images)

    def dendro_tree(self, ctx: ActionContext, vector_type_id: int, content_ids: list[int],
                    force: bool = False) -> Binary:
        """Build, or read from the cache, the tree of the content ids (one per slot group), in the
        format of `dendro.cache.encode_response`; its key is in the header X-Dendro-Key."""
        from panoptic.core.dendro.cache import tree_response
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
        return Binary(data, {DENDRO_KEY_HEADER: key} if key else {})


def _iiif_config(**options: Any):
    from panoptic.core.file_source.iiif_config import IIIFSourceConfig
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
