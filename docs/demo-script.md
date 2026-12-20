# Demo video script (about 3 minutes)

Everything shown here is verified in [`deployment-status.md`](deployment-status.md). The demo
drives the deployed stack with signed WhatsApp payloads, because the WhatsApp number isn't
connected yet.

## Before recording

- Run the demo once, about a minute before recording, so the Lambda functions are warm and the
  first reply doesn't stall on a cold start. Each run uses fresh numbers, so reruns are fine.
- Open three windows:
  1. A terminal in the project folder, with:
     ```sh
     export PYTHONIOENCODING=utf-8 AWS_DEFAULT_REGION=ap-south-1
     ```
  2. CloudWatch, on the log group `/aws/lambda/scene-set-WorkerFunction-…`.
  3. DynamoDB, in the item explorer for the `scene-set-PlanTable-…` table.
- Make the terminal font large. The replies use emoji, so check that they render.

## Script

| Time | Show | Say |
|---|---|---|
| 0:00 to 0:20 | README title | "Planning a New Year dinner with friends means one person chasing everyone on WhatsApp. Scene Set does the chasing: it asks each friend what works, picks the date by clear rules, and moves the plan if someone important drops out." |
| 0:20 to 0:45 | README, "How it runs on AWS" diagram | "WhatsApp calls a Lambda function URL. The webhook checks Meta's signature, drops duplicates and puts the message on an SQS FIFO queue, one group per sender, so replies stay in order. A worker Lambda handles it and saves everything in DynamoDB. A scheduled Lambda runs every five minutes for nudges and deadlines. It's all one SAM stack in Mumbai." |
| 0:45 to 1:50 | Terminal: `uv run python scripts/demo_deployed.py` | "My WhatsApp number isn't connected yet, so this script plays the phones. It sends signed WhatsApp webhook payloads to the live URL, the same path a real message takes, and reads back what the bot said." Then follow the output: "Aarav sets up the whole plan in one message. Priya and Kabir join with the code. Priya says '30th works, 31st only after 8', and the condition is understood. Once everyone has answered, the plan locks for Wednesday and everyone is told. Aarav asks for status." |
| 1:50 to 2:20 | CloudWatch: the newest worker log stream | "Here is the worker in AWS: one line per incoming message, and these are the test numbers, so it logs them instead of sending to WhatsApp. No errors, and the dead-letter queue is empty." |
| 2:20 to 2:45 | DynamoDB item explorer: filter `PK` begins with `PLAN#`, open the `META`, `MEMBER#…` and `EVENT#…` items | "One table holds everything. The plan, with status `locked` and the chosen slot. Each member, with their answers per slot, including the 'not before 8 PM'. And an audit log of every decision: created, joined, availability, lock." |
| 2:45 to 3:00 | README, "Language goes through a provider" | "Decisions are plain, tested Python; the language part is a provider. I built a Strands agent on Amazon Bedrock, but my free-plan account is blocked from Bedrock, so the deployed stack uses a rules provider I wrote that understands English and some Hinglish. Swapping back is one setting." |

## If something goes wrong while recording

- **A step prints "no reply in time":** wait 30 seconds and rerun the script. It starts a new
  plan with new numbers.
- **The stack is unreachable:** run `uv run python scripts/simulate.py --rules`. It runs the
  longer eleven-message chat scenario locally with the same code, including a compromise slot
  and a must-attend friend dropping out.
