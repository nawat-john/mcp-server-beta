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

This is a scaffold: every MCP tool and most orchestration internals are stubs
(`raise NotImplementedError`) with the intended contract documented in their
docstrings. Nothing here has been run yet. Follow the sprint plan in design
doc section 14 — Sprint 1 is "read": wire up `mcp-metrics` + `mcp-logs` for
real, then `sentinel investigate --alert "..." --service "..."` should print
findings from two live systems.

## Setup

```bash
cp .env.example .env   # fill in ANTHROPIC_API_KEY at minimum
pip install -e ".[dev]"
docker compose up -d db redis   # everything else is still stubs
```

```bash
sentinel investigate --alert "checkout-api p99 > 3s" --service checkout-api
```

## Before touching `mcp_servers/ops_server.py` or `core/approval.py`

Read design doc section 10 (security) and the production checklist in the
appendix first. The two invariants that must never regress:
- every write tool defaults `dry_run=True` and rejects a missing/expired `approval_token`
- the Logs agent (the one that ingests attacker-controlled text) never gets a write tool
