import io
import json
import math
import os
import struct

import pytest

from botocore.model import ServiceModel
from botocore.parsers import (
    BaseCBORParser,
    EventStreamCBORParser,
    ResponseParserError,
    RpcV2CBORParser,
)

IGNORE_CASES = [
    # We ignore all the tag tests since none of them are supported tags in AWS.
    # The majority of these aren't even defined tags in CBOR and just test that we
    # can properly parse the number
    'tag - 0/min',
    'tag - 1/min',
    'tag - 2/min',
    'tag - 4/min',
    'tag - 8/min',
    'tag - 0/max',
    'tag - 1/max',
    'tag - 2/max',
    'tag - 4/max',
    'tag - 8/max',
    # We are expected to drop keys with null values, which is the opposite of the
    # assertion in these two map tests
    'map - {_ null}',
    'map - {null}',
]

TEST_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)))


@pytest.fixture(scope="module")
def parser():
    return RpcV2CBORParser()


def _decode_with_offsets(parser, data):
    return parser._parse_cbor(data)


def _decode_with_stream(parser, data):
    stream = parser.get_peekable_stream_from_bytes(data)
    return parser.parse_data_item(stream)


# The offset-based decoder is what botocore's response parsers use, and the
# stream-based parse_data_item is kept for code that calls it directly.
DECODERS = [
    pytest.param(_decode_with_offsets, id='offsets'),
    pytest.param(_decode_with_stream, id='stream'),
]


def _get_cbor_decoding_success_tests():
    success_test_file_name = os.path.join(
        TEST_DIR, 'decode-success-tests.json'
    )
    success_test_data = json.load(open(success_test_file_name))
    for case in success_test_data:
        if case['description'] in IGNORE_CASES:
            continue
        yield case['description'], case['input'], case['expect']


def _get_cbor_decoding_error_tests():
    error_test_file_name = os.path.join(TEST_DIR, 'decode-error-tests.json')
    error_test_data = json.load(open(error_test_file_name))
    for case in error_test_data:
        yield case['description'], case['input'], case['error']


@pytest.mark.parametrize('decode', DECODERS)
@pytest.mark.parametrize(
    "json_description, input, expect", _get_cbor_decoding_success_tests()
)
def test_cbor_decoding_success(
    json_description, input, expect, parser, decode
):
    parsed = decode(parser, bytes.fromhex(input))
    _assert_expected_value(parsed, expect)


@pytest.mark.parametrize('decode', DECODERS)
@pytest.mark.parametrize(
    "json_description, input, error", _get_cbor_decoding_error_tests()
)
def test_cbor_decoding_error(json_description, input, error, parser, decode):
    with pytest.raises(ResponseParserError):
        decode(parser, bytes.fromhex(input))


def assert_null(actual):
    assert actual is None


def assert_bytestring(actual, value):
    assert actual == bytes(value)


def assert_list(actual, value):
    assert isinstance(actual, list)
    for act_val, exp_val in zip(actual, value):
        _assert_expected_value(act_val, exp_val)


def assert_map(actual, value):
    assert isinstance(actual, dict)
    for key, val in value.items():
        assert key in actual
        _assert_expected_value(actual[key], val)


def assert_tag(actual, value):
    assert actual.tag == value['id']
    assert actual.value == value['value']['uint']


def assert_float(actual, expected_key, value):
    struct_format = '<f' if expected_key == 'float32' else '<d'
    packed_value = struct.pack(
        '<I' if expected_key == 'float32' else '<Q', value
    )
    unpacked_value = struct.unpack(struct_format, packed_value)[0]
    assert actual == unpacked_value


def assert_default(actual, value):
    assert actual == value


ASSERTION_MAP = {
    'null': assert_null,
    'undefined': assert_null,
    'bytestring': assert_bytestring,
    'list': assert_list,
    'map': assert_map,
    'tag': assert_tag,
    'float32': assert_float,
    'float64': assert_float,
}


def _assert_expected_value(actual, expected):
    for expected_key, value in expected.items():
        assertion_func = ASSERTION_MAP.get(expected_key, assert_default)
        if expected_key in ['null']:
            assertion_func(actual)
        elif expected_key in ['float32', 'float64']:
            assertion_func(actual, expected_key, value)
        else:
            assertion_func(actual, value)


