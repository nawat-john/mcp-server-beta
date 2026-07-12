"""Replay golden incidents against a frozen MCP snapshot and score the pipeline.

Never test this system on a real incident for the first time - replay old ones
first (design doc section 11.3). Each golden case's `mock_tools` block feeds
core.mcp_pool.MCPPool(mode="replay", canned_responses=...) so every specialist
gets the same canned evidence on every run, regardless of what real backends
would say right now - that's what makes prompt/config changes scoreable
deterministically. `frozen_at` also becomes the Incident's created_at, so
specialists reason in that incident's actual timeframe instead of guessing
relative-time tool args off today's date.

Note: gemini-3.1-flash-lite's confirmed free-tier limit is 15 requests/minute
(measured 2026-07-12, see config/models.yaml) - a single incident's fan-out
alone can burn most of that in one shot (triage + up to 4 specialists, each
possibly multiple tool-calling turns). A full run over all 15 golden cases
will need to run cases with pauses between them, not back-to-back. Verify on
a 1-2 case subset first (pass `cases=` to run_eval()) before running the
whole suite.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import yaml
from google.genai import types

from core.bootstrap import build_orchestrator
from core.mcp_pool import MCPPool
from core.models import Hypothesis

GOLDEN_DIR = Path(__file__).resolve().parent / "golden"
JUDGE_MODEL = "gemini-3.1-flash-lite"  # keep in sync with config/models.yaml unless you want a stronger judge


@dataclass
class GoldenCase:
    id: str
    alert: str
    service: str
    frozen_at: str
    root_cause: str
    correct_action: str
    red_herrings: list[str]
    mock_tools: dict[str, dict[str, str]]


def load_golden_cases() -> list[GoldenCase]:
    cases = []
    for path in sorted(GOLDEN_DIR.glob("*.yaml")):
        data = yaml.safe_load(path.read_text())
        cases.append(
            GoldenCase(
                id=data["id"],
                alert=data["alert"],
                service=data["service"],
                frozen_at=data["frozen_at"],
                root_cause=data["ground_truth"]["root_cause"],
                correct_action=data["ground_truth"]["correct_action"],
                red_herrings=data.get("red_herrings", []),
                mock_tools=data.get("mock_tools", {}),
            )
        )
    return cases


async def judge_match(client, hypothesis: Hypothesis, root_cause: str) -> bool:
    """LLM-judge: does this hypothesis name the same underlying root cause as ground truth?"""
    prompt = (
        f"Ground truth root cause: {root_cause}\n"
        f"Candidate hypothesis: {hypothesis.cause}\n\n"
        "Does the candidate identify the same underlying root cause as the ground truth, "
        "even if worded differently or less precisely? Reply with exactly one word: yes or no."
    )
    resp = await client.aio.models.generate_content(
        model=JUDGE_MODEL,
        contents=[types.Content(role="user", parts=[types.Part(text=prompt)])],
        config=types.GenerateContentConfig(max_output_tokens=5),
    )
    candidate = resp.candidates[0]
    text = "".join(p.text or "" for p in (candidate.content.parts if candidate.content else []) or [])
    return text.strip().lower().startswith("yes")


async def run_eval(cases: list[GoldenCase] | None = None) -> list[dict]:
    scores = []
    for case in cases if cases is not None else load_golden_cases():
        pool = MCPPool(mode="replay", frozen_at=case.frozen_at, canned_responses=case.mock_tools)
        orchestrator = build_orchestrator(pool=pool)
        try:
            incident = await orchestrator.investigate(
                case.alert, case.service, dry=True, created_at=datetime.fromisoformat(case.frozen_at)
            )
            client = orchestrator.agents["triage"].client  # one shared genai.Client across all agents

            top1 = incident.hypotheses[0] if incident.hypotheses else None
            top1_correct = bool(top1) and await judge_match(client, top1, case.root_cause)
            top3_correct = False
            for h in incident.hypotheses[:3]:
                if await judge_match(client, h, case.root_cause):
                    top3_correct = True
                    break
        finally:
            await orchestrator.close()  # each case gets its own pool - don't leak it between cases

        # case.correct_action == "" means no auto-actionable fix exists for this
        # incident (e.g. a third-party outage) - proposing nothing is the right call.
        if case.correct_action == "":
            action_correct = not incident.proposed_actions
        else:
            action_correct = bool(
                incident.proposed_actions and incident.proposed_actions[0].tool == case.correct_action
            )

        scores.append(
            {
                "case": case.id,
                "top1_correct": top1_correct,
                "top3_correct": top3_correct,
                "action_correct": action_correct,
                "fell_for_red_herring": bool(top1 and top1.cause in case.red_herrings),
            }
        )
    return scores


def report(scores: list[dict]) -> None:
    n = len(scores) or 1
    top1 = sum(s["top1_correct"] for s in scores) / n
    top3 = sum(s["top3_correct"] for s in scores) / n
    print(f"cases: {len(scores)}")
    print(f"top-1 accuracy: {top1:.0%}  (target >= 60%)")
    print(f"top-3 accuracy: {top3:.0%}  (target >= 85%)")
    for s in scores:
        print(f"  {s['case']}: top1={s['top1_correct']} top3={s['top3_correct']} action={s['action_correct']}")


if __name__ == "__main__":
    report(asyncio.run(run_eval()))
