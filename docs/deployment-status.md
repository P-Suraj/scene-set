# Deployment status

Only what is listed as verified here should be claimed in the README or the writeup.

| Item | State | Checked |
|---|---|---|
| Unit and conversation tests (120) | Passing | 2026-12-20 |
| Rules provider (`MODEL_PROVIDER=rules`, deployed default) | Passes the full live chat scenario locally (`simulate.py --rules`) and the demo script's conversation | 2026-12-20 |
| `sam build` on Windows without Docker | Works | 2026-12-20 |
| Bedrock model calls from this account | **Blocked**: every model, Nova included, returns `ValidationException: Operation not allowed` in ap-south-1 and us-east-1 (`authorizationStatus: NOT_AUTHORIZED`). This is an account restriction. The Bedrock provider stays in the code, unused by the deployed stack | 2026-12-20 |
| Secrets in SSM Parameter Store (ap-south-1) | Stored. The WhatsApp token is a placeholder, and the app secret and verify token are random values; the Meta ones replace them once WhatsApp is set up | 2026-12-20 |
| Stack `scene-set` deployed to ap-south-1 with `ModelProvider=rules`, `DemoMode=true` and placeholder WhatsApp ids: the table, FIFO queue and dead-letter queue, and the webhook, worker and sweeper Lambda functions with a 5-minute schedule | Deployed. Created on the first attempt, then updated once to log test-number sends as one line | 2026-12-20 |
| Stack redeployed with the real WhatsApp test-number ids (Meta test number) | Deployed. Secrets are now re-read every 5 minutes, so a rotated token needs no redeploy | 2026-12-20 |
| Webhook handshake on the live URL | Returns the challenge for the right verify token and 403 for a wrong one, tested by hand | 2026-12-20 |
| Webhook verified by Meta | The app is subscribed to the WhatsApp Business account. A signed POST from Meta arrived at 19:11 IST, and its signature checked out against the real app secret. It was an event with no text messages in it | 2026-12-20 |
| `scripts/demo_deployed.py` against the stack | Works end to end: 6 signed webhook posts, all HTTP 200, through SQS to the worker. The plan was created, both friends joined and answered, it locked for Wed 30 Dec and the status reply was right. The dead-letter queue stayed empty. Rerun after the update: the worker log has 0 errors, and each reply to a demo number is logged as `test number ...NNNN, not sent` | 2026-12-20 |
| Scheduled sweeper | Runs every 5 minutes with no errors. No nudge has been sent by the deployed stack yet, because the demo's friends answer straight away; nudge timing is covered by unit and conversation tests | 2026-12-20 |
| Real WhatsApp conversation | Not yet | |
