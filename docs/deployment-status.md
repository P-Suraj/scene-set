# Deployment status

Only what is listed as verified here should be claimed in the README or the writeup.

| Item | State | Checked |
|---|---|---|
| Unit and conversation tests (105) | Passing | 2026-12-20 |
| `sam build` on Windows without Docker | Works | 2026-12-20 |
| Bedrock model calls from this account | **Blocked**: every model, Nova included, returns `ValidationException: Operation not allowed` in ap-south-1 and us-east-1 (`authorizationStatus: NOT_AUTHORIZED`). This is an account restriction | 2026-12-20 |
| Stack deployed (`sam deploy`) | Not yet | |
| Webhook verified by Meta | Not yet | |
| `scripts/demo_deployed.py` against the stack | Not yet | |
| Real WhatsApp conversation | Not yet | |
