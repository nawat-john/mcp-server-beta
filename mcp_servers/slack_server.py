"""Real Slack Web API implementation over `slack_sdk` - design doc section 4.6.

Sprint 3 adds a 4th tool beyond the design doc's original three:
`post_incident_brief` posts the shadow-mode Incident Brief (design doc
roadmap section 14's Sprint 3 DoD - brief only, no approve button) with
feedback buttons. `request_approval`'s Block Kit rendering (the Sprint 4
path, once shadow mode is off) reuses api/slack.py's build_approval_blocks.

Needs its own read-only Postgres connection to resolve `incident_id ->
slack_thread_ts` (and, for request_approval, the full incident) - same "MCP
server owns its own DB access, no import from core/ at runtime" boundary
mcp_servers/kb_server.py already establishes for its pgvector queries; the
`incidents` table itself is owned by core/state.py (imported here only for
the pydantic model, not for its Postgres logic). The CREATE TABLE here is
defensive/idempotent in case this process starts before that one ever has.

Degrades gracefully (returns a "(no SLACK_BOT_TOKEN configured...)" string
instead of raising) when SLACK_BOT_TOKEN is unset, same pattern as
mcp_servers/kb_server.py's Confluence tools when CONFLUENCE_URL is unset -
so the rest of the pipeline can still be exercised without a real Slack app.
"""

from __future__ import annotations

import argparse
import json
import os

import asyncpg
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP
from slack_sdk.web.async_client import AsyncWebClient

from api.slack import build_approval_blocks
from core.models import Incident

load_dotenv()  # run standalone (`python slack_server.py`), so load ../.env ourselves

mcp = FastMCP("mcp-slack")

SLACK_BOT_TOKEN = os.environ.get("SLACK_BOT_TOKEN", "")
SLACK_INCIDENTS_CHANNEL = os.environ.get("SLACK_INCIDENTS_CHANNEL", "#incidents")
DATABASE_URL = os.environ.get("DATABASE_URL", "")

_slack_client: AsyncWebClient | None = None
_pg_pool: asyncpg.Pool | None = None


def _slack() -> AsyncWebClient:
    global _slack_client
    if _slack_client is None:
        _slack_client = AsyncWebClient(token=SLACK_BOT_TOKEN)
    return _slack_client


async def _pg() -> asyncpg.Pool:
    global _pg_pool
    if _pg_pool is None:
        if not DATABASE_URL:
            raise RuntimeError("DATABASE_URL not set - can't resolve incident -> Slack thread")
        _pg_pool = await asyncpg.create_pool(DATABASE_URL)
        async with _pg_pool.acquire() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS incidents (
                    id TEXT PRIMARY KEY,
                    slack_thread_ts TEXT,
                    data JSONB NOT NULL,
                    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
    return _pg_pool


async def _thread_ts(incident_id: str) -> str:
    pool = await _pg()
    row = await pool.fetchrow("SELECT slack_thread_ts FROM incidents WHERE id = $1", incident_id)
    if row is None or row["slack_thread_ts"] is None:
        raise RuntimeError(f"incident {incident_id!r} has no Slack thread yet - create_incident_thread wasn't called")
    return row["slack_thread_ts"]


async def _load_incident(incident_id: str) -> Incident:
    pool = await _pg()
    row = await pool.fetchrow("SELECT data FROM incidents WHERE id = $1", incident_id)
    if row is None:
        raise RuntimeError(f"no incident {incident_id!r} on file")
    return Incident.model_validate_json(row["data"])


@mcp.tool()
async def create_incident_thread(title: str, severity: str) -> str:
    """Create a new #incidents thread and return its thread_ts.

    Returns "" (not a descriptive placeholder) when SLACK_BOT_TOKEN is unset -
    core/orchestrator.py stores this return value verbatim into
    `incident.slack_thread_ts`, so anything other than a real ts or empty
    string would corrupt that column.
    """
    if not SLACK_BOT_TOKEN:
        return ""
    resp = await _slack().chat_postMessage(channel=SLACK_INCIDENTS_CHANNEL, text=f"{severity} · {title}")
    return resp["ts"]


@mcp.tool()
async def post_incident_update(incident_id: str, markdown: str) -> str:
    """Post a plain-text update into the incident's Slack thread."""
    if not SLACK_BOT_TOKEN:
        return f"(no SLACK_BOT_TOKEN configured - would have posted to {incident_id}: {markdown})"
    thread_ts = await _thread_ts(incident_id)
    await _slack().chat_postMessage(channel=SLACK_INCIDENTS_CHANNEL, thread_ts=thread_ts, text=markdown, mrkdwn=True)
    return "posted"


@mcp.tool()
async def post_incident_brief(incident_id: str, blocks_json: str) -> str:
    """Post a pre-rendered Block Kit message - the Sprint 3 shadow-mode
    Incident Brief from agents/comms.py's post_shadow_brief (see
    api/slack.py's render_shadow_brief) - into the incident's Slack thread.
    """
    if not SLACK_BOT_TOKEN:
        return f"(no SLACK_BOT_TOKEN configured - would have posted the brief for {incident_id})"
    thread_ts = await _thread_ts(incident_id)
    blocks = json.loads(blocks_json)
    await _slack().chat_postMessage(
        channel=SLACK_INCIDENTS_CHANNEL, thread_ts=thread_ts, blocks=blocks, text="Incident Brief"
    )
    return "posted"


@mcp.tool()
async def request_approval(incident_id: str, action: str, risk: str) -> str:
    """Post approval buttons; a human clicking one drives core.approval.on_slack_approve.

    Sprint 4 path - not reached while SENTINEL_SHADOW_MODE is on.
    """
    if not SLACK_BOT_TOKEN:
        return f"(no SLACK_BOT_TOKEN configured - would have requested approval for {incident_id}.{action})"
    incident = await _load_incident(incident_id)
    proposed = next((a for a in incident.proposed_actions if a.tool == action), None)
    if proposed is None:
        raise RuntimeError(f"incident {incident_id} has no proposed action {action!r}")
    thread_ts = await _thread_ts(incident_id)
    blocks = build_approval_blocks(incident, proposed)
    await _slack().chat_postMessage(
        channel=SLACK_INCIDENTS_CHANNEL, thread_ts=thread_ts, blocks=blocks, text=f"Approval requested: {action}"
    )
    return "posted"


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", default="streamable-http")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8084)
    args = parser.parse_args()
    mcp.settings.host = args.host
    mcp.settings.port = args.port
    mcp.run(transport=args.transport)
