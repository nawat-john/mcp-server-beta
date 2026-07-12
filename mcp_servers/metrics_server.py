"""Read-only MCP server over Prometheus/Grafana - design doc section 4.1.

Every tool must summarize server-side. Never return raw datapoints into an
agent's context - e.g. query_range should answer with something like
"p99 jumped 240ms -> 3.1s starting 14:32:10, flat after 14:35", not a
10,000-point series.
"""

from __future__ import annotations

import argparse
import os

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("mcp-metrics")

PROMETHEUS_URL = os.environ.get("PROMETHEUS_URL", "http://localhost:9090")


@mcp.tool()
def query_range(promql: str, start: str, end: str, step: str) -> str:
    """Run a PromQL range query and return a compact natural-language summary, not raw datapoints."""
    # TODO: call PROMETHEUS_URL, then summarize the series server-side
    raise NotImplementedError


@mcp.tool()
def list_service_slos(service: str) -> str:
    """Return the current SLO / error budget for a service."""
    raise NotImplementedError


@mcp.tool()
def find_anomalies(service: str, window: str) -> str:
    """Return metrics that deviated more than 3 sigma within `window`, with the start time."""
    raise NotImplementedError


@mcp.tool()
def get_dashboard_url(service: str) -> str:
    """Return a Grafana link for a human to open."""
    raise NotImplementedError


@mcp.resource("metrics://slo/{service}")
def slo_definition(service: str) -> str:
    """SLO definition for a service."""
    raise NotImplementedError


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", default="streamable-http")
    parser.add_argument("--port", type=int, default=8081)
    args = parser.parse_args()
    mcp.run(transport=args.transport, port=args.port)
