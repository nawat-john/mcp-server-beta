"""Limited-write MCP server over the Slack Web API - design doc section 4.6."""

from __future__ import annotations

import argparse
import os

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("mcp-slack")

SLACK_BOT_TOKEN = os.environ.get("SLACK_BOT_TOKEN", "")


@mcp.tool()
def post_incident_update(incident_id: str, markdown: str) -> str:
    """Post an update into the incident's Slack thread."""
    raise NotImplementedError


@mcp.tool()
def request_approval(incident_id: str, action: str, risk: str) -> str:
    """Post approval buttons; a human clicking one drives core.approval.on_slack_approve."""
    raise NotImplementedError


@mcp.tool()
def create_incident_thread(title: str, severity: str) -> str:
    """Create a new #incidents thread and return its thread_ts."""
    raise NotImplementedError


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", default="streamable-http")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8084)
    args = parser.parse_args()
    mcp.settings.host = args.host
    mcp.settings.port = args.port
    mcp.run(transport=args.transport)
