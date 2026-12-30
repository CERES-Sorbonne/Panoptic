"""Conversion and checks between API values and the values stored in data.db.

A write never converts: a value of the wrong type raises `ValueTypeError` (`'12'` is not a number,
`1` is not a checkbox). A read is lenient: a stored value of the wrong type reads as `None`."""
import hashlib
import json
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
ZONES = 'zones'
# not a property type: the `dtype` of a `ValueTypeError` about a zone
RECT = 'rect'

TEXT_DTYPES = frozenset({TEXT, URL, PATH, IMAGE_LINK})
# types whose cell is one row of a `*_values` table
VALUE_DTYPES = frozenset({NUMBER, CHECKBOX, DATE, COLOR, TAG, ZONES}) | TEXT_DTYPES
# types whose cells are rows of a `*_tag_values` table
ROW_DTYPES = frozenset({MULTI_TAGS, WEIGHTED_MULTI_TAGS})

# The JSON text stored in data.db. One encoder: `json.dumps` with options makes a new one at each call.
dump_json = json.JSONEncoder(separators=(',', ':'), ensure_ascii=False).encode

INT64_MIN = -(1 << 63)
INT64_MAX = (1 << 63) - 1


class ValueTypeError(ValueError):
    """A value refused: wrong type, or invalid for its property type."""

    def __init__(self, dtype: str, value, reason: str):
        self.dtype = dtype
        self.value = value
        self.reason = reason
        super().__init__(f"{dtype}: {reason}, got {type(value).__name__} {value!r}")


# Values

def is_utf8(text: str) -> bool:
    """Whether SQLite can store `text`: False when it holds a lone surrogate."""
    try:
        text.encode('utf-8')
        return True
    except UnicodeEncodeError:
        return False


def encode_value(dtype: str, value):
    """The value to store for an API value; `None` gives `None`, which the caller writes as a delete.

    Raises `ValueTypeError` for a value the type refuses, `ValueError` for a type without value column."""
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
        return str.__str__(value)   # not `str(value)`: it gives the name of a text enum
    if dtype == TAG:
        return encode_tag_id(value, dtype)
    if dtype == ZONES:
        return encode_zones(value)
    if dtype in ROW_DTYPES:
        raise ValueError(f"{dtype} has no value column: its cells are rows of their own table")
    raise ValueError(f"unknown property type {dtype!r}")


def decode_value(dtype: str, stored):
    """The API value of a stored value. A `tag` cell gives its tag id."""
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
    if dtype == ZONES:
        return json.loads(stored) if type(stored) is str else None
    if dtype in ROW_DTYPES:
        raise ValueError(f"{dtype} has no value column: its cells are rows of their own table")
    raise ValueError(f"unknown property type {dtype!r}")


def encode_tag_id(value, dtype: str = TAG) -> int:
    """A tag id, 1 or more. Whether the tag exists is not checked."""
    tag_id = _encode_int(dtype, value, "expected a tag id (integer)")
    if tag_id < 1:
        raise ValueTypeError(dtype, value, "a tag id is 1 or more")
    return tag_id


def _encode_number(value):
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise ValueTypeError(NUMBER, value, "expected a number")
    if isinstance(value, numbers.Integral):
        return _encode_int(NUMBER, value, "expected a number")
    value = _float(value)
    if not math.isfinite(value):
        # SQLite stores NaN as NULL, and JSON has neither NaN nor infinities
        raise ValueTypeError(NUMBER, value, "expected a finite number")
    return value


def _float(value) -> float:
    """A real number as a float, infinite when it is too large for one."""
    try:
        return float(value)
    except OverflowError:
        return math.inf


def _encode_int(dtype: str, value, reason: str) -> int:
    if isinstance(value, bool) or not isinstance(value, numbers.Integral):
        raise ValueTypeError(dtype, value, reason)
    value = int(value)
    if not INT64_MIN <= value <= INT64_MAX:
        raise ValueTypeError(dtype, value, "outside the 64-bit integer range")
    return value


# Dates: unix ms of the wall-clock time, read as UTC

