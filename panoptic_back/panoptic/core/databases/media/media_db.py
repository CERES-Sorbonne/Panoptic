from panoptic.core.databases.media.create import IMAGE_TYPE_SHEMA, IMAGE_SHEMA, IMAGE_ATLAS_SHEMA
from panoptic.core.databases.media.models import ImageType, Image, ImageAtlas
from panoptic.core.databases.row_counts import read_counts
import msgspec

from panoptic.core.databases.sqlite_db import DbHelper, next_id
from panoptic_datadb.sqlite_file import write_transaction


class MediaDB(DbHelper):
    """media.db: stored images (thumbnails) and atlases, over a connection opened with
    `datastore_desc.file`. Vectors, maps and trees are in vectors.db (`VectorDB`). Opening a
    file older than version 4 needs a `MediaUpgrade` as the open's `owner`."""
    _READ_BATCH = 20_000

    # ------------------------------------------------------------------
    # ImageType
    # ------------------------------------------------------------------

    def get_image_types(self, **filters) -> list[ImageType]:
        return IMAGE_TYPE_SHEMA.get(self.conn, **filters)

    def upsert_image_type(self, image_type: ImageType) -> None:
        with write_transaction(self.conn) as tx:
            IMAGE_TYPE_SHEMA.upsert(tx, image_type)

    def add_image_type(self, image_type: ImageType) -> ImageType:
        """Insert a new image type with an id this file allocates; returns it with that id."""
        with write_transaction(self.conn) as tx:
            image_type = msgspec.structs.replace(image_type, id=next_id(tx, 'image_types'))
            IMAGE_TYPE_SHEMA.upsert(tx, image_type)
        return image_type

    def delete_image_type(self, image_type_id: int) -> None:
        with write_transaction(self.conn) as tx:
            IMAGE_TYPE_SHEMA.delete(tx, id=image_type_id)
            tx.execute("DELETE FROM images WHERE type_id = ?", (image_type_id,))

    # ------------------------------------------------------------------
    # Image
    # ------------------------------------------------------------------

    def get_image_stats(self) -> dict[int, int]:
        return read_counts(self.conn, 'image_counts')

    def get_images(self, **filters) -> list[Image]:
        return IMAGE_SHEMA.get(self.conn, **filters)

    def get_image_keys(self, content_ids: list[int]) -> set[tuple[int, int]]:
        """(type_id, content_id) pairs that already have a stored blob, without reading it.
        One lookup per type: the key is (type_id, content_id)."""
        if not content_ids:
            return set()
        content_ids = list(content_ids)
        types = [r[0] for r in self.conn.execute("SELECT id FROM image_types")]
        out = set()
        for i in range(0, len(content_ids), self._READ_BATCH):
            chunk = content_ids[i:i + self._READ_BATCH]
            marks = ','.join('?' * len(chunk))
            for t in types:
                out.update((t, r[0]) for r in self.conn.execute(
                    f"SELECT content_id FROM images WHERE type_id = ? AND content_id IN ({marks})",
                    (t, *chunk)))
        return out

    def upsert_images(self, images: list[Image]) -> None:
        with write_transaction(self.conn) as tx:
            IMAGE_SHEMA.upsert(tx, images)

    def delete_image(self, type_id: int, content_id: int) -> None:
        with write_transaction(self.conn) as tx:
            IMAGE_SHEMA.delete(tx, type_id=type_id, content_id=content_id)

    def content_ids(self) -> list[int]:
        """Every content id that has a stored image, of any type, sorted. One ordered read of the
        key per type."""
        ids = set()
        for (t,) in self.conn.execute("SELECT id FROM image_types").fetchall():
            ids.update(r[0] for r in self.conn.execute(
                "SELECT content_id FROM images WHERE type_id = ?", (t,)))
        return sorted(ids)

    def delete_contents(self, content_ids: list[int]) -> None:
        """Drop every stored image of the given contents. One delete per type on the
        (type_id, content_id) key: a filter on content_id alone would scan."""
        if not content_ids:
            return
        content_ids = list(content_ids)
        with write_transaction(self.conn) as tx:
            type_ids = [r[0] for r in tx.execute("SELECT id FROM image_types")]
            tx.executemany("DELETE FROM images WHERE type_id = ? AND content_id = ?",
                           [(t, c) for t in type_ids for c in content_ids])

    # ------------------------------------------------------------------
    # ImageAtlas
    # ------------------------------------------------------------------

    def get_image_atlases(self, **filters) -> list[ImageAtlas]:
        return IMAGE_ATLAS_SHEMA.get(self.conn, **filters)

    def upsert_image_atlas(self, atlas: ImageAtlas) -> None:
        with write_transaction(self.conn) as tx:
            IMAGE_ATLAS_SHEMA.upsert(tx, atlas)
