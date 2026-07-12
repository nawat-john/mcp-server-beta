"""FastAPI gateway - auth/RBAC in front of the orchestrator (design doc section 3).

trace_id = incident_id on every request that touches an in-flight incident.
"""

from __future__ import annotations

import hashlib
import hmac
import os
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request

from core import approval, rbac
from core.bootstrap import build_orchestrator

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
    """Handles messages typed into #incidents, e.g. "what did that deploy change?" (US-2)."""
    _verify_slack_request(request, await request.body())
    # TODO: parse the Slack event payload and route it into the relevant
    # incident's transcript / a follow-up question to the orchestrator.
    raise NotImplementedError


@app.post("/slack/interactions")
async def slack_interactions(request: Request):
    """Fired when someone clicks an approval button - see core/approval.py."""
    _verify_slack_request(request, await request.body())
    # TODO: parse the Block Kit interaction payload (incident_id, user_id,
    # action_idx from api/slack.py's button `value`s), then:
    # await approval.on_slack_approve(incident_id, user_id, action_idx,
    #                                  orchestrator.state, orchestrator.comms, rbac, orchestrator)
    raise NotImplementedError


def _verify_slack_request(request: Request, body: bytes) -> None:
    timestamp = request.headers.get("X-Slack-Request-Timestamp", "")
    signature = request.headers.get("X-Slack-Signature", "")
    secret = os.environ["SLACK_SIGNING_SECRET"].encode()
    basestring = b"v0:" + timestamp.encode() + b":" + body
    expected = "v0=" + hmac.new(secret, basestring, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise HTTPException(status_code=401, detail="invalid Slack signature")
