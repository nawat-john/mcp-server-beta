"""Read-only MCP server over Confluence + a pgvector index of past incidents
(design doc section 4.4).
"""

from __future__ import annotations

import argparse
import os

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("mcp-kb")

CONFLUENCE_URL = os.environ.get("CONFLUENCE_URL", "")
CONFLUENCE_TOKEN = os.environ.get("CONFLUENCE_TOKEN", "")
DATABASE_URL = os.environ.get("DATABASE_URL", "")  # pgvector-backed past-incident search


@mcp.tool()
def search_runbook(query: str, service: str) -> str:
    """Return the closest-matching runbook steps."""
    raise NotImplementedError


@mcp.tool()
def search_past_incidents(symptoms: str) -> str:
    """Return past incidents with similar symptoms + what fixed them (pgvector similarity search)."""
    raise NotImplementedError


@mcp.tool()
def get_service_ownership(service: str) -> str:
    """Return the owning team, escalation contact, and dependencies."""
    raise NotImplementedError


@mcp.prompt()
def postmortem_template(incident_id: str) -> str:
    """Postmortem-writing template, pre-filled with the incident's id."""
    raise NotImplementedError


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", default="streamable-http")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8085)
    args = parser.parse_args()
    mcp.settings.host = args.host
    mcp.settings.port = args.port
    mcp.run(transport=args.transport)
