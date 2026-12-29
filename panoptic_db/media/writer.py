"""Writer of media.db. Each method is one transaction: it writes everything or nothing.

Values are checked, never converted."""
from dataclasses import dataclass
from typing import Iterable

from panoptic_db.media.errors import WriteError
from panoptic_db.media.reader import ids_json
from panoptic_db.media.schema import COLOR_BLOCK
from panoptic_db.sqlite import write_transaction

__all__ = ['LargeImage', 'SmallImages', 'Writer', 'WriteError']

FORMATS = frozenset({'jpeg', 'png', 'webp'})


@dataclass(frozen=True)
class SmallImages:
    """The whole set of one content. The formats are in `schema.TABLES`."""
    content_id: int
    color: bytes   # R, G, B
    px16: bytes
    px64: bytes
    px256: bytes


@dataclass(frozen=True)
class LargeImage:
    type_id: int
    content_id: int
    data: bytes


class Writer:
    """Writes media.db on one connection opened by `schema.open_media_db`."""

    def __init__(self, conn):
        self.conn = conn

    # Large image types

    def add_type(self, name: str, format: str, max_width: int | None, max_height: int | None,
                 at_import: bool) -> int:
        """A new large image type; returns its id."""
        _check_type(name, at_import)
        if format not in FORMATS:
            raise WriteError(f"format: expected one of {', '.join(sorted(FORMATS))}, got {format!r}")
        for what, size in (('max_width', max_width), ('max_height', max_height)):
            if size is not None:
                _check_int(size, what, 1)
        with write_transaction(self.conn) as tx:
            _check_name_free(tx, name)
            return tx.execute(
                "INSERT INTO large_types (name, format, max_width, max_height, at_import) "
                "VALUES (?, ?, ?, ?, ?)",
                (name, format, max_width, max_height, int(at_import))).lastrowid

    def update_type(self, type_id: int, name: str, at_import: bool) -> None:
        """Set what can change in a type. Its images were made with the rest."""
        _check_int(type_id, 'image type', 1)
        _check_type(name, at_import)
        with write_transaction(self.conn) as tx:
            _check_types_exist(tx, {type_id})
            _check_name_free(tx, name, type_id)
            tx.execute("UPDATE large_types SET name = ?, at_import = ? WHERE id = ?",
                       (name, int(at_import), type_id))

    def delete_type(self, type_id: int) -> None:
        """Delete a type. Its images are hidden at once; `clean` removes them. Accepted when it is
        already deleted."""
        _check_int(type_id, 'image type', 1)
        with write_transaction(self.conn) as tx:
            tx.execute("DELETE FROM large_types WHERE id = ?", (type_id,))

    def clean(self, n: int) -> bool:
        """Remove up to `n` images of deleted types. True when some are left."""
        _check_int(n, 'number of images', 1)
        with write_transaction(self.conn) as tx:
            known = {r[0] for r in tx.execute("SELECT id FROM large_types")}
            for type_id in _types_with_images(tx):
                if type_id in known:
                    continue
                if n == 0:
                    return True
                n -= tx.execute(
                    "DELETE FROM large_images WHERE rowid IN "
                    "(SELECT rowid FROM large_images WHERE type_id = ? LIMIT ?)", (type_id, n)).rowcount
                if tx.execute("SELECT 1 FROM large_images WHERE type_id = ? LIMIT 1", (type_id,)).fetchone():
                    return True
        return False

    # Images

    def put_small(self, images: Iterable[SmallImages]) -> None:
        """Write the small images of contents. Those already there are replaced."""
        by_content: dict[int, SmallImages] = {}
        for image in images:
            _check_int(image.content_id, 'content', 1)
            what = f"of content {image.content_id}"
            _check_data(image.color, f"color {what}", 3)
            _check_data(image.px16, f"16 px image {what}", 768)
            _check_data(image.px64, f"64 px image {what}")
            _check_data(image.px256, f"256 px image {what}")
            if image.content_id in by_content:
                raise WriteError(f"content {image.content_id} is given twice")
            by_content[image.content_id] = image
        if not by_content:
            return
        with write_transaction(self.conn) as tx:
            for table, field in (('small_16', 'px16'), ('small_64', 'px64'), ('small_256', 'px256')):
                tx.executemany(
                    f"INSERT INTO {table} (content_id, data) VALUES (?, ?) "
                    "ON CONFLICT (content_id) DO UPDATE SET data = excluded.data",
                    ((c, getattr(by_content[c], field)) for c in sorted(by_content)))
            _set_colors(tx, {c: image.color + b'\xff' for c, image in by_content.items()})

    def put_large(self, images: Iterable[LargeImage]) -> None:
        """Write large images. One that is already there is replaced."""
        by_type: dict[int, dict[int, bytes]] = {}
        for image in images:
            _check_int(image.type_id, 'image type', 1)
            _check_int(image.content_id, 'content', 1)
            _check_data(image.data, f"image of content {image.content_id}")
            of_type = by_type.setdefault(image.type_id, {})
            if image.content_id in of_type:
                raise WriteError(f"content {image.content_id} is given twice for image type {image.type_id}")
            of_type[image.content_id] = image.data
        if not by_type:
            return
        with write_transaction(self.conn) as tx:
            _check_types_exist(tx, by_type)
            for type_id, of_type in by_type.items():
                replaced = tx.execute(
                    "SELECT count(*) FROM large_images WHERE type_id = ? "
                    "AND content_id IN (SELECT value FROM json_each(?))",
                    (type_id, ids_json(of_type))).fetchone()[0]
                tx.executemany(
                    "INSERT INTO large_images (type_id, content_id, data) VALUES (?, ?, ?) "
                    "ON CONFLICT (type_id, content_id) DO UPDATE SET data = excluded.data",
                    ((type_id, content_id, data) for content_id, data in of_type.items()))
                _add_to_count(tx, type_id, len(of_type) - replaced)

    def remove_contents(self, content_ids: Iterable[int]) -> None:
        """Remove the small and large images of these contents. Those that have none are accepted."""
        content_ids = list(content_ids)
        for content_id in content_ids:
            _check_int(content_id, 'content', 1)
        content_ids = set(content_ids)
        if not content_ids:
            return
        ids = ids_json(content_ids)
        with write_transaction(self.conn) as tx:
            for table in ('small_16', 'small_64', 'small_256'):
                tx.execute(f"DELETE FROM {table} WHERE content_id IN (SELECT value FROM json_each(?))", (ids,))
            _set_colors(tx, dict.fromkeys(content_ids, bytes(4)))
            # by type: the key starts with it. Deleted types included: their images may still be there
            for type_id in _types_with_images(tx):
                removed = tx.execute(
                    "DELETE FROM large_images WHERE type_id = ? "
                    "AND content_id IN (SELECT value FROM json_each(?))", (type_id, ids)).rowcount
                _add_to_count(tx, type_id, -removed)


