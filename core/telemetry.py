"""Structured JSON logging - every event is keyed by trace_id = incident_id
so a single incident's whole history can be replayed from logs alone
(design doc section 11.1).
"""

from __future__ import annotations

import json
import logging
import time

logger = logging.getLogger("sentinel")
logger.setLevel(logging.INFO)
if not logger.handlers:
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.addHandler(handler)


def _emit(trace_id: str, event: str, **fields) -> None:
    record = {
        "trace_id": trace_id,
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "event": event,
        **fields,
    }
    logger.info(json.dumps(record, default=str))


def log_tool_call(incident_id: str, agent: str, tool: str, args: dict, **extra) -> None:
    _emit(incident_id, "tool_call", agent=agent, tool=tool, args=args, **extra)


def info(incident_id: str, message: str, **extra) -> None:
    _emit(incident_id, "info", message=message, **extra)


def warn(incident_id: str, message: str, **extra) -> None:
    _emit(incident_id, "warn", message=message, **extra)


def error(incident_id: str, message: str, **extra) -> None:
    _emit(incident_id, "error", message=message, **extra)
