"""The actions of the backend: everything long a project can be asked to do, and how it runs.

Each function calls the project, which does the work. The actions of plugins are added by
`APlugin.add_action_easy`."""
from __future__ import annotations

from typing import TYPE_CHECKING

from panoptic.core.actions.results import Counts, Exported, Value
from panoptic.models.action_models import ActionContext

if TYPE_CHECKING:
    from panoptic.core.actions.panel import ActionPanel
    from panoptic.core.project.project import Project

#: the steps of a dendro tree build, in order (the client translates the keys)
DENDRO_STEPS = ('vectors', 'cache', 'load', 'pca', 'kmeans', 'tree', 'order', 'coords', 'save')


def add_core_actions(panel: ActionPanel, project: Project) -> None:
    core = CoreActions(project)

    # Imports and generated images: queued. Not public: their routes check the paths.
    panel.add_core('import.folder', core.import_folder, label='Import folder', run='queued',
                   unique=True, makes_task=True, public=False)
    panel.add_core('import.iiif', core.import_iiif, label='Import IIIF', run='queued',
                   unique=True, makes_task=True, public=False)
    panel.add_core('import.resync', core.resync, label='Resync', run='queued',
                   unique=True, makes_task=True, public=False)
    panel.add_core('import.csv', core.import_csv, label='Import CSV', run='queued',
                   makes_task=True, public=False)
    panel.add_core('atlas.generate', core.generate_atlas, label='Generate atlas', run='queued',
                   unique=True, makes_task=True)
    panel.add_core('thumbnails.generate', core.generate_thumbnails, label='Generate thumbnails',
                   run='queued', unique=True, makes_task=True)

    # Counts: one run for everyone, reused until data.db changes. The images and vectors live in
    # other files, whose changes data.db does not see: their counts are only shared while running.
    for name in ('levels', 'tags', 'folders'):
        panel.add_core(f'count.{name}', getattr(core, f'count_{name}'), label=f'Count {name}',
                       unique=True, version=data_version)
    panel.add_core('count.images', core.count_images, label='Count images', unique=True)
    panel.add_core('count.vectors', core.count_vectors, label='Count vectors', unique=True)

    panel.add_core('export.data', core.export, label='Export', public=False)
    panel.add_core('dendro.tree', core.dendro_tree, label='Dendrogram', public=False)

    # Settings > Data, one at a time. The ones that write cannot be stopped half way.
    data = project.data_actions
    for kind, label, stoppable in (
            ('deleteAll', 'Delete all instances', False), ('eraseDeleted', 'Erase deleted data', False),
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
        return self.project.folder_import_task(path)

    def import_iiif(self, ctx: ActionContext, url: str, config: dict | None = None):
        """Import a IIIF collection or manifest, or read it again."""
        return self.project.iiif_import_task(url, config)

    def resync(self, ctx: ActionContext, source_id: int):
        """Import the root of a file source again."""
        return self.project.resync_task(source_id)

    def import_csv(self, ctx: ActionContext, **options):
        """Write the values of the CSV the user verified."""
        return self.project.import_sessions.of(ctx.user_id).import_task(**options)

    def generate_atlas(self, ctx: ActionContext):
        """Rebuild the thumbnail atlas from the small rendition of every image."""
        from panoptic.core.task.generate_atlas_task import GenerateAtlasTask
        return GenerateAtlasTask(self.project)

    def generate_thumbnails(self, ctx: ActionContext, type_ids: list[int] | None = None):
        """Make the missing renditions of the given image types (all of them by default)."""
        from panoptic.core.task.generate_thumbnails_task import GenerateThumbnailsTask
        if type_ids is None:
            type_ids = [t.id for t in self.project.get_image_types()]
        return GenerateThumbnailsTask(self.project, clear_flag=False, type_ids=type_ids)

    # --- counts ------------------------------------------------------------------------------

    def count_levels(self, ctx: ActionContext) -> Counts:
        """{instances, files, paths, files_with_instance, subimages}."""
        from panoptic.core.databases.datadb import file_reads
        ctx.progress.step('Counting')
        with self.project._data_reader() as reader:
            return Counts(file_reads.level_counts(reader))

    def count_tags(self, ctx: ActionContext, property_id: int | None = None,
                   level: str = 'instance') -> Counts:
        """Rows of the level holding each tag."""
        from panoptic.core.databases.datadb import file_reads
        ctx.progress.step('Counting')
        if level == 'instance':
            return Counts(self.project.get_tag_counts(property_id=property_id))
        with self.project._data_reader() as reader:
            return Counts(file_reads.tag_counts(reader, level, property_id))

    def count_folders(self, ctx: ActionContext, level: str = 'instance') -> Counts:
        """`{folder_id: rows under it}` of the level, parents included."""
        from panoptic.core.databases.datadb import file_reads
        ctx.progress.step('Counting')
        if level == 'instance':
            return Counts(self.project.count_instances_per_folder())
        with self.project._data_reader() as reader:
            return Counts(file_reads.folder_counts(reader, level))

    def count_images(self, ctx: ActionContext) -> Counts:
        """Stored images of each image type, and image files."""
        ctx.progress.step('Counting')
        return Counts(self.project.get_image_stats())

    def count_vectors(self, ctx: ActionContext) -> Counts:
        """Vectors of each vector type, and image files."""
        ctx.progress.step('Counting')
        return Counts(self.project.get_vector_stats())

    # --- export, dendro ------------------------------------------------------------------------

    def export(self, ctx: ActionContext, **options) -> Exported:
        """Write a CSV and/or the images in the `exports` folder of the project."""
        done = self.project.exporter.export(path=str(self.project.folder),
                                            progress=ctx.progress, **options)
        return Exported(path=done.path, missing_images=done.missing_images)

    def dendro_tree(self, ctx: ActionContext, vector_type_id: int, content_ids, force: bool) -> Value:
        """Build, or read from the cache, the tree of the content ids: `(bytes, cache key)`."""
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

        return Value(tree_response(self.project, vector_type_id, content_ids, force, report=report))
