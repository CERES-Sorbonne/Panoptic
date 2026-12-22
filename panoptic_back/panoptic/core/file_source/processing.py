import hashlib
import io

# (type_id, format, max_width, max_height)
ImageTypeSpec = tuple[int, str, int | None, int | None]

#: original files a browser can display as they are
BROWSER_IMAGE_EXTENSIONS = ('.jpg', '.jpeg', '.png', '.gif', '.webp', '.avif', '.bmp')

#: files picked up on import: everything PIL decodes without extra dependencies
#: (TIFF and JPEG 2000 are only ever shown through their thumbnails)
IMAGE_EXTENSIONS = BROWSER_IMAGE_EXTENSIONS + ('.tif', '.tiff', '.jp2', '.j2k', '.jpf', '.jpx')


def render(img, fmt: str, max_w: int | None, max_h: int | None) -> bytes:
    """Resize to fit within (max_w, max_h) — both optional — then encode."""
    copy = img.copy()
    if max_w or max_h:
        copy.thumbnail((max_w or 10 ** 6, max_h or 10 ** 6))
    buf = io.BytesIO()
    # PIL uses 'jpeg' not 'jpg'
    copy.save(buf, format='jpeg' if fmt.lower() in ('jpg', 'jpeg') else fmt)
    return buf.getvalue()


def process_bytes(raw: bytes, image_types: list[ImageTypeSpec]) -> dict:
    """sha1 + PIL dimensions/format + a rendition per auto_gen image type.

    Source-agnostic: shared by every FileSourceReader so a locally-read file and a
    downloaded IIIF canvas go through the exact same hashing/thumbnailing code.
    Returns {'sha1', 'size', 'width', 'height', 'format', 'images': [(type_id, bytes), ...],
    'error'} (`size`: bytes of the original; `error`: why the image could not be read, None when
    it was).
    """
    from PIL import Image as PilImage, ImageOps

    sha1 = hashlib.sha1(raw).hexdigest()
    width = height = None
    fmt = None
    images: list[tuple[int, bytes]] = []
    error = None

    try:
        with PilImage.open(io.BytesIO(raw)) as img:
            ImageOps.exif_transpose(img, in_place=True)
            width, height = img.size
            fmt = (img.format or '').lower() or None
            img.load()   # decodes the pixels: a truncated file has a valid header
            if image_types:
                if img.mode != 'RGB':
                    img = img.convert('RGB')
                for type_id, image_fmt, max_w, max_h in image_types:
                    images.append((type_id, render(img, image_fmt, max_w, max_h)))
    except Exception as e:
        error = f'{type(e).__name__}: {e}'

    return {'sha1': sha1, 'size': len(raw), 'width': width, 'height': height, 'format': fmt,
            'images': images, 'error': error}
