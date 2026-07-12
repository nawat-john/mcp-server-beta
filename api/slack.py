"""Block Kit rendering for the Incident Brief + approval buttons a human sees
in Slack (design doc section 9.4's mock).
"""

from __future__ import annotations

from core.models import Incident, ProposedAction

SEVERITY_EMOJI = {"SEV1": "\U0001f534", "SEV2": "\U0001f534", "SEV3": "\U0001f7e1", "SEV4": "⚪"}


def render_brief(incident: Incident) -> str:
    lines = [f"{SEVERITY_EMOJI.get(incident.severity, '')} {incident.severity} · {incident.service}"]
    lines.append("")
    lines.append("Hypotheses:")
    for h in incident.hypotheses:
        lines.append(f"{h.rank}. ({h.likelihood:.0%}) {h.cause}")
        for s in h.supporting:
            lines.append(f"   └ evidence: {s}")
        for c in h.contradicting:
            lines.append(f"   └ contradicts: {c}")
    return "\n".join(lines)


def render_shadow_brief(incident: Incident) -> list[dict]:
    """Sprint 3 shadow mode (design doc roadmap section 14's DoD): post the
    brief, but do *not* surface a proposed action or an approve button yet -
    that's gated on Sprint 4. Feedback buttons let the team mark whether the
    diagnosis itself was useful, independent of any action.
    """
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": render_brief(incident)}},
        {
            "type": "context",
            "elements": [{"type": "mrkdwn", "text": "\U0001f576️ shadow mode - diagnosis only, no action proposed"}],
        },
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "\U0001f44d Helpful"},
                    "action_id": "feedback_up",
                    "value": incident.id,
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "\U0001f44e Not helpful"},
                    "action_id": "feedback_down",
                    "value": incident.id,
                },
            ],
        },
    ]


def build_approval_blocks(incident: Incident, action: ProposedAction) -> list[dict]:
    """Slack Block Kit payload for the approval message."""
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": render_brief(incident)}},
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": f"*Proposed:* `{action.tool}` (risk: {action.risk} · "
                f"{'reversible' if action.reversible else 'not reversible'})\n{action.rationale}",
            },
        },
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": f"Approve {action.tool}"},
                    "style": "primary",
                    "action_id": "approve_action",
                    "value": incident.id,
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "Need more evidence"},
                    "action_id": "request_more_evidence",
                    "value": incident.id,
                },
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": "I'll handle it"},
                    "action_id": "hand_off",
                    "value": incident.id,
                },
            ],
        },
    ]
