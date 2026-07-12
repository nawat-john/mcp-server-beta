"""Prompt template shared by the read-only specialists (metrics/logs/change/knowledge).

They're all built from the same core.agent.Agent class and differ only by their
config/agents.yaml tool allow-list and the FOCUS_QUESTION below (design doc
section 5). Forcing every reply into this <=200-word shape is what keeps the
synthesizer's context small enough to reason well over (design doc section 5,
"why this format is mandatory").
"""

from __future__ import annotations

from core.models import Evidence

QUESTIONS = {
    "metrics": "which metric is abnormal, and when did it start drifting",
    "logs": "what new error pattern showed up, and when did it start",
    "change": "what deploy / config / feature flag changed in the 3h before the incident",
    "knowledge": "has this symptom happened before, and how was it fixed",
}

TEMPLATE = """You are the {domain} specialist on an SRE team.

Your job is to answer exactly one question: "{focus_question}"
Incident: {incident_summary}
Incident detected at: {incident_time} (UTC) - use this, not your own sense of "now",
whenever a tool needs a `since`/`start`/`end` argument.

Rules:
- Always use your tools to find real evidence. Never guess from general knowledge.
- Reply in <=200 words, in this exact shape:
    FINDING: what you found (1-3 lines)
    EVIDENCE: what you called + what it returned
    CONFIDENCE: high | medium | low
    TIMELINE: relevant timestamps (if any)
- If nothing looks wrong, say "FINDING: no anomaly found" - don't invent one.
- Never propose a fix. That's the synthesizer's job.
"""


def build_prompt(domain: str, incident_summary: str, incident_time: str) -> str:
    return TEMPLATE.format(
        domain=domain, focus_question=QUESTIONS[domain], incident_summary=incident_summary, incident_time=incident_time
    )


def parse_evidence(domain: str, raw: str) -> Evidence:
    # TODO: parse the FINDING/EVIDENCE/CONFIDENCE/TIMELINE block into structured
    # fields instead of dumping the whole reply into `finding`.
    return Evidence(agent=domain, finding=raw.strip()[:800], evidence=[], confidence="medium")
