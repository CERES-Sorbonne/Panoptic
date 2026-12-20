# Copied from panoptic_back/panoptic/core/databases/layout3/codec.py by tools/sync_layout3.py.
# Do not edit: change the backend module, then run the tool.
"""Value, hash, weighted tag and coordinate codecs of data.db (layout §3 notes, §4, §7 rule 9).

API values are what the routes and plugins hand over: numbers, booleans, ISO date
strings, strings, tag ids. Stored values are the native SQLite values of layout §4. `None` is "no
value" on both sides: a writer turns it into a delete, never into a stored NULL.

Writes never coerce: a value of the wrong Python type for its dtype raises `ValueTypeError`
(`'12'` is not a number, `1` is not a checkbox, `True` is not a number). Reads are lenient:
a stored value of the wrong SQLite type (an outside writer's) decodes to `None`, "no value"
(note 05 §3.2).
"""
import math
import numbers
import re
from datetime import datetime, timedelta

NUMBER = 'number'
CHECKBOX = 'checkbox'
DATE = 'date'
COLOR = 'color'
TEXT = 'text'
URL = 'url'
PATH = 'path'
IMAGE_LINK = 'image_link'
TAG = 'tag'
MULTI_TAGS = 'multi_tags'
WEIGHTED_MULTI_TAGS = 'weighted_multi_tags'
# the `what` of a refused coordinate (`ValueTypeError.dtype`): zones of subcontents
RECT = 'rect'

TEXT_DTYPES = frozenset({TEXT, URL, PATH, IMAGE_LINK})
# dtypes whose cell is one row of a value table (`*_values.value`)
VALUE_DTYPES = frozenset({NUMBER, CHECKBOX, DATE, COLOR, TAG}) | TEXT_DTYPES
# dtypes with no `value` column: their cells are `*_tag_values` rows
ROW_DTYPES = frozenset({MULTI_TAGS, WEIGHTED_MULTI_TAGS})

INT64_MIN = -(1 << 63)
INT64_MAX = (1 << 63) - 1


class ValueTypeError(ValueError):
    """A value refused by layout §7 rule 9: wrong type or invalid for its property type."""

    def __init__(self, dtype: str, value, reason: str):
        self.dtype = dtype
        self.value = value
        self.reason = reason
        super().__init__(f"{dtype}: {reason}, got {type(value).__name__} {value!r}")


# ---------------------------------------------------------------------------------------------
# values

def is_utf8(text: str) -> bool:
    """Whether SQLite can store `text`: False for a lone surrogate (`json.loads('"\\ud800"')`)."""
    try:
        text.encode('utf-8')
        return True
    except UnicodeEncodeError:
        return False


def encode_value(dtype: str, value):
    """Check an API value against its property type and return the native value to store.

    `None` returns `None`: no value, the caller writes a delete. Raises `ValueTypeError` for a
    value the type refuses, `ValueError` for a dtype with no value column (`multi_tags`,
    `weighted_multi_tags`: use `encode_tag_id` / `encode_weighted_tags`).
    """
    if value is None:
        return None
    if dtype == NUMBER:
        return _encode_number(value)
    if dtype == CHECKBOX:
        if type(value) is not bool:
            raise ValueTypeError(dtype, value, "expected true or false")
        return 1 if value else 0
    if dtype == DATE:
        return parse_date(value)
    if dtype == COLOR:
        return _encode_int(dtype, value, "expected an integer")
    if dtype in TEXT_DTYPES:
        if not isinstance(value, str):
            raise ValueTypeError(dtype, value, "expected a string")
        if not is_utf8(value):
            raise ValueTypeError(dtype, value, "expected valid text (a lone surrogate)")
        return str(value)
    if dtype == TAG:
        return encode_tag_id(value, dtype)
    if dtype in ROW_DTYPES:
        raise ValueError(f"{dtype} has no value column: its cells are rows of their own table")
    raise ValueError(f"unknown property type {dtype!r}")


