# Architecture

How the code is split, how messages flow on AWS, and the table layout.

## Layers

| Module | Job | Does I/O |
|---|---|---|
| `models.py` | Domain types | No |
| `logic.py` | Every decision: scoring, quorum, lock, reopen, compromise, nudge timing | No |
| `store.py` | DynamoDB reads and writes | Yes |
| `service.py` | Loads state, asks `logic` for the decision, saves the result | Through the store |
| `agent/` | Prompts, tools, the Strands agent (`chat.py`) and the model-free rules provider (`rules.py`) | Bedrock, when that provider is chosen |
| `messages.py` | Fixed wording for anything that states a date, place or guest list | No |
| `conversation.py` | One incoming message, start to finish; the scheduled sweep | Through the others |
| `whatsapp.py` | Webhook parsing, signature check, sending | Graph API |
| `handlers.py` | Lambda entry points: webhook, worker, sweeper | SQS, SSM |

## What happens to a message

1. Join links and "stop" are handled by code, with no model call.
2. Anything else goes to the agent with the organiser or friend prompt, the current facts and
   the recent chat. The model records what it understood through tools, then writes a reply.
3. Code evaluates the plan and locks, reopens or proposes a compromise if the rules say so.
4. Code writes the announcements. They also go into each recipient's chat history, so a later
   "yes, works" makes sense to the model.

## On AWS

1. **Webhook** (Lambda Function URL): answers Meta's verification handshake, checks the
   `X-Hub-Signature-256` header, claims each message id in DynamoDB so redeliveries are
   dropped, and queues the message on an SQS FIFO queue grouped by sender.
2. **Worker** (SQS trigger, batch of one): runs the conversation and sends the replies. An
   error leaves the message on the queue; after three tries it goes to a dead-letter queue.
3. **Sweeper** (EventBridge Scheduler, every five minutes): for each plan still collecting
   answers, applies the deadline decision and sends any nudges that are due.

Secrets (WhatsApp token, app secret, verify token) are SecureStrings in SSM Parameter Store.

## Limits on the agent

- Tools are created for one sender and one plan. The model never supplies a phone number or a
  plan id, so a friend can't talk it into changing someone else's answers.
- Friends get three tools: record their availability, drop out, stop reminders.
- There is no lock or reopen tool. Code makes that decision after every message, so a plan
  can't stall because the model forgot to ask.
- Mistakes such as an invented date go back to the model to correct. Outages fail the turn, so
  the queue can retry it.
- A turn can use at most six model calls.

## DynamoDB table

| PK | SK | Holds |
|---|---|---|
| `PLAN#<planId>` | `META` | The plan: slots, deadline, quorum, status, locked slot |
| `PLAN#<planId>` | `MEMBER#<phone>` | One person: status, answers, nudge count, last message time |
| `PLAN#<planId>` | `EVENT#<time>#<random>` | Audit log of decisions |
| `PHONE#<phone>` | `ACTIVE` | The plan an incoming message belongs to |
| `PHONE#<phone>` | `CHAT` | Chat text with the agent; removed by TTL after 30 days |
| `JOIN#<code>` | `META` | The plan behind a join link |
| `MSG#<waMessageId>` | `META` | Marks a message as handled; removed by TTL after two days |

Two workers can finish at the same moment, so state changes use conditional writes: only one
can lock or reopen a plan. Answers are written per slot, so two updates to the same person
don't erase each other.
