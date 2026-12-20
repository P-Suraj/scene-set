# Scene Set

Getting friends to agree on a Christmas or New Year plan is tiring: people are busy, reply
late or say "maybe", and one person ends up chasing everyone. Scene Set is a WhatsApp agent
that does the chasing. It asks each friend what works, nudges the slow ones, picks the date
and reopens the plan if someone important drops out.

Built for WeMakeDevs Winter Hacks (Bharat Builds Tour with AWS), December 2026.

## The LLM handles language; deterministic code handles decisions

- The agent reads messy replies ("can't do sat, sun maybe after 7") and turns them into
  structured availability through tools. It also writes the messages.
- Scoring, quorum, locking, reopening and nudge timing are pure functions in
  [`src/scene_set/logic.py`](src/scene_set/logic.py) with unit tests. The agent can ask for a
  decision, but it can't override one.

## Status

| Milestone | State |
|---|---|
| 1. Decision logic, DynamoDB store, local simulator | Done |
| 2. Strands agent on Amazon Bedrock | Done, tested with a scripted model |
| 3. WhatsApp webhook, SQS FIFO queue and worker | Done |
| 4. Scheduled sweep: nudges and locking at the deadline | Done |
| 5. Broadcasts and dropouts | Done (calendar files left out to keep it simple) |

## How it runs on AWS

```
WhatsApp -> Lambda Function URL (webhook) -> SQS FIFO -> worker Lambda -> Bedrock + DynamoDB
                                                                      -> WhatsApp Cloud API
EventBridge Scheduler (every 5 min) -> sweeper Lambda -> nudges, deadline locks
```

The webhook checks Meta's signature, drops redelivered messages and queues the rest, so
WhatsApp gets its 200 straight away. The queue keeps each sender's messages in order and
retries failed turns, then moves them to a dead-letter queue after three failed attempts.

## Run it locally

You need [uv](https://docs.astral.sh/uv/). No AWS account is needed for these commands.

```sh
uv sync
uv run python scripts/simulate.py   # a full plan with five scripted friends
uv run pytest
uv run ruff check .
uv run mypy
```

To use the real model, set up AWS credentials with Bedrock access:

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

You need the AWS CLI, the [SAM CLI](https://docs.aws.amazon.com/serverless-application-model/)
and Docker, plus a Meta app with the WhatsApp product (the test number is fine).

1. Store the secrets in Parameter Store. They never go into the template:

   ```sh
   aws ssm put-parameter --name /scene-set/whatsapp-token --type SecureString --value "<access token>"
   aws ssm put-parameter --name /scene-set/app-secret     --type SecureString --value "<Meta app secret>"
   aws ssm put-parameter --name /scene-set/verify-token   --type SecureString --value "<any random string>"
   ```

2. Build and deploy (`--use-container` builds for the Lambda Python 3.12 runtime):

   ```sh
   sam build --use-container
   sam deploy --guided --parameter-overrides PhoneNumberId=<id> BotNumber=<number> DemoMode=true
   ```

3. In the Meta developer console, set the webhook URL to the `WebhookUrl` output, use the
   same verify token and subscribe to `messages`.
4. Message the bot "plan a new year dinner" and follow along.

`DemoMode=true` sends nudges after minutes rather than hours. WhatsApp only allows free-form
messages within 24 hours of a person's last message, so for real-world timings the nudges
would need an approved message template. After changing dependencies, regenerate
`src/requirements.txt` with
`uv export --no-dev --no-hashes --no-emit-project --frozen -o src/requirements.txt`.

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