@pytest.mark.parametrize(
    'hex_input, expected',
    [
        ('17', 23),
        ('1818', 24),
        ('18ff', 255),
        ('190100', 256),
        ('19ffff', 65535),
        ('1a00010000', 65536),
        ('1affffffff', 4294967295),
        ('1b0000000100000000', 4294967296),
        ('1bffffffffffffffff', 18446744073709551615),
        ('20', -1),
        ('37', -24),
        ('3818', -25),
        ('38ff', -256),
        ('390100', -257),
        ('39ffff', -65536),
        ('3a00010000', -65537),
        ('3affffffff', -4294967296),
        ('3bffffffffffffffff', -18446744073709551616),
    ],
)
def test_integer_argument_widths(hex_input, expected, parser):
    assert parser._parse_cbor(bytes.fromhex(hex_input)) == expected


@pytest.mark.parametrize(
    'length, header',
    [
        (0, '60'),
        (23, '77'),
        (24, '7818'),
        (255, '78ff'),
        (256, '790100'),
        (65535, '79ffff'),
        (65536, '7a00010000'),
    ],
)
def test_text_string_lengths(length, header, parser):
    value = 'a' * length
    data = bytes.fromhex(header) + value.encode('utf-8')
    assert parser._parse_cbor(data) == value


def test_text_string_length_counts_utf8_bytes(parser):
    encoded = ('é' * 12).encode('utf-8')
    assert parser._parse_cbor(b'\x78\x18' + encoded) == 'é' * 12


@pytest.mark.parametrize(
    'hex_input, expected',
    [
        ('5f42010243030405ff', b'\x01\x02\x03\x04\x05'),
        ('7f657374726561646d696e67ff', 'streaming'),
        ('5fff', b''),
        ('7fff', ''),
    ],
)
def test_indefinite_length_strings(hex_input, expected, parser):
    assert parser._parse_cbor(bytes.fromhex(hex_input)) == expected


@pytest.mark.parametrize(
    'hex_input, expected',
    [
        ('9f018202039f0405ffff', [1, [2, 3], [4, 5]]),
        ('bf61610161629f0203ffff', {'a': 1, 'b': [2, 3]}),
        ('9fff', []),
        ('bfff', {}),
        ('9819' + '01' * 25, [1] * 25),
    ],
)
def test_arrays_and_maps(hex_input, expected, parser):
    assert parser._parse_cbor(bytes.fromhex(hex_input)) == expected


@pytest.mark.parametrize(
    'hex_input', ['a1616101', 'b801616101', 'b90001616101', 'ba00000001616101']
)
def test_map_header_widths(hex_input, parser):
    # Map headers wider than the minimum are valid CBOR.
    assert parser._parse_cbor(bytes.fromhex(hex_input)) == {'a': 1}


def test_map_drops_null_values(parser):
    # {"a": 0, "k": null}
    assert parser._parse_cbor(bytes.fromhex('a2616100616bf6')) == {'a': 0}


def test_deeply_nested_lists(parser):
    depth = 200
    data = b'\x81' * depth + b'\x01'
    parsed = parser._parse_cbor(data)
    for _ in range(depth):
        parsed = parsed[0]
    assert parsed == 1


@pytest.mark.parametrize(
    'hex_input, expected',
    [
        ('f4', False),
        ('f5', True),
        ('f6', None),
        ('f7', None),
        ('f93c00', 1.0),
        ('fa47c35000', 100000.0),
        ('fb3ff8000000000000', 1.5),
        ('f97c00', float('inf')),
        ('f9fc00', float('-inf')),
    ],
)
def test_simple_values_and_floats(hex_input, expected, parser):
    actual = parser._parse_cbor(bytes.fromhex(hex_input))
    assert type(actual) is type(expected)
    assert actual == expected


def test_half_precision_nan(parser):
    assert math.isnan(parser._parse_cbor(bytes.fromhex('f97e00')))


