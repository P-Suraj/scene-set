from __future__ import annotations

from collections.abc import Iterator

import boto3
import pytest
from moto import mock_aws

from scene_set.store import PlanStore


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Iterator[PlanStore]:
    for name in ("AWS_ACCESS_KEY_ID", "AWS_SECRET_ACCESS_KEY", "AWS_SESSION_TOKEN"):
        monkeypatch.setenv(name, "testing")
    with mock_aws():
        table = boto3.resource("dynamodb", region_name="ap-south-1").create_table(
            TableName="scene-set-test",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
        )
        yield PlanStore(table)
