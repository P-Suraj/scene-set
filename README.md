<p align="center">
  <img src="docs/assets/banner.svg" alt="Scene Set: the WhatsApp assistant that gets your friends to agree on a date" width="100%">
</p>

<p align="center">
  <img alt="Python 3.12" src="https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white">
  <img alt="AWS Lambda" src="https://img.shields.io/badge/AWS-Lambda%20%7C%20SQS%20%7C%20DynamoDB-FF9900?logo=amazonwebservices&logoColor=white">
  <img alt="AWS SAM" src="https://img.shields.io/badge/IaC-AWS%20SAM-232F3E">
  <img alt="Tests" src="https://img.shields.io/badge/tests-120%20passing-2ea44f">
  <img alt="mypy strict" src="https://img.shields.io/badge/mypy-strict-1f5082">
  <img alt="ruff" src="https://img.shields.io/badge/lint-ruff-261230">
  <img alt="Deployed" src="https://img.shields.io/badge/deployed-ap--south--1-0f172a">
</p>

<p align="center">
  <b>Built for WeMakeDevs Winter Hacks · Bharat Builds Tour with AWS · December 2026</b><br>
  <a href="docs/writeup.md">Writeup</a> ·
  <a href="docs/demo-script.md">Demo script</a> ·
  <a href="docs/architecture.md">Architecture notes</a> ·
  <a href="docs/deployment-status.md">What's verified</a>
</p>

---

## 🎯 The problem

Every December, someone tries to get the group to agree on a date for Christmas or New Year.

<table>
<tr>
<th width="50%">😩 Without Scene Set</th>
<th width="50%">😌 With Scene Set</th>
</tr>
<tr valign="top">
<td>

- "Who's free on the 30th?" gets 3 replies out of 8
- Someone says "maybe", someone says "only after 8"
- The organiser chases everyone one by one
- A key friend drops out and it all starts again

</td>
<td>

- The organiser describes the plan once
- Friends tap a link and reply however they like
- The assistant chases, scores and **locks the date**
- If a must-attend friend drops out, the plan **moves by itself**

</td>
</tr>
</table>

## 💬 See it work

This transcript is from the **deployed stack** in ap-south-1. Signed WhatsApp webhook payloads
went to the live Lambda URL and through the queue, worker and DynamoDB. The run is
reproducible with [`scripts/demo_deployed.py`](scripts/demo_deployed.py).

<table>
<tr><th>👤 Person</th><th>💬 They send</th><th>🤖 Scene Set replies</th></tr>
<tr valign="top">
<td><b>Aarav</b><br><sub>organiser</sub></td>
<td><i>Plan a New Year dinner with 2 friends, 30 or 31 Dec in the evening, at least 3 of us, decide by 29 Dec 6 PM. Priya must come. Near Banjara Hills.</i></td>
<td>Done! <b>New Year dinner</b> is set up ✅<br>Options: Wed 30 Dec, 7:00 PM; Thu 31 Dec, 7:00 PM<br>Minimum 3 people incl. you, deciding by 29 Dec, 6:00 PM.<br><sub>Followed by a join link to share in the group</sub></td>
</tr>
<tr valign="top">
<td><b>Priya</b></td>
<td><i>JOIN-Q7RTR9</i></td>
<td>Hi Priya! 👋 I'm helping Aarav plan <b>New Year dinner</b> (Banjara Hills). Which of these work for you? …</td>
</tr>
<tr valign="top">
<td><b>Priya</b></td>
<td><i>30th works, 31st only after 8</i></td>
<td>Got it, thanks! 👍<br>✅ Wed 30 Dec, 7:00 PM: yes<br>✅ Thu 31 Dec, 7:00 PM: yes <b>(from 8:00 PM)</b></td>
</tr>
<tr valign="top">
<td><b>Kabir</b></td>
<td><i>both are fine for me</i></td>
<td>✅ Wed 30 Dec: yes · ✅ Thu 31 Dec: yes<br><br>📣 <b>to everyone:</b><br><b>New Year dinner is on!</b> 🎉<br>📅 Wed 30 Dec, 7:00 PM · 📍 Banjara Hills<br>👥 Coming: Aarav, Priya, Kabir</td>
</tr>
<tr valign="top">
<td><b>Aarav</b></td>
<td><i>how's it going?</i></td>
<td>📊 <b>New Year dinner</b><br>🔒 Locked for Wed 30 Dec, 7:00 PM<br>✅ Replied: Aarav, Priya, Kabir · ⏳ Waiting on: nobody</td>
</tr>
</table>