def check_value(dtype: str, value) -> None:
    """Rule 9 check alone: raise `ValueTypeError` if `value` cannot be written to `dtype`."""
    encode_value(dtype, value)


def decode_value(dtype: str, stored):
    """Native stored value → API value. A stored value of the wrong SQLite type gives `None`.

    A `tag` cell decodes to its one tag id (an int); the API's list shape is the adapter's.
    """
    if stored is None:
        return None
    if dtype == NUMBER:
        return stored if type(stored) in (int, float) else None
    if dtype == CHECKBOX:
        return bool(stored) if type(stored) is int and stored in (0, 1) else None
    if dtype == DATE:
        return format_date(stored) if type(stored) is int else None
    if dtype == COLOR:
        return stored if type(stored) is int else None
    if dtype in TEXT_DTYPES:
        return stored if type(stored) is str else None
    if dtype == TAG:
        return stored if type(stored) is int and stored >= 1 else None
    if dtype in ROW_DTYPES:
        raise ValueError(f"{dtype} has no value column: its cells are rows of their own table")
    raise ValueError(f"unknown property type {dtype!r}")


def encode_tag_id(value, dtype: str = TAG) -> int:
    """A tag id: an integer ≥ 1 (ids start at 1, layout §3). Whether the tag is in the property's
    tag list is the writer's check, against the database."""
    tag_id = _encode_int(dtype, value, "expected a tag id (integer)")
    if tag_id < 1:
        raise ValueTypeError(dtype, value, "a tag id is 1 or more")
    return tag_id


def _encode_number(value):
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise ValueTypeError(NUMBER, value, "expected a number")
    if isinstance(value, numbers.Integral):
        return _encode_int(NUMBER, value, "expected a number")
    value = float(value)
    if not math.isfinite(value):
        # SQLite stores NaN as NULL, and JSON has neither NaN nor infinities
        raise ValueTypeError(NUMBER, value, "expected a finite number")
    return value


def _encode_int(dtype: str, value, reason: str) -> int:
    if isinstance(value, bool) or not isinstance(value, numbers.Integral):
        raise ValueTypeError(dtype, value, reason)
    value = int(value)
    if not INT64_MIN <= value <= INT64_MAX:
        raise ValueTypeError(dtype, value, "outside the 64-bit integer range")
    return value


# ---------------------------------------------------------------------------------------------
# dates (layout §4): unix ms of the wall-clock time read as UTC

_EPOCH = datetime(1970, 1, 1)
_MS = timedelta(milliseconds=1)
# Accepted: YYYY-MM-DD, then optionally [T or space]HH:MM:SS, optionally .sss (exactly three
# digits), optionally Z. No other zone, no sub-millisecond digits.
_DATE_RE = re.compile(
    r'(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}):(\d{2})(?:\.(\d{3}))?(Z)?)?', re.ASCII)


def parse_date(value) -> int:
    """ISO date string → unix ms.

    Accepted: `YYYY-MM-DDTHH:MM:SS.sssZ` (what the front sends), the same without `.sss`, a
    naive date-time (with or without `.sss`, read as UTC) and a bare date (midnight UTC). The
    date and time separator may be `T` or a space. Anything else raises `ValueTypeError`:
    another zone or offset, sub-millisecond digits, years outside 0001-9999, invalid dates.
    """
    if not isinstance(value, str):
        raise ValueTypeError(DATE, value, "expected an ISO date string")
    m = _DATE_RE.fullmatch(value)
    if m is None:
        raise ValueTypeError(DATE, value, "expected YYYY-MM-DD[THH:MM:SS[.sss][Z]]")
    year, month, day, hour, minute, second, millis, _zone = m.groups()
    try:
        moment = datetime(int(year), int(month), int(day),
                          int(hour or 0), int(minute or 0), int(second or 0))
    except ValueError as e:
        raise ValueTypeError(DATE, value, f"invalid date ({e})") from None
    return (moment - _EPOCH) // _MS + int(millis or 0)


