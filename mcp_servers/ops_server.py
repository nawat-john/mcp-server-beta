"""Write-capable MCP server over the Kubernetes API + a feature-flag store -
design doc section 4.5.

Deploy this as its own container on its own network (see docker-compose.yml's
`ops_net`) with a ServiceAccount scoped to `deployments:patch` only - never
cluster-admin. Every rule enforced below is load-bearing; see the production
checklist in the design doc's appendix before relaxing any of it:
  - every tool supports dry_run, defaulting to True
  - every tool requires a still-valid approval_token, independently
    re-validated here (not just trusted from the caller) via
    core.approval.validate_token() - see that module's docstring for why
    sharing the validation *code* doesn't weaken the actual security
    boundary, which is that only a real Slack approval click ever mints one
  - every write is audit-logged with incident_id + approved_by, in this
    process's own Postgres connection (`ops_audit_log`)
  - the read-only kill switch (design doc section 10.4) can disable writes
    instantly without a redeploy - checked here independently of
    core/agent.py's own in-process check, via the same Redis-backed
    core.killswitch module

restart_pods/scale_replicas/rollback_deploy talk to a real Kubernetes API
server over plain httpx (this repo's established idiom - scm_server.py and
kb_server.py both use httpx against a REST API rather than a heavy SDK, not
the `kubernetes` pip package), using k8s's native `dryRun=All` query
parameter for the dry-run path. toggle_feature_flag has no Kubernetes
equivalent - like mcp-scm's list_feature_flags, it's a stand-in that mutates
config/feature_flags.yaml directly until a real flag provider is wired up.
"""

from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import asyncpg
import httpx
import yaml
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

from core.approval import validate_token
from core.killswitch import is_readonly

load_dotenv()  # run standalone (`python ops_server.py`), so load ../.env ourselves

mcp = FastMCP("mcp-ops")

REQUIRE_APPROVAL_TOKEN = os.environ.get("REQUIRE_APPROVAL_TOKEN", "true") == "true"

KUBE_API_SERVER = os.environ.get("KUBE_API_SERVER", "").rstrip("/")
KUBE_SA_TOKEN = os.environ.get("KUBE_SA_TOKEN", "")
KUBE_NAMESPACE = os.environ.get("KUBE_NAMESPACE", "default")
KUBE_CA_CERT_PATH = os.environ.get("KUBE_CA_CERT_PATH", "")  # optional, for a self-signed cluster CA

DATABASE_URL = os.environ.get("DATABASE_URL", "")
FLAGS_PATH = Path(__file__).resolve().parent.parent / "config" / "feature_flags.yaml"

_pg_pool: asyncpg.Pool | None = None


async def _pg() -> asyncpg.Pool | None:
    global _pg_pool
    if not DATABASE_URL:
        return None
    if _pg_pool is None:
        _pg_pool = await asyncpg.create_pool(DATABASE_URL)
        async with _pg_pool.acquire() as conn:
            await conn.execute(
                """
                CREATE TABLE IF NOT EXISTS ops_audit_log (
                    id BIGSERIAL PRIMARY KEY,
                    incident_id TEXT NOT NULL,
                    approved_by TEXT NOT NULL,
                    tool TEXT NOT NULL,
                    args JSONB NOT NULL,
                    dry_run BOOLEAN NOT NULL,
                    result TEXT NOT NULL,
                    ts TIMESTAMPTZ NOT NULL DEFAULT now()
                )
                """
            )
    return _pg_pool


async def _check_kill_switch() -> None:
    if await is_readonly():
        raise PermissionError("Sentinel is in read-only mode (kill switch) - propose only, don't act")


async def _check_approval(approval_token: str | None, tool_name: str, service: str | None = None) -> dict:
    """Returns the token's payload ({incident_id, tool, approved_by, service})
    for audit logging, or {} if approval isn't required and none was given.
    """
    if not approval_token:
        if REQUIRE_APPROVAL_TOKEN:
            raise PermissionError("this tool requires a valid approval_token from the human-approval gate")
        return {}
    payload = await validate_token(approval_token)
    if payload is None:
        raise PermissionError("approval_token is invalid or has expired")
    if payload["tool"] != tool_name:
        raise PermissionError(f"approval_token was issued for {payload['tool']!r}, not {tool_name!r}")
    if service is not None and payload.get("service") != service:
        # Argument-level allow-list (design doc section 10.1) - blocks a
        # prompt-injected/hallucinated call from touching a different
        # service than the one this approval was actually scoped to.
        raise PermissionError(
            f"refusing to touch {service!r} - this approval_token is scoped to {payload.get('service')!r}"
        )
    return payload


async def _audit(payload: dict, tool: str, args: dict, dry_run: bool, result: str) -> None:
    pool = await _pg()
    if pool is None:
        return
    await pool.execute(
        """
        INSERT INTO ops_audit_log (incident_id, approved_by, tool, args, dry_run, result)
        VALUES ($1, $2, $3, $4, $5, $6)
        """,
        payload.get("incident_id", ""),
        payload.get("approved_by", ""),
        tool,
        json.dumps(args, default=str),
        dry_run,
        result[:2000],
    )


