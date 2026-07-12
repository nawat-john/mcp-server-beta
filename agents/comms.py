"""Thin wrapper over the `comms` Agent's mcp-slack tools (design doc section 4.6).

core.bootstrap.build_orchestrator() calls bind() once at startup; everything
else in the codebase (core.approval, core.orchestrator) just imports this
module and calls its functions.
"""

from __future__ import annotations

from core.agent import Agent

_agent: Agent | None = None


def bind(agent: Agent) -> None:
    global _agent
    _agent = agent


async def post_incident_update(incident_id: str, markdown: str) -> None:
    assert _agent is not None, "call agents.comms.bind() before using this module"
    await _agent._call("post_incident_update", {"incident_id": incident_id, "markdown": markdown}, incident_id)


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


async def reply_ephemeral(user_id: str, text: str) -> None:
    # TODO: mcp-slack doesn't expose an ephemeral-reply tool yet - add one, or
    # post via the Slack Web API directly from api/slack.py.
    raise NotImplementedError
