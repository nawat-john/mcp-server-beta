"""Opens a fresh streamable-http MCP session per call, scoped entirely within
the calling coroutine - it does not cache a persistent connection per server.

That's a deliberate tradeoff, not an oversight: core/orchestrator.py's
fan_out() runs specialists concurrently via asyncio.gather, each in its own
task. The MCP SDK's streamable-http transport opens an anyio task group tied
to whichever task first entered its context manager; a session cached here
and closed later from a *different* task (e.g. the orchestrator's own task,
after fan_out returns) hits anyio's "Attempted to exit cancel scope in a
different task than it was entered in". Per-call connections sidestep that
entirely at the cost of a handshake per call - acceptable, since a Gemini
round-trip (seconds) already dwarfs an MCP handshake (milliseconds). Revisit
only if that stops being true.

Any server's URL can be overridden with an MCP_<NAME>_URL env var (e.g.
MCP_METRICS_URL) - that's how docker-compose.yml points containers at each
other by service name instead of localhost, without a second copy of the URL
map.

mode="live" talks to the configured streamable-http endpoints. mode="replay"
answers from `canned_responses` instead - a {server: {tool: response_text}}
map that evals/run_eval.py builds from each golden case's `mock_tools` block -
so prompt/config changes can be scored deterministically without touching
real systems (design doc section 11.3). Replay tool *schemas* are static
(hardcoded below): specialists only ever call the same handful of tools with
predictable argument shapes, so one canned answer per (server, tool) is
enough for eval purposes - no per-argument matching.
"""

from __future__ import annotations

import os
from contextlib import asynccontextmanager
from pathlib import Path

import yaml
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "servers.yaml"


def _env_override(server: str) -> str | None:
    var = "MCP_" + server.upper().replace("-", "_") + "_URL"
    return os.environ.get(var)


class MCPPool:
    def __init__(
        self,
        mode: str = "live",
        frozen_at: str | None = None,
        canned_responses: dict[str, dict[str, str]] | None = None,
    ):
        self.mode = mode
        self.frozen_at = frozen_at
        self.canned_responses = canned_responses or {}
        self._servers: dict = yaml.safe_load(CONFIG_PATH.read_text())

    def _url(self, server: str) -> str:
        return _env_override(server) or self._servers[server]["url"]

    @asynccontextmanager
    async def _session(self, server: str):
        async with streamablehttp_client(self._url(server)) as (read, write, _):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session

    async def list_tools(self, server: str) -> list[dict]:
        if self.mode == "replay":
            return REPLAY_TOOL_SCHEMAS.get(server, [])
        async with self._session(server) as session:
            result = await session.list_tools()
        # by_alias=True so the dict key is `inputSchema` (the MCP wire name),
        # matching what core/agent.py's Gemini FunctionDeclaration converter expects.
        return [t.model_dump(by_alias=True) for t in result.tools]

    async def call(self, server: str, tool_name: str, args: dict) -> str:
        if self.mode == "replay":
            return self.canned_responses.get(server, {}).get(
                tool_name, f"(replay) no canned response for {server}.{tool_name} - check the golden case's mock_tools"
            )
        async with self._session(server) as session:
            result = await session.call_tool(tool_name, args)
        text = "\n".join(getattr(block, "text", str(block)) for block in result.content)
        if result.isError:
            raise RuntimeError(f"{server}.{tool_name} failed: {text}")
        return text

    async def close(self) -> None:
        """No persistent connections to close - kept as a stable shutdown hook
        (see core/cli.py, api/main.py, evals/run_eval.py) in case connection
        pooling comes back later.
        """


def _schema(name: str, properties: dict[str, str], required: list[str] | None = None) -> dict:
    return {
        "name": name,
        "description": name,
        "inputSchema": {
            "type": "object",
            "properties": {k: {"type": v} for k, v in properties.items()},
            "required": required if required is not None else list(properties.keys()),
        },
    }


# Mirrors the real tool signatures in mcp_servers/*.py - kept here (not
# imported from those modules) so replay mode never needs mcp_servers/'s own
# dependencies (asyncpg, google-genai, ...) inside the core/api process.
REPLAY_TOOL_SCHEMAS: dict[str, list[dict]] = {
    "mcp-metrics": [
        _schema("query_range", {"promql": "string", "start": "string", "end": "string", "step": "string"}),
        _schema("list_service_slos", {"service": "string"}),
        _schema("find_anomalies", {"service": "string", "window": "string"}),
        _schema("get_dashboard_url", {"service": "string"}),
    ],
    "mcp-logs": [
        _schema(
            "search_logs",
            {"service": "string", "query": "string", "since": "string", "limit": "integer"},
            required=["service", "query", "since"],
        ),
        _schema("error_histogram", {"service": "string", "since": "string"}),
        _schema("sample_traces", {"service": "string", "min_duration_ms": "integer"}),
    ],
    "mcp-scm": [
        _schema("recent_deploys", {"service": "string", "since": "string"}),
        _schema("get_diff_summary", {"service": "string", "from_sha": "string", "to_sha": "string"}),
        _schema("get_pr", {"service": "string", "pr_number": "integer"}),
        _schema("list_feature_flags", {"service": "string"}),
    ],
    "mcp-kb": [
        _schema("search_runbook", {"query": "string", "service": "string"}),
        _schema("search_past_incidents", {"symptoms": "string"}),
        _schema("get_service_ownership", {"service": "string"}),
    ],
}
