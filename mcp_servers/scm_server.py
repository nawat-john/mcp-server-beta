"""Read-only MCP server over GitHub/ArgoCD - design doc section 4.3.

get_diff_summary must return a *summary* (files touched, +/- lines, PR title),
never a raw 2,000-line diff - that alone can blow out an agent's context.
"""

from __future__ import annotations

import argparse
import os

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("mcp-scm")

GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "")  # must be a read-only scoped token


@mcp.tool()
def recent_deploys(service: str, since: str) -> str:
    """List recent deploys: sha, time, deployer, status."""
    raise NotImplementedError


@mcp.tool()
def get_diff_summary(service: str, from_sha: str, to_sha: str) -> str:
    """Summarize a diff (files touched, +/- lines, PR title) - never the raw diff."""
    raise NotImplementedError


@mcp.tool()
def get_pr(pr_number: int) -> str:
    """Return PR details + description."""
    raise NotImplementedError


@mcp.tool()
def list_feature_flags(service: str) -> str:
    """List feature flags that recently changed value."""
    raise NotImplementedError


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", default="streamable-http")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8083)
    args = parser.parse_args()
    mcp.settings.host = args.host
    mcp.settings.port = args.port
    mcp.run(transport=args.transport)
