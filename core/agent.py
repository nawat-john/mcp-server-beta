"""The one LLM-loop class every agent instance is built from. What an agent may
see and do is entirely a function of its config/agents.yaml entry - there is no
per-agent subclass (design doc section 9.1).

Runs on the Gemini API via the `google-genai` SDK. That SDK's exact surface
(esp. how function-response Content/role is expressed) moves fast - re-check
https://ai.google.dev/gemini-api/docs/function-calling against whatever
`google-genai` version is pinned in pyproject.toml before relying on this in
production.
"""

from __future__ import annotations

import asyncio
import re

from google import genai
from google.genai import errors, types

from core import telemetry
from core.mcp_pool import MCPPool
from core.state import IncidentStore

MAX_TURNS = 6  # hard stop so a confused tool-use loop can't run forever
MAX_OUTPUT_TOKENS = 1024
MAX_RATE_LIMIT_RETRIES = 3  # gemini-3.1-flash-lite's free tier is 15 req/min - a single
# incident's fan-out can burn through most of that in one shot (confirmed live,
# see config/models.yaml). Retry 429s instead of failing the specialist outright.

_RETRY_DELAY_RE = re.compile(r"retry in ([\d.]+)s", re.IGNORECASE)


async def _generate_with_retry(client: genai.Client, **kwargs):
    for attempt in range(MAX_RATE_LIMIT_RETRIES + 1):
        try:
            return await client.aio.models.generate_content(**kwargs)
        except errors.ClientError as e:
            if e.code != 429 or attempt == MAX_RATE_LIMIT_RETRIES:
                raise
            m = _RETRY_DELAY_RE.search(e.message or "")
            delay = float(m.group(1)) + 1 if m else 5.0 * (attempt + 1)
            await asyncio.sleep(delay)


def _to_gemini_tools(mcp_tools: list[dict]) -> list[types.Tool]:
    """MCP's {name, description, inputSchema} -> Gemini's FunctionDeclaration."""
    if not mcp_tools:
        return []
    declarations = [
        types.FunctionDeclaration(
            name=t["name"],
            description=t.get("description", ""),
            parameters=t.get("inputSchema"),
        )
        for t in mcp_tools
    ]
    return [types.Tool(function_declarations=declarations)]


class Agent:
    def __init__(
        self,
        name: str,
        cfg: dict,
        pool: MCPPool,
        client: genai.Client,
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
        tools = _to_gemini_tools(await self._tools())
        contents: list[types.Content] = [types.Content(role="user", parts=[types.Part(text=prompt)])]

        config_kwargs = {"tools": tools, "max_output_tokens": MAX_OUTPUT_TOKENS}
        if self.cfg.get("response_json"):
            # forces the model's final text turn to be valid JSON - see
            # agents/triage.py, agents/synthesizer.py, agents/reviewer.py's parse()
            config_kwargs["response_mime_type"] = "application/json"

        for _ in range(MAX_TURNS):
            response = await _generate_with_retry(
                self.client,
                model=self.model,
                contents=contents,
                config=types.GenerateContentConfig(**config_kwargs),
            )
            candidate = response.candidates[0]
            if candidate.content is None or not candidate.content.parts:
                # e.g. a MAX_TOKENS or safety finish with no actual content - nothing to
                # continue the conversation from, so stop here instead of crashing on
                # `for p in None`.
                return f"(model produced no content - finish_reason={candidate.finish_reason})"

            contents.append(candidate.content)

            function_calls = [p.function_call for p in candidate.content.parts if p.function_call]
            if not function_calls:
                return "".join(p.text or "" for p in candidate.content.parts)

            response_parts = []
            for fc in function_calls:
                try:
                    result = await self._call(fc.name, dict(fc.args or {}), incident_id)
                    response_parts.append(
                        types.Part.from_function_response(name=fc.name, response={"result": str(result)})
                    )
                except PermissionError as e:
                    response_parts.append(
                        types.Part.from_function_response(name=fc.name, response={"error": str(e)})
                    )
            contents.append(types.Content(role="user", parts=response_parts))

        raise RuntimeError(f"agent {self.name} exceeded {MAX_TURNS} turns without finishing")


def _approval_is_valid(incident_id: str, tool_name: str) -> bool:
    from core import approval  # local import - approval imports Agent-adjacent modules too

    return approval.is_valid(incident_id, tool_name)
