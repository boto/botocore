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
from tests.functional.docs import BaseDocsFunctionalTest


class TestRdsDocs(BaseDocsFunctionalTest):
    def test_copy_db_snapshot_source_region_documents_presigned_url_behavior(
        self,
    ):
        docs = self.get_parameter_documentation_from_service(
            'rds', 'copy_db_snapshot', 'SourceRegion'
        ).decode('utf-8')
        param_docs = docs.split(':rtype:')[0]
        self.assertIn('PreSignedUrl', param_docs)
        self.assertIn('encrypted DB snapshot', param_docs)
        self.assertIn('not sent to the RDS API', param_docs)
