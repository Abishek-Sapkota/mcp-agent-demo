# mcp-agent-demo

An incident triage agent. You describe a problem, Claude investigates it through two local
MCP servers (a PostgreSQL database and a GitHub repository), and writes a markdown report:
Summary, Timeline, Evidence, Likely cause, Suggested next steps, Open questions.

It shows an agent tool loop over MCP, several stdio servers in one client, least-privilege
configuration (read-only tools, each server gets only its own credentials) and handling of
partial failure (a missing server is skipped and reported to the model).

## Architecture

```
triage.py  ->  SDK tool runner  <->  Claude API (Messages)
                     |
                     v
               MCP client (stdio)
                 |            |
                 v            v
          postgres-mcp    github-mcp
                 |            |
                 v            v
            PostgreSQL    GitHub API
```

## Setup

Needs Python 3.12, [uv](https://docs.astral.sh/uv/), and the two server projects checked out
next to this one (`../postgres-mcp`, `../github-mcp`).

```bash
uv sync
ant auth login   # or set ANTHROPIC_API_KEY
```

The `ant` CLI: https://platform.claude.com/docs/en/cli-sdks-libraries/cli/quickstart

| Variable | For | |
| --- | --- | --- |
| `DATABASE_URL` | postgres | a SELECT-only role; superusers are refused |
| `GITHUB_TOKEN` | github | use a read-only token |
| `GITHUB_REPO` | github | optional |

Servers are listed in `servers.json`: command, arguments, required (`env`) and optional
(`optional_env`) variables. Set `"enabled": false` to turn one off. A server is also skipped
if a required variable is unset or it fails to start. Each server receives only its listed
variables plus the MCP SDK's small default set (`PATH`, `HOME` and similar).
`GITHUB_MCP_ALLOW_WRITE` is not listed, so the GitHub server's `create_issue` stays off.

### Demo data

`demo/seed.sql` creates `orders`, `payments` and `error_events` with a spike of failed
payments from 14:00 UTC. Use a disposable database:

```bash
docker run -d --name triage-pg -e POSTGRES_PASSWORD=test -p 55432:5432 postgres:17-alpine
# wait a few seconds for it to start
psql postgresql://postgres:test@localhost:55432/postgres -c "CREATE ROLE mcp_reader LOGIN PASSWORD 'r'"
psql postgresql://postgres:test@localhost:55432/postgres -v ON_ERROR_STOP=1 -f demo/seed.sql
export DATABASE_URL=postgresql://mcp_reader:r@localhost:55432/postgres
```

## Running

```bash
# Start the servers and list their tools. No Claude API call.
uv run triage.py "checkout API returning 500s" --dry-run

# Investigate.
uv run triage.py "checkout API returning 500s since 14:00; orders table may be involved" --out report.md
```

The report goes to stdout; progress and token counts go to stderr. Exit code 0 means a
complete report, 1 a failure or refusal, 3 a report that may be incomplete (output token
limit or the 25-iteration cap).

Tests (the database tests are skipped without `DATABASE_URL`; none call the Claude API):

```bash
uv run pytest
```

## Cost and data

Each run calls Claude Opus 5.6 several times and is billed per token. Opus 5.6 requires
30-day data retention on the organization. Whatever the tools return, including database
rows, is sent to the API, so do not point this at data you may not share.

## Design notes

**Messages API with local MCP helpers, not Managed Agents.** These servers run locally over
stdio, which Anthropic-hosted agents cannot reach. Once the servers are deployed over HTTP
with OAuth, the API's remote `mcp_servers` connector or Managed Agents become options.

**Tool loop.** `anthropic.lib.tools.mcp.async_mcp_tool` converts each MCP tool and the SDK's
`tool_runner` runs the loop. No custom bridge is needed with `mcp` 2.x.

**Refusal fallback.** Server-side fallbacks are enabled with `fallbacks="default"`, so a
declined request can be retried on a fallback model. If the final answer is still a
refusal, the CLI says so and writes no report.

## Limitations

- Read-only access is enforced by the database role and the GitHub token, not by the prompt.
- Tool results are untrusted input. The prompt says to treat them as data, which lowers but
  does not remove the risk of prompt injection.
- The report is a model's analysis. Check the evidence before acting on it.
- Only stdio servers. No conversation state between runs and no follow-up questions.
- Token counts are summed from each reply's `usage`, so they may leave out attempts that
  were retried on a fallback model.
