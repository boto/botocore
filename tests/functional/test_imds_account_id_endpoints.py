# Copyright 2026 Amazon.com, Inc. or its affiliates. All Rights Reserved.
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
import json
from unittest import mock

import pytest

from botocore.awsrequest import AWSResponse
from botocore.credentials import CredentialResolver, InstanceMetadataProvider
from botocore.utils import InstanceMetadataFetcher
from tests import ClientHTTPStubber, RawResponse, create_session

_CREDENTIALS = {
    'AccessKeyId': 'IMDS_AKID',
    'SecretAccessKey': 'IMDS_SECRET',
    'Token': 'IMDS_TOKEN',
    'Expiration': '2999-01-01T00:00:00Z',
}


class _FakeIMDS:
    """Answers the token PUT, role name GET, and credentials GET in order."""

    def __init__(self, credentials):
        bodies = [b'token', b'imds-role', json.dumps(credentials).encode()]
        self._responses = [
            AWSResponse('http://169.254.169.254/', 200, {}, RawResponse(body))
            for body in bodies
        ]
        self.requests = []

    def send(self, request):
        self.requests.append(request)
        return self._responses.pop(0)


@pytest.fixture(autouse=True)
def isolated_environment():
    # Keep the machine's environment and config file out of the test.
    with mock.patch('os.environ', {'AWS_CONFIG_FILE': 'no-exist-foo'}):
        yield


@pytest.mark.parametrize(
    'imds_credentials, expected_host',
    [
        (
            {**_CREDENTIALS, 'AccountId': '123456789012'},
            '123456789012.ddb.us-east-1.amazonaws.com',
        ),
        (_CREDENTIALS, 'dynamodb.us-east-1.amazonaws.com'),
    ],
    ids=['with_account_id', 'without_account_id'],
)
def test_imds_account_id_selects_the_dynamodb_endpoint(
    imds_credentials, expected_host
):
    imds = _FakeIMDS(imds_credentials)
    fetcher = InstanceMetadataFetcher()
    session = create_session()
    session.register_component(
        'credential_provider',
        CredentialResolver([InstanceMetadataProvider(fetcher)]),
    )

    with mock.patch.object(fetcher._session, 'send', side_effect=imds.send):
        client = session.create_client('dynamodb', region_name='us-east-1')
        with ClientHTTPStubber(client) as dynamodb:
            dynamodb.add_response(body=b'{"TableNames": []}')
            client.list_tables()

    assert dynamodb.requests[0].url == f'https://{expected_host}/'
    assert imds.requests[-1].headers['X-amzn-extended'] == '1'
