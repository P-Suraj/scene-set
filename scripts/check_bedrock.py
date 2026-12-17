"""Find a model this account can use, proving it with one tiny paid call per model tried.

    uv run python scripts/check_bedrock.py

Amazon Nova is tried before Claude, and Mumbai before N. Virginia. It stops at the first model
that works. Nothing is changed in your account.
"""

from __future__ import annotations

import sys

import boto3
from botocore.exceptions import ClientError, NoCredentialsError

REGIONS = ("ap-south-1", "us-east-1")
MODELS = ("amazon.nova-pro-v1:0", "amazon.nova-lite-v1:0", "anthropic.claude-sonnet-5-5")


def list_profiles(region: str) -> list[str]:
    """Ids of the cross-region inference profiles that can be called from this region."""
    client = boto3.client("bedrock", region_name=region)
    pages = client.get_paginator("list_inference_profiles").paginate(typeEquals="SYSTEM_DEFINED")
    return [
        str(profile["inferenceProfileId"])
        for page in pages
        for profile in page["inferenceProfileSummaries"]
    ]


def choose_profile(model: str, profiles: list[str]) -> str | None:
    """The profile for a model, preferring the global one where there is a choice."""
    matching = [profile for profile in profiles if profile.split(".", 1)[1] == model]
    return min(matching, key=lambda name: (not name.startswith("global."), name), default=None)


def can_call(region: str, model_id: str) -> bool:
    client = boto3.client("bedrock-runtime", region_name=region)
    try:
        response = client.converse(
            modelId=model_id,
            messages=[{"role": "user", "content": [{"text": "Reply with the word ready."}]}],
            inferenceConfig={"maxTokens": 200},
        )
    except ClientError as error:
        print(f"{region}: {model_id} is listed, but calling it failed: {error}")
        return False
    usage = response["usage"]
    print(f"{region}: {model_id} works ({usage['inputTokens']} in, {usage['outputTokens']} out)")
    return True


def main() -> int:
    for region in REGIONS:
        try:
            profiles = list_profiles(region)
        except NoCredentialsError:
            print("No AWS credentials found. Run `aws configure` first.")
            return 1
        except ClientError as error:
            print(f"{region}: couldn't list models: {error}")
            continue
        for model in MODELS:
            model_id = choose_profile(model, profiles)
            if model_id is None:
                print(f"{region}: no inference profile for {model}")
            elif can_call(region, model_id):
                print(f"\nUse:\nBEDROCK_REGION={region}\nMODEL_ID={model_id}")
                return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
