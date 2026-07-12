"""Shared read-only kill switch (design doc section 10.4) - disables every
write action instantly, without a redeploy. Backed by Redis so both this
process's in-process check (core/agent.py::_call, before any `can_write`
tool call) and the isolated mcp-ops process's own independent check
(mcp_servers/ops_server.py) agree on the same state - that's the whole
point of putting it in Redis rather than an env var or in-memory flag.

`sentinel killswitch on|off|status` (core/cli.py) is the operator interface.
"""

from __future__ import annotations

import os

import redis.asyncio as redis

KEY = "sentinel:readonly_mode"  # mirrored in mcp_servers/ops_server.py's own check

_client: redis.Redis | None = None


def _redis() -> redis.Redis:
    global _client
    if _client is None:
        # Read lazily, not at import time - core/bootstrap.py's load_dotenv()
        # can run after this module is first imported (see core/state.py's
        # DATABASE_URL note for the exact same failure mode).
        _client = redis.from_url(os.environ.get("REDIS_URL", "redis://localhost:6379/0"))
    return _client


async def is_readonly() -> bool:
    value = await _redis().get(KEY)
    return value == b"1"


async def set_readonly(on: bool) -> None:
    await _redis().set(KEY, "1" if on else "0")


async def close() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None
