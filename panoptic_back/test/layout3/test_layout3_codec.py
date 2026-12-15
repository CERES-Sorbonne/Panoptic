"""data.db layout 5: value, date, hash, weighted tag and coordinate codecs (layout3_plan.md
step 2, sql-changes.md step 1)."""
import calendar
import hashlib
from fractions import Fraction

import pytest

from panoptic.core.databases.layout3 import codec
from panoptic.core.databases.layout3.codec import ValueTypeError, decode_value, encode_value
from panoptic.core.databases.layout3.schema import open_data_db, write_transaction

SHA1_EMPTY = 'da39a3ee5e6b4b0d3255bfef95601890afd80709'  # sha1(b'')


def _refused(dtype, value):
    with pytest.raises(ValueTypeError) as e:
        encode_value(dtype, value)
    assert e.value.dtype == dtype
    assert dtype in str(e.value)
    return e.value


# ---------------------------------------------------------------------------------------------
# values

@pytest.mark.parametrize('dtype', sorted(codec.VALUE_DTYPES))
def test_none_is_no_value(dtype):
    assert encode_value(dtype, None) is None
    assert decode_value(dtype, None) is None


@pytest.mark.parametrize('value, stored', [(12, 12), (-3, -3), (0, 0), (1.5, 1.5), (12.0, 12.0),
                                           (Fraction(1, 2), 0.5), (2 ** 63 - 1, 2 ** 63 - 1)])
def test_number(value, stored):
    out = encode_value('number', value)
    assert out == stored and type(out) is type(stored)
    assert decode_value('number', out) == stored


@pytest.mark.parametrize('value', ['12', '1.5', 'not a number', True, False, float('nan'),
                                   float('inf'), -float('inf'), 2 ** 63, -(2 ** 63) - 1, [1], {}])
def test_number_refused(value):
    _refused('number', value)


def test_number_numpy():
    np = pytest.importorskip('numpy')
    assert type(encode_value('number', np.int64(4))) is int
    assert type(encode_value('number', np.float32(0.5))) is float
    _refused('number', np.bool_(True))
    _refused('number', np.float64('nan'))


def test_number_decode_wrong_stored_type():
    assert decode_value('number', '12') is None
    assert decode_value('number', b'\x01') is None


def test_checkbox():
    assert encode_value('checkbox', True) == 1
    assert encode_value('checkbox', False) == 0
    assert decode_value('checkbox', 1) is True
    assert decode_value('checkbox', 0) is False  # false is a value, distinct from no value
    for stored in (2, -1, 1.0, 'true', 'yes'):
        assert decode_value('checkbox', stored) is None


@pytest.mark.parametrize('value', [1, 0, 'yes', 'true', 'false', 1.0, [True]])
def test_checkbox_refused(value):
    _refused('checkbox', value)


@pytest.mark.parametrize('value', [0, 2, 11, -1, 2 ** 40])
def test_color(value):
    assert encode_value('color', value) == value
    assert decode_value('color', value) == value


@pytest.mark.parametrize('value', [1.5, 2.0, '2', True, [2]])
def test_color_refused(value):
    _refused('color', value)


def test_color_decode_wrong_stored_type():
    assert decode_value('color', 1.5) is None
    assert decode_value('color', '2') is None


@pytest.mark.parametrize('dtype', ['text', 'url', 'path', 'image_link'])
@pytest.mark.parametrize('value', ['abc', '', 'été 🙂', 'a\nb', 'https://x.org/a?b=1', '12'])
def test_text(dtype, value):
    out = encode_value(dtype, value)
    assert out == value and type(out) is str
    assert decode_value(dtype, out) == value


@pytest.mark.parametrize('dtype', ['text', 'url', 'path', 'image_link'])
@pytest.mark.parametrize('value', [12, 1.5, True, b'abc', ['a']])
def test_text_refused(dtype, value):
    _refused(dtype, value)
    assert decode_value(dtype, 12) is None


