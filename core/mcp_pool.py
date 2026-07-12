"""Owns one client connection per MCP server, config-driven from config/servers.yaml.

mode="live" talks to the configured streamable-http endpoints. mode="replay"
answers from a frozen snapshot instead, so prompt/config changes can be scored
in evals/run_eval.py without touching real systems (design doc section 11.3).
"""

from __future__ import annotations

from pathlib import Path

import yaml

CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "servers.yaml"


class MCPPool:
    def __init__(self, mode: str = "live", frozen_at: str | None = None):
        self.mode = mode
        self.frozen_at = frozen_at
        self._servers: dict = yaml.safe_load(CONFIG_PATH.read_text())
        self._sessions: dict[str, object] = {}

    async def _session(self, server: str):
        if server not in self._sessions:
            # TODO: open a streamable-http MCP ClientSession against
            # self._servers[server]["url"] and cache it here.
            raise NotImplementedError(f"no live connection wired up yet for {server}")
        return self._sessions[server]

    async def list_tools(self, server: str) -> list[dict]:
        if self.mode == "replay":
            return REPLAY_TOOL_SCHEMAS.get(server, [])
        session = await self._session(server)
        result = await session.list_tools()
        return [t.model_dump() for t in result.tools]

    async def call(self, server: str, tool_name: str, args: dict):
        if self.mode == "replay":
            return replay_call(server, tool_name, args, self.frozen_at)
        session = await self._session(server)
        result = await session.call_tool(tool_name, args)
        return result.content

    async def close(self) -> None:
        for session in self._sessions.values():
            await session.close()  # type: ignore[attr-defined]


# TODO: populate from evals/golden/*.yaml snapshots
REPLAY_TOOL_SCHEMAS: dict[str, list[dict]] = {}


def replay_call(server: str, tool_name: str, args: dict, frozen_at: str | None):
    raise NotImplementedError("wire up evals/golden snapshots here")
