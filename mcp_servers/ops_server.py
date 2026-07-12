"""Write-capable MCP server over kubectl/ArgoCD/feature-flag store - design doc
section 4.5.

Deploy this as its own container on its own network (see docker-compose.yml's
`ops_net`) with a ServiceAccount scoped to `deployments:patch` only - never
cluster-admin. Every rule enforced below is load-bearing; see the production
checklist in the design doc's appendix before relaxing any of it:
  - every tool supports dry_run, defaulting to True
  - every tool requires a still-valid approval_token
  - every write is audit-logged with incident_id + approved_by
  - the read-write kill switch (design doc section 10.4) can disable writes
    instantly without a redeploy
"""

from __future__ import annotations

import argparse
import os

from mcp.server.fastmcp import FastMCP

mcp = FastMCP("mcp-ops")

REQUIRE_APPROVAL_TOKEN = os.environ.get("REQUIRE_APPROVAL_TOKEN", "true") == "true"


def _check_kill_switch() -> None:
    # TODO: back this with the shared Redis instance so `sentinel:readonly_mode`
    # can be flipped without a redeploy (design doc section 10.4).
    if os.environ.get("SENTINEL_READONLY_MODE") == "1":
        raise PermissionError("Sentinel is in read-only mode - propose only, don't act")


def _check_approval(approval_token: str | None) -> None:
    if REQUIRE_APPROVAL_TOKEN and not approval_token:
        raise PermissionError("this tool requires a valid approval_token from the human-approval gate")
    # TODO: validate the token against core.approval's TTL-tracked tokens (needs
    # a shared store - e.g. Redis - since this runs in a separate container).


def _audit(tool: str, args: dict) -> None:
    # TODO: write {incident_id, approved_by, tool, args, ts} to a durable audit log
    pass


@mcp.tool()
def rollback_deploy(
    service: str, to_sha: str, approval_token: str | None = None, dry_run: bool = True
) -> str:
    """Roll a service back to a previous sha. dry_run defaults to True - always run dry first."""
    _check_kill_switch()
    _check_approval(approval_token)
    _audit("rollback_deploy", {"service": service, "to_sha": to_sha, "dry_run": dry_run})
    raise NotImplementedError


@mcp.tool()
def scale_replicas(
    service: str, replicas: int, approval_token: str | None = None, dry_run: bool = True
) -> str:
    """Change a service's replica count."""
    _check_kill_switch()
    _check_approval(approval_token)
    _audit("scale_replicas", {"service": service, "replicas": replicas, "dry_run": dry_run})
    raise NotImplementedError


@mcp.tool()
def restart_pods(
    service: str, selector: str, approval_token: str | None = None, dry_run: bool = True
) -> str:
    """Restart pods matching a selector."""
    _check_kill_switch()
    _check_approval(approval_token)
    _audit("restart_pods", {"service": service, "selector": selector, "dry_run": dry_run})
    raise NotImplementedError


@mcp.tool()
def toggle_feature_flag(
    flag: str, enabled: bool, approval_token: str | None = None, dry_run: bool = True
) -> str:
    """Flip a feature flag."""
    _check_kill_switch()
    _check_approval(approval_token)
    _audit("toggle_feature_flag", {"flag": flag, "enabled": enabled, "dry_run": dry_run})
    raise NotImplementedError


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", default="streamable-http")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8090)
    args = parser.parse_args()
    mcp.settings.host = args.host
    mcp.settings.port = args.port
    mcp.run(transport=args.transport)