async def _kube_request(method: str, path: str, *, params: dict | None = None, json_body: dict | None = None, content_type: str | None = None) -> dict:
    if not KUBE_API_SERVER or not KUBE_SA_TOKEN:
        raise RuntimeError("no Kubernetes cluster configured (missing KUBE_API_SERVER/KUBE_SA_TOKEN)")
    headers = {"Authorization": f"Bearer {KUBE_SA_TOKEN}"}
    if content_type:
        headers["Content-Type"] = content_type
    async with httpx.AsyncClient(
        timeout=30, verify=KUBE_CA_CERT_PATH or True
    ) as client:
        resp = await client.request(method, f"{KUBE_API_SERVER}{path}", params=params, json=json_body, headers=headers)
    resp.raise_for_status()
    return resp.json() if resp.content else {}


@mcp.tool()
async def rollback_deploy(
    service: str, to_sha: str, approval_token: str | None = None, dry_run: bool = True
) -> str:
    """Roll a service back to a previous sha. dry_run defaults to True - always run dry first."""
    await _check_kill_switch()
    payload = await _check_approval(approval_token, "rollback_deploy", service)

    if not KUBE_API_SERVER:
        result = f"(no Kubernetes cluster configured - would have rolled {service} back to {to_sha})"
    else:
        deployment = await _kube_request(
            "GET", f"/apis/apps/v1/namespaces/{KUBE_NAMESPACE}/deployments/{service}"
        )
        containers = deployment["spec"]["template"]["spec"]["containers"]
        current_image = containers[0]["image"]
        repo = current_image.rsplit(":", 1)[0]
        new_image = f"{repo}:{to_sha}"
        patch = {
            "spec": {"template": {"spec": {"containers": [{"name": containers[0]["name"], "image": new_image}]}}}
        }
        params = {"dryRun": "All"} if dry_run else None
        await _kube_request(
            "PATCH",
            f"/apis/apps/v1/namespaces/{KUBE_NAMESPACE}/deployments/{service}",
            params=params,
            json_body=patch,
            content_type="application/strategic-merge-patch+json",
        )
        result = f"{'(dry-run) ' if dry_run else ''}{service} image {current_image} -> {new_image}"

    await _audit(payload, "rollback_deploy", {"service": service, "to_sha": to_sha}, dry_run, result)
    return result


@mcp.tool()
async def scale_replicas(
    service: str, replicas: int, approval_token: str | None = None, dry_run: bool = True
) -> str:
    """Change a service's replica count."""
    await _check_kill_switch()
    payload = await _check_approval(approval_token, "scale_replicas", service)

    if not KUBE_API_SERVER:
        result = f"(no Kubernetes cluster configured - would have scaled {service} to {replicas} replicas)"
    else:
        params = {"dryRun": "All"} if dry_run else None
        await _kube_request(
            "PATCH",
            f"/apis/apps/v1/namespaces/{KUBE_NAMESPACE}/deployments/{service}/scale",
            params=params,
            json_body={"spec": {"replicas": replicas}},
            content_type="application/merge-patch+json",
        )
        result = f"{'(dry-run) ' if dry_run else ''}{service} scaled to {replicas} replicas"

    await _audit(payload, "scale_replicas", {"service": service, "replicas": replicas}, dry_run, result)
    return result


@mcp.tool()
async def restart_pods(
    service: str, selector: str, approval_token: str | None = None, dry_run: bool = True
) -> str:
    """Restart pods matching a selector (deletes them; their controller recreates them)."""
    await _check_kill_switch()
    payload = await _check_approval(approval_token, "restart_pods", service)

    if not KUBE_API_SERVER:
        result = f"(no Kubernetes cluster configured - would have restarted pods matching {selector!r} for {service})"
    else:
        params = {"labelSelector": selector}
        if dry_run:
            params["dryRun"] = "All"
        await _kube_request("DELETE", f"/api/v1/namespaces/{KUBE_NAMESPACE}/pods", params=params)
        result = f"{'(dry-run) ' if dry_run else ''}restarted pods matching {selector!r} for {service}"

    await _audit(payload, "restart_pods", {"service": service, "selector": selector}, dry_run, result)
    return result


@mcp.tool()
async def toggle_feature_flag(
    flag: str, enabled: bool, approval_token: str | None = None, dry_run: bool = True
) -> str:
    """Flip a feature flag. Mutates config/feature_flags.yaml (see module docstring).

    Note: a real (non-dry-run) call rewrites the whole file via
    `yaml.safe_dump`, which drops any hand-written comments in it (pyyaml
    doesn't round-trip them) - acceptable for a stand-in config, but worth
    knowing before hand-editing that file expecting comments to survive.
    """
    await _check_kill_switch()
    payload = await _check_approval(approval_token, "toggle_feature_flag")

    if not FLAGS_PATH.exists():
        result = "no feature-flag source configured (missing config/feature_flags.yaml)"
    else:
        data = yaml.safe_load(FLAGS_PATH.read_text()) or {}
        match = None
        for service_flags in data.values():
            for entry in service_flags:
                if entry["flag"] == flag:
                    match = entry
                    break
            if match:
                break

        if match is None:
            result = f"no feature flag named {flag!r} found in config/feature_flags.yaml"
        elif dry_run:
            result = f"(dry-run) {flag}: {match['enabled']} -> {enabled}"
        else:
            match["enabled"] = enabled
            match["changed_at"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            FLAGS_PATH.write_text(yaml.safe_dump(data, sort_keys=False))
            result = f"{flag}: now enabled={enabled}"

    await _audit(payload, "toggle_feature_flag", {"flag": flag, "enabled": enabled}, dry_run, result)
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", default="streamable-http")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8090)
    args = parser.parse_args()
    mcp.settings.host = args.host
    mcp.settings.port = args.port
    mcp.run(transport=args.transport)
