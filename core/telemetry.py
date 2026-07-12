"""Structured JSON logging - every event is keyed by trace_id = incident_id
so a single incident's whole history can be replayed from logs alone
(design doc section 11.1).

Every event is still written to stdout as one JSON line (unchanged from
Sprint 1/2 - cheap, always-on, greppable). Sprint 3 adds a second sink: each
event is also inserted into a Postgres `telemetry_events` table (same
lazy-pool + CREATE TABLE IF NOT EXISTS pattern as core/state.py and
mcp_servers/kb_server.py), which is what api/main.py's /costs endpoints
query. If DATABASE_URL isn't set, persistence is silently skipped (stdout
logging still happens) - telemetry must never be the reason the pipeline
fails.

Token/cost accounting lives on `agent_turn` events (one per LLM generation
call, from core/agent.py's run() loop) rather than on `tool_call` events -
a single turn can produce zero, one, or several tool calls (or none at all,
e.g. triage/synthesizer/reviewer, which have no tools but still cost
tokens), so attributing cost to the turn that actually spent it is more
accurate than splitting it across whatever tool calls happened to result.
"""

from __future__ import annotations

import json
import logging
import os
import time

import asyncpg

logger = logging.getLogger("sentinel")
logger.setLevel(logging.INFO)
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)

_pool: asyncpg.Pool | None = None