def format_date(ms: int) -> str | None:
    """Unix ms → `YYYY-MM-DDTHH:MM:SS.sssZ`. `None` outside years 0001-9999."""
    try:
        moment = _EPOCH + timedelta(milliseconds=ms)
    except OverflowError:
        return None
    return (f"{moment.year:04d}-{moment.month:02d}-{moment.day:02d}T"
            f"{moment.hour:02d}:{moment.minute:02d}:{moment.second:02d}."
            f"{moment.microsecond // 1000:03d}Z")


# ---------------------------------------------------------------------------------------------
# image hash: BLOB = algorithm byte + digest; the API keeps hex sha1 strings

HASH_SHA1 = 0x01
_SHA1_HEX_RE = re.compile(r'[0-9a-f]{40}', re.ASCII)


def hash_from_hex(sha1_hex) -> bytes:
    """Hex sha1 (40 lowercase hex digits, as the API and media.db use) → `images.hash`."""
    if not isinstance(sha1_hex, str) or _SHA1_HEX_RE.fullmatch(sha1_hex) is None:
        raise ValueTypeError('sha1', sha1_hex, "expected 40 lowercase hex digits")
    return bytes((HASH_SHA1,)) + bytes.fromhex(sha1_hex)


def hex_from_hash(blob: bytes) -> str:
    """`images.hash` → hex sha1. Raises `ValueError` for a hash of another algorithm or size."""
    if not isinstance(blob, (bytes, bytearray, memoryview)):
        raise ValueError(f"image hash: expected bytes, got {type(blob).__name__}")
    blob = bytes(blob)
    if len(blob) != 21 or blob[0] != HASH_SHA1:
        raise ValueError(f"image hash: not a sha1 hash (0x01 + 20 bytes): {blob.hex()}")
    return blob[1:].hex()


# ---------------------------------------------------------------------------------------------
# weighted tags (layout §3 notes, weighted tags): a cell is a list of (tag id, weight)

def encode_weight(value) -> float:
    """A tag weight: a real number in 0..1, finite, not a bool. Stored as REAL."""
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise ValueTypeError(WEIGHTED_MULTI_TAGS, value, "a weight is a number in 0..1")
    value = float(value)
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise ValueTypeError(WEIGHTED_MULTI_TAGS, value, "a weight is a finite number in 0..1")
    return value


def encode_weighted_tags(cell) -> list[tuple[int, float]]:
    """A `weighted_multi_tags` API cell → its rows, `[(tag_id, weight), ...]`.

    The cell is a list (or tuple) of pairs `(tag id, weight)`; a pair may be a list or a tuple.
    A tag appears once per cell. `None` returns `None` (no value: the caller deletes the rows);
    an empty list is an empty cell. Whether each tag is in the property's tag list is the
    writer's check, against the database.
    """
    if cell is None:
        return None
    if not isinstance(cell, (list, tuple)):
        raise ValueTypeError(WEIGHTED_MULTI_TAGS, cell, "expected a list of (tag id, weight)")
    rows, seen = [], set()
    for pair in cell:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueTypeError(WEIGHTED_MULTI_TAGS, pair, "expected a (tag id, weight) pair")
        tag_id = encode_tag_id(pair[0], WEIGHTED_MULTI_TAGS)
        if tag_id in seen:
            raise ValueTypeError(WEIGHTED_MULTI_TAGS, cell, f"tag {tag_id} appears twice")
        seen.add(tag_id)
        rows.append((tag_id, encode_weight(pair[1])))
    return rows


def check_weighted_tags(cell) -> None:
    """Rule 9 check alone for a `weighted_multi_tags` cell."""
    encode_weighted_tags(cell)


def decode_weight(stored):
    """A stored weight → float, or `None` when it is not a REAL / INTEGER in 0..1 (an outside
    writer's): the reader then treats the row as having no weight."""
    if type(stored) not in (int, float):
        return None
    value = float(stored)
    return value if math.isfinite(value) and 0.0 <= value <= 1.0 else None


