import gc
import io
import struct
import weakref
from concurrent.futures import ThreadPoolExecutor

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
    'character, count, expected_header',
    [
        ('a', 0, '60'),
        ('a', 23, '77'),
        ('a', 24, '7818'),
        ('a', 255, '78ff'),
        ('a', 256, '790100'),
        ('a', 65535, '79ffff'),
        ('a', 65536, '7a00010000'),
        # The length counts UTF-8 bytes, not characters.
        ('é', 12, '7818'),
    ],
)
def test_string_encoding(character, count, expected_header):
    value = character * count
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


def _structure_with_members(count):
    return {
        'type': 'structure',
        'members': {
            f'M{i:03d}': {'shape': 'IntegerShape'} for i in range(count)
        },
    }


@pytest.mark.parametrize(
    'member_count, none_count, expected_header',
    [
        # Every key has a value, so the header is minimal.
        (3, 0, 'a3'),
        (24, 0, 'b818'),
        # Fewer than 24 keys in the input: the count is patched in place.
        (3, 1, 'a2'),
        (23, 23, 'a0'),
        # 24 or more keys: the header keeps the width reserved for the
        # input's key count, which can be wider than the minimum.
        (24, 1, 'b817'),
        (30, 30, 'b800'),
        (255, 255, 'b800'),
        (256, 255, 'b90001'),
        (256, 256, 'b90000'),
    ],
)
def test_structure_map_header_with_none_values(
    member_count, none_count, expected_header
):
    value = {
        f'M{i:03d}': None if i < none_count else 1 for i in range(member_count)
    }
    encoded = _serialize_value(
        _structure_with_members(member_count),
        value,
        extra_shapes={'IntegerShape': {'type': 'integer'}},
    )
    expected_entries = b''.join(
        b'\x64' + f'M{i:03d}'.encode() + b'\x01'
        for i in range(none_count, member_count)
    )
    assert encoded == bytes.fromhex(expected_header) + expected_entries


def _attribute_value_shapes():
    return {
        'AttributeValue': {
            'type': 'structure',
            'members': {
                'S': {'shape': 'StringShape'},
                'M': {'shape': 'AttributeMap'},
            },
        },
        'AttributeMap': {
            'type': 'map',
            'key': {'shape': 'StringShape'},
            'value': {'shape': 'AttributeValue'},
        },
        'StringShape': {'type': 'string'},
    }


def test_recursive_structure_serializes_every_level():
    value = {'M': {'a': {'M': {'b': {'S': 'x'}}}}}
    encoded = _serialize_value(
        {
            'type': 'map',
            'key': {'shape': 'StringShape'},
            'value': {'shape': 'AttributeValue'},
        },
        {'top': value},
        extra_shapes=_attribute_value_shapes(),
    )
    assert encoded == (
        b'\xa1\x63top\xa1\x61M\xa1\x61a\xa1\x61M\xa1\x61b\xa1\x61S\x61x'
    )


def test_members_added_to_structure_on_later_requests():
    service_model = _build_service_model(
        {
            'type': 'structure',
            'members': {
                'First': {'shape': 'StringShape'},
                'Second': {'shape': 'StringShape', 'locationName': 'wire'},
            },
        },
        extra_shapes={'StringShape': {'type': 'string'}},
    )
    serializer = serialize.create_serializer(
        'smithy-rpc-v2-cbor', include_validation=False
    )
    first = _serialize_body(
        service_model, {'Value': {'First': 'a'}}, serializer
    )
    second = _serialize_body(
        service_model, {'Value': {'First': 'a', 'Second': 'b'}}, serializer
    )
    assert first == b'\xa1\x65Value\xa1\x65First\x61a'
    assert second == b'\xa1\x65Value\xa2\x65First\x61a\x64wire\x61b'


def test_separate_service_models_do_not_share_wire_names():
    serializer = serialize.create_serializer(
        'smithy-rpc-v2-cbor', include_validation=False
    )
    bodies = []
    for wire_name in ('one', 'two'):
        service_model = _build_service_model(
            {
                'type': 'structure',
                'members': {
                    'Name': {'shape': 'StringShape', 'locationName': wire_name}
                },
            },
            extra_shapes={'StringShape': {'type': 'string'}},
        )
        bodies.append(
            _serialize_body(
                service_model, {'Value': {'Name': 'a'}}, serializer
            )
        )
    assert bodies == [
        b'\xa1\x65Value\xa1\x63one\x61a',
        b'\xa1\x65Value\xa1\x63two\x61a',
    ]


def _attribute_map_model():
    return _build_service_model(
        {
            'type': 'map',
            'key': {'shape': 'StringShape'},
            'value': {'shape': 'AttributeValue'},
        },
        extra_shapes=_attribute_value_shapes(),
    )


def _nested_attribute_value(depth):
    value = {'S': 'x'}
    for _ in range(depth):
        value = {'M': {'k': value}}
    return {'top': value}


@pytest.mark.parametrize('depth', [1, 8])
def test_recursive_shapes_share_one_structure_plan(depth):
    # Plans are cached per model definition, so the number of plans
    # depends on the structures in the model, not on nesting depth.
    service_model = _attribute_map_model()
    _serialize_body(service_model, {'Value': _nested_attribute_value(depth)})
    plans = vars(service_model._shape_resolver)['_cbor_structure_plans']
    # One plan for the input structure and one for AttributeValue.
    assert len(plans) == 2


def test_structure_plans_are_released_with_the_service_model():
    serializer = serialize.create_serializer(
        'smithy-rpc-v2-cbor', include_validation=False
    )
    service_model = _attribute_map_model()
    _serialize_body(
        service_model, {'Value': _nested_attribute_value(3)}, serializer
    )
    resolver_ref = weakref.ref(service_model._shape_resolver)
    del service_model
    gc.collect()
    assert resolver_ref() is None


def test_concurrent_serialization_produces_consistent_output():
    service_model = _build_service_model(
        {
            'type': 'map',
            'key': {'shape': 'StringShape'},
            'value': {'shape': 'AttributeValue'},
        },
        extra_shapes=_attribute_value_shapes(),
    )
    serializer = serialize.create_serializer(
        'smithy-rpc-v2-cbor', include_validation=False
    )
    params = {
        'Value': {f'k{i}': {'M': {'n': {'S': str(i)}}} for i in range(50)}
    }
    expected = _serialize_body(
        _build_service_model(
            {
                'type': 'map',
                'key': {'shape': 'StringShape'},
                'value': {'shape': 'AttributeValue'},
            },
            extra_shapes=_attribute_value_shapes(),
        ),
        params,
    )
    with ThreadPoolExecutor(max_workers=8) as executor:
        results = list(
            executor.map(
                lambda _: _serialize_body(service_model, params, serializer),
                range(64),
            )
        )
    assert all(result == expected for result in results)
