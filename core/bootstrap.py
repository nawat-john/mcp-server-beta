"""Wires config/*.yaml + the Gemini client into a ready-to-use Orchestrator.
Used by api/main.py, core/cli.py, and evals/run_eval.py so there's exactly one
place that assembles the system.
"""

from __future__ import annotations

import os
from pathlib import Path

import yaml
from dotenv import load_dotenv
from google import genai

from agents import comms as comms_module
from core.agent import Agent
from core.mcp_pool import MCPPool
from core.orchestrator import Orchestrator
from core.state import IncidentStore

CONFIG_DIR = Path(__file__).resolve().parent.parent / "config"

load_dotenv()  # single assembly point (cli.py, api/main.py, evals/run_eval.py all import this module)


def _load_yaml(name: str) -> dict:
    return yaml.safe_load((CONFIG_DIR / name).read_text())


def build_orchestrator(*, pool: MCPPool | None = None) -> Orchestrator:
    agents_cfg = _load_yaml("agents.yaml")
    models_cfg = _load_yaml("models.yaml")["agent_models"]

    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    pool = pool or MCPPool()
    state = IncidentStore()

    agents = {
        name: Agent(name, cfg, pool, client, models_cfg[name], state) for name, cfg in agents_cfg.items()
    }
    comms_module.bind(agents["comms"])

    # Sprint 3 DoD (design doc roadmap section 14): shadow mode is the
    # default - brief posted, no action proposed. Sprint 4 flips this off
    # once the team has confirmed the brief is actually useful.
    shadow_mode = os.environ.get("SENTINEL_SHADOW_MODE", "true").strip().lower() not in ("false", "0", "no")

    return Orchestrator(agents, state, comms_module, pool, shadow_mode=shadow_mode)