def test_tag():
    assert encode_value('tag', 5) == 5
    assert decode_value('tag', 5) == 5
    assert decode_value('tag', 0) is None
    assert decode_value('tag', '5') is None
    assert codec.encode_tag_id(7, 'multi_tags') == 7


@pytest.mark.parametrize('value', [0, -1, True, '5', 5.0, [5], [5, 6]])
def test_tag_refused(value):
    _refused('tag', value)
    with pytest.raises(ValueTypeError):
        codec.encode_tag_id(value, 'multi_tags')


@pytest.mark.parametrize('dtype', ['multi_tags', 'weighted_multi_tags', 'box', 'nope', 'sha1'])
def test_dtypes_with_no_value_column(dtype):
    for fn, arg in ((encode_value, [1]), (decode_value, 1)):
        with pytest.raises(ValueError) as e:
            fn(dtype, arg)
        assert not isinstance(e.value, ValueTypeError)


def test_check_value():
    codec.check_value('number', 3)
    with pytest.raises(ValueTypeError):
        codec.check_value('number', '3')


def test_native_types_through_sqlite(tmp_path):
    """Encoded values keep their SQLite type in the STRICT `ANY` column and decode back."""
    cases = [
        ('number', 12, 'integer'), ('number', 1.5, 'real'), ('checkbox', True, 'integer'),
        ('checkbox', False, 'integer'), ('date', '2024-01-10T08:30:00.000Z', 'integer'),
        ('color', 3, 'integer'), ('text', '12', 'text'), ('url', '', 'text'), ('tag', 9, 'integer'),
    ]
    conn = open_data_db(tmp_path / 'data.db')
    with write_transaction(conn) as (cur, seq):
        for pid, (dtype, value, _) in enumerate(cases, 1):
            cur.execute("INSERT INTO instance_values VALUES (?, 1, ?, ?)",
                        (pid, encode_value(dtype, value), seq))
    rows = conn.execute("SELECT property_id, value, typeof(value) FROM instance_values "
                        "ORDER BY property_id").fetchall()
    for (pid, stored, kind), (dtype, value, expected_kind) in zip(rows, cases):
        assert kind == expected_kind, dtype
        assert decode_value(dtype, stored) == value, dtype
    conn.close()


# ---------------------------------------------------------------------------------------------
# dates

def _ms(*parts):
    return calendar.timegm(parts[:6] + (0, 0, 0)) * 1000 + (parts[6] if len(parts) > 6 else 0)


@pytest.mark.parametrize('text', [
    '2024-01-10T08:30:00.000Z', '2023-12-31T23:59:59.999Z', '1970-01-01T00:00:00.000Z',
    '1969-12-31T23:59:59.999Z', '0001-01-01T00:00:00.000Z', '9999-12-31T23:59:59.999Z',
    '2024-02-29T12:00:00.001Z',
])
def test_date_round_trip_byte_for_byte(text):
    assert decode_value('date', encode_value('date', text)) == text


@pytest.mark.parametrize('text, ms, back', [
    ('2024-05-03T14:00:00.000Z', _ms(2024, 5, 3, 14, 0, 0), '2024-05-03T14:00:00.000Z'),
    ('2024-09-01T00:00:00Z', _ms(2024, 9, 1, 0, 0, 0), '2024-09-01T00:00:00.000Z'),
    ('2024-09-01T10:20:30', _ms(2024, 9, 1, 10, 20, 30), '2024-09-01T10:20:30.000Z'),
    ('2024-09-01T10:20:30.250', _ms(2024, 9, 1, 10, 20, 30, 250), '2024-09-01T10:20:30.250Z'),
    ('2024-09-01 10:20:30', _ms(2024, 9, 1, 10, 20, 30), '2024-09-01T10:20:30.000Z'),
    ('2024-09-01 10:20:30.007Z', _ms(2024, 9, 1, 10, 20, 30, 7), '2024-09-01T10:20:30.007Z'),
    ('2024-09-01', _ms(2024, 9, 1, 0, 0, 0), '2024-09-01T00:00:00.000Z'),
    ('1970-01-01', 0, '1970-01-01T00:00:00.000Z'),
    ('1969-12-31T23:59:59.999Z', -1, '1969-12-31T23:59:59.999Z'),
])
def test_date_parse(text, ms, back):
    assert codec.parse_date(text) == ms
    assert encode_value('date', text) == ms
    assert codec.format_date(ms) == back


