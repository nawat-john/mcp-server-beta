"""The core loop: triage -> fan-out -> synthesize -> reflect -> (human) -> act.

See design doc sections 6 and 9.2/9.3 for the flow this implements.
"""

from __future__ import annotations

import asyncio
import uuid
from datetime import datetime, timezone
from pathlib import Path

import yaml

from agents import reviewer as reviewer_prompts
from agents import specialists
from agents import synthesizer as synthesizer_prompts
from agents import triage as triage_prompts
from agents import verification as verification_prompts
from core import approval, killswitch, telemetry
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

VERIFY_SETTLE_S = 120  # let the metric settle before judging whether the action helped

ROLLOUT_PATH = Path(__file__).resolve().parent.parent / "config" / "action_rollout.yaml"


def _enabled_tools() -> list[str]:
    """Design doc roadmap section 14's staged rollout - re-read on every call
    (not cached) so promoting a tool in config/action_rollout.yaml takes
    effect without a restart."""
    return (yaml.safe_load(ROLLOUT_PATH.read_text()) or {}).get("enabled_tools", [])


class NoEvidenceError(RuntimeError):
    """Every specialist failed or timed out - hand off to a human."""


class Orchestrator:
    def __init__(
        self,
        agents: dict[str, Agent],
        state: IncidentStore,
        comms,
        pool: MCPPool,
        *,
        shadow_mode: bool = True,
    ):
        self.agents = agents
        self.state = state
        self.comms = comms
        self.pool = pool
        # Sprint 3 DoD (design doc roadmap section 14): brief posted, no
        # action proposed or approved. Sprint 4 (mcp-ops, the approval gate,
        # RBAC, the kill switch) is what makes flipping this to `false` safe
        # to do - see investigate()'s branch below.
        self.shadow_mode = shadow_mode

    async def close(self) -> None:
        """Every MCP session the pool opened is a live streamable-http connection -
        call this when you're done with the orchestrator (see core/cli.py,
        api/main.py's shutdown handler, evals/run_eval.py) or they leak. Also
        closes the Postgres pools core/state.py and core/telemetry.py open,
        and the Redis connections core/approval.py and core/killswitch.py open.
        """
        await self.pool.close()
        await self.state.close()
        await telemetry.close()
        await approval.close()
        await killswitch.close()

    async def fan_out(self, incident: Incident, targets: list[str]) -> list:
        """Ask every target specialist at once - total time is the slowest one, not the sum."""
        await telemetry.fanout_start(incident.id, targets)

        async def ask(name: str):
            agent = self.agents[name]
            prompt = specialists.build_prompt(name, incident.summary, incident.created_at.isoformat())
            try:
                raw = await asyncio.wait_for(
                    agent.run(prompt, incident_id=incident.id), timeout=FANOUT_TIMEOUT_S
                )
                evidence = specialists.parse_evidence(name, raw)
                await telemetry.evidence_parsed(incident.id, name, evidence.confidence)
                return evidence
            except asyncio.TimeoutError:
                await telemetry.warn(incident.id, f"{name} timed out")
                return None
            except Exception as e:  # noqa: BLE001 - one specialist failing must not sink fan-out
                await telemetry.error(incident.id, f"{name} failed: {e}")
                return None

        results = await asyncio.gather(*[ask(t) for t in targets])
        evidence = [e for e in results if e is not None]
        succeeded = [e.agent for e in evidence]
        await telemetry.fanout_end(incident.id, succeeded, [t for t in targets if t not in succeeded])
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
            await telemetry.triage_decision(incident.id, severity, targets)
            return targets
        except Exception:
            await telemetry.warn(incident.id, "triage output didn't parse, falling back to all specialists")
            return list(specialists.QUESTIONS)

    async def diagnose(self, incident: Incident) -> Incident:
        evidence = incident.evidence

        for round_num in range(MAX_REFLECTION_ROUNDS + 1):
            raw = await self.agents["synthesizer"].run(
                synthesizer_prompts.build_prompt(incident.summary, evidence), incident_id=incident.id
            )
            incident.hypotheses, incident.proposed_actions = synthesizer_prompts.parse(raw)
            incident.evidence = evidence
            await telemetry.hypothesis_ranked(incident.id, incident.hypotheses)

            if round_num == MAX_REFLECTION_ROUNDS:
                break  # cap reflection rounds so this can't loop forever

            raw_review = await self.agents["reviewer"].run(
                reviewer_prompts.build_prompt(incident.hypotheses, evidence), incident_id=incident.id
            )
            verdict = reviewer_prompts.parse(raw_review)
            await telemetry.reflection_verdict(
                incident.id, verdict["verdict"], verdict.get("reasoning", ""), verdict.get("missing_from", [])
            )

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

        # The real cross-process credential mcp_servers/ops_server.py checks -
        # core/approval.py minted this the moment a human clicked Approve.
        token = await approval.get_token(incident.id, action.tool)
        call_args = {**action.args, "approval_token": token}

        # dry-run first, always - see config/agents.yaml and mcp_servers/ops_server.py
        dry = await action_agent._call(action.tool, {**call_args, "dry_run": True}, incident.id)
        await telemetry.action_dryrun(incident.id, action.tool, str(dry))
        await self.comms.post_incident_update(incident.id, f"dry-run: {dry}")

        if action.tool not in _enabled_tools():
            # Design doc roadmap section 14's staged rollout - this tool
            # hasn't been promoted yet. The dry-run above is still useful
            # signal; the real call is skipped and a human takes it from here.
            await telemetry.info(incident.id, f"{action.tool} not yet promoted for real execution - handing off")
            await self.comms.post_incident_update(
                incident.id,
                f"🔒 `{action.tool}` isn't promoted for real execution yet (staged rollout) - "
                "dry-run above is accurate, but a human needs to run this one manually.",
            )
            incident.state = IncidentState.HANDED_OFF
            await self.state.save(incident)
            return

        result = await action_agent._call(action.tool, {**call_args, "dry_run": False}, incident.id)
        await telemetry.action_executed(incident.id, action.tool, str(result))
        await self.comms.post_incident_update(incident.id, f"done: {result}")

        incident.state = IncidentState.VERIFYING
        await self.state.save(incident)

        await asyncio.sleep(VERIFY_SETTLE_S)  # let the metric settle before judging it
        check = await self.agents["metrics"].run(
            f"has the original symptom ({incident.summary}) improved since {action.tool} ran?",
            incident_id=incident.id,
        )
        await telemetry.verification_result(incident.id, check)

        # Design doc section 6.3's state diagram: VERIFYING -metric didn't
        # improve-> back to INVESTIGATING. Deliberately does *not* auto-retry
        # another action - a fresh action always needs a fresh human
        # approval, never an automatic loop (false-action-rate 0% is the one
        # metric this project trades everything else to protect).
        metrics_agent = self.agents["metrics"]
        improved = await verification_prompts.judge_improved(
            metrics_agent.client, metrics_agent.model, incident.summary, check
        )
        if improved:
            incident.state = IncidentState.RESOLVED
        else:
            incident.state = IncidentState.INVESTIGATING
            await self.comms.post_incident_update(
                incident.id, f"⚠️ `{action.tool}` didn't resolve the symptom - back to investigating: {check}"
            )
        await self.state.save(incident)

    async def investigate(
        self, alert_summary: str, service: str, *, dry: bool = False, created_at: datetime | None = None
    ) -> Incident:
        """Top-level entry point used by api/main.py, core/cli.py, and evals/run_eval.py.

        `created_at` defaults to now; evals/run_eval.py passes each golden
        case's `frozen_at` instead, so specialists reason in that incident's
        actual timeframe rather than guessing relative-time tool args off
        today's date (see agents/specialists.py's incident_time).

        `dry=True` (CLI, evals) skips all Slack contact - this is what lets
        `sentinel investigate` and the eval suite run without mcp-slack up.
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

        if not dry:
            # Thread first, evidence second - every later Slack post (brief,
            # dry-run/action updates, follow-up replies) targets this thread.
            # "" (no SLACK_BOT_TOKEN configured) must stay None, not a fake ts.
            thread_ts = await self.comms.create_incident_thread(incident.summary, incident.severity)
            incident.slack_thread_ts = thread_ts or None
        await self.state.save(incident)

        incident.evidence = await self.fan_out(incident, targets)
        incident = await self.diagnose(incident)

        if not dry:
            if self.shadow_mode:
                # Sprint 3 DoD: post the brief, collect 👍/👎, stop - no
                # action proposed or approved (design doc roadmap section 14).
                await self.comms.post_shadow_brief(incident)
            elif incident.proposed_actions:
                await approval.request_approval(incident, incident.proposed_actions[0], self.state, self.comms)

        return incident
