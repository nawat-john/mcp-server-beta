"""The human-in-the-loop gate every write action must clear (design doc section 9.4).

No write tool call succeeds without a token minted here, and tokens expire in
TOKEN_TTL_SECONDS - core/agent.py checks is_valid() on every call to a
`requires_approval` agent, and mcp_servers/ops_server.py independently
re-validates the actual token string via validate_token() before executing
anything, since it runs in a different, isolated process (design doc section
10.3) and must not just trust whatever the caller claims. Both sides read
the same Redis-backed store so a token minted here is real regardless of
which process is checking it - the security boundary is that only a real
Slack approval click (on_slack_approve) ever writes one, not that the
validation code is private to one process.
"""

from __future__ import annotations

import json
import os
import secrets

import redis.asyncio as redis

from core import telemetry
from core.models import Incident, IncidentState
from core.state import IncidentStore

TOKEN_TTL_SECONDS = 300  # design doc's 5-minute TOKEN_TTL

_client: redis.Redis | None = None


def _redis() -> redis.Redis:
    global _client
    if _client is None:
        # Read lazily, not at import time - see core/state.py's DATABASE_URL note.
        _client = redis.from_url(os.environ.get("REDIS_URL", "redis://localhost:6379/0"))
    return _client


async def close() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


def _token_key(token: str) -> str:
    return f"sentinel:approval:{token}"


def _by_tool_key(incident_id: str, tool: str) -> str:
    return f"sentinel:approval:by-tool:{incident_id}:{tool}"


async def _mint_token(incident_id: str, tool: str, approved_by: str, service: str) -> str:
    token = secrets.token_urlsafe(32)
    payload = json.dumps(
        {"incident_id": incident_id, "tool": tool, "approved_by": approved_by, "service": service}
    )
    r = _redis()
    # Two keys, same TTL: the token itself (what mcp-ops validates) and a
    # by-(incident,tool) lookup (what core/agent.py's cheap in-process check
    # and get_token() use) - both expire together, so they can't drift.
    await r.set(_token_key(token), payload, ex=TOKEN_TTL_SECONDS)
    await r.set(_by_tool_key(incident_id, tool), token, ex=TOKEN_TTL_SECONDS)
    return token


async def is_valid(incident_id: str, tool_name: str) -> bool:
    return bool(await _redis().exists(_by_tool_key(incident_id, tool_name)))


async def get_token(incident_id: str, tool_name: str) -> str | None:
    """Used by core/orchestrator.py's execute_action to fetch the real token
    to pass along as the `approval_token` tool argument."""
    token = await _redis().get(_by_tool_key(incident_id, tool_name))
    return token.decode() if token else None


async def validate_token(token: str) -> dict | None:
    """Used by mcp_servers/ops_server.py's own approval check. Returns
    {incident_id, tool, approved_by, service} or None if missing/expired.
    """
    raw = await _redis().get(_token_key(token))
    return json.loads(raw) if raw else None


async def request_approval(incident: Incident, action, state: IncidentStore, comms) -> None:
    """Post the approval buttons to Slack and return - execution resumes from
    on_slack_approve once a human clicks, which may be any amount of time later.
    """
    incident.state = IncidentState.AWAITING_APPROVAL
    await state.save(incident)  # persist before waiting - the process may not survive the wait
    await telemetry.approval_requested(incident.id, action.tool, action.risk)

    await comms.post_approval_request(
        incident_id=incident.id,
        action=action,
        risk=action.risk,
        reversible=action.reversible,
    )


async def on_slack_approve(
    incident_id: str,
    user_id: str,
    action_idx: int,
    state: IncidentStore,
    comms,
    rbac,
    orchestrator,
) -> None:
    """Called from POST /slack/interactions when someone clicks Approve."""
    incident = await state.load(incident_id)

    if incident.state != IncidentState.AWAITING_APPROVAL:
        return  # double-click, or a click after the approval window closed

    action = incident.proposed_actions[action_idx]
    if not rbac.can_approve(user_id, incident.severity, action.risk):
        reason = "not authorized to approve an action at this risk level"
        await comms.reply_ephemeral(user_id, f"you are {reason}")
        await telemetry.approval_denied(incident_id, user_id, action.tool, reason)
        return

    incident.approved_by = user_id
    incident.state = IncidentState.ACTING
    await state.save(incident)

    await _mint_token(incident_id, action.tool, user_id, incident.service)
    await telemetry.approval_granted(incident_id, user_id, action.tool)

    await orchestrator.execute_action(incident, action_idx)