def _set_colors(tx, colors: dict[int, bytes]) -> None:
    """Set the 4 bytes of these contents. A block without any color is removed."""
    by_block: dict[int, dict[int, bytes]] = {}
    for content_id, color in colors.items():
        block, place = divmod(content_id, COLOR_BLOCK)
        by_block.setdefault(block, {})[place] = color
    for block, places in by_block.items():
        row = tx.execute("SELECT data FROM colors WHERE block = ?", (block,)).fetchone()
        data = bytearray(row[0] if row else 4 * COLOR_BLOCK)
        for place, color in places.items():
            data[4 * place:4 * place + 4] = color
        if any(data):
            tx.execute("INSERT INTO colors (block, data) VALUES (?, ?) "
                       "ON CONFLICT (block) DO UPDATE SET data = excluded.data", (block, bytes(data)))
        else:
            tx.execute("DELETE FROM colors WHERE block = ?", (block,))


def _types_with_images(tx) -> list[int]:
    """The types that have rows in large_images, deleted ones included. One step in the index each."""
    found, last = [], 0
    while (last := tx.execute("SELECT min(type_id) FROM large_images WHERE type_id > ?",
                              (last,)).fetchone()[0]) is not None:
        found.append(last)
    return found


def _add_to_count(tx, type_id: int, n: int) -> None:
    if n:
        tx.execute("UPDATE large_types SET image_count = image_count + ? WHERE id = ?", (n, type_id))


def _check_types_exist(tx, type_ids) -> None:
    unknown = set(type_ids) - {r[0] for r in tx.execute("SELECT id FROM large_types")}
    if unknown:
        raise WriteError(f"no such image type: {', '.join(map(str, sorted(unknown)))}")


def _check_name_free(tx, name: str, own_id: int | None = None) -> None:
    row = tx.execute("SELECT id FROM large_types WHERE name = ?", (name,)).fetchone()
    if row is not None and row[0] != own_id:
        raise WriteError(f"image type {row[0]} already has the name {name!r}")


def _check_type(name, at_import) -> None:
    if not isinstance(name, str) or not name:
        raise WriteError(f"name: expected a text that is not empty, got {name!r}")
    if not isinstance(at_import, bool):
        raise WriteError(f"at_import: expected true or false, got {at_import!r}")


def _check_int(value, what: str, least: int) -> None:
    if type(value) is not int or not least <= value < 2 ** 63:
        raise WriteError(f"{what}: expected a whole number from {least}, got {value!r}")


def _check_data(data, what: str, size: int | None = None) -> None:
    if not isinstance(data, bytes) or not data:
        raise WriteError(f"{what}: expected bytes, not empty")
    if size is not None and len(data) != size:
        raise WriteError(f"{what}: expected {size} bytes, got {len(data)}")
