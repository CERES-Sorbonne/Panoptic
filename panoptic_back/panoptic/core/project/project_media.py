"""The images (media.db) and the vectors (vectors.db) of a project.

A task can end after the content it worked on was erased, or its type deleted: `put_images` and `put_vectors`
then leave that out, so that a new content never shows the image of an old one."""
import logging
from contextlib import contextmanager
from typing import Callable, Iterable, Iterator, Mapping

from panoptic.core.errors import NotFoundError
from panoptic.core.project import data_queries
from panoptic.core.project.gate import Gate
from panoptic.core.project.project_conns import ProjectConns
from panoptic.panoptic_databases.media import reader as media_reader
from panoptic.panoptic_databases.media import writer as media_writer
from panoptic.panoptic_databases.media.reader import LargeType
from panoptic.panoptic_databases.media.writer import LargeImage, SmallImages
from panoptic.panoptic_databases.vectors import reader as vectors_reader
from panoptic.panoptic_databases.vectors import writer as vectors_writer

logger = logging.getLogger(__name__)

#: the largest side of the biggest small image
SMALL_SIZE = 256
#: an image at least 1/UPSCALE_OK of the asked size is sent, rather than the original: that is a whole file to read
UPSCALE_OK = 2
#: the setting that says some contents have no small images
THUMBNAILS_DIRTY = 'thumbnails_dirty'


class ProjectMedia:
    def __init__(self, conns: ProjectConns, gate: Gate):
        self.conns = conns
        self.gate = gate
        self.types: dict[int, LargeType] = {}   # the image types, read again when one changes
        self.on_changed: Callable[[], None] | None = None               # an image type changed, set by the server
        self.on_vector_type_deleted: Callable[[int], None] | None = None

    def open(self) -> None:
        with self.images() as reader:
            self.types = reader.types()

    @contextmanager
    def images(self) -> Iterator[media_reader.Reader]:
        with self.conns.media() as conn:
            yield media_reader.Reader(conn)

    @contextmanager
    def vectors(self) -> Iterator[vectors_reader.Reader]:
        with self.conns.vectors() as conn:
            yield vectors_reader.Reader(conn)

    @contextmanager
    def _image_writer(self) -> Iterator[media_writer.Writer]:
        with self.gate.write(), self.conns.media() as conn:
            yield media_writer.Writer(conn)

    @contextmanager
    def _vector_writer(self) -> Iterator[vectors_writer.Writer]:
        with self.gate.write(), self.conns.vectors() as conn:
            yield vectors_writer.Writer(conn)

    def _held(self, content_ids: Iterable[int]) -> set[int]:
        """Those of these contents that data.db still has, deleted or not."""
        with self.conns.data() as conn:
            return data_queries.known(conn, 'contents', content_ids)

    # --- Images

    def put_images(self, small: list[SmallImages] = (), large: list[LargeImage] = ()) -> None:
        with self._image_writer() as writer:
            held = self._held({i.content_id for i in (*small, *large)})
            writer.put_small([i for i in small if i.content_id in held])
            types = media_reader.Reader(writer.conn).types()
            try:
                writer.put_large([i for i in large if i.content_id in held and i.type_id in types])
            except media_writer.WriteError as e:
                logger.warning('large images not written: %s', e)   # a type deleted at this moment

    def add_type(self, name: str, format: str, max_width: int | None, max_height: int | None,
                 at_import: bool) -> LargeType:
        with self._image_writer() as writer:
            type_id = writer.add_type(name, format, max_width, max_height, at_import)
        self._types_changed()
        return self.types[type_id]

    def update_type(self, type_id: int, name: str, at_import: bool) -> LargeType:
        """Its size and format never change: another size is a new type."""
        self.require_types([type_id])
        with self._image_writer() as writer:
            writer.update_type(type_id, name, at_import)
        self._types_changed()
        return self.types[type_id]

    def delete_type(self, type_id: int) -> None:
        self.require_types([type_id])
        with self._image_writer() as writer:
            writer.delete_type(type_id)
        self._types_changed()

    def require_types(self, type_ids: Iterable[int]) -> None:
        unknown = sorted(set(type_ids) - set(self.types))
        if unknown:
            raise NotFoundError('image type', unknown)

    def _types_changed(self) -> None:
        self.open()
        if self.on_changed is not None:
            self.on_changed()

    def colors(self) -> dict[int, int]:
        """The mean colour of each content that has small images, as 0xRRGGBB."""
        with self.images() as reader:
            blocks = reader.colors()
        return {first + k // 4: int.from_bytes(data[k:k + 3], 'big')
                for first, data in blocks for k in range(0, len(data), 4) if data[k + 3]}

    def image(self, content_id: int, size: int | None) -> tuple[bytes | None, bool]:
        """The stored image to show at `size` px (None: the largest one), and whether it is big enough for it:
        the smallest that covers the size, else the largest there is."""
        with self.images() as reader:
            if size is not None and size <= 64:
                data = reader.small_images(64, [content_id]).get(content_id)
                if data:
                    return data, True
            if size is not None and size <= SMALL_SIZE:
                data = reader.small_images(256, [content_id]).get(content_id)
                if data:
                    return data, True
            by_side = sorted(self.types.values(), key=_side)
            order = [t for t in by_side if size is not None and _side(t) >= size]
            order += [t for t in reversed(by_side) if t not in order]
            for t in order:
                data = reader.large_image(t.id, content_id)
                if data:
                    return data, size is None or _side(t) * UPSCALE_OK >= size
            data = reader.small_images(256, [content_id]).get(content_id)
            return data, size is None or SMALL_SIZE * UPSCALE_OK >= size

    # --- Vectors and maps

    def require_vector_type(self, type_id: int) -> vectors_reader.VectorType:
        with self.vectors() as reader:
            found = reader.types().get(type_id)
        if found is None:
            raise NotFoundError('vector type', [type_id])
        return found

    def add_vector_type(self, source: str, params: dict) -> int:
        with self._vector_writer() as writer:
            return writer.add_type(source, params)

    def delete_vector_type(self, type_id: int) -> None:
        self.require_vector_type(type_id)
        with self._vector_writer() as writer:
            writer.delete_type(type_id)
        if self.on_vector_type_deleted is not None:
            self.on_vector_type_deleted(type_id)

    def put_vectors(self, type_id: int, vectors: Mapping[int, bytes]) -> None:
        """`{content id: float32 bytes}`. Raises when the type is deleted."""
        with self._vector_writer() as writer:
            held = self._held(vectors)
            writer.put_vectors(type_id, {c: v for c, v in vectors.items() if c in held})

    def add_map(self, kind: str, name: str, info: dict, arrays: Mapping[str, vectors_writer.Array],
                type_id: int | None = None, read_at: int | None = None) -> int:
        with self._vector_writer() as writer:
            return writer.add_map(kind, name, info, arrays, type_id, read_at)

    def delete_map(self, map_id: int) -> None:
        with self.vectors() as reader:
            if map_id not in reader.maps():
                raise NotFoundError('map', [map_id])
        with self._vector_writer() as writer:
            writer.delete_map(map_id)

    # --- Maintenance

    def clean(self) -> None:
        """Give the space of what was deleted back to the disk. The caller holds the maintenance."""
        with self.conns.media() as conn:
            media_writer.Writer(conn).clean()
        with self.conns.vectors() as conn:
            vectors_writer.Writer(conn).clean()


def _side(t: LargeType) -> float:
    return max(t.max_width or 0, t.max_height or 0) or float('inf')
