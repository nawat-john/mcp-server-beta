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

Sprints 1–3 (design doc section 14) are implemented:

- `mcp-metrics` (Prometheus), `mcp-logs` (Loki), `mcp-scm` (GitHub), `mcp-kb`
  (Confluence + pgvector), and `mcp-slack` (Slack Web API) are all real.
  Only `mcp-ops` remains a stub (`raise NotImplementedError`) — that's
  Sprint 4, deliberately gated on Sprint 3 proving the brief is useful.
- Incident state (`core/state.py`) and telemetry (`core/telemetry.py`) are
  Postgres-backed, not the Sprint 1 JSON-file/stdout-only versions — **a
  reachable `DATABASE_URL` is now required**, not optional.
- The pipeline runs in **shadow mode** by default (`SENTINEL_SHADOW_MODE=true`
  in `.env.example`): the Slack bot posts the Incident Brief with 👍/👎
  feedback buttons, but proposes no action and never reaches the approval
  gate. Flipping that env var to `false` is Sprint 4's job, not a code change.
- Follow-up questions asked inside an incident's Slack thread (US-2) are
  answered by the `followup` agent (`agents/followup.py`), which sees every
  read-only MCP server and the incident's existing evidence/transcript.
- Cost/telemetry: every pipeline event now logs (design doc section 11.1's
  full list), and `GET /costs/summary` / `GET /incidents/{id}/cost` serve as
  the cost dashboard.

## Setup

```bash
cp .env.example .env   # fill in GEMINI_API_KEY at minimum (free key: aistudio.google.com/apikey)
pip install -e ".[dev]"
pip install -r mcp_servers/requirements.txt
```

You need:

- A Prometheus and a Loki reachable at `PROMETHEUS_URL`/`LOKI_URL` in `.env`
  (default `localhost:9090`/`localhost:3100`). If you don't have them
  running already, the quickest way to get real data to query is
  `docker compose up -d prometheus loki` from a stack that scrapes an actual
  service — there isn't one bundled here, since Sentinel is meant to point
  at your existing observability stack, not ship its own.
- **A reachable Postgres** at `DATABASE_URL` (default
  `postgres://sentinel:pass@localhost:5432/sentinel`) — incident state and
  telemetry are both Postgres-backed as of Sprint 3; nothing in `core/` or
  the CLI works without it. `docker compose up -d db` is the fastest way to
  get one locally if you don't already have one.
- A Slack app's `SLACK_BOT_TOKEN`/`SLACK_SIGNING_SECRET` if you want real
  message delivery. Without them, `mcp_servers/slack_server.py` degrades
  gracefully (same pattern as `mcp_servers/kb_server.py`'s unset
  `CONFLUENCE_URL`) — it logs what it *would* have posted instead of
  raising, so the rest of the pipeline still runs.

Start the MCP servers, each in its own terminal (or `docker compose up`):

```bash
python mcp_servers/metrics_server.py
python mcp_servers/logs_server.py
python mcp_servers/scm_server.py
python mcp_servers/kb_server.py
python mcp_servers/slack_server.py
```

CLI runs, which use `dry=True` and so never touch Slack:

```bash
sentinel investigate --alert "checkout-api p99 > 3s" --service checkout-api
```

To exercise the real Slack path, run the API gateway and point an
Alertmanager webhook (or a hand-built `POST /webhook/alert`) at it:

```bash
uvicorn api.main:app
```

## Before touching `mcp_servers/ops_server.py` or `core/approval.py`

Read design doc section 10 (security) and the production checklist in the
appendix first. The two invariants that must never regress:
- every write tool defaults `dry_run=True` and rejects a missing/expired `approval_token`
- the Logs agent (the one that ingests attacker-controlled text) never gets a write tool