@pytest.mark.parametrize('text', [
    'not a date', '', '2024', '2024-09', '2024-9-1', '2024-02-30', '2023-02-29', '2024-13-01',
    '2024-00-10', '2024-09-01T25:00:00Z', '2024-06-30T23:59:60Z', '2024-09-01T10:20Z',
    '2024-09-01T10:20', '2024-09-01Z', '2024-09-01T10:20:30+02:00', '2024-09-01T10:20:30+00:00',
    '2024-09-01T10:20:30.250000Z', '2024-09-01T10:20:30.25Z', '2024-09-01T10:20:30.Z',
    '2024-09-01t10:20:30z', ' 2024-09-01', '2024-09-01 ', '0000-01-01', '+275760-09-13T00:00:00.000Z',
    '-000001-01-01T00:00:00.000Z', '２０２４-01-01', '2024-09-01T10:20:30ZZ', '20240901',
])
def test_date_refused(text):
    _refused('date', text)


@pytest.mark.parametrize('value', [1714744800000, 1.5, True, b'2024-01-01'])
def test_date_refused_types(value):
    _refused('date', value)


def test_date_decode():
    assert decode_value('date', 0) == '1970-01-01T00:00:00.000Z'
    assert decode_value('date', 1714744800000.0) is None  # REAL is not a stored date
    assert decode_value('date', '2024-01-01') is None
    assert decode_value('date', 10 ** 18) is None  # beyond year 9999
    assert decode_value('date', -(10 ** 18)) is None


# ---------------------------------------------------------------------------------------------
# image hash

def test_hash_codec():
    blob = codec.hash_from_hex(SHA1_EMPTY)
    assert blob == b'\x01' + hashlib.sha1(b'').digest()
    assert len(blob) == 21
    assert codec.hex_from_hash(blob) == SHA1_EMPTY
    assert codec.hex_from_hash(memoryview(blob)) == SHA1_EMPTY


def test_hash_in_sqlite(tmp_path):
    conn = open_data_db(tmp_path / 'data.db')
    with write_transaction(conn) as (cur, seq):
        cur.execute("INSERT INTO files (kind, hash, size, sequence) VALUES (1, ?, 0, ?)",
                    (codec.hash_from_hex(SHA1_EMPTY), seq))
    stored, hexed = conn.execute("SELECT hash, hex(hash) FROM files").fetchone()
    assert hexed == '01' + SHA1_EMPTY.upper()
    assert codec.hex_from_hash(stored) == SHA1_EMPTY
    conn.close()


@pytest.mark.parametrize('value', [SHA1_EMPTY.upper(), SHA1_EMPTY[:-1], SHA1_EMPTY + '0',
                                   'g' * 40, 'da39 a3ee5e6b4b0d3255bfef95601890afd8070',
                                   SHA1_EMPTY.encode(), None, 0, ''])
def test_hash_refused(value):
    with pytest.raises(ValueTypeError):
        codec.hash_from_hex(value)


@pytest.mark.parametrize('blob', [b'\x02' + bytes(20), bytes(20), b'\x01' + bytes(19),
                                  b'\x01' + bytes(32), SHA1_EMPTY, None])
def test_hash_decode_refused(blob):
    with pytest.raises(ValueError):
        codec.hex_from_hash(blob)


# ---------------------------------------------------------------------------------------------
# coordinates (subimages)

def test_box_dtype_and_region_key_are_gone():
    assert not hasattr(codec, 'BOX') and not hasattr(codec, 'region_key')
    assert not hasattr(codec, 'check_box')
    assert 'box' not in codec.ROW_DTYPES | codec.VALUE_DTYPES