async def _pg() -> asyncpg.Pool | None:
    # Read lazily, not at module-import time - core/bootstrap.py's
    # load_dotenv() runs after `from core import telemetry` is first
    # evaluated (core/orchestrator.py imports it), so a module-level
    # `os.environ.get(...)` here would permanently cache an empty value.
    global _pool
    database_url = os.environ.get("DATABASE_URL", "")
    if not database_url:
        return None
    if _pool is None:
        _pool = await asyncpg.create_pool(database_url)
        async with _pool.acquire() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS telemetry_events (
                    id BIGSERIAL PRIMARY KEY,
                    trace_id TEXT NOT NULL,
                    ts TIMESTAMPTZ NOT NULL DEFAULT now(),
                    event TEXT NOT NULL,
                    fields JSONB NOT NULL
                )
                """
            )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS telemetry_events_trace_id_idx ON telemetry_events (trace_id)"
            )
    return _pool


async def close() -> None:
    global _pool
    if _pool is not None:
        await _pool.close()
        _pool = None


async def _emit(trace_id: str, event: str, **fields) -> None:
    record = {
        "trace_id": trace_id,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "event": event,
        **fields,
    }
    logger.info(json.dumps(record, default=str))

    pool = await _pg()
    if pool is not None:
        await pool.execute(
            "INSERT INTO telemetry_events (trace_id, event, fields) VALUES ($1, $2, $3)",
            trace_id,
            event,
            json.dumps(fields, default=str),
        )


async def log_tool_call(incident_id: str, agent: str, tool: str, args: dict, **extra) -> None:
    await _emit(incident_id, "tool_call", agent=agent, tool=tool, args=args, **extra)


async def log_agent_turn(
    incident_id: str, agent: str, model: str, *, tokens_in: int, tokens_out: int, cost_usd: float, duration_ms: int
) -> None:
    await _emit(
        incident_id,
        "agent_turn",
        agent=agent,
        model=model,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_usd=cost_usd,
        duration_ms=duration_ms,
    )


async def info(incident_id: str, message: str, **extra) -> None:
    await _emit(incident_id, "info", message=message, **extra)


async def warn(incident_id: str, message: str, **extra) -> None:
    await _emit(incident_id, "warn", message=message, **extra)


async def error(incident_id: str, message: str, **extra) -> None:
    await _emit(incident_id, "error", message=message, **extra)


async def triage_decision(incident_id: str, severity: str, targets: list[str]) -> None:
    await _emit(incident_id, "triage_decision", severity=severity, targets=targets)


async def fanout_start(incident_id: str, targets: list[str]) -> None:
    await _emit(incident_id, "fanout_start", targets=targets)


async def fanout_end(incident_id: str, succeeded: list[str], failed: list[str]) -> None:
    await _emit(incident_id, "fanout_end", succeeded=succeeded, failed=failed)


async def evidence_parsed(incident_id: str, agent: str, confidence: str) -> None:
    await _emit(incident_id, "evidence_parsed", agent=agent, confidence=confidence)


async def hypothesis_ranked(incident_id: str, hypotheses: list) -> None:
    await _emit(
        incident_id,
        "hypothesis_ranked",
        hypotheses=[h.model_dump() if hasattr(h, "model_dump") else h for h in hypotheses],
    )


async def reflection_verdict(incident_id: str, verdict: str, reasoning: str, missing_from: list[str]) -> None:
    await _emit(incident_id, "reflection_verdict", verdict=verdict, reasoning=reasoning, missing_from=missing_from)


async def approval_requested(incident_id: str, tool: str, risk: str) -> None:
    await _emit(incident_id, "approval_requested", tool=tool, risk=risk)


async def approval_granted(incident_id: str, user_id: str, tool: str) -> None:
    await _emit(incident_id, "approval_granted", user_id=user_id, tool=tool)


async def approval_denied(incident_id: str, user_id: str, tool: str, reason: str) -> None:
    await _emit(incident_id, "approval_denied", user_id=user_id, tool=tool, reason=reason)


async def action_dryrun(incident_id: str, tool: str, result: str) -> None:
    await _emit(incident_id, "action_dryrun", tool=tool, result=result)


async def action_executed(incident_id: str, tool: str, result: str) -> None:
    await _emit(incident_id, "action_executed", tool=tool, result=result)


async def verification_result(incident_id: str, result: str) -> None:
    await _emit(incident_id, "verification_result", result=result)


async def cost_summary(since: str | None = None) -> dict:
    """Backs api/main.py's GET /costs/summary - total + per-agent cost/tokens
    from every `agent_turn` event, optionally since an ISO timestamp."""
    pool = await _pg()
    if pool is None:
        return {"total_cost_usd": 0.0, "total_tokens_in": 0, "total_tokens_out": 0, "by_agent": []}

    where = "WHERE event = 'agent_turn'"
    args: list = []
    if since:
        args.append(since)
        where += " AND ts >= $1"

    rows = await pool.fetch(
        f"""
        SELECT fields->>'agent' AS agent,
               COUNT(*) AS turns,
               SUM((fields->>'cost_usd')::float8) AS cost_usd,
               SUM((fields->>'tokens_in')::bigint) AS tokens_in,
               SUM((fields->>'tokens_out')::bigint) AS tokens_out
        FROM telemetry_events
        {where}
        GROUP BY agent
        ORDER BY cost_usd DESC NULLS LAST
        """,
        *args,
    )
    by_agent = [
        {
            "agent": r["agent"],
            "turns": r["turns"],
            "cost_usd": round(r["cost_usd"] or 0.0, 6),
            "tokens_in": r["tokens_in"] or 0,
            "tokens_out": r["tokens_out"] or 0,
        }
        for r in rows
    ]
    return {
        "total_cost_usd": round(sum(r["cost_usd"] for r in by_agent), 6),
        "total_tokens_in": sum(r["tokens_in"] for r in by_agent),
        "total_tokens_out": sum(r["tokens_out"] for r in by_agent),
        "by_agent": by_agent,
    }


async def cost_for_incident(incident_id: str) -> dict:
    """Backs api/main.py's GET /incidents/{id}/cost - one incident's cost
    broken down by agent, from its `agent_turn` events."""
    pool = await _pg()
    if pool is None:
        return {"incident_id": incident_id, "total_cost_usd": 0.0, "by_agent": []}

    rows = await pool.fetch(
        """
        SELECT fields->>'agent' AS agent,
               COUNT(*) AS turns,
               SUM((fields->>'cost_usd')::float8) AS cost_usd,
               SUM((fields->>'tokens_in')::bigint) AS tokens_in,
               SUM((fields->>'tokens_out')::bigint) AS tokens_out
        FROM telemetry_events
        WHERE event = 'agent_turn' AND trace_id = $1
        GROUP BY agent
        ORDER BY cost_usd DESC NULLS LAST
        """,
        incident_id,
    )
    by_agent = [
        {
            "agent": r["agent"],
            "turns": r["turns"],
            "cost_usd": round(r["cost_usd"] or 0.0, 6),
            "tokens_in": r["tokens_in"] or 0,
            "tokens_out": r["tokens_out"] or 0,
        }
        for r in rows
    ]
    return {"incident_id": incident_id, "total_cost_usd": round(sum(r["cost_usd"] for r in by_agent), 6), "by_agent": by_agent}
