# Sentinel — On-call Incident Copilot

Multi-agent chatbot over MCP that collects evidence from every on-call system
in parallel, ranks root-cause hypotheses with citations, and proposes a fix —
but never acts without a human clicking approve. Full design doc:
[`sentinel-mcp-multi-agent-design.md`](./sentinel-mcp-multi-agent-design.md).

## Architecture

```
Slack / Alertmanager / Web UI
        │
   FastAPI gateway (api/)
        │
   Orchestrator (core/orchestrator.py)
   triage → fan-out → synthesize → reflect → human approval → act
        │
   ┌────┴────┬────────┬─────────┐
 Metrics    Logs    Change   Knowledge   (read-only specialists, agents/)
   │          │        │         │
mcp-metrics mcp-logs mcp-scm  mcp-kb     (MCP servers, mcp_servers/)

Synthesizer → Reviewer → Human approval → Action agent → mcp-ops (write, gated)
```

See design doc section 3 for the full diagram and section 5 for the agent/tool
contract table.

## Repo layout

| Path | What's there |
|---|---|
| `config/` | `models.yaml` (agent → model string), `agents.yaml` (tool allow-list, the security-critical file), `servers.yaml`, `rbac.yaml` |
| `mcp_servers/` | The MCP servers themselves — 5 read-only, 1 write-gated (`ops_server.py`) |
| `core/` | `agent.py` (the LLM loop class), `orchestrator.py` (the flow), `approval.py` (human-in-the-loop gate), `state.py`, `mcp_pool.py`, `telemetry.py`, `rbac.py` |
| `agents/` | Per-role prompt templates + parsers (triage/specialists/synthesizer/reviewer/comms) |
| `api/` | FastAPI gateway: Alertmanager webhook, Slack events/interactions |
| `evals/` | Golden-case replay harness — score prompt changes before shipping them |

## Status

Sprint 1 (design doc section 14) is implemented: `mcp-metrics` (Prometheus)
and `mcp-logs` (Loki) are real, `core/mcp_pool.py` opens live streamable-http
MCP sessions, and the CLI runs the Metrics + Logs specialists end-to-end.
Everything else — `mcp-scm`, `mcp-kb`, `mcp-ops`, `mcp-slack`, the FastAPI
routes, Postgres-backed state — is still a stub (`raise NotImplementedError`)
with the intended contract documented in its docstring.

## Setup

```bash
cp .env.example .env   # fill in GEMINI_API_KEY at minimum (free key: aistudio.google.com/apikey)
pip install -e ".[dev]"
pip install -r mcp_servers/requirements.txt
```

You need a Prometheus and a Loki reachable at the URLs in `.env`
(`PROMETHEUS_URL`, `LOKI_URL` — default to `localhost:9090`/`localhost:3100`).
If you don't have them running already, the quickest way to get real data to
query is `docker compose up -d prometheus loki` from a stack that scrapes an
actual service — there isn't one bundled here, since Sentinel is meant to
point at your existing observability stack, not ship its own.

Start the two servers Sprint 1 needs, each in its own terminal:

```bash
python mcp_servers/metrics_server.py
python mcp_servers/logs_server.py
```

Then run the CLI, which fans out to every specialist in `config/agents.yaml`
but only Metrics and Logs will get real answers until the rest of Sprint 2's
servers are implemented — `change` and `knowledge` will time out and get
skipped (`core/orchestrator.py`'s `fan_out` tolerates that by design):

```bash
sentinel investigate --alert "checkout-api p99 > 3s" --service checkout-api
```

## Before touching `mcp_servers/ops_server.py` or `core/approval.py`

Read design doc section 10 (security) and the production checklist in the
appendix first. The two invariants that must never regress:
- every write tool defaults `dry_run=True` and rejects a missing/expired `approval_token`
- the Logs agent (the one that ingests attacker-controlled text) never gets a write tool
