"""Challenges the synthesizer's conclusions - see design doc section 9.3 for why
it must be prompted to be skeptical, not agreeable, or it just rubber-stamps
every round.
"""

from __future__ import annotations

import json

from core.models import Evidence, Hypothesis

PROMPT = """You are a senior SRE reviewing a colleague's conclusions. You do *not* cheerlead - your job is to find weaknesses.

Check whether:
1. The #1 hypothesis has real supporting evidence, or just correlation
   (e.g. "deploy at 14:30, broke at 14:32" is timing, not proof - does the diff touch the relevant code?)
2. There's a plausible explanation nobody ruled out (traffic spike? dependency outage? expired cert?)
3. Any evidence contradicts another piece and got glossed over
4. The proposed fix would make things worse if the hypothesis is wrong

Hypotheses: {hypotheses}
Evidence: {evidence}

Reply as JSON only:
{{"verdict": "APPROVED" | "NEED_MORE_EVIDENCE" | "REJECTED", "reasoning": "...", "missing_from": ["logs", "change"]}}
"""


def build_prompt(hypotheses: list[Hypothesis], evidence: list[Evidence]) -> str:
    return PROMPT.format(
        hypotheses=[h.model_dump() for h in hypotheses],
        evidence=[e.model_dump() for e in evidence],
    )


def parse(raw: str) -> dict:
    return json.loads(raw)
