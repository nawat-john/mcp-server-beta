"""One-off script to populate past_incidents for mcp-kb's search_past_incidents.

Run manually after the Postgres/pgvector container is up:
    python mcp_servers/seed_kb.py

Not an MCP server itself - just fills the table kb_server.py reads from. In a
real deployment this table would be populated by your postmortem process
(see kb_server.py's postmortem_template prompt), not a static seed script.
"""

from __future__ import annotations

import asyncio
import os

import asyncpg
from dotenv import load_dotenv
from google import genai
from google.genai import types
from pgvector.asyncpg import register_vector

load_dotenv()

EMBED_MODEL = "gemini-embedding-001"
EMBED_DIM = 768

SEED_INCIDENTS = [
    {
        "incident_id": "inc-2025-0312",
        "summary": "checkout-api p99 latency spiked to 4s after a deploy added an N+1 query in the cart pricing path",
        "root_cause": "N+1 query introduced by a refactor of CartRepository.get_line_items",
        "resolution": "rolled back the deploy, then fixed the N+1 with a batched query in the follow-up PR",
    },
    {
        "incident_id": "inc-2025-0508",
        "summary": "checkout-api started returning 502s for 8 minutes during a traffic spike from a marketing campaign",
        "root_cause": "connection pool to postgres-primary exhausted under 4x normal traffic",
        "resolution": "scaled checkout-api replicas from 6 to 14, then raised the pool size and set up autoscaling",
    },
    {
        "incident_id": "inc-2025-0721",
        "summary": "checkout-api TLS handshake failures for all external clients",
        "root_cause": "the payment-gateway integration's client certificate expired",
        "resolution": "rotated the certificate, added a 30-day-before-expiry alert",
    },
    {
        "incident_id": "inc-2025-0904",
        "summary": "checkout-api elevated 5xx rate right after a feature flag rollout",
        "root_cause": "the new-checkout-flow flag exposed a null-pointer path for guest checkouts",
        "resolution": "disabled the flag, patched the null check, re-enabled gradually",
    },
    {
        "incident_id": "inc-2025-1103",
        "summary": "checkout-api p99 latency > 3s, error rate normal",
        "root_cause": "N+1 query from PR #4821 touching CartRepository",
        "resolution": "rolled back to the previous sha",
    },
]


async def main() -> None:
    client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    pool = await asyncpg.create_pool(os.environ["DATABASE_URL"], init=register_vector)

    async with pool.acquire() as conn:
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
        await conn.execute("DELETE FROM past_incidents")  # idempotent re-seed

        for inc in SEED_INCIDENTS:
            resp = await client.aio.models.embed_content(
                model=EMBED_MODEL,
                contents=inc["summary"],
                config=types.EmbedContentConfig(output_dimensionality=EMBED_DIM, task_type="RETRIEVAL_DOCUMENT"),
            )
            embedding = resp.embeddings[0].values
            await conn.execute(
                "INSERT INTO past_incidents (incident_id, summary, root_cause, resolution, embedding) "
                "VALUES ($1, $2, $3, $4, $5)",
                inc["incident_id"],
                inc["summary"],
                inc["root_cause"],
                inc["resolution"],
                embedding,
            )
            print(f"seeded {inc['incident_id']}")

    await pool.close()


if __name__ == "__main__":
    asyncio.run(main())
