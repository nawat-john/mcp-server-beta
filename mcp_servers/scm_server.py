"""Read-only MCP server over GitHub - design doc section 4.3.

get_diff_summary must return a *summary* (files touched, +/- lines, PR title),
never a raw 2,000-line diff - that alone can blow out an agent's context.

service -> {owner, repo} comes from config/services.yaml (design doc doesn't
specify a service catalog). get_pr takes a `service` argument for the same
reason - GitHub PR numbers aren't globally unique, they're scoped to a repo.

list_feature_flags has no GitHub equivalent (flags aren't a GitHub concept);
it reads config/feature_flags.yaml instead - see that file's header. ArgoCD,
which the design doc also groups under this server, isn't implemented here.
"""

from __future__ import annotations

import argparse
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import yaml
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

load_dotenv()  # run standalone (`python scm_server.py`), so load ../.env ourselves

mcp = FastMCP("mcp-scm")

GITHUB_TOKEN = os.environ.get("GITHUB_READONLY_TOKEN", "")  # must be a read-only scoped token
GITHUB_API = "https://api.github.com"

SERVICES_PATH = Path(__file__).resolve().parent.parent / "config" / "services.yaml"
FLAGS_PATH = Path(__file__).resolve().parent.parent / "config" / "feature_flags.yaml"

_DURATION_RE = re.compile(r"^(\d+)(s|m|h|d|w)$")


def _parse_duration(duration: str) -> timedelta:
    m = _DURATION_RE.match(duration.strip())
    if not m:
        raise ValueError(f"unrecognized duration: {duration!r} (expected e.g. '5m', '3h', '1d')")
    n, unit = int(m.group(1)), m.group(2)
    seconds = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[unit]
    return timedelta(seconds=n * seconds)


def _load_services() -> dict:
    if not SERVICES_PATH.exists():
        return {}
    return yaml.safe_load(SERVICES_PATH.read_text()) or {}


def _repo_for(service: str) -> tuple[str, str, str] | None:
    entry = _load_services().get(service)
    if not entry:
        return None
    return entry["owner"], entry["repo"], entry.get("default_branch", "main")


def _headers() -> dict:
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
    if GITHUB_TOKEN:
        headers["Authorization"] = f"Bearer {GITHUB_TOKEN}"
    return headers


async def _get(path: str, params: dict | None = None) -> httpx.Response:
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(f"{GITHUB_API}{path}", headers=_headers(), params=params)
    if resp.status_code == 403 and resp.headers.get("X-RateLimit-Remaining") == "0":
        raise RuntimeError(
            "GitHub rate limit exhausted (60/hr unauthenticated) - set GITHUB_READONLY_TOKEN for 5000/hr"
        )
    resp.raise_for_status()
    return resp


@mcp.tool()
async def recent_deploys(service: str, since: str) -> str:
    """List recent deploys: sha, time, deployer, status.

    Approximated as commits to the service's default branch, since this repo
    has no real deploy/CD system wired up - swap for GitHub Deployments API
    (GET /repos/{owner}/{repo}/deployments) or ArgoCD once you have one.
    """
    repo = _repo_for(service)
    if repo is None:
        return f"unknown service {service!r} - add it to config/services.yaml"
    owner, name, branch = repo

    since_iso = (datetime.now(timezone.utc) - _parse_duration(since)).isoformat()
    resp = await _get(f"/repos/{owner}/{name}/commits", params={"sha": branch, "since": since_iso, "per_page": 10})
    commits = resp.json()
    if not commits:
        return f"no commits to {branch} for {service} in the last {since}"

    lines = []
    for c in commits:
        sha = c["sha"][:10]
        author = (c["commit"]["author"] or {}).get("name", "unknown")
        date = c["commit"]["author"]["date"]
        message = c["commit"]["message"].splitlines()[0][:100]
        lines.append(f"{sha} | {date} | {author} | {message}")
    return "\n".join(lines)


@mcp.tool()
async def get_diff_summary(service: str, from_sha: str, to_sha: str) -> str:
    """Summarize a diff (files touched, +/- lines, PR title) - never the raw diff."""
    repo = _repo_for(service)
    if repo is None:
        return f"unknown service {service!r} - add it to config/services.yaml"
    owner, name, _ = repo

    resp = await _get(f"/repos/{owner}/{name}/compare/{from_sha}...{to_sha}")
    data = resp.json()

    files = data.get("files", [])
    total_add = sum(f.get("additions", 0) for f in files)
    total_del = sum(f.get("deletions", 0) for f in files)

    pr_titles = set()
    for c in data.get("commits", []):
        m = re.search(r"#(\d+)", c["commit"]["message"])
        if m:
            pr_titles.add(m.group(1))

    lines = [f"{len(files)} files changed, +{total_add}/-{total_del}"]
    if pr_titles:
        lines.append(f"referenced PR(s): {', '.join('#' + p for p in sorted(pr_titles))}")
    for f in files[:15]:
        lines.append(f"  {f['filename']}: +{f.get('additions', 0)}/-{f.get('deletions', 0)} ({f['status']})")
    if len(files) > 15:
        lines.append(f"  ... and {len(files) - 15} more files")
    return "\n".join(lines)


@mcp.tool()
async def get_pr(service: str, pr_number: int) -> str:
    """Return PR details + description."""
    repo = _repo_for(service)
    if repo is None:
        return f"unknown service {service!r} - add it to config/services.yaml"
    owner, name, _ = repo

    resp = await _get(f"/repos/{owner}/{name}/pulls/{pr_number}")
    pr = resp.json()
    body = (pr.get("body") or "").strip().replace("\r\n", "\n")[:500]
    return (
        f"#{pr['number']} {pr['title']} by {pr['user']['login']} ({pr['state']})\n"
        f"merged: {pr.get('merged_at')}\n"
        f"{body}"
    )


@mcp.tool()
def list_feature_flags(service: str) -> str:
    """List feature flags that recently changed value, from config/feature_flags.yaml."""
    if not FLAGS_PATH.exists():
        return "no feature-flag source configured (missing config/feature_flags.yaml)"
    flags = (yaml.safe_load(FLAGS_PATH.read_text()) or {}).get(service)
    if not flags:
        return f"no feature flags tracked for {service}"
    return "\n".join(f"{f['flag']}: enabled={f['enabled']} (changed {f['changed_at']})" for f in flags)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", default="streamable-http")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8083)
    args = parser.parse_args()
    mcp.settings.host = args.host
    mcp.settings.port = args.port
    mcp.run(transport=args.transport)