_EPOCH = datetime(1970, 1, 1)
_MS = timedelta(milliseconds=1)
_DATE_RE = re.compile(
    r'(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2}):(\d{2})(?:\.(\d{3}))?(Z)?)?', re.ASCII)


def parse_date(value) -> int:
    """ISO date string → unix ms.

    Accepted: `YYYY-MM-DD`, then optionally `T` or a space and `HH:MM:SS`, then `.sss`, then `Z`. Any
    other zone or precision raises `ValueTypeError`."""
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
    """Unix ms → `YYYY-MM-DDTHH:MM:SS.sssZ`, or `None` outside years 0001-9999."""
    try:
        moment = _EPOCH + timedelta(milliseconds=ms)
    except OverflowError:
        return None
    return (f"{moment.year:04d}-{moment.month:02d}-{moment.day:02d}T"
            f"{moment.hour:02d}:{moment.minute:02d}:{moment.second:02d}."
            f"{moment.microsecond // 1000:03d}Z")


# Content hash: one byte for the algorithm, then the digest

HASH_SHA1 = 0x01
_SHA1_HEX_RE = re.compile(r'[0-9a-f]{40}', re.ASCII)


def hash_from_hex(sha1_hex) -> bytes:
    """Hex sha1, 40 lowercase digits → `contents.hash`."""
    if not isinstance(sha1_hex, str) or _SHA1_HEX_RE.fullmatch(sha1_hex) is None:
        raise ValueTypeError('sha1', sha1_hex, "expected 40 lowercase hex digits")
    return bytes((HASH_SHA1,)) + bytes.fromhex(sha1_hex)


def hex_from_hash(blob: bytes) -> str:
    """`contents.hash` → hex sha1. Raises `ValueError` for a hash of another algorithm."""
    if not isinstance(blob, (bytes, bytearray, memoryview)):
        raise ValueError(f"content hash: expected bytes, got {type(blob).__name__}")
    blob = bytes(blob)
    if len(blob) != 21 or blob[0] != HASH_SHA1:
        raise ValueError(f"content hash: not a sha1 hash (0x01 + 20 bytes): {blob.hex()}")
    return blob[1:].hex()


def zone_hash(parent_hash: bytes, box, polygon=None) -> bytes:
    """The `contents.hash` of a subcontent: the sha1 of its parent's hash and of its zone, written
    `x0,y0,x1,y1` then, with a polygon, `;x,y,x,y,...`. The `info` is not part of it."""
    rect = check_rect(*box)
    polygon = check_polygon(polygon, rect)
    text = ','.join(map(str, rect)) + ('' if polygon is None else ';' + ','.join(map(str, polygon)))
    return hash_from_hex(hashlib.sha1(bytes(parent_hash) + text.encode()).hexdigest())


# Weighted tags: a cell is a list of (tag id, weight)

def encode_weight(value, dtype: str = WEIGHTED_MULTI_TAGS) -> float:
    """A tag weight, from 0 to 1, as a float."""
    if isinstance(value, bool) or not isinstance(value, numbers.Real):
        raise ValueTypeError(dtype, value, "a weight is a number in 0..1")
    value = _float(value)
    if not math.isfinite(value) or not 0.0 <= value <= 1.0:
        raise ValueTypeError(dtype, value, "a weight is a finite number in 0..1")
    return value


def encode_weighted_tags(cell, dtype: str = WEIGHTED_MULTI_TAGS) -> list[tuple[int, float]]:
    """The rows of a weighted cell, `[(tag_id, weight), ...]`, each tag at most once.

    `None` gives `None`: the caller deletes the rows. Whether the tags exist is not checked."""
    if cell is None:
        return None
    if not isinstance(cell, (list, tuple)):
        raise ValueTypeError(dtype, cell, "expected a list of (tag id, weight)")
    rows, seen = [], set()
    for pair in cell:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            raise ValueTypeError(dtype, pair, "expected a (tag id, weight) pair")
        tag_id = encode_tag_id(pair[0], dtype)
        if tag_id in seen:
            raise ValueTypeError(dtype, cell, f"tag {tag_id} appears twice")
        seen.add(tag_id)
        rows.append((tag_id, encode_weight(pair[1], dtype)))
    return rows


