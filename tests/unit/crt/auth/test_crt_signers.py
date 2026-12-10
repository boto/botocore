import pytest

import botocore
from botocore.awsrequest import AWSRequest
from botocore.compat import HAS_CRT
from botocore.credentials import Credentials
from botocore.exceptions import UnseekableStreamError
from tests import requires_crt
from tests.unit.auth.test_signers import (
    TestS3SigV4Auth,
    TestSigV4Presign,
    TestSigV4Resign,
)


class UnseekableStream:
    def read(self, amt=-1):
        return b''


def _unseekable_request(url):
    request = AWSRequest(method='PUT', url=url, data=UnseekableStream())
    request.context['payload_signing_enabled'] = False
    return request


def _create_signer(auth_type):
    auth_class = botocore.crt.auth.CRT_AUTH_TYPE_MAPS[auth_type]
    credentials = Credentials('access_key', 'secret_key')
    return auth_class(credentials, 'service', 'us-east-1')


@requires_crt()
@pytest.mark.parametrize('auth_type', ['v4', 'v4a'])
def test_unseekable_payload_raises_error_when_hashed(auth_type):
    request = _unseekable_request('http://amazonaws.com')
    with pytest.raises(UnseekableStreamError):
        _create_signer(auth_type).add_auth(request)


@requires_crt()
@pytest.mark.parametrize('auth_type', ['v4', 'v4a'])
def test_unseekable_payload_not_read_when_unsigned(auth_type):
    request = _unseekable_request('https://amazonaws.com')
    _create_signer(auth_type).add_auth(request)
    assert 'Authorization' in request.headers


@requires_crt()
def test_crt_supported_auth_types_list():
    # The list CRT_SUPPORTED_AUTH_TYPES is available even when awscrt is not
    # installed. Its entries must always match the keys of the
    # CRT_AUTH_TYPE_MAPS dict which is only available when CRT is installed.
    with_crt_list = set(botocore.crt.CRT_SUPPORTED_AUTH_TYPES)
    without_crt_list = set(botocore.crt.auth.CRT_AUTH_TYPE_MAPS.keys())
    assert with_crt_list == without_crt_list


@requires_crt()
class TestCrtS3SigV4Auth(TestS3SigV4Auth):
    # Repeat TestS3SigV4Auth tests, but using CRT signer
    if HAS_CRT:
        AuthClass = botocore.crt.auth.CrtS3SigV4Auth


@requires_crt()
class TestCrtSigV4Resign(TestSigV4Resign):
    # Run same tests against CRT auth
    if HAS_CRT:
        AuthClass = botocore.crt.auth.CrtSigV4Auth


@requires_crt()
class TestCrtSigV4Presign(TestSigV4Presign):
    # Run same tests against CRT auth
    if HAS_CRT:
        AuthClass = botocore.crt.auth.CrtSigV4QueryAuth
