"""Root-cause ranking + remediation proposals.

Deliberately has no tools of its own (config/agents.yaml: servers: []) - it
reasons only over the evidence specialists already compressed, which is what
keeps its context small and its reasoning sharp (design doc section 3).
"""

from __future__ import annotations

import json

from core.models import Evidence, Hypothesis, ProposedAction

PROMPT = """You are the incident synthesizer. You have no tools - reason only from the evidence below.

Incident: {summary}

Evidence:
{evidence}

Rank root-cause hypotheses by likelihood (highest first) and propose remediation(s).
Reply as JSON only:
{{"hypotheses": [{{"rank": 1, "cause": "...", "likelihood": 0.78, "supporting": ["change", "logs"], "contradicting": []}}],
  "actions": [{{"tool": "rollback_deploy", "args": {{"service": "...", "to_sha": "..."}}, "risk": "medium", "rationale": "...", "reversible": true}}]}}
"""


def build_prompt(summary: str, evidence: list[Evidence]) -> str:
    bundled = "\n\n".join(f"[{e.agent}] ({e.confidence}) {e.finding}" for e in evidence)
    return PROMPT.format(summary=summary, evidence=bundled)


def parse(raw: str) -> tuple[list[Hypothesis], list[ProposedAction]]:
    data = json.loads(raw)
    hypotheses = [Hypothesis(**h) for h in data.get("hypotheses", [])]
    actions = [ProposedAction(**a) for a in data.get("actions", [])]
    return hypotheses, actions
