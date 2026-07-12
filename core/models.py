"""Pydantic data model - single source of truth for incident state (design doc section 7)."""

from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel


class IncidentState(str, Enum):
    TRIAGING = "triaging"
    INVESTIGATING = "investigating"
    DIAGNOSED = "diagnosed"
    AWAITING_APPROVAL = "awaiting_approval"
    ACTING = "acting"
    VERIFYING = "verifying"
    RESOLVED = "resolved"
    HANDED_OFF = "handed_off"  # handed off to a human


class Evidence(BaseModel):
    """One specialist's output - short, structured, citable."""

    agent: str  # "metrics" | "logs" | "change" | "knowledge"
    finding: str  # <=200 words
    evidence: list[str]  # ["query_range(promql=...) -> p99 3.1s"]
    confidence: str  # high | medium | low
    timeline: list[str] = []
    tool_calls: list[dict] = []  # raw calls, kept for audit - never fed back into context


class Hypothesis(BaseModel):
    rank: int
    cause: str
    likelihood: float  # 0.0-1.0
    supporting: list[str]  # references Evidence.agent
    contradicting: list[str] = []


class ProposedAction(BaseModel):
    tool: str  # "rollback_deploy"
    args: dict
    risk: str  # low | medium | high
    rationale: str
    reversible: bool


class Incident(BaseModel):
    id: str  # doubles as trace_id everywhere
    state: IncidentState
    service: str
    severity: str  # SEV1..SEV4
    summary: str
    created_at: datetime
    evidence: list[Evidence] = []
    hypotheses: list[Hypothesis] = []
    proposed_actions: list[ProposedAction] = []
    approved_by: str | None = None
    slack_thread_ts: str | None = None
    transcript: list[dict] = []  # conversation with the human (US-2)
