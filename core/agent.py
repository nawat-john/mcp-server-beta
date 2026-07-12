"""The one LLM-loop class every agent instance is built from. What an agent may
see and do is entirely a function of its config/agents.yaml entry - there is no
per-agent subclass (design doc section 9.1).
"""

from __future__ import annotations

import anthropic

from core import telemetry
from core.mcp_pool import MCPPool
from core.state import IncidentStore

MAX_TURNS = 6  # hard stop so a confused tool-use loop can't run forever


class Agent:
    def __init__(
        self,
        name: str,
        cfg: dict,
        pool: MCPPool,
        client: anthropic.AsyncAnthropic,
        model: str,
        state: IncidentStore,
    ):
        self.name = name
        self.cfg = cfg
        self.pool = pool
        self.client = client
        self.model = model
        self.state = state

    async def _tools(self) -> list[dict]:
        """Only the tools in this agent's allow-list - not everything the server exposes."""
        tools = []
        for server in self.cfg.get("servers", []):
            for t in await self.pool.list_tools(server):
                if t["name"] in self.cfg.get("allow_tools", []):
                    tools.append(t)
        return tools

    async def _call(self, tool_name: str, args: dict, incident_id: str):
        # Second gate, independent of what the model was shown: catches a
        # hallucinated tool name or a prompt-injected instruction to call
        # something outside this agent's allow-list.
        if tool_name not in self.cfg.get("allow_tools", []):
            raise PermissionError(f"agent {self.name} may not call {tool_name}")

        if self.cfg.get("requires_approval") and not _approval_is_valid(incident_id, tool_name):
            raise PermissionError(f"{tool_name} requires human approval first")

        if self.cfg.get("can_write") and args.get("service"):
            incident = await self.state.load(incident_id)
            if args["service"] != incident.service:
                raise PermissionError(
                    f"refusing to touch {args['service']} - incident {incident_id} is scoped to {incident.service}"
                )

        telemetry.log_tool_call(incident_id, self.name, tool_name, args)
        server = self.cfg["servers"][0]
        return await self.pool.call(server, tool_name, args)

    async def run(self, prompt: str, incident_id: str) -> str:
        """Bounded tool-use loop. Returns the model's final text response."""
        tools = await self._tools()
        messages: list[dict] = [{"role": "user", "content": prompt}]

        for _ in range(MAX_TURNS):
            response = await self.client.messages.create(
                model=self.model,
                max_tokens=1024,
                tools=tools,
                messages=messages,
            )

            if response.stop_reason != "tool_use":
                return "".join(b.text for b in response.content if b.type == "text")

            messages.append({"role": "assistant", "content": response.content})
            tool_results = []
            for block in response.content:
                if block.type != "tool_use":
                    continue
                try:
                    result = await self._call(block.name, block.input, incident_id)
                    tool_results.append(
                        {"type": "tool_result", "tool_use_id": block.id, "content": str(result)}
                    )
                except PermissionError as e:
                    tool_results.append(
                        {
                            "type": "tool_result",
                            "tool_use_id": block.id,
                            "content": str(e),
                            "is_error": True,
                        }
                    )
            messages.append({"role": "user", "content": tool_results})

        raise RuntimeError(f"agent {self.name} exceeded {MAX_TURNS} turns without finishing")


def _approval_is_valid(incident_id: str, tool_name: str) -> bool:
    from core import approval  # local import - approval imports Agent-adjacent modules too

    return approval.is_valid(incident_id, tool_name)
