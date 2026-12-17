"""Find a region where the model is available, then make one tiny paid call to prove it.

    uv run python scripts/check_bedrock.py

Mumbai is tried first, then N. Virginia. Nothing is changed in your account.
"""

from __future__ import annotations

import sys

import boto3
from botocore.exceptions import ClientError, NoCredentialsError

REGIONS = ("ap-south-1", "us-east-1")
MODEL = "anthropic.claude-sonnet-5-5"


def find_profile(region: str) -> str | None:
    """Return the model's inference profile id in this region, preferring the global one."""
    client = boto3.client("bedrock", region_name=region)
    pages = client.get_paginator("list_inference_profiles").paginate(typeEquals="SYSTEM_DEFINED")
    found = {
        str(profile["inferenceProfileId"])
        for page in pages
        for profile in page["inferenceProfileSummaries"]
        if profile["inferenceProfileId"].endswith(MODEL)
    }
    return min(found, key=lambda name: (not name.startswith("global."), name), default=None)


def can_call(region: str, model_id: str) -> bool:
    client = boto3.client("bedrock-runtime", region_name=region)
    try:
        response = client.converse(
            modelId=model_id,
            messages=[{"role": "user", "content": [{"text": "Reply with the word ready."}]}],
            inferenceConfig={"maxTokens": 200},
            additionalModelRequestFields={"output_config": {"effort": "low"}},
        )
    except ClientError as error:
        print(f"{region}: {model_id} is listed but the call failed: {error}")
        return False
    print(f"{region}: {model_id} answered, usage {response['usage']}")
    return True


def main() -> int:
    for region in REGIONS:
        try:
            model_id = find_profile(region)
        except NoCredentialsError:
            print("No AWS credentials found. Run `aws configure` first.")
            return 1
        except ClientError as error:
            print(f"{region}: couldn't list models: {error}")
            continue
        if model_id is None:
            print(f"{region}: no inference profile for {MODEL}")
        elif can_call(region, model_id):
            print(f"\nUse:\nBEDROCK_REGION={region}\nBEDROCK_MODEL_ID={model_id}")
            return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
