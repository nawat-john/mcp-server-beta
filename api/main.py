"""FastAPI gateway - auth/RBAC in front of the orchestrator (design doc section 3).

trace_id = incident_id on every request that touches an in-flight incident.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from contextlib import asynccontextmanager
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request

from agents import followup as followup_prompts
from core import approval, rbac, telemetry
from core.bootstrap import build_orchestrator
from core.models import IncidentState

orchestrator = build_orchestrator()


@asynccontextmanager
async def _lifespan(app: FastAPI):
    yield
    await orchestrator.close()  # each MCP session is a live connection - don't leak it on shutdown


app = FastAPI(title="Sentinel", lifespan=_lifespan)


@app.post("/webhook/alert")
async def alert_webhook(payload: dict):
    """Alertmanager -> Incident. Kicks off the pipeline in design doc section 6.1."""
    alert = payload["alerts"][0]
    summary = alert["annotations"].get("summary", alert["labels"].get("alertname", "unknown alert"))
    service = alert["labels"].get("service", "unknown")

    incident = await orchestrator.investigate(summary, service)
    return {"incident_id": incident.id, "state": incident.state}


@app.post("/slack/events")
async def slack_events(request: Request):
    """Handles messages typed into an incident's thread, e.g. "what did that
    deploy change?" (US-2) - routed to the `followup` agent (agents/followup.py).
    """
    body = await request.body()
    _verify_slack_request(request, body)
    payload = json.loads(body)

    if payload.get("type") == "url_verification":  # Slack's one-time app-setup handshake
        return {"challenge": payload["challenge"]}

    event = payload.get("event", {})
    # Only plain human messages replying inside an existing thread - skip our
    # own posts (bot_id set), edits/joins/etc (subtype set), and the thread's
    # own root message (thread_ts == ts means "starts a thread", not "replies
    # in one").
    if event.get("type") != "message" or event.get("bot_id") or event.get("subtype"):
        return {"ok": True}
    thread_ts = event.get("thread_ts")
    if not thread_ts or thread_ts == event.get("ts"):
        return {"ok": True}

    incident = await orchestrator.state.load_by_thread_ts(thread_ts)
    if incident is None:
        return {"ok": True}  # not one of Sentinel's incident threads

    question = event.get("text", "")
    incident.transcript.append({"role": "user", "user_id": event.get("user", ""), "text": question})

    answer = await orchestrator.agents["followup"].run(
        followup_prompts.build_prompt(incident, question), incident_id=incident.id
    )
    incident.transcript.append({"role": "assistant", "text": answer})
    await orchestrator.state.save(incident)

    await orchestrator.comms.post_incident_update(incident.id, answer)
    return {"ok": True}


@app.post("/slack/interactions")
async def slack_interactions(request: Request):
    """Fired when someone clicks a button - approval buttons (core/approval.py,
    Sprint 4) or the shadow-mode brief's 👍/👎 feedback buttons (Sprint 3).
    """
    body = await request.body()
    _verify_slack_request(request, body)
    form = parse_qs(body.decode())
    payload = json.loads(form["payload"][0])

    user_id = payload["user"]["id"]
    action = payload["actions"][0]
    action_id = action["action_id"]
    incident_id = action["value"]

    if action_id in ("feedback_up", "feedback_down"):
        vote = "up" if action_id == "feedback_up" else "down"
        await orchestrator.state.record_feedback(incident_id, user_id, vote)
        await orchestrator.comms.reply_ephemeral(user_id, f"thanks, logged {'👍' if vote == 'up' else '👎'}")
    elif action_id == "approve_action":
        # Sentinel only ever proposes/asks approval for proposed_actions[0] -
        # see core/orchestrator.py's investigate().
        await approval.on_slack_approve(incident_id, user_id, 0, orchestrator.state, orchestrator.comms, rbac, orchestrator)
    elif action_id == "hand_off":
        incident = await orchestrator.state.load(incident_id)
        incident.state = IncidentState.HANDED_OFF
        await orchestrator.state.save(incident)
        await orchestrator.comms.reply_ephemeral(user_id, "handed off - Sentinel will stop here")
    elif action_id == "request_more_evidence":
        await orchestrator.comms.reply_ephemeral(user_id, "noted - ask a follow-up in this thread and I'll dig in")

    return {"ok": True}


@app.get("/costs/summary")
async def costs_summary(since: str | None = None):
    """Cost dashboard, part 1: aggregate cost/tokens by agent (design doc
    section 11.1/12) - `since` is an optional ISO timestamp."""
    return await telemetry.cost_summary(since)


@app.get("/incidents/{incident_id}/cost")
async def incident_cost(incident_id: str):
    """Cost dashboard, part 2: one incident's cost broken down by agent."""
    return await telemetry.cost_for_incident(incident_id)


def _verify_slack_request(request: Request, body: bytes) -> None:
    timestamp = request.headers.get("X-Slack-Request-Timestamp", "")
    signature = request.headers.get("X-Slack-Signature", "")
    if not timestamp or abs(time.time() - int(timestamp)) > 60 * 5:
        # Replay protection - Slack's own recommendation. A signature alone
        # never expires, so without this a captured request could be replayed
        # forever.
        raise HTTPException(status_code=401, detail="stale Slack request")
    secret = os.environ["SLACK_SIGNING_SECRET"].encode()
    basestring = b"v0:" + timestamp.encode() + b":" + body
    expected = "v0=" + hmac.new(secret, basestring, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(status_code=401, detail="invalid Slack signature")