def decode_weighted_tags(rows) -> list[tuple[int, float]]:
    """Stored `(tag_id, weight)` rows of one cell → the API cell. Rows with a bad tag id or
    weight are dropped (lenient reads, note 05 §3.2)."""
    out = []
    for tag_id, weight in rows:
        weight = decode_weight(weight)
        if type(tag_id) is int and tag_id >= 1 and weight is not None:
            out.append((tag_id, weight))
    return out


# ---------------------------------------------------------------------------------------------
# coordinates of zones (`content_zones`, layout §3 notes, coordinates)

COORD_MAX = 10000


def round_coord(value) -> int:
    """Round a coordinate in 1/10000 units to the nearest integer, halves away from zero (as
    Rust's `f64::round`). Done once, when a writer starts from floats or pixels."""
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise ValueTypeError(RECT, value, "expected a number")
    if isinstance(value, numbers.Integral):
        return int(value)
    value = float(value)
    if not math.isfinite(value):
        raise ValueTypeError(RECT, value, "expected a finite number")
    magnitude = abs(value)
    whole = math.floor(magnitude)
    # magnitude - whole is exact for doubles, so 0.49999999999999994 stays below one half
    rounded = whole + 1 if magnitude - whole >= 0.5 else whole
    return int(rounded) if value >= 0 else -int(rounded)


def coord_from_fraction(fraction) -> int:
    """A fraction of the frame (0..1) → 1/10000 units."""
    if isinstance(fraction, bool) or not isinstance(fraction, numbers.Real):
        raise ValueTypeError(RECT, fraction, "expected a number")
    return round_coord(float(fraction) * COORD_MAX)


def coord_from_pixels(pixels, extent) -> int:
    """A pixel position on an axis of `extent` pixels (of the EXIF-rotated frame) → 1/10000 units."""
    if isinstance(pixels, bool) or not isinstance(pixels, numbers.Real):
        raise ValueTypeError(RECT, pixels, "expected a number")
    if isinstance(extent, bool) or not isinstance(extent, numbers.Real) or not extent > 0:
        raise ValueTypeError(RECT, extent, "expected a positive frame size")
    return round_coord(float(pixels) * COORD_MAX / float(extent))


def check_rect(x0, y0, x1, y1) -> tuple[int, int, int, int]:
    """Check stored zone coordinates: integers in 0..10000, `x0 <= x1` and `y0 <= y1`."""
    coords = (x0, y0, x1, y1)
    for c in coords:
        if isinstance(c, bool) or not isinstance(c, numbers.Integral):
            raise ValueTypeError(RECT, c, "a coordinate is an integer in 1/10000 of the frame")
        if not 0 <= c <= COORD_MAX:
            raise ValueTypeError(RECT, c, f"a coordinate is in 0..{COORD_MAX}")
    if x0 > x1 or y0 > y1:
        raise ValueTypeError(RECT, coords, "expected x0 <= x1 and y0 <= y1")
    return tuple(int(c) for c in coords)


def check_polygon(polygon, rect) -> list[int] | None:
    """Check a zone's outline (`content_zones.polygon`, as a list): None, or alternating x, y
    integers in 1/10000 units, at least 3 points, each inside the bounding box `rect`
    (x0, y0, x1, y1). Returns it as a list of ints."""
    if polygon is None:
        return None
    if not isinstance(polygon, (list, tuple)):
        raise ValueTypeError(RECT, polygon, "a polygon is a list of x, y coordinates")
    if len(polygon) < 6 or len(polygon) % 2:
        raise ValueTypeError(RECT, polygon, "a polygon has at least 3 points, as x, y pairs")
    x0, y0, x1, y1 = rect
    for n, c in enumerate(polygon):
        if isinstance(c, bool) or not isinstance(c, numbers.Integral):
            raise ValueTypeError(RECT, c, "a coordinate is an integer in 1/10000 of the frame")
        low, high = (x0, x1) if n % 2 == 0 else (y0, y1)
        if not low <= c <= high:
            raise ValueTypeError(RECT, c, "a polygon point is inside the zone's box")
    return [int(c) for c in polygon]