def decode_weight(stored):
    """A stored weight as a float, or `None` when it is not a number from 0 to 1."""
    if type(stored) not in (int, float):
        return None
    value = float(stored)
    return value if math.isfinite(value) and 0.0 <= value <= 1.0 else None


# Zone coordinates: integers in 1/10000 of the frame of the root content

COORD_MAX = 10000


def check_rect(x0, y0, x1, y1) -> tuple[int, int, int, int]:
    """Check a box: integers in 0..10000, `x0 <= x1` and `y0 <= y1`."""
    coords = (x0, y0, x1, y1)
    for c in coords:
        if type(c) is not int and (isinstance(c, bool) or not isinstance(c, numbers.Integral)):
            raise ValueTypeError(RECT, c, "a coordinate is an integer in 1/10000 of the frame")
        if not 0 <= c <= COORD_MAX:
            raise ValueTypeError(RECT, c, f"a coordinate is in 0..{COORD_MAX}")
    if x0 > x1 or y0 > y1:
        raise ValueTypeError(RECT, coords, "expected x0 <= x1 and y0 <= y1")
    return tuple(int(c) for c in coords)


def check_polygon(polygon, rect) -> list[int] | None:
    """Check an outline, `[x, y, x, y, ...]`: at least 3 points, all inside the box `rect`."""
    if polygon is None:
        return None
    if not isinstance(polygon, (list, tuple)):
        raise ValueTypeError(RECT, polygon, "a polygon is a list of x, y coordinates")
    if len(polygon) < 6 or len(polygon) % 2:
        raise ValueTypeError(RECT, polygon, "a polygon has at least 3 points, as x, y pairs")
    x0, y0, x1, y1 = rect
    for n, c in enumerate(polygon):
        if type(c) is not int and (isinstance(c, bool) or not isinstance(c, numbers.Integral)):
            raise ValueTypeError(RECT, c, "a coordinate is an integer in 1/10000 of the frame")
        low, high = (x0, x1) if n % 2 == 0 else (y0, y1)
        if not low <= c <= high:
            raise ValueTypeError(RECT, c, "a polygon point is inside the zone's box")
    return [int(c) for c in polygon]


# Zones: a cell is the whole list of the zones of a content

def encode_zones(cell) -> str | None:
    """The stored text of a list of zones `[x0, y0, x1, y1, polygon, [[tag id, weight], ...]]`, in the order
    given. An empty list gives None. Whether the tags exist is not checked."""
    if not isinstance(cell, (list, tuple)):
        raise ValueTypeError(ZONES, cell, "expected a list of zones")
    zones, places = [], set()
    for zone in cell:
        if not isinstance(zone, (list, tuple)) or len(zone) != 6:
            raise ValueTypeError(ZONES, zone, "a zone is [x0, y0, x1, y1, polygon, labels]")
        *box, polygon, labels = zone
        rect = check_rect(*box)
        polygon = check_polygon(polygon, rect)
        place = (rect, None if polygon is None else tuple(polygon))
        if place in places:
            raise ValueTypeError(ZONES, zone, "the same zone twice in a cell")
        places.add(place)
        zones.append([*rect, polygon, [list(p) for p in encode_weighted_tags(labels, ZONES) or []]])
    return dump_json(zones) if zones else None


def zone_tags(zones: list) -> set[int]:
    """The tags of the labels of these zones."""
    return {tag_id for zone in zones for tag_id, _weight in zone[5]}


def without_labels(zones: list, tag_ids) -> list:
    """These zones without the labels of `tag_ids`."""
    return [[*z[:5], [label for label in z[5] if label[0] not in tag_ids]] for z in zones]


# --- the tags of a multi-tag cell, in the history

def dump_tags(tags: dict) -> str:
    """`{tag: weight}` as text: `[tag, ...]`, or `[[tag, weight], ...]` with weights."""
    return dump_json([t if w is None else [t, w] for t, w in sorted(tags.items())])


def load_tags(text: str | None) -> dict:
    """`{tag: weight}` of `dump_tags`, the weights None without them."""
    given = json.loads(text) if text is not None else []
    return dict(given) if given and isinstance(given[0], list) else dict.fromkeys(given)
