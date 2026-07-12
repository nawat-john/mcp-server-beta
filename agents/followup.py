"""Prompt builder for follow-up questions asked inside an incident's Slack
thread (US-2, design doc section 2) - api/main.py's /slack/events handler
calls this after resolving the thread back to its incident via
core/state.py's load_by_thread_ts.

Unlike the specialists in agents/specialists.py, this agent isn't answering
one fixed question - it's answering whatever the human actually asked, using
the incident's existing evidence + prior transcript as context so it doesn't
re-derive things Sprint 1/2's fan-out already found. It still has tools (see
config/agents.yaml's `followup` entry, all four read-only servers) for
anything the existing evidence doesn't cover, e.g. "what did that deploy
change?" -> get_diff_summary/get_pr.
"""

from __future__ import annotations

from core.models import Incident

TEMPLATE = """You are the on-call assistant for this incident, answering a follow-up
question from the engineer working it. Use your tools if the answer needs
evidence beyond what's already below - never guess.

Incident: {incident_summary} ({service}, {severity})
Detected at: {incident_time} (UTC) - use this, not your own sense of "now",
whenever a tool needs a since/start/end argument.

Evidence gathered so far:
{evidence}

Conversation so far:
{transcript}

New question: {question}

Reply in <=150 words, plain prose - this goes straight into a Slack thread,
not a structured report.
"""


def build_prompt(incident: Incident, question: str) -> str:
    evidence = "\n".join(f"- [{e.agent}] {e.finding}" for e in incident.evidence) or "(none yet)"
    transcript = "\n".join(f"{t['role']}: {t['text']}" for t in incident.transcript) or "(none yet)"
    return TEMPLATE.format(
        incident_summary=incident.summary,
        service=incident.service,
        severity=incident.severity,
        incident_time=incident.created_at.isoformat(),
        evidence=evidence,
        transcript=transcript,
        question=question,
    )