@pytest.mark.parametrize(
    'hex_input, epoch_seconds',
    [
        ('c11a514b67b0', 1363896240),
        ('c1fb41d452d9ec200000', 1363896240.5),
        ('c120', -1),
    ],
)
def test_epoch_timestamp_tag(hex_input, epoch_seconds, parser):
    parsed = parser._parse_cbor(bytes.fromhex(hex_input))
    assert parsed.timestamp() == epoch_seconds


@pytest.mark.parametrize(
    'hex_input',
    [
        # Empty input
        '',
        # Truncated integer argument
        '19ff',
        # Text string shorter than its declared length
        '6461',
        # Byte string declaring an extremely large length
        '5bffffffffffffffff',
        # Truncated float
        'fb3ff8',
        # Indefinite-length containers without a break code
        '9f01',
        'bf616101',
        '7f6161',
        # Array declaring more items than are present
        '9bffffffffffffffff01',
        # Reserved additional info values
        '1c',
        '5c',
        # Unsupported simple values
        'f8ff',
        'fc',
        # Unsupported tag
        'c200',
        # Timestamp tag with a non-numeric value
        'c16161',
    ],
)
def test_malformed_input_raises_response_parser_error(hex_input, parser):
    with pytest.raises(ResponseParserError):
        parser._parse_cbor(bytes.fromhex(hex_input))


def test_accepts_bytearray_and_memoryview(parser):
    data = bytes.fromhex('a1616101')
    assert parser._parse_cbor(bytearray(data)) == {'a': 1}
    assert parser._parse_cbor(memoryview(data)) == {'a': 1}


class _ReadOnlyStream:
    """A stream that only supports read(n), like a socket or pipe."""

    def __init__(self, data):
        self._data = io.BytesIO(data)

    def read(self, size):
        return self._data.read(size)


def test_parse_data_item_reads_items_sequentially(parser):
    stream = parser.get_peekable_stream_from_bytes(
        bytes.fromhex('01a1616102' + '6378797a')
    )
    assert parser.parse_data_item(stream) == 1
    assert parser.parse_data_item(stream) == {'a': 2}
    assert parser.parse_data_item(stream) == 'xyz'
    assert stream.read() == b''


def test_parse_data_item_leaves_stream_after_the_item(parser):
    stream = io.BytesIO(bytes.fromhex('a1616101ff00'))
    assert parser.parse_data_item(stream) == {'a': 1}
    assert stream.read() == b'\xff\x00'


def test_parse_data_item_reads_definite_lengths_from_non_seekable_stream(
    parser,
):
    stream = _ReadOnlyStream(bytes.fromhex('a2616101616282020360') + b'rest')
    assert parser.parse_data_item(stream) == {'a': 1, 'b': [2, 3]}
    assert parser.parse_data_item(stream) == ''
    assert stream.read(4) == b'rest'


def _cbor_service_model():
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
                    'output': {'shape': 'OutputShape'},
                }
            },
            'shapes': {
                'OutputShape': {
                    'type': 'structure',
                    'members': {
                        'Name': {'shape': 'StringShape'},
                        'Count': {'shape': 'IntegerShape'},
                    },
                },
                'StringShape': {'type': 'string'},
                'IntegerShape': {'type': 'integer'},
            },
        }
    )


def test_response_parsing_does_not_use_stream_decoder(monkeypatch):
    def fail(*args, **kwargs):
        raise AssertionError('stream decoder used')

    monkeypatch.setattr(BaseCBORParser, 'parse_data_item', fail)
    monkeypatch.setattr(BaseCBORParser, 'get_peekable_stream_from_bytes', fail)
    output_shape = (
        _cbor_service_model().operation_model('TestOperation').output_shape
    )
    response = {
        'status_code': 200,
        'headers': {'smithy-protocol': 'rpc-v2-cbor'},
        'body': b'\xa2\x64Name\x63abc\x65Count\x07',
    }
    parsed = RpcV2CBORParser().parse(response, output_shape)
    assert parsed['Name'] == 'abc'
    assert parsed['Count'] == 7
    # Event stream payloads go through the same decoder.
    payload = EventStreamCBORParser()._initial_body_parse(response['body'])
    assert payload == {'Name': 'abc', 'Count': 7}