@pytest.mark.parametrize('coords', [(0, 0, 10000, 10000), (5, 5, 5, 5), (1, 2, 3, 4)])
def test_rect_accepted(coords):
    assert codec.check_rect(*coords) == coords   # a zero-area rectangle is not refused by 01
    assert all(type(c) is int for c in codec.check_rect(*coords))


@pytest.mark.parametrize('coords', [(-1, 0, 10, 10), (0, 0, 10001, 10), (11, 0, 10, 10),
                                    (0, 11, 10, 10), (0.0, 0, 10, 10), (True, 0, 10, 10),
                                    ('0', 0, 10, 10), (None, 0, 10, 10)])
def test_rect_refused(coords):
    with pytest.raises(ValueTypeError) as e:
        codec.check_rect(*coords)
    assert e.value.dtype == codec.RECT


# ---------------------------------------------------------------------------------------------
# weighted_multi_tags

def test_weighted_tags_roundtrip():
    rows = codec.encode_weighted_tags([(3, 0.5), [7, 1], (9, 0)])
    assert rows == [(3, 0.5), (7, 1.0), (9, 0.0)]
    assert all(type(w) is float for _t, w in rows)
    assert codec.decode_weighted_tags(rows) == rows
    assert codec.encode_weighted_tags([]) == []
    assert codec.encode_weighted_tags(None) is None
    assert codec.encode_weighted_tags([(1, Fraction(1, 4))]) == [(1, 0.25)]
    codec.check_weighted_tags([(1, 0.3)])


@pytest.mark.parametrize('cell', [
    [(1, 1.5)], [(1, -0.1)], [(1, float('nan'))], [(1, float('inf'))], [(1, True)], [(1, False)],
    [(1, '0.5')], [(1, None)], [(0, 0.5)], [(True, 0.5)], [('1', 0.5)], [(1.0, 0.5)],
    [1], [(1,)], [(1, 0.5, 2)], [(1, 0.5), (1, 0.2)], (1, 0.5), 'x', 3, {1: 0.5},
])
def test_weighted_tags_refused(cell):
    with pytest.raises(ValueTypeError) as e:
        codec.encode_weighted_tags(cell)
    assert e.value.dtype == 'weighted_multi_tags'
    with pytest.raises(ValueTypeError):
        codec.check_weighted_tags(cell)


def test_weight_decode_is_lenient():
    assert codec.decode_weight(0.25) == 0.25 and codec.decode_weight(1) == 1.0
    for stored in (None, 'x', 1.5, -1, b'\x00', float('nan')):
        assert codec.decode_weight(stored) is None
    assert codec.decode_weighted_tags([(1, 0.5), (2, None), (0, 0.5), ('3', 0.1), (4, 2.0)]) == [(1, 0.5)]


@pytest.mark.parametrize('value, rounded', [
    (0.5, 1), (1.5, 2), (2.5, 3), (0.49999999999999994, 0), (9999.5, 10000), (1234.4999, 1234),
    (-0.5, -1), (-1.4, -1), (7, 7), (0, 0), (10000.0, 10000),
])
def test_round_coord(value, rounded):
    assert codec.round_coord(value) == rounded
    assert type(codec.round_coord(value)) is int


@pytest.mark.parametrize('value', [float('nan'), float('inf'), '1', True, None])
def test_round_coord_refused(value):
    with pytest.raises(ValueTypeError):
        codec.round_coord(value)


def test_coord_helpers():
    assert codec.coord_from_fraction(0.1234) == 1234
    assert codec.coord_from_fraction(1 / 3) == 3333
    assert codec.coord_from_fraction(2 / 3) == 6667
    assert codec.coord_from_fraction(0.5) == 5000
    assert codec.coord_from_fraction(1) == 10000
    assert codec.coord_from_pixels(512, 1024) == 5000
    assert codec.coord_from_pixels(1, 3) == 3333
    assert codec.coord_from_pixels(4000, 4000) == 10000
    for bad in ((1, 0), (1, -5), (1, True), ('1', 10)):
        with pytest.raises(ValueTypeError):
            codec.coord_from_pixels(*bad)
    with pytest.raises(ValueTypeError):
        codec.coord_from_fraction('0.5')
