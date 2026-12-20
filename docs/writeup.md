# Scene Set: a WhatsApp assistant that does the chasing

Built for WeMakeDevs Winter Hacks (Bharat Builds Tour with AWS), December 2026. Every claim
below about what runs is backed by [`deployment-status.md`](deployment-status.md).

## The problem

Every December, someone in a friend group tries to fix a date for Christmas or New Year. Half
the group replies late, some say "maybe", someone can only come after 8, and the person who
started it ends up chasing everyone one by one. Then one key friend drops out and it starts
again.

## What Scene Set does

The organiser tells the assistant what they want, in one message or over a few:

> Plan a New Year dinner with 2 friends, 30 or 31 Dec in the evening, at least 3 of us,
> decide by 29 Dec 6 PM. Priya must come. Near Banjara Hills.

Scene Set turns this into options and replies with a join link to share in the group chat. Then
it:

- asks each friend which options work, in plain language ("30th works, 31st only after 8",
  "yaar 30 ko office hai, 1st pakka")
- nudges people who haven't answered, at most twice, never at night and never after "stop"
- offers a later start once, if that lets more people come
- locks the date when everyone has answered, or at the deadline, and tells everyone
- reopens and moves the plan if a must-attend friend or enough people drop out
- answers the organiser's "status?", and lets them change the minimum or the deadline, pass a
  message on, or cancel

## Design: language in a provider, decisions in plain code

All the decisions are in plain Python functions with unit tests: scoring, minimum headcount,
must-attend people, locking, reopening, compromise times and nudge timing. Language goes
through a provider, which can only record what someone said through narrow tools. It never
decides the outcome. After every message, code evaluates the plan, so a plan can't stall
because a model forgot to do something. Tools are created for one sender and one plan, so
nothing typed in a chat can change someone else's answers.

There are two providers with the same interface:

- **Rules provider (deployed).** It uses no model. It parses dates ("30th", "Dec 31",
  "Dec 30 - Jan 1", "sat"), yes/no/maybe, "only after 7:30" and "8 ke baad" conditions,
  "rest are fine", "both", "stop", "count me out" and light Hinglish. It replies from friendly
  templates, in Hinglish when the user writes that way.
- **Bedrock provider (implemented, not deployed).** A Strands agent on Amazon Bedrock, with
  Amazon Nova Pro by default and Claude as an option. It is tested against a scripted model.
  It can't run on my free-plan AWS account: every Bedrock model, Nova included, returns
  "Operation not allowed" in ap-south-1 and us-east-1. That is an account restriction, so the
  deployed stack uses the rules provider. Switching back is one setting, `ModelProvider=bedrock`.

The eleven-message chat scenario in `scripts/live_run.py` was written to check the Bedrock
provider live. It covers asking for missing details, Hinglish replies, a compromise time,
locking, and moving the plan when a must-attend friend drops out. Bedrock was never reachable,
so that live run never happened. The rules provider passes every check in the scenario
locally, with no model (`simulate.py --rules`).

## Architecture on AWS

One SAM stack in ap-south-1 (Mumbai):

| Service | Job |
|---|---|
| Lambda function URL (webhook) | Answers Meta's verification, checks the `X-Hub-Signature-256` signature, drops redelivered messages and queues the rest, so WhatsApp gets its 200 straight away |
| SQS FIFO queue and dead-letter queue | One message group per sender keeps each person's messages in order. Failed turns are retried, then parked after three attempts |
| Worker Lambda | Runs one conversation turn and sends the replies |
| EventBridge Scheduler and sweeper Lambda | Every 5 minutes: locks plans at their deadline and sends nudges that are due |
| DynamoDB (one table, on-demand) | Plans, members, answers, an audit log of decisions, chat history and dedupe markers. Conditional writes mean only one worker can lock or reopen a plan |
| SSM Parameter Store | WhatsApp token, app secret and verify token, as SecureStrings |
| Amazon Bedrock | Used by the Bedrock provider only; blocked on my account, see above |

## What is verified

- **Tests:** 120 unit and conversation tests pass, with ruff and strict mypy clean.
- **Deployment:** the stack is deployed to ap-south-1. `scripts/demo_deployed.py` sends signed
  WhatsApp payloads to the live webhook URL, and every step works end to end through SQS, the
  worker and DynamoDB. The plan is created, friends join and answer (including "only after
  8"), the plan locks and everyone is told, and the status reply is right. The worker log has
  no errors, and the dead-letter queue is empty.
- **Sweeper:** it runs every 5 minutes without errors. Nudges and deadline locking are verified
  by tests; the deployed demo doesn't wait long enough to trigger a nudge.

Not done yet: connecting a real WhatsApp number. The webhook handshake code is tested, but Meta
hasn't verified the deployed URL, and the WhatsApp token in Parameter Store is a placeholder.

## Challenges

- **Bedrock was blocked on my account.** First the Anthropic access form was rejected, then
  every model returned "Operation not allowed". I kept the decisions independent of the model
  from day one, so I could add a deterministic provider behind the same interface and still
  ship a working deployed system on the last day.
- **Building Lambda packages on Windows without Docker.** SAM's pip build pulled in a
  Windows-only package. Instead, uv installs Linux wheels into a Lambda layer, and the
  functions ship only the source.
- **Amazon Nova's limits.** For the Bedrock provider, Nova rejects tool schemas with `$defs`
  and needs greedy decoding for reliable tool calls, so the tool schemas are written out by
  hand.
- **WhatsApp's 24-hour rule.** Free-form messages are only allowed within 24 hours of a person's
  last message. Demo mode keeps nudges inside that window. Real-world timings would need an
  approved message template.

## What's next

- Connect the WhatsApp number and record a real conversation.
- Turn the Bedrock provider back on once the account restriction is lifted, and compare it with
  the rules provider on the same scenario.
- Add an approved template for nudges sent outside the 24-hour window, and calendar invites when
  a plan locks.

## AI tools

Every AI tool used to build this is listed in [`ai-tools.md`](ai-tools.md).