It also understands Hinglish. This exchange is from the local chat scenario
(`simulate.py --rules`):

> **Kabir:** _yaar 30 ko office hai aur 31st family ke saath. 1st pakka_
>
> **Scene Set:** Done, noted! 👍<br>
> ❌ Wed 30 Dec, 7:00 PM: no<br>
> ❌ Thu 31 Dec, 7:00 PM: no<br>
> ✅ Fri 1 Jan, 7:00 PM: yes<br>
> Bas, itna hi chahiye tha. Final date soon! 🎉

## 🏗️ Architecture

One AWS SAM stack ([`template.yaml`](template.yaml)), fully serverless, deployed in Mumbai.
Secrets (WhatsApp token, app secret, verify token) are read from SSM Parameter Store at runtime.

```mermaid
flowchart LR
    U(["Friend sends a<br/>WhatsApp message"]) --> W["λ Webhook<br/>verify signature, dedupe"]
    W --> Q[("SQS FIFO<br/>ordered per sender")]
    Q --> K["λ Worker"]
    K --> P("Language provider<br/>rules or Bedrock")
    P -->|narrow tools| S["Service + logic<br/>pure, tested Python"]
    S --> D[("DynamoDB")]
    K --> R(["Replies via<br/>WhatsApp Cloud API"])
    Q -.->|3 failures| DLQ[("Dead-letter queue")]
    E["EventBridge<br/>every 5 min"] --> X["λ Sweeper<br/>nudges, deadline locks"]
    X --> S
```

### The life of one message

```mermaid
sequenceDiagram
    autonumber
    participant F as 📱 Friend
    participant W as λ Webhook
    participant Q as SQS FIFO
    participant K as λ Worker
    participant P as Provider
    participant L as Logic
    participant D as DynamoDB
    F->>W: "30th works, 31st only after 8"
    W->>W: check X-Hub-Signature-256
    W->>D: claim message id (conditional put)
    W->>Q: enqueue (group = sender)
    W-->>F: 200 OK in milliseconds
    Q->>K: deliver in order
    K->>P: message + current facts + tools
    P->>D: record_availability(30 yes, 31 yes from 20:00)
    K->>L: evaluate the plan
    L-->>K: LOCK Wed 30 Dec (everyone answered, quorum met)
    K->>D: lock plan (conditional write)
    K->>F: reply + announcement to everyone
```

### How a plan moves

While **Collecting**, answers come in, slow friends get nudged, and a later start is offered
once if it fits more people.

```mermaid
stateDiagram-v2
    [*] --> Collecting: organiser creates plan
    Collecting --> Locked: all answered or deadline, minimum met
    Collecting --> OrganiserDecides: deadline, nothing works
    OrganiserDecides --> Collecting: lower minimum or extend deadline
    Locked --> Reopened: must-attend or too many drop out
    Reopened --> Locked: next best slot works
    Collecting --> Cancelled: organiser cancels
    Locked --> [*]: the event happens
```

## 🧠 Design: language in a provider, decisions in code

The key design choice: **the model never decides anything.**

