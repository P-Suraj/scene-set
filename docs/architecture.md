# Architecture

This grows with each milestone. So far it covers the code layers and the table.

## Layers

| Module | Job | Does I/O |
|---|---|---|
| `models.py` | Domain types | No |
| `logic.py` | Every decision: scoring, quorum, lock, reopen, compromise, nudge timing | No |
| `store.py` | DynamoDB reads and writes | Yes |
| `service.py` | Loads state, asks `logic` for the decision, saves the result | Through the store |

## DynamoDB table

| PK | SK | Holds |
|---|---|---|
| `PLAN#<planId>` | `META` | The plan: slots, deadline, quorum, status, locked slot |
| `PLAN#<planId>` | `MEMBER#<phone>` | One person: status, answers, nudge count, last message time |
| `PLAN#<planId>` | `EVENT#<time>#<random>` | Audit log of decisions |
| `PHONE#<phone>` | `ACTIVE` | The plan an incoming message belongs to |
| `JOIN#<code>` | `META` | The plan behind a join link |
| `MSG#<waMessageId>` | `META` | Marks a message as handled; removed by TTL after two days |

Two workers can finish at the same moment, so state changes use conditional writes: only one
can lock or reopen a plan. Answers are written per slot, so two updates to the same person
don't erase each other.
