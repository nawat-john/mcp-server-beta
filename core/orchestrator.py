"""The core loop: triage -> fan-out -> synthesize -> reflect -> (human) -> act.

See design doc sections 6 and 9.2/9.3 for the flow this implements.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone

from agents import reviewer as reviewer_prompts
from agents import specialists
from agents import synthesizer as synthesizer_prompts
from agents import triage as triage_prompts
from core import approval, telemetry
from core.agent import Agent
from core.mcp_pool import MCPPool
from core.models import Incident, IncidentState
from core.state import IncidentStore

MAX_REFLECTION_ROUNDS = 2
# A single stuck specialist must not stall the whole incident. 90s (not the
# design doc's target ~15s) to leave room for core/agent.py's 429 backoff
# retries - on gemini-3.1-flash-lite's confirmed 15 req/min free tier, a
# specialist that needs several tool-calling turns can hit the rate limit
# more than once in one agent.run() call (observed live during Sprint 2
# testing). Tighten this back down once running against a paid tier / higher
# RPM quota.
FANOUT_TIMEOUT_S = 90


class NoEvidenceError(RuntimeError):
    """Every specialist failed or timed out - hand off to a human."""


class Orchestrator:
    def __init__(self, agents: dict[str, Agent], state: IncidentStore, comms, pool: MCPPool):
        self.agents = agents
        self.state = state
        self.comms = comms
        self.pool = pool

    async def close(self) -> None:
        """Every MCP session the pool opened is a live streamable-http connection -
        call this when you're done with the orchestrator (see core/cli.py,
        api/main.py's shutdown handler, evals/run_eval.py) or they leak.
        """
        await self.pool.close()

    async def fan_out(self, incident: Incident, targets: list[str]) -> list:
        """Ask every target specialist at once - total time is the slowest one, not the sum."""

        async def ask(name: str):
            agent = self.agents[name]
            prompt = specialists.build_prompt(name, incident.summary, incident.created_at.isoformat())
            try:
                raw = await asyncio.wait_for(
                    agent.run(prompt, incident_id=incident.id), timeout=FANOUT_TIMEOUT_S
                )
                return specialists.parse_evidence(name, raw)
            except asyncio.TimeoutError:
                telemetry.warn(incident.id, f"{name} timed out")
                return None
            except Exception as e:  # noqa: BLE001 - one specialist failing must not sink fan-out
                telemetry.error(incident.id, f"{name} failed: {e}")
                return None

        results = await asyncio.gather(*[ask(t) for t in targets])
        evidence = [e for e in results if e is not None]
        if not evidence:
            raise NoEvidenceError("every specialist failed - hand off to a human")
        return evidence

    async def triage(self, incident: Incident) -> list[str]:
        raw = await self.agents["triage"].run(
            triage_prompts.build_prompt(incident.summary), incident_id=incident.id
        )
        try:
            severity, targets = triage_prompts.parse(raw)
            incident.severity = severity
            return targets
        except Exception:
            telemetry.warn(incident.id, "triage output didn't parse, falling back to all specialists")
            return list(specialists.QUESTIONS)

    async def diagnose(self, incident: Incident) -> Incident:
        evidence = incident.evidence

        for round_num in range(MAX_REFLECTION_ROUNDS + 1):
            raw = await self.agents["synthesizer"].run(
                synthesizer_prompts.build_prompt(incident.summary, evidence), incident_id=incident.id
            )
            incident.hypotheses, incident.proposed_actions = synthesizer_prompts.parse(raw)
            incident.evidence = evidence

            if round_num == MAX_REFLECTION_ROUNDS:
                break  # cap reflection rounds so this can't loop forever

            raw_review = await self.agents["reviewer"].run(
                reviewer_prompts.build_prompt(incident.hypotheses, evidence), incident_id=incident.id
            )
            verdict = reviewer_prompts.parse(raw_review)
            telemetry.info(incident.id, "reflection_verdict", **verdict)

            if verdict["verdict"] == "APPROVED":
                break
            if verdict["verdict"] == "NEED_MORE_EVIDENCE":
                # targeted re-query, not a full fan-out replay
                evidence = evidence + await self.fan_out(incident, verdict["missing_from"])

        incident.state = IncidentState.DIAGNOSED
        await self.state.save(incident)
        return incident

    async def execute_action(self, incident: Incident, action_idx: int) -> None:
        action = incident.proposed_actions[action_idx]
        action_agent = self.agents["action"]

        # dry-run first, always - see config/agents.yaml and mcp_servers/ops_server.py
        dry = await action_agent._call(action.tool, {**action.args, "dry_run": True}, incident.id)
        await self.comms.post_incident_update(incident.id, f"dry-run: {dry}")

        result = await action_agent._call(action.tool, {**action.args, "dry_run": False}, incident.id)
        await self.comms.post_incident_update(incident.id, f"done: {result}")

        incident.state = IncidentState.VERIFYING
        await self.state.save(incident)

        await asyncio.sleep(120)  # let the metric settle before judging it
        check = await self.agents["metrics"].run(
            f"has the original symptom ({incident.summary}) improved since {action.tool} ran?",
            incident_id=incident.id,
        )
        telemetry.info(incident.id, "verification_result", result=check)
        incident.state = IncidentState.RESOLVED
        await self.state.save(incident)

    async def investigate(
        self, alert_summary: str, service: str, *, dry: bool = False, created_at: datetime | None = None
    ) -> Incident:
        """Top-level entry point used by api/main.py, core/cli.py, and evals/run_eval.py.

        `created_at` defaults to now; evals/run_eval.py passes each golden
        case's `frozen_at` instead, so specialists reason in that incident's
        actual timeframe rather than guessing relative-time tool args off
        today's date (see agents/specialists.py's incident_time).
        """
        incident = Incident(
            id=f"inc-{uuid.uuid4().hex[:12]}",
            state=IncidentState.TRIAGING,
            service=service,
            severity="SEV3",
            summary=alert_summary,
            created_at=created_at or datetime.now(timezone.utc),
        )
        await self.state.save(incident)

        targets = await self.triage(incident)
        incident.state = IncidentState.INVESTIGATING
        await self.state.save(incident)

        incident.evidence = await self.fan_out(incident, targets)
        incident = await self.diagnose(incident)

        if incident.proposed_actions and not dry:
            await approval.request_approval(incident, incident.proposed_actions[0], self.state, self.comms)

        return incident
