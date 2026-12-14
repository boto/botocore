# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
#
# Licensed under the Apache License, Version 2.0 (the "License"). You
# may not use this file except in compliance with the License. A copy of
# the License is located at
#
# http://aws.amazon.com/apache2.0/
#
# or in the "license" file accompanying this file. This file is
# distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR CONDITIONS OF
# ANY KIND, either express or implied. See the License for the specific
# language governing permissions and limitations under the License.
from botocore.auth import UNSIGNED_PAYLOAD, SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.credentials import Credentials
from botocore.exceptions import UnseekableStreamError
from tests import BaseSessionTest, ClientHTTPStubber


class UnseekableStream:
    def __init__(self, data):
        self._data = data

    def read(self, amt=-1):
        data, self._data = self._data, b''
        return data


def _to_str(value):
    if isinstance(value, bytes):
        return value.decode('utf-8')
    return value


class TestUnsignedBodyOperations(BaseSessionTest):
    def setUp(self):
        super().setUp()
        self.region = 'us-east-1'
        self.credentials = Credentials('access_key', 'secret_key')

    def _send_put_object(self, endpoint_url, body):
        client = self.session.create_client(
            'mediastore-data',
            self.region,
            endpoint_url=endpoint_url,
            aws_access_key_id=self.credentials.access_key,
            aws_secret_access_key=self.credentials.secret_key,
        )
        with ClientHTTPStubber(client) as http_stubber:
            http_stubber.add_response(body=b'{}')
            client.put_object(Body=body, Path='/folder/file.txt')
        return http_stubber.requests[0]

    def _signature_matches(self, request, body):
        headers = {k: _to_str(v) for k, v in request.headers.items()}
        authorization = headers['Authorization']
        signature = authorization.split('Signature=')[1]
        signed_headers = (
            authorization.split('SignedHeaders=')[1].split(',')[0].split(';')
        )
        signed = {
            k: v for k, v in headers.items() if k.lower() in signed_headers
        }
        verify_request = AWSRequest(
            method=request.method, url=request.url, headers=signed, data=body
        )
        verify_request.context['timestamp'] = headers['X-Amz-Date']
        signer = SigV4Auth(self.credentials, 'mediastore', self.region)
        canonical_request = signer.canonical_request(verify_request)
        string_to_sign = signer.string_to_sign(
            verify_request, canonical_request
        )
        return signer.signature(string_to_sign, verify_request) == signature

    def test_payload_signed_over_http(self):
        body = b'original body'
        request = self._send_put_object(
            'http://data.mediastore.us-east-1.amazonaws.com', body
        )
        self.assertNotEqual(
            _to_str(request.headers.get('X-Amz-Content-SHA256')),
            UNSIGNED_PAYLOAD,
        )
        self.assertTrue(self._signature_matches(request, body))
        self.assertFalse(self._signature_matches(request, b'modified body'))

    def test_unsigned_payload_over_https(self):
        request = self._send_put_object(
            'https://data.mediastore.us-east-1.amazonaws.com', b'body'
        )
        self.assertEqual(
            _to_str(request.headers['X-Amz-Content-SHA256']), UNSIGNED_PAYLOAD
        )

    def test_unseekable_payload_over_http_raises_error(self):
        with self.assertRaises(UnseekableStreamError):
            self._send_put_object(
                'http://data.mediastore.us-east-1.amazonaws.com',
                UnseekableStream(b'body'),
            )

    def test_unseekable_payload_unsigned_over_https(self):
        request = self._send_put_object(
            'https://data.mediastore.us-east-1.amazonaws.com',
            UnseekableStream(b'body'),
        )
        self.assertEqual(
            _to_str(request.headers['X-Amz-Content-SHA256']), UNSIGNED_PAYLOAD
        )