| Layer | Its job | It cannot |
|---|---|---|
| 🗣️ **Provider** ([`agent/`](src/scene_set/agent)) | Turn "31st only after 8" into `{31 Dec: yes, not before 20:00}`, and write friendly replies | Lock, reopen or cancel a plan, or touch another person's answers |
| 🛠️ **Tools** ([`tools.py`](src/scene_set/agent/tools.py)) | Created per sender and per plan, so no phone number or plan id ever comes from chat text | Be pointed at someone else's plan |
| ⚖️ **Logic** ([`logic.py`](src/scene_set/logic.py)) | Every decision: scoring, quorum, must-attend, lock, reopen, compromise, nudge timing | Do any I/O. It is pure functions with unit tests |
| 💾 **Store** ([`store.py`](src/scene_set/store.py)) | DynamoDB with conditional writes, so only one worker can lock or reopen a plan | Lose an update. Answers are written per slot |

There are two providers behind one interface (`MODEL_PROVIDER`):

| Provider | Status | How it works |
|---|---|---|
| **`rules`** | ✅ **Deployed** | Deterministic parser plus template replies. No model, no cost, same tools |
| **`bedrock`** | 🧩 Implemented and tested with a scripted model | A Strands agent on Amazon Bedrock (Amazon Nova Pro by default, Claude optional). **Blocked by an account restriction on my free-plan AWS account**: every model returns "Operation not allowed" |

### What the rules provider understands

| They write | It records |
|---|---|
| `30th works, 31st only after 8` | 30 Dec ✅ · 31 Dec ✅ from 20:00 |
| `can't do 31, maybe 1st` | 31 Dec ❌ · 1 Jan 🤔 |
| `wed no, thu yes, fri 8 ke baad` | Wed ❌ · Thu ✅ · Fri ✅ from 20:00 |
| `30th I'm out, rest are fine` | 30 Dec ❌ · every other option ✅ |
| `yaar 30 ko office hai aur 31st family ke saath. 1st pakka` | 30 ❌ · 31 ❌ · 1 Jan ✅ |
| `haan chalega` | ✅ for whatever they were just asked |
| `stop` · `count me out` | no more reminders · drops out of the plan |

Each row is a test case in [`tests/test_rules.py`](tests/test_rules.py) or the chat scenario.

## ⚖️ Decision rules

| Rule | Detail |
|---|---|
| 🧮 Scoring | yes = 1, maybe = 0.5, no = 0. A slot is invalid if a must-attend person said no |
| 👥 Minimum headcount | Includes the organiser. Only a firm **yes** counts |
| 🔒 Locking | When every invited guest has answered, or at the deadline, if a valid slot meets the minimum. Ties go to more yes answers, then the earlier date |
| 🕗 Compromise | If starting up to 2 hours later fits more people, it offers that **once** |
| 🙋 Deadlock | If nothing works, the organiser decides. The assistant never cancels by itself |
| 🔔 Nudges | At most 2 per person, never 10 PM to 8 AM IST, never after "stop" |

## 🔩 Engineering details

| | |
|---|---|
| **Idempotent webhook** | WhatsApp redelivers messages. Each message id is claimed with a conditional put that expires after 2 days |
| **Ordering** | SQS FIFO with `MessageGroupId = sender`. One person's messages never race each other |
| **Concurrency** | Locking and reopening are conditional writes. Two workers can't both lock a plan |
| **Failure handling** | Outages fail the turn so SQS retries it. After 3 tries it goes to a dead-letter queue. Bad model input is sent back to the model to fix |
| **Security** | Every POST is HMAC-checked against the app secret. Secrets are SecureStrings in SSM, never in the template or the repo |
| **Builds without Docker** | uv installs Linux wheels into a Lambda layer, so `sam build` works on Windows |
| **Quality** | 120 tests (pytest and moto), `mypy --strict`, ruff. The whole conversation runs against an in-memory DynamoDB |

## ✅ What's verified

From [`docs/deployment-status.md`](docs/deployment-status.md), the single source of truth for
what can be claimed:

