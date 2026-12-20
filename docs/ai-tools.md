# AI tools used

The tour rules ask for every AI tool used, so this list is updated as the project goes.

## To build the project

| Tool | Used for |
|---|---|
| Claude (claude.ai chat) | Brainstorming the idea, writing the build brief, and help with AWS and WhatsApp setup |
| Claude Code with Claude Opus 5.5 | Planning, code, tests, infrastructure and docs, from the author's brief and decisions. Milestones 3 to 5 used a Claude Code subagent to write tests in parallel |

## Inside the product

| Service | Used for |
|---|---|
| Amazon Nova Pro on Amazon Bedrock | The `bedrock` provider: understanding replies and writing chat messages. Implemented, but not used in the deployed demo because my free-plan account is blocked from Bedrock. The deployed `rules` provider uses no AI model |
| Strands Agents SDK | Running the model and its tools (open source, by AWS) |
