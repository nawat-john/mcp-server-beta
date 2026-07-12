"""Haiku-fast severity classification + specialist selection (design doc section 5/6.1)."""

from __future__ import annotations

import json

from agents.specialists import QUESTIONS

PROMPT = """Classify this incident's severity and choose which specialists should investigate.

Available specialists: {specialists}
Incident: {summary}

Reply as JSON only: {{"severity": "SEV1"|"SEV2"|"SEV3"|"SEV4", "specialists": [...]}}
"""


def build_prompt(summary: str) -> str:
    return PROMPT.format(specialists=list(QUESTIONS), summary=summary)


def parse(raw: str) -> tuple[str, list[str]]:
    data = json.loads(raw)
    return data["severity"], data["specialists"]
