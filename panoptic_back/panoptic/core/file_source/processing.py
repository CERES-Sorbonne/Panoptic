"""From the bytes of an image to what is stored of it. Shared by every source."""
import hashlib
import io
from dataclasses import dataclass

from panoptic.panoptic_databases.media.reader import LargeType
from panoptic.panoptic_databases.media.writer import LargeImage, SmallImages

#: original files a browser can display as they are
BROWSER_IMAGE_EXTENSIONS = ('.jpg', '.jpeg', '.png', '.gif', '.webp', '.avif', '.bmp')

#: files picked up on import: everything PIL decodes without extra dependencies
#: (TIFF and JPEG 2000 are only ever shown through their stored images)
IMAGE_EXTENSIONS = BROWSER_IMAGE_EXTENSIONS + ('.tif', '.tiff', '.jp2', '.j2k', '.jpf', '.jpx')


@dataclass
class Rendered:
    """The images made from one original, before its content has an id."""
    small: tuple[bytes, bytes, bytes, bytes] | None   # colour, 16, 64 and 256 px
    large: list[tuple[int, bytes]]                    # type id, data

    def small_images(self, content_id: int) -> list[SmallImages]:
        return [SmallImages(content_id, *self.small)] if self.small else []

    def large_images(self, content_id: int) -> list[LargeImage]:
        return [LargeImage(type_id, content_id, data) for type_id, data in self.large]


@dataclass
class Processed:
    """An original that was read. `error`: why its pixels could not be, None when they were."""
    sha1: str
    size: int
    width: int | None = None
    height: int | None = None
    format: str | None = None
    images: Rendered | None = None
    error: str | None = None
    created_at: int | None = None   # unix ms


def _encoded(img, fmt: str, max_width: int | None, max_height: int | None) -> bytes:
    copy = img.copy()
    if max_width or max_height:
        copy.thumbnail((max_width or 10 ** 6, max_height or 10 ** 6))
    buf = io.BytesIO()
    copy.save(buf, format=fmt)
    return buf.getvalue()


def _rgb(img):
    """The image in RGB, a transparent one on white."""
    from PIL import Image
    if img.mode in ('RGBA', 'LA', 'PA') or 'transparency' in img.info:
        img = img.convert('RGBA')
        img = Image.alpha_composite(Image.new('RGBA', img.size, 'white'), img)
    return img if img.mode == 'RGB' else img.convert('RGB')


def render(img, small: bool, types: list[LargeType]) -> Rendered:
    """The stored images of a decoded and upright one: the small set when asked, and one of each large type."""
    img = _rgb(img)
    small_set = None
    if small:
        base = img.copy()
        base.thumbnail((256, 256))
        px16 = base.resize((16, 16))
        color = px16.resize((1, 1), 4)   # 4: the mean of the pixels
        small_set = (color.tobytes(), px16.tobytes(), _encoded(base, 'webp', 64, 64), _encoded(base, 'jpeg', None, None))
    return Rendered(small_set, [(t.id, _encoded(img, t.format, t.max_width, t.max_height)) for t in types])


def process_bytes(raw: bytes, types: list[LargeType]) -> Processed:
    """The hash and the size of an original, then its dimensions and its stored images when it can be read."""
    from PIL import Image, ImageOps
    out = Processed(hashlib.sha1(raw).hexdigest(), len(raw))
    try:
        with Image.open(io.BytesIO(raw)) as img:
            out.format = (img.format or '').lower() or None
            img = ImageOps.exif_transpose(img)
            img.load()   # decodes the pixels: a truncated file has a valid header
            out.width, out.height = img.size
            out.images = render(img, True, types)
    except Exception as e:
        out.error = f'{type(e).__name__}: {e}'
    return out


def render_file(path: str, small: bool, types: list[LargeType]) -> Rendered | None:
    """The missing images of a local original, None when it cannot be read. Runs in a worker process."""
    from PIL import Image, ImageOps
    try:
        with Image.open(path) as img:
            return render(ImageOps.exif_transpose(img), small, types)
    except Exception:
        return None
