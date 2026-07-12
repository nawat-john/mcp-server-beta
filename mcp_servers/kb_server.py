"""Read-only MCP server over Confluence + a pgvector index of past incidents
(design doc section 4.4).

get_service_ownership reads config/ownership.yaml - there's no external
service catalog specified in the design doc, so this is a stand-in (same
pattern as config/slos.yaml, config/services.yaml).
"""

from __future__ import annotations

import argparse
import base64
import os
import re
from pathlib import Path

import asyncpg
import httpx
import yaml
from dotenv import load_dotenv
from google import genai
from google.genai import types
from mcp.server.fastmcp import FastMCP
from pgvector.asyncpg import register_vector

load_dotenv()  # run standalone (`python kb_server.py`), so load ../.env ourselves

mcp = FastMCP("mcp-kb")

CONFLUENCE_URL = os.environ.get("CONFLUENCE_URL", "").rstrip("/")
CONFLUENCE_EMAIL = os.environ.get("CONFLUENCE_EMAIL", "")
CONFLUENCE_TOKEN = os.environ.get("CONFLUENCE_TOKEN", "")

DATABASE_URL = os.environ.get("DATABASE_URL", "")
EMBED_MODEL = "gemini-embedding-001"
EMBED_DIM = 768

OWNERSHIP_PATH = Path(__file__).resolve().parent.parent / "config" / "ownership.yaml"

_TAG_RE = re.compile(r"<[^>]+>")
_genai_client: genai.Client | None = None
_pg_pool: asyncpg.Pool | None = None


def _genai() -> genai.Client:
    global _genai_client
    if _genai_client is None:
        _genai_client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    return _genai_client


async def _pg() -> asyncpg.Pool:
    """Lazily create the pool and make sure the past_incidents table exists.

    See mcp_servers/seed_kb.py for how rows get in here.
    """
    global _pg_pool
    if _pg_pool is None:
        _pg_pool = await asyncpg.create_pool(DATABASE_URL, init=register_vector)
        async with _pg_pool.acquire() as conn:
            await conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
            await conn.execute(
                f"""
                CREATE TABLE IF NOT EXISTS past_incidents (
                    id SERIAL PRIMARY KEY,
                    incident_id TEXT NOT NULL,
                    summary TEXT NOT NULL,
                    root_cause TEXT NOT NULL,
                    resolution TEXT NOT NULL,
                    embedding VECTOR({EMBED_DIM}) NOT NULL
                )
                """
            )
    return _pg_pool


async def embed(text: str, task_type: str) -> list[float]:
    resp = await _genai().aio.models.embed_content(
        model=EMBED_MODEL,
        contents=text,
        config=types.EmbedContentConfig(output_dimensionality=EMBED_DIM, task_type=task_type),
    )
    return resp.embeddings[0].values


@mcp.tool()
async def search_runbook(query: str, service: str) -> str:
    """Return the closest-matching runbook steps."""
    if not CONFLUENCE_URL:
        return "no Confluence configured (missing CONFLUENCE_URL) - can't search runbooks"

    cql = f'text ~ "{query}" AND text ~ "{service}"'
    auth = base64.b64encode(f"{CONFLUENCE_EMAIL}:{CONFLUENCE_TOKEN}".encode()).decode()
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(
            f"{CONFLUENCE_URL}/wiki/rest/api/content/search",
            headers={"Authorization": f"Basic {auth}", "Accept": "application/json"},
            params={"cql": cql, "limit": 3, "expand": "body.view"},
        )
        resp.raise_for_status()
        data = resp.json()

    results = data.get("results", [])
    if not results:
        return f"no runbook found for {service} matching {query!r}"

    lines = []
    for page in results:
        html = page.get("body", {}).get("view", {}).get("value", "")
        text = _TAG_RE.sub(" ", html)
        text = re.sub(r"\s+", " ", text).strip()[:800]
        lines.append(f"# {page['title']}\n{text}")
    return "\n\n".join(lines)


@mcp.tool()
async def search_past_incidents(symptoms: str) -> str:
    """Return past incidents with similar symptoms + what fixed them (pgvector similarity search)."""
    if not DATABASE_URL:
        return "no database configured (missing DATABASE_URL) - can't search past incidents"

    query_vec = await embed(symptoms, task_type="RETRIEVAL_QUERY")
    pool = await _pg()
    async with pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT incident_id, summary, root_cause, resolution,
                   1 - (embedding <=> $1) AS similarity
            FROM past_incidents
            ORDER BY embedding <=> $1
            LIMIT 3
            """,
            query_vec,
        )

    if not rows:
        return "no past incidents on file"

    lines = []
    for r in rows:
        lines.append(
            f"{r['incident_id']} (similarity {r['similarity']:.2f}): {r['summary']}\n"
            f"  root cause: {r['root_cause']}\n"
            f"  resolution: {r['resolution']}"
        )
    return "\n".join(lines)


@mcp.tool()
def get_service_ownership(service: str) -> str:
    """Return the owning team, escalation contact, and dependencies."""
    if not OWNERSHIP_PATH.exists():
        return "no ownership catalog configured (missing config/ownership.yaml)"
    entry = (yaml.safe_load(OWNERSHIP_PATH.read_text()) or {}).get(service)
    if not entry:
        return f"no ownership record for {service}"
    deps = ", ".join(entry.get("depends_on", [])) or "none recorded"
    return f"team: {entry['team']}\nescalation: {entry['escalation']}\ndepends on: {deps}"


@mcp.prompt()
def postmortem_template(incident_id: str) -> str:
    """Postmortem-writing template, pre-filled with the incident's id."""
    return f"""# Postmortem: {incident_id}

## Summary
(one paragraph - what happened, user impact, duration)

## Timeline
(UTC timestamps - detection, diagnosis, mitigation, resolution)

## Root cause

## What went well

## What went poorly

## Action items
| Action | Owner | Due |
|---|---|---|
"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", default="streamable-http")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8085)
    args = parser.parse_args()
    mcp.settings.host = args.host
    mcp.settings.port = args.port
    mcp.run(transport=args.transport)
