# Scene Set

Getting friends to agree on a Christmas or New Year plan is tiring: people are busy, reply
late or say "maybe", and one person ends up chasing everyone. Scene Set is a WhatsApp agent
that does the chasing. It asks each friend what works, nudges the slow ones, picks the date
and reopens the plan if someone important drops out.

Built for WeMakeDevs Winter Hacks (Bharat Builds Tour with AWS), December 2026.

## Language goes through a provider; deterministic code makes the decisions

- A provider reads messy replies ("can't do sat, sun maybe after 7", "30 ko office hai, 1st
  pakka") and turns them into structured availability through tools. It also writes the chat
  replies. There are two providers with the same interface, chosen by `MODEL_PROVIDER`:
  - **`rules`** (the deployed default) uses no model. It parses days and dates,
    yes/no/maybe, "only after 7:30" conditions, "stop" and light Hinglish, and replies from
    templates. Code is in [`src/scene_set/agent/rules.py`](src/scene_set/agent/rules.py).
  - **`bedrock`** runs a Strands agent on Amazon Bedrock (Amazon Nova by default). It is
    implemented and tested with a scripted model, but it can't run on my free-plan AWS
    account: an account restriction makes every Bedrock model return "Operation not allowed".
- Scoring, quorum, locking, reopening and nudge timing are pure functions in
  [`src/scene_set/logic.py`](src/scene_set/logic.py) with unit tests. The agent can ask for a
  decision, but it can't override one.

## Status

| Milestone | State |
|---|---|
| 1. Decision logic, DynamoDB store, local simulator | Done |
| 2. Strands agent on Amazon Bedrock | Implemented and tested with a scripted model; blocked by an account restriction on my free-plan AWS account |
| 2b. Rules provider (no model) | Done; passes the same chat scenario |
| 3. WhatsApp webhook, SQS FIFO queue and worker | Deployed to ap-south-1 and verified end to end with signed test payloads. Not yet connected to a real WhatsApp number |
| 4. Scheduled sweep: nudges and locking at the deadline | Deployed and running every 5 minutes; nudge and deadline behaviour verified by tests |
| 5. Broadcasts and dropouts | Done (calendar files left out to keep it simple) |

## How it runs on AWS

```
WhatsApp -> Lambda Function URL (webhook) -> SQS FIFO -> worker Lambda -> provider + DynamoDB
                                                                      -> WhatsApp Cloud API
           (provider: rules, deployed; or a Strands agent on Bedrock)
EventBridge Scheduler (every 5 min) -> sweeper Lambda -> nudges, deadline locks
```

The webhook checks Meta's signature, drops redelivered messages and queues the rest, so
WhatsApp gets its 200 straight away. The queue keeps each sender's messages in order and
retries failed turns, then moves them to a dead-letter queue after three failed attempts.

Everything above is deployed as one SAM stack ([`template.yaml`](template.yaml)). Secrets
live in SSM Parameter Store. [`docs/deployment-status.md`](docs/deployment-status.md) lists
exactly what has been verified, and the writeup is in [`docs/writeup.md`](docs/writeup.md).

## Run it locally

You need [uv](https://docs.astral.sh/uv/). No AWS account is needed for these commands.

```sh
uv sync
uv run python scripts/simulate.py          # a full plan with five scripted friends
uv run python scripts/simulate.py --rules  # the eleven-message chat scenario, rules provider
uv run pytest
uv run ruff check .
uv run mypy
```

To use the Bedrock provider, set up AWS credentials with Bedrock access:

```sh
uv run python scripts/check_bedrock.py      # finds a working region, makes one tiny call
uv run python scripts/simulate.py --live    # eleven chat turns, in-memory database
```

The live run costs real money, so it is short, and it prints the tokens used.

The default model is Amazon Nova Pro, called from Mumbai through the Asia Pacific
cross-region profile. Set `MODEL_ID` to use another one, such as `apac.amazon.nova-lite-v1:0`
or `global.anthropic.claude-sonnet-5-5`. [`.env.example`](.env.example) lists the settings;
load them with `uv run --env-file .env ...`.

## Deploy

You need AWS credentials and [uv](https://docs.astral.sh/uv/). The AWS and SAM CLIs run
through `uvx`, and Docker isn't needed. You also need a Meta app with the WhatsApp product
(the test number is fine). [`docs/deployment-status.md`](docs/deployment-status.md) records
what is actually deployed and verified.

```sh
# 1. Secrets go in Parameter Store, never in the template
uvx --from awscli aws ssm put-parameter --region ap-south-1 --type SecureString --name /scene-set/whatsapp-token --value "<access token>"
uvx --from awscli aws ssm put-parameter --region ap-south-1 --type SecureString --name /scene-set/app-secret --value "<Meta app secret>"
uvx --from awscli aws ssm put-parameter --region ap-south-1 --type SecureString --name /scene-set/verify-token --value "<any random string>"

# (If your Windows user folder has a space, the aws launcher fails: use boto3's
#  ssm.put_parameter(..., Type="SecureString") instead.)

# 2. Linux wheels for the dependency layer, then build and deploy
uv export --no-dev --no-hashes --no-emit-project --frozen -o requirements-lambda.txt
uv pip install -r requirements-lambda.txt --target build/layer/python --python-platform x86_64-manylinux_2_28 --python-version 3.12 --only-binary :all:
uvx --python 3.12 --from aws-sam-cli sam build
uvx --python 3.12 --from aws-sam-cli sam deploy --guided
```

3. In the Meta developer console, set the webhook URL to the `WebhookUrl` output, use the
   same verify token and subscribe to `messages`.
4. Message the bot "plan a new year dinner" and follow along.

### Without a phone

`uv run python scripts/demo_deployed.py` posts signed WhatsApp payloads to the deployed
webhook and prints the replies the worker saved. It goes through the same Lambda functions,
queue and DynamoDB table as a real message. The demo numbers start with `9100`, which no real
Indian mobile number does, so the worker logs `test number ...NNNN, not sent` instead of
calling WhatsApp. Each run uses fresh numbers, so it can be rerun.

`DemoMode=true` sends nudges after minutes rather than hours. WhatsApp only allows free-form
messages within 24 hours of a person's last message, so real-world timings would need an
approved message template for nudges.

## Decision rules

- A yes is 1 point, a maybe 0.5, a no 0. A slot is invalid if a must-attend person said no.
- The minimum headcount includes the organiser, and only a firm yes counts towards it.
- A plan locks when every invited guest has answered, or at the deadline, if a valid slot
  has the minimum headcount. Ties go to more yes answers, then the earlier date.
- If a start up to two hours later would fit more people, the agent offers it once.
- If nothing works, the organiser decides. The agent never cancels a plan by itself.
- At most two nudges per person, none between 10 PM and 8 AM IST, none after "stop".

## AI tools

Everything used to build this is listed in [`docs/ai-tools.md`](docs/ai-tools.md).
