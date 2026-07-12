"""The human-in-the-loop gate every write action must clear (design doc section 9.4).

No write tool call succeeds without a token minted here, and tokens expire in
TOKEN_TTL - core/agent.py checks is_valid() on every call to a
`requires_approval` agent.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from core import telemetry
from core.models import Incident, IncidentState
from core.state import IncidentStore

TOKEN_TTL = timedelta(minutes=5)

_valid_tokens: dict[tuple[str, str], datetime] = {}  # (incident_id, tool_name) -> expiry


def is_valid(incident_id: str, tool_name: str) -> bool:
    expiry = _valid_tokens.get((incident_id, tool_name))
    return expiry is not None and expiry > datetime.now(timezone.utc)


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

    _valid_tokens[(incident_id, action.tool)] = datetime.now(timezone.utc) + TOKEN_TTL
    await telemetry.approval_granted(incident_id, user_id, action.tool)

    await orchestrator.execute_action(incident, action_idx)
