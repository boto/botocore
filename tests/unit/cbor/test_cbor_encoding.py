import io
import struct

import pytest

from botocore import serialize
from botocore.model import ServiceModel


def _build_service_model(value_shape, extra_shapes=None):
    shapes = {
        'InputShape': {
            'type': 'structure',
            'members': {'Value': {'shape': 'ValueShape'}},
        },
        'ValueShape': value_shape,
    }
    shapes.update(extra_shapes or {})
    return ServiceModel(
        {
            'metadata': {
                'protocol': 'smithy-rpc-v2-cbor',
                'apiVersion': '2014-01-01',
                'serviceId': 'MyService',
                'targetPrefix': 'sampleservice',
            },
            'operations': {
                'TestOperation': {
                    'name': 'TestOperation',
                    'input': {'shape': 'InputShape'},
                }
            },
            'shapes': shapes,
        }
    )


def _serialize_body(service_model, params, serializer=None):
    if serializer is None:
        serializer = serialize.create_serializer(
            'smithy-rpc-v2-cbor', include_validation=False
        )
    request = serializer.serialize_to_request(
        params, service_model.operation_model('TestOperation')
    )
    return bytes(request['body'])


def _serialize_value(value_shape, value, extra_shapes=None):
    service_model = _build_service_model(value_shape, extra_shapes)
    body = _serialize_body(service_model, {'Value': value})
    # Strip the one-member map header and the "Value" key.
    prefix = b'\xa1\x65Value'
    assert body.startswith(prefix)
    return body[len(prefix) :]


@pytest.mark.parametrize(
    'value, expected',
    [
        (0, '00'),
        (23, '17'),
        (24, '1818'),
        (255, '18ff'),
        (256, '190100'),
        (65535, '19ffff'),
        (65536, '1a00010000'),
        (4294967295, '1affffffff'),
        (4294967296, '1b0000000100000000'),
        (18446744073709551615, '1bffffffffffffffff'),
        (-1, '20'),
        (-24, '37'),
        (-25, '3818'),
        (-256, '38ff'),
        (-257, '390100'),
        (-65536, '39ffff'),
        (-65537, '3a00010000'),
        (-4294967296, '3affffffff'),
        (-4294967297, '3b0000000100000000'),
        (-18446744073709551616, '3bffffffffffffffff'),
    ],
)
def test_integer_encoding(value, expected):
    assert _serialize_value({'type': 'long'}, value).hex() == expected


@pytest.mark.parametrize('value', [2**64, -(2**64) - 1])
def test_integer_outside_cbor_range_raises(value):
    with pytest.raises(OverflowError):
        _serialize_value({'type': 'long'}, value)


@pytest.mark.parametrize(
    'value, expected_header',
    [
        ('', '60'),
        ('a' * 23, '77'),
        ('a' * 24, '7818'),
        ('a' * 255, '78ff'),
        ('a' * 256, '790100'),
        ('a' * 65535, '79ffff'),
        ('a' * 65536, '7a00010000'),
        # The length counts UTF-8 bytes, not characters.
        ('é' * 12, '7818'),
    ],
)
def test_string_encoding(value, expected_header):
    encoded = _serialize_value({'type': 'string'}, value)
    assert encoded == bytes.fromhex(expected_header) + value.encode('utf-8')


@pytest.mark.parametrize(
    'value',
    [
        b'\x00\x01\x02',
        bytearray(b'\x00\x01\x02'),
        '\x00\x01\x02',
        io.BytesIO(b'\x00\x01\x02'),
    ],
)
def test_blob_encoding_accepts_bytes_str_and_file_like(value):
    encoded = _serialize_value({'type': 'blob'}, value)
    assert encoded == b'\x43\x00\x01\x02'


class _IntIterableReader:
    def read(self):
        return [0, 1, 2]


def test_blob_accepts_reader_returning_iterable_of_ints():
    encoded = _serialize_value({'type': 'blob'}, _IntIterableReader())
    assert encoded == b'\x43\x00\x01\x02'


def test_blob_length_header_uses_following_bytes():
    value = b'\xff' * 300
    encoded = _serialize_value({'type': 'blob'}, value)
    assert encoded == b'\x59\x01\x2c' + value


