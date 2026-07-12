"""Thin wrapper over the `comms` Agent's mcp-slack tools (design doc section 4.6).

core.bootstrap.build_orchestrator() calls bind() once at startup; everything
else in the codebase (core.approval, core.orchestrator) just imports this
module and calls its functions.
"""

from __future__ import annotations

import json
import os

from slack_sdk.web.async_client import AsyncWebClient

from core.agent import Agent

_agent: Agent | None = None

SLACK_INCIDENTS_CHANNEL = os.environ.get("SLACK_INCIDENTS_CHANNEL", "#incidents")
_slack_client: AsyncWebClient | None = None


def bind(agent: Agent) -> None:
    global _agent
    _agent = agent


async def post_incident_update(incident_id: str, markdown: str) -> None:
    assert _agent is not None, "call agents.comms.bind() before using this module"
    await _agent._call("post_incident_update", {"incident_id": incident_id, "markdown": markdown}, incident_id)


async def post_shadow_brief(incident) -> None:
    """Sprint 3 shadow mode (design doc roadmap section 14's DoD): post the
    Incident Brief with 👍/👎 feedback buttons - no approve button, no
    proposed action surfaced. See api/slack.py's render_shadow_brief.
    """
    from api.slack import render_shadow_brief  # local import - keeps agents/ free of api's import chain at module load

    assert _agent is not None, "call agents.comms.bind() before using this module"
    blocks = render_shadow_brief(incident)
    await _agent._call(
        "post_incident_brief",
        {"incident_id": incident.id, "blocks_json": json.dumps(blocks)},
        incident.id,
    )


async def post_approval_request(incident_id: str, action, risk: str, reversible: bool) -> None:
    assert _agent is not None, "call agents.comms.bind() before using this module"
    await _agent._call(
        "request_approval",
        {"incident_id": incident_id, "action": action.tool, "risk": risk},
        incident_id,
    )


async def create_incident_thread(title: str, severity: str) -> str:
    assert _agent is not None, "call agents.comms.bind() before using this module"
    return await _agent._call("create_incident_thread", {"title": title, "severity": severity}, incident_id="")


def _slack() -> AsyncWebClient | None:
    global _slack_client
    token = os.environ.get("SLACK_BOT_TOKEN", "")
    if not token:
        return None
    if _slack_client is None:
        _slack_client = AsyncWebClient(token=token)
    return _slack_client


async def reply_ephemeral(user_id: str, text: str) -> None:
    """Called from api/main.py's request-handling path (RBAC rejections,
    feedback acks), not from inside an Agent's tool-call loop - so this goes
    straight through slack_sdk rather than through the MCP server, per this
    function's original TODO.
    """
    client = _slack()
    if client is None:
        return  # no SLACK_BOT_TOKEN configured locally - nothing to send
    await client.chat_postEphemeral(channel=SLACK_INCIDENTS_CHANNEL, user=user_id, text=text)
