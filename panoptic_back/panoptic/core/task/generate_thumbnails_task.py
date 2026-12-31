"""Makes the missing stored images from the local originals: after a type is added, or when the setting
`thumbnails_dirty` says that contents lack their small images."""
import logging
import os
from concurrent.futures import ProcessPoolExecutor

from panoptic.core.file_source.processing import render_file
from panoptic.core.project.project_erasure import SYSTEM
from panoptic.core.project.project_media import THUMBNAILS_DIRTY
from panoptic.core.task.task import Task
from panoptic.panoptic_databases.project.writer import Writer as ProjectWriter

logger = logging.getLogger(__name__)

BATCH_SIZE = 200


class GenerateThumbnailsTask(Task):
    """`type_ids`: the large types to make, those made at import when not given. The small images always are."""

    def __init__(self, project, type_ids: list[int] | None = None):
        super().__init__()
        self.name = 'Generate Thumbnails'
        self._project = project
        self._type_ids = type_ids
        self.max_workers = min(os.cpu_count() or 4, 10)

    def start(self):
        media = self._project.media
        types = [t for t in media.types.values()
                 if (t.at_import if self._type_ids is None else t.id in self._type_ids)]
        paths = self._project.local_paths()
        content_ids = sorted(paths)
        self.set_total(len(content_ids))
        with ProcessPoolExecutor(max_workers=self.max_workers) as pool:
            for start in range(0, len(content_ids), BATCH_SIZE):
                if self.is_cancelled():
                    return
                batch = content_ids[start:start + BATCH_SIZE]
                with media.images() as reader:
                    having_small = reader.having_small(batch)
                    having = {t.id: reader.having_large(t.id, batch) for t in types}
                futures = {}
                for c in batch:
                    lacking = [t for t in types if c not in having[t.id]]
                    if lacking or c not in having_small:
                        futures[c] = pool.submit(render_file, paths[c], c not in having_small, lacking)
                small, large = [], []
                for c, future in futures.items():
                    images = future.result()
                    if images is None:
                        self.state.failed += 1
                        logger.warning('no image made for %s', paths[c])
                    else:
                        small += images.small_images(c)
                        large += images.large_images(c)
                media.put_images(small, large)
                self.state.done += len(batch)
                self._notify()
        with self._project.conns.project() as conn:
            ProjectWriter(conn).set_settings(SYSTEM, {THUMBNAILS_DIRTY: None})
