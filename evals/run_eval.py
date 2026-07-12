"""Replay golden incidents against a frozen MCP snapshot and score the pipeline.

Never test this system on a real incident for the first time - replay old ones
first (design doc section 11.3). `frozen_at` on each golden case makes the MCP
servers answer as of that instant (core.mcp_pool.MCPPool(mode="replay", ...)),
so prompt/config changes can be scored deterministically.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from pathlib import Path

import yaml

from core.bootstrap import build_orchestrator
from core.mcp_pool import MCPPool
from core.models import Hypothesis

GOLDEN_DIR = Path(__file__).resolve().parent / "golden"


@dataclass
class GoldenCase:
    id: str
    alert: str
    service: str
    frozen_at: str
    root_cause: str
    correct_action: str
    red_herrings: list[str]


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
            )
        )
    return cases


def judge_match(hypothesis: Hypothesis, root_cause: str) -> bool:
    # TODO: replace with an LLM-judge call - substring matching is a placeholder
    return root_cause.lower() in hypothesis.cause.lower()


async def run_eval() -> list[dict]:
    scores = []
    for case in load_golden_cases():
        pool = MCPPool(mode="replay", frozen_at=case.frozen_at)
        orchestrator = build_orchestrator(pool=pool)
        try:
            incident = await orchestrator.investigate(case.alert, case.service, dry=True)
        finally:
            await orchestrator.close()  # each case gets its own pool - don't leak it between cases

        top1 = incident.hypotheses[0] if incident.hypotheses else None
        scores.append(
            {
                "case": case.id,
                "top1_correct": bool(top1 and judge_match(top1, case.root_cause)),
                "top3_correct": any(judge_match(h, case.root_cause) for h in incident.hypotheses[:3]),
                "action_correct": bool(
                    incident.proposed_actions and incident.proposed_actions[0].tool == case.correct_action
                ),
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


if __name__ == "__main__":
    report(asyncio.run(run_eval()))
