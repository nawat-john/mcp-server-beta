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

Sprints 1–4 (design doc section 14) are implemented:

- `mcp-metrics` (Prometheus), `mcp-logs` (Loki), `mcp-scm` (GitHub), `mcp-kb`
  (Confluence + pgvector), `mcp-slack` (Slack Web API), and now `mcp-ops`
  (Kubernetes REST API + a feature-flag store) are all real.
- Incident state (`core/state.py`) and telemetry (`core/telemetry.py`) are
  Postgres-backed — **a reachable `DATABASE_URL` is now required**, not
  optional. Approval tokens (`core/approval.py`) and the kill switch
  (`core/killswitch.py`) are Redis-backed — **a reachable `REDIS_URL` is
  now required too**, so `core/agent.py` and the isolated `mcp-ops` process
  agree on the same state.
- The pipeline runs in **shadow mode** by default (`SENTINEL_SHADOW_MODE=true`
  in `.env.example`): the Slack bot posts the Incident Brief with 👍/👎
  feedback buttons, but proposes no action and never reaches the approval
  gate. Sprint 4 built everything needed to turn this off safely (real
  `mcp-ops`, RBAC, the kill switch, the verification loop) — flipping it to
  `false` is now a config change any engineer running this can make when
  they're ready, not a code change.
- Follow-up questions asked inside an incident's Slack thread (US-2) are
  answered by the `followup` agent (`agents/followup.py`), which sees every
  read-only MCP server and the incident's existing evidence/transcript.
- Cost/telemetry: every pipeline event now logs (design doc section 11.1's
  full list), and `GET /costs/summary` / `GET /incidents/{id}/cost` serve as
  the cost dashboard.
- **RBAC** (`core/rbac.py`) reads real approver roles from
  `config/user_roles.yaml` (a stand-in for a real user directory — see that
  file's header) instead of treating everyone as an observer.
- **Staged rollout** (`config/action_rollout.yaml`): only `restart_pods` is
  promoted to actually execute once approved, per the roadmap's "turn tools
  on one at a time, watch two weeks" plan. `scale_replicas`/`rollback_deploy`
  still get a dry-run on approval, then hand off to a human instead of
  executing — promote them here once `restart_pods` has been clean for a
  while.
- **Verification loop now branches** (design doc §6.3's state diagram):
  `execute_action` judges the post-action metrics check
  (`agents/verification.py`) and moves back to `INVESTIGATING` — not
  `RESOLVED` — if the symptom didn't actually improve. It never auto-retries
  another action; a fresh action always needs a fresh human approval.
- **Kill switch**: `sentinel killswitch on|off|status` (Redis-backed,
  `sentinel:readonly_mode`) disables every write tool instantly, checked
  independently by both `core/agent.py` and `mcp_servers/ops_server.py`.
- **Not verified against a live cluster**: `restart_pods`/`scale_replicas`/
  `rollback_deploy` make real Kubernetes REST calls, but there's no
  `KUBE_API_SERVER`/`KUBE_DEPLOY_SA_TOKEN` configured for this repo to test
  against — they're correct by construction (request shape, dry-run query
  params) but unverified end-to-end. `toggle_feature_flag` (mutates
  `config/feature_flags.yaml`) has no such gap and is fully tested.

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
- **A reachable Redis** at `REDIS_URL` (default `redis://localhost:6379/0`)
  — approval tokens and the kill switch are Redis-backed as of Sprint 4;
  `core/agent.py` and `mcp_servers/ops_server.py` both need it.
  `docker compose up -d redis` if you don't have one.
- A Slack app's `SLACK_BOT_TOKEN`/`SLACK_SIGNING_SECRET` if you want real
  message delivery. Without them, `mcp_servers/slack_server.py` degrades
  gracefully (same pattern as `mcp_servers/kb_server.py`'s unset
  `CONFLUENCE_URL`) — it logs what it *would* have posted instead of
  raising, so the rest of the pipeline still runs.
- A Kubernetes cluster's `KUBE_API_SERVER`/`KUBE_DEPLOY_SA_TOKEN` if you
  want `mcp-ops`'s `restart_pods`/`scale_replicas`/`rollback_deploy` to
  actually execute. Without them, they degrade the same way — dry-run and
  real calls alike report "no Kubernetes cluster configured" instead of
  raising. `toggle_feature_flag` needs no external config; it mutates
  `config/feature_flags.yaml` directly.

Start the MCP servers, each in its own terminal (or `docker compose up`):

```bash
python mcp_servers/metrics_server.py
python mcp_servers/logs_server.py
python mcp_servers/scm_server.py
python mcp_servers/kb_server.py
python mcp_servers/slack_server.py
python mcp_servers/ops_server.py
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
appendix first. The invariants that must never regress:
- every write tool defaults `dry_run=True` and rejects a missing/expired `approval_token`
- `approval_token`s are independently re-validated inside `mcp_servers/ops_server.py`
  itself (via Redis), never just trusted from the caller
- the Logs agent (the one that ingests attacker-controlled text) never gets a write tool
- a tool not listed in `config/action_rollout.yaml`'s `enabled_tools` never executes
  for real, no matter how valid its approval token is
- `sentinel killswitch on` must disable every write tool within 5 seconds,
  checked independently by both `core/agent.py` and `mcp_servers/ops_server.py`
