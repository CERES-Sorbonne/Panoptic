"""Reads of media.db: small images, colors, large image types and large images."""
import json
from dataclasses import dataclass

from panoptic_db.media.schema import COLOR_BLOCK

SMALL_TABLES = {16: 'small_16', 64: 'small_64', 256: 'small_256'}


@dataclass(frozen=True)
class LargeType:
    id: int
    name: str
    format: str
    max_width: int | None    # px. None: no maximum
    max_height: int | None
    at_import: bool
    image_count: int


def ids_json(ids) -> str:
    """A list of ids as one SQL parameter, read with `json_each`."""
    return json.dumps([int(i) for i in ids])


# The images of a deleted type stay in the file until `Writer.clean`: no read may show them.
_NOT_DELETED = "type_id IN (SELECT id FROM large_types)"


class Reader:
    """Reads on one connection from `schema.open_media_db`."""

    def __init__(self, conn):
        self.conn = conn

    # Small images

    def small_images(self, size: int, content_ids) -> dict[int, bytes]:
        """content id → its image of 16, 64 or 256 px, without the contents that have none."""
        return dict(self.conn.execute(
            f"SELECT content_id, data FROM {SMALL_TABLES[size]} "
            "WHERE content_id IN (SELECT value FROM json_each(?))", (ids_json(content_ids),)))

    def having_small(self, content_ids) -> set[int]:
        """Those of `content_ids` that have small images. No image is read."""
        by_block: dict[int, list[int]] = {}
        for content_id in content_ids:
            by_block.setdefault(content_id // COLOR_BLOCK, []).append(content_id)
        blocks = self.conn.execute(
            "SELECT block, data FROM colors WHERE block IN (SELECT value FROM json_each(?))",
            (ids_json(by_block),))
        return {c for block, data in blocks for c in by_block[block] if data[4 * (c % COLOR_BLOCK) + 3]}

    def colors(self) -> list[tuple[int, bytes]]:
        """The mean color of every content, by blocks: (first content id, 4 bytes per content).

        The ids of a block follow each other. The 4 bytes are R, G, B, then 255, or 0 for a content
        without small images."""
        return [(block * COLOR_BLOCK, data) for block, data in self.conn.execute(
            "SELECT block, data FROM colors ORDER BY block")]

    # Large images

    def types(self) -> dict[int, LargeType]:
        """The large image types by id, each with its number of images."""
        return {r[0]: LargeType(*r[:5], bool(r[5]), r[6]) for r in self.conn.execute(
            "SELECT id, name, format, max_width, max_height, at_import, image_count "
            "FROM large_types ORDER BY id")}

    def large_image(self, type_id: int, content_id: int) -> bytes | None:
        row = self.conn.execute("SELECT data FROM large_images WHERE type_id = ? AND content_id = ? "
                                f"AND {_NOT_DELETED}",
                                (type_id, content_id)).fetchone()
        return None if row is None else row[0]

    def large_images(self, type_id: int, content_ids) -> dict[int, bytes]:
        """content id → image, without the contents that have none."""
        return dict(self.conn.execute(
            f"SELECT content_id, data FROM large_images WHERE type_id = ? AND {_NOT_DELETED} "
            "AND content_id IN (SELECT value FROM json_each(?))", (type_id, ids_json(content_ids))))

    def having_large(self, type_id: int, content_ids) -> set[int]:
        """Those of `content_ids` that have an image of this type. No image is read."""
        return {r[0] for r in self.conn.execute(
            f"SELECT content_id FROM large_images WHERE type_id = ? AND {_NOT_DELETED} "
            "AND content_id IN (SELECT value FROM json_each(?))", (type_id, ids_json(content_ids)))}

    def content_ids(self) -> list[int]:
        """Every content that has an image, sorted. No image is read."""
        # one transaction, so one snapshot, unless the caller already has one
        own = not self.conn.in_transaction
        if own:
            self.conn.execute("BEGIN")
        try:
            ids = {first + place for first, data in self.colors()
                   for place, has in enumerate(data[3::4]) if has}
            ids.update(r[0] for r in self.conn.execute(
                f"SELECT content_id FROM large_images WHERE {_NOT_DELETED}"))
        finally:
            if own:
                self.conn.execute("COMMIT")
        return sorted(ids)
