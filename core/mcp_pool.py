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
answers from a frozen snapshot instead, so prompt/config changes can be scored
in evals/run_eval.py without touching real systems (design doc section 11.3).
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
    def __init__(self, mode: str = "live", frozen_at: str | None = None):
        self.mode = mode
        self.frozen_at = frozen_at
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
            return replay_call(server, tool_name, args, self.frozen_at)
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


# TODO: populate from evals/golden/*.yaml snapshots
REPLAY_TOOL_SCHEMAS: dict[str, list[dict]] = {}


def replay_call(server: str, tool_name: str, args: dict, frozen_at: str | None):
    raise NotImplementedError("wire up evals/golden snapshots here")