| | Item |
|---|---|
| ✅ | 120 unit and conversation tests passing, mypy strict and ruff clean |
| ✅ | Stack deployed to **ap-south-1**: webhook, worker and sweeper Lambdas, SQS FIFO queue and dead-letter queue, DynamoDB, EventBridge schedule |
| ✅ | End-to-end run against the deployed stack: 6/6 webhook calls returned HTTP 200, the plan locked, everyone was notified, **0 errors** in the worker log, the dead-letter queue is empty |
| ✅ | Sweeper runs every 5 minutes without errors |
| ✅ | Rules provider passes the full eleven-message chat scenario (compromise, lock, must-attend dropout, re-lock) |
| ⏳ | Real WhatsApp number: the webhook isn't verified by Meta yet, and the token is a placeholder |
| ⛔ | Bedrock: implemented, but blocked by an account restriction on my free-plan AWS account |

## 🚀 Run it

**Locally**, with only [uv](https://docs.astral.sh/uv/) and no AWS account:

```sh
uv sync
uv run python scripts/simulate.py --rules   # the eleven-message chat scenario, free
uv run python scripts/simulate.py           # a scripted plan with five friends and scoring tables
uv run pytest && uv run mypy && uv run ruff check .
```

**Against a deployed stack**, without a phone:

```sh
uv run python scripts/demo_deployed.py      # signed webhook calls, prints every reply
```

<details>
<summary><b>📦 Deploy it yourself</b> (SAM through uvx, no Docker)</summary>

<br>

You need AWS credentials and [uv](https://docs.astral.sh/uv/), plus a Meta app with the
WhatsApp product to connect a real number.

```sh
# 1. Secrets go in SSM Parameter Store, never in the template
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

Then set the `WebhookUrl` output and your verify token in the Meta developer console, and
subscribe to `messages`.

| Parameter | Default | Meaning |
|---|---|---|
| `ModelProvider` | `rules` | `rules` (no model) or `bedrock` |
| `ModelId` | `apac.amazon.nova-pro-v1:0` | Used only with `bedrock` |
| `DemoMode` | `false` | `true` nudges after minutes rather than hours, with no quiet hours |
| `PhoneNumberId` / `BotNumber` | — | Your WhatsApp Cloud API ids |

WhatsApp only allows free-form messages within 24 hours of a person's last message.
Real-world nudge timings would need an approved message template.

</details>

<details>
<summary><b>🧪 Using the Bedrock provider</b></summary>

<br>

```sh
uv run python scripts/check_bedrock.py      # finds a working region and model, one tiny call
uv run python scripts/simulate.py --live    # eleven chat turns with the real model
```

Amazon Nova rejects tool schemas with `$defs` and needs greedy decoding for reliable tool
calls, so the schemas are written out by hand. Set `MODEL_ID` to use another model, such as
`global.anthropic.claude-sonnet-5-5`. [`.env.example`](.env.example) lists the settings.

</details>

## 🗂️ Project layout

```text
src/scene_set/
├── handlers.py        λ entry points: webhook, worker, sweeper
├── whatsapp.py        payload parsing, signature check, sending
├── conversation.py    one message start to finish, plus the scheduled sweep
├── logic.py           every decision, as pure functions
├── service.py         use cases: load, decide, save
├── store.py           DynamoDB single-table access
├── messages.py        fixed wording for dates, places and guest lists
└── agent/
    ├── rules.py       deterministic provider (deployed)
    ├── chat.py        Strands + Bedrock provider
    ├── tools.py       per-sender, per-plan tools
    └── prompts.py     prompts and live facts
scripts/               simulators, live run, deployed demo, Bedrock check
tests/                 120 tests: logic, service, conversation, rules, webhook, handlers
template.yaml          the whole AWS stack
```

## 🤖 AI tools

Everything used to build this is listed in [`docs/ai-tools.md`](docs/ai-tools.md), as the tour
rules require.
