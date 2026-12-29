"""ProjectMedia: a project's media.db (image types, stored images, atlases) and vectors.db
(vector types, vectors, maps, trees).

Both are opened by `open` through the project's connections (`ProjectConns.open_media`,
`open_vectors`) and closed with them. Export keys (`export_keys`) make the two files reusable
by another project; a project opening files made exportable by another one remaps them.
"""
from __future__ import annotations

import logging
from collections import Counter
from io import BytesIO
from typing import Callable, List

from panoptic.core.databases import export_keys
from panoptic_datadb.errors import NotFoundError, WriteError
from panoptic_datadb.reader import content_ids_by_hash
from panoptic.core.databases.media.media_db import MediaDB
from panoptic.core.databases.media.models import ImageAtlas, ImageType
from panoptic.core.databases.vectors.vector_db import VectorDB
from panoptic.core.project.media_upgrade import ProjectMediaUpgrade
from panoptic.core.project.project_conns import ProjectConns

logger = logging.getLogger(__name__)

#: 0.x thumbnail sizes by name, used when a migrated type has no size and no stored image
LEGACY_THUMBNAIL_SIZES = {'small': 128, 'medium': 256, 'large': 1024}


class ProjectMedia:
    # A stored thumbnail at least 1/UPSCALE_OK of the asked size is served (slightly
    # upscaled) rather than the original: an original is a full file read and decode per cell.
    UPSCALE_OK = 2

    def __init__(self, conns: ProjectConns):
        self.conns = conns
        self.media: MediaDB | None = None
        self.vectors: VectorDB | None = None
        # image types, read at open and after every change of them
        self.image_types: list[ImageType] = []
        # called after a change of the image types or the atlas, set by the server
        self.on_changed: Callable[[], None] | None = None

    def open(self, project_id: str) -> None:
        """Open vectors.db, then media.db (an old one is upgraded with data.db's content ids, its
        vectors moved to vectors.db), and remap files made exportable by another project."""
        self.vectors = self.conns.open_vectors()
        self.media = self.conns.open_media(
            ProjectMediaUpgrade(self.conns.data_db_path, self.vectors, self.conns.data_readonly))
        self.conns.start_media()
        self._adopt_foreign_media(project_id)

    def setup_image_types(self) -> None:
        """The default image types of a new project, or the sizes a 0.x migration left out."""
        existing = self.media.get_image_types()
        if not existing:   # a new project: media.db allocates their ids
            self.media.add_image_type(
                ImageType(id=-1, name='small', format='jpeg', width=256, height=256, auto_gen=True))
            self.media.add_image_type(
                ImageType(id=-1, name='large', format='jpeg', width=1024, height=1024, auto_gen=True))
        else:
            self._fill_legacy_image_type_sizes(existing)
        self.image_types = self.media.get_image_types()

    def closed(self) -> None:
        """The connections were closed (`ProjectConns.close`)."""
        self.media = None
        self.vectors = None

    def _fill_legacy_image_type_sizes(self, types: list[ImageType]):
        """Give a size to the thumbnail types a 0.x migration left without one.

        Legacy projects that did not record their thumbnail sizes are migrated with
        `small`/`medium`/`large` types that have no width and no height. Without a
        size, the image server cannot tell them apart (it always served `small`),
        and new imports would store full-size images under these names. The size
        is read from the stored thumbnails; the 0.x default is used when the type
        has none. Types with other names are left alone: there, no size means
        "full size" on purpose.
        """
        from PIL import Image as PilImage

        for t in types:
            if t.width or t.height or t.name not in LEGACY_THUMBNAIL_SIZES:
                continue
            # Every image bigger than the thumbnail size comes out at exactly that size,
            # so the most common long side is the size. Taking the max instead would be
            # thrown off by the odd full-size image stored while the type had no size.
            sides = Counter()
            with self.conns.media_read() as conn:
                rows = conn.execute(
                    "SELECT data FROM images WHERE type_id=? LIMIT 200", (t.id,)).fetchall()
            for (data,) in rows:
                try:
                    with PilImage.open(BytesIO(data)) as img:  # reads the header only
                        sides[max(img.size)] += 1
                except Exception:
                    continue
            size = sides.most_common(1)[0][0] if sides else LEGACY_THUMBNAIL_SIZES[t.name]
            self.media.upsert_image_type(ImageType(
                id=t.id, name=t.name, format=t.format, width=size, height=size,
                auto_gen=t.auto_gen))
            logger.info('Image type %r had no size, set to %dpx', t.name, size)

    # ------------------------------------------------------------------
    # Export keys
    # ------------------------------------------------------------------

    def _ids_by_sha1(self) -> dict[bytes, int]:
        """20-byte sha1 -> content id of every content of data.db, alive or dead."""
        with self.conns.data_readonly() as conn:
            return {bytes.fromhex(h): c for h, c in content_ids_by_hash(conn).items()}

    def make_exportable(self, project_id: str) -> dict:
        """Write the export keys of media.db and vectors.db: their files can then be copied into
        another project, which keeps what it has the contents of (matched by sha1) instead of
        computing it again. A snapshot: rows added later have no key until the next run.
        Returns `{'media': n, 'vectors': n}` (contents keyed)."""
        sha1_of = {c: s for s, c in self._ids_by_sha1().items()}
        out = {}
        for name, db in (('media', self.media), ('vectors', self.vectors)):
            keys = {c: sha1_of[c] for c in db.content_ids() if c in sha1_of}
            out[name] = export_keys.write_keys(db, project_id, keys)
        return out

    def _adopt_foreign_media(self, project_id: str) -> None:
        """Remap media.db and vectors.db when they were made exportable by another project."""
        ids = None
        for name, db, fn in (('media.db', self.media, export_keys.remap_media),
                             ('vectors.db', self.vectors, export_keys.remap_vectors)):
            owner = export_keys.owner(db.conn)
            if owner is None or owner == project_id:
                continue
            if ids is None:
                ids = self._ids_by_sha1()
            done = fn(db, project_id, ids)
            logger.info(f"{name} from project {owner}: {done['kept']} contents kept, "
                        f"{done['dropped']} dropped")

    # ------------------------------------------------------------------
    # Images
    # ------------------------------------------------------------------

    def get_image_types(self, **filters) -> List[ImageType]:
        if not filters:
            return self.image_types
        return self.media.get_image_types(**filters)

    def _changed(self, types: bool = False) -> None:
        if types:
            self.image_types = self.media.get_image_types()
        if self.on_changed is not None:
            self.on_changed()

    def _image_type(self, image_type_id: int) -> ImageType:
        found = next((t for t in self.image_types if t.id == image_type_id), None)
        if found is None:
            raise NotFoundError('image type', [image_type_id])
        return found

    def add_image_type(self, image_type: ImageType) -> ImageType:
        """A new image type, its id allocated by media.db."""
        image_type = self.media.add_image_type(image_type)
        self._changed(types=True)
        return image_type

    def update_image_type(self, image_type: ImageType) -> None:
        """Change the name of an image type, or whether imports make its images. Its size and
        format never change: the images it has were made with them. Another size is a new type."""
        old = self._image_type(image_type.id)
        if any(getattr(old, f) != getattr(image_type, f) for f in ('format', 'width', 'height')):
            raise WriteError(f'image type {old.id}: its size and format are set once, at creation')
        self.media.upsert_image_type(image_type)
        self._changed(types=True)

    def delete_image_type(self, image_type_id: int) -> None:
        self._image_type(image_type_id)
        self.media.delete_image_type(image_type_id)
        self._changed(types=True)

    def upsert_image_atlas(self, atlas: ImageAtlas) -> None:
        self.media.upsert_image_atlas(atlas)
        self._changed()

    def get_image_for_size(self, content_id: int, size: int | None) -> tuple[bytes | None, bool]:
        """Thumbnail bytes of a content and whether the chosen type is at least `size` big.

        size=None → largest stored type.
        size=N   → smallest type whose max dimension >= N; falls back to largest (False).
        """
        type_id, covers = self._pick_image_type(size)
        if type_id is None:
            return None, False
        with self.conns.media_read() as conn:
            row = conn.execute(
                "SELECT data FROM images WHERE type_id=? AND content_id=?", (type_id, content_id)
            ).fetchone()
        return (row[0] if row else None), covers

    def _pick_image_type(self, size: int | None) -> tuple[int | None, bool]:
        """(type id, whether it reaches `size`, give or take UPSCALE_OK). A type with no
        width and no height is full size, so it reaches any size."""
        types = self.image_types
        if not types:
            return None, False

        def bound(t: ImageType) -> float:
            return max(t.width or 0, t.height or 0) or float('inf')

        if size is None:
            return max(types, key=bound).id, True
        candidates = [t for t in types if bound(t) >= size]
        if candidates:
            return min(candidates, key=bound).id, True
        largest = max(types, key=bound)
        return largest.id, bound(largest) * self.UPSCALE_OK >= size
