"""Classifies whether a post-action verification check indicates the
original symptom improved - design doc section 6.3's state diagram has a
"VERIFYING -metric didn't improve-> back to INVESTIGATING" branch that
core/orchestrator.py's execute_action never actually implemented before
Sprint 4 (it always ended in RESOLVED). Same cheap, JSON-forced LLM-judge
shape as evals/run_eval.py's judge_match - reuses whichever agent already
ran the check (its model/client), rather than introducing a second
hardcoded model string outside config/models.yaml.
"""

from __future__ import annotations

from google.genai import types


async def judge_improved(client, model: str, symptom: str, check_text: str) -> bool:
    prompt = (
        f"Original symptom: {symptom}\n"
        f"Post-action verification check: {check_text}\n\n"
        "Does this check indicate the original symptom has improved or "
        "resolved? Reply with exactly one word: yes or no."
    )
    resp = await client.aio.models.generate_content(
        model=model,
        contents=[types.Content(role="user", parts=[types.Part(text=prompt)])],
        config=types.GenerateContentConfig(max_output_tokens=5),
    )
    candidate = resp.candidates[0]
    text = "".join(p.text or "" for p in (candidate.content.parts if candidate.content else []) or [])
    return text.strip().lower().startswith("yes")