@pytest.mark.parametrize('value, expected', [(True, 'f5'), (False, 'f4')])
def test_boolean_encoding(value, expected):
    assert _serialize_value({'type': 'boolean'}, value).hex() == expected


@pytest.mark.parametrize(
    'value, expected',
    [
        (1.5, 'fb' + struct.pack('>d', 1.5).hex()),
        (float('inf'), 'f97c00'),
        (float('-inf'), 'f9fc00'),
        (float('nan'), 'f97e00'),
    ],
)
def test_double_encoding(value, expected):
    assert _serialize_value({'type': 'double'}, value).hex() == expected


def test_float_encoding():
    encoded = _serialize_value({'type': 'float'}, 1.5)
    assert encoded == b'\xfa' + struct.pack('>f', 1.5)


@pytest.mark.parametrize(
    'length, expected_header',
    [(0, '80'), (23, '97'), (24, '9818'), (255, '98ff'), (256, '990100')],
)
def test_list_encoding(length, expected_header):
    encoded = _serialize_value(
        {'type': 'list', 'member': {'shape': 'IntegerShape'}},
        [1] * length,
        extra_shapes={'IntegerShape': {'type': 'integer'}},
    )
    assert encoded.hex() == expected_header + '01' * length


@pytest.mark.parametrize(
    'length, expected_header', [(0, 'a0'), (23, 'b7'), (24, 'b818')]
)
def test_map_encoding(length, expected_header):
    value = {f'k{i:02d}': i for i in range(length)}
    encoded = _serialize_value(
        {
            'type': 'map',
            'key': {'shape': 'StringShape'},
            'value': {'shape': 'IntegerShape'},
        },
        value,
        extra_shapes={
            'StringShape': {'type': 'string'},
            'IntegerShape': {'type': 'integer'},
        },
    )
    expected_entries = ''.join(
        '63' + key.encode('utf-8').hex() + f'{i:02x}'
        for i, key in enumerate(value)
    )
    assert encoded.hex() == expected_header + expected_entries


def test_structure_omits_none_members_and_uses_wire_names():
    encoded = _serialize_value(
        {
            'type': 'structure',
            'members': {
                'First': {'shape': 'StringShape'},
                'Second': {'shape': 'StringShape', 'locationName': 'wire'},
                'Third': {'shape': 'StringShape'},
            },
        },
        {'First': 'a', 'Second': 'b', 'Third': None},
        extra_shapes={'StringShape': {'type': 'string'}},
    )
    assert encoded == b'\xa2\x65First\x61a\x64wire\x61b'


def test_nested_structures():
    encoded = _serialize_value(
        {
            'type': 'structure',
            'members': {'Inner': {'shape': 'InnerShape'}},
        },
        {'Inner': {'Count': 2, 'Flag': True}},
        extra_shapes={
            'InnerShape': {
                'type': 'structure',
                'members': {
                    'Count': {'shape': 'IntegerShape'},
                    'Flag': {'shape': 'BooleanShape'},
                },
            },
            'IntegerShape': {'type': 'integer'},
            'BooleanShape': {'type': 'boolean'},
        },
    )
    assert encoded == b'\xa1\x65Inner\xa2\x65Count\x02\x64Flag\xf5'


def test_serializer_reused_across_requests_and_types():
    service_model = _build_service_model(
        {
            'type': 'structure',
            'members': {
                'Name': {'shape': 'StringShape'},
                'Tags': {'shape': 'TagList'},
            },
        },
        extra_shapes={
            'StringShape': {'type': 'string'},
            'TagList': {'type': 'list', 'member': {'shape': 'StringShape'}},
        },
    )
    serializer = serialize.create_serializer(
        'smithy-rpc-v2-cbor', include_validation=False
    )
    first = _serialize_body(
        service_model, {'Value': {'Name': 'a'}}, serializer
    )
    second = _serialize_body(
        service_model, {'Value': {'Tags': ['x', 'y']}}, serializer
    )
    assert first == b'\xa1\x65Value\xa1\x64Name\x61a'
    assert second == b'\xa1\x65Value\xa1\x64Tags\x82\x61x\x61y'
