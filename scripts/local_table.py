"""An in-memory DynamoDB table for the simulators."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

import boto3
from moto import mock_aws
from moto.core.config import DefaultConfig

from scene_set.store import PlanStore


@contextmanager
def local_store(allow_bedrock: bool = False) -> Iterator[PlanStore]:
    """Yield a store that never touches AWS. Optionally let real Bedrock calls through."""
    passthrough = [r"https://bedrock-runtime\."] if allow_bedrock else []
    config: DefaultConfig = {
        "core": {
            "mock_credentials": not allow_bedrock,
            "passthrough": {"urls": passthrough},
        }
    }
    with mock_aws(config=config):
        # Fake keys, so this table could not reach a real account even without the mock.
        table = boto3.resource(
            "dynamodb",
            region_name="ap-south-1",
            aws_access_key_id="simulated",
            aws_secret_access_key="simulated",
        ).create_table(
            TableName="scene-set-sim",
            BillingMode="PAY_PER_REQUEST",
            AttributeDefinitions=[
                {"AttributeName": key, "AttributeType": "S"} for key in ("PK", "SK")
            ],
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
        )
        yield PlanStore(table)
