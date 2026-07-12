"""Persists Incident state so a paused (awaiting-approval) incident survives a
restart - it can sit in AWAITING_APPROVAL for up to 30 minutes, so this cannot
live in memory alone (design doc section 6.3).

Backed by Postgres (the `db` service in docker-compose.yml) - same lazy-pool +
CREATE TABLE IF NOT EXISTS pattern as mcp_servers/kb_server.py's `_pg()`.
`slack_thread_ts` is pulled out of the JSONB blob into its own indexed column
because api/main.py's /slack/events handler needs to resolve an incoming
thread reply back to its incident (US-2) without scanning every row.

Also owns `incident_feedback` (the shadow-mode 👍/👎 votes from design doc
roadmap section 14's Sprint 3 DoD - "team gives feedback every time,
collected for eval") since it's the same lifecycle/connection as incident
state, not telemetry.
"""

from __future__ import annotations

import os

import asyncpg

from core.models import Incident


class IncidentStore:
    def __init__(self, dsn: str | None = None):
        # Resolved lazily (not at class-definition time) - core/bootstrap.py's
        # load_dotenv() runs after `from core.state import IncidentStore` is
        # first evaluated, so a module-level `os.environ.get(...)` here would
        # permanently cache an empty DATABASE_URL.
        self._dsn = dsn
        self._pool: asyncpg.Pool | None = None

    async def _pg(self) -> asyncpg.Pool:
        if self._pool is None:
            dsn = self._dsn or os.environ.get("DATABASE_URL", "")
            if not dsn:
                raise RuntimeError("DATABASE_URL is not set - IncidentStore requires Postgres")
            self._pool = await asyncpg.create_pool(dsn)
            async with self._pool.acquire() as conn:
                await conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS incidents (
                        id TEXT PRIMARY KEY,
                        slack_thread_ts TEXT,
                        data JSONB NOT NULL,
                        updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
                    )
                    """
                )
                await conn.execute(
                    "CREATE INDEX IF NOT EXISTS incidents_slack_thread_ts_idx "
                    "ON incidents (slack_thread_ts)"
                )
                await conn.execute(
                    """
                    CREATE TABLE IF NOT EXISTS incident_feedback (
                        id BIGSERIAL PRIMARY KEY,
                        incident_id TEXT NOT NULL,
                        user_id TEXT NOT NULL,
                        vote TEXT NOT NULL,
                        ts TIMESTAMPTZ NOT NULL DEFAULT now()
                    )
                    """
                )
        return self._pool

    async def save(self, incident: Incident) -> None:
        pool = await self._pg()
        await pool.execute(
            """
            INSERT INTO incidents (id, slack_thread_ts, data, updated_at)
            VALUES ($1, $2, $3, now())
            ON CONFLICT (id) DO UPDATE
                SET slack_thread_ts = EXCLUDED.slack_thread_ts,
                    data = EXCLUDED.data,
                    updated_at = now()
            """,
            incident.id,
            incident.slack_thread_ts,
            incident.model_dump_json(),
        )

    async def load(self, incident_id: str) -> Incident:
        pool = await self._pg()
        row = await pool.fetchrow("SELECT data FROM incidents WHERE id = $1", incident_id)
        if row is None:
            raise KeyError(f"no incident {incident_id!r}")
        return Incident.model_validate_json(row["data"])

    async def load_by_thread_ts(self, slack_thread_ts: str) -> Incident | None:
        """Used by api/main.py's /slack/events handler to route a thread reply
        back to the incident it belongs to (US-2)."""
        pool = await self._pg()
        row = await pool.fetchrow(
            "SELECT data FROM incidents WHERE slack_thread_ts = $1 ORDER BY updated_at DESC LIMIT 1",
            slack_thread_ts,
        )
        return Incident.model_validate_json(row["data"]) if row else None

    async def record_feedback(self, incident_id: str, user_id: str, vote: str) -> None:
        """vote is "up" or "down" - api/main.py's /slack/interactions handler
        writes one row per click, duplicates and all, since the eval pipeline
        wants raw signal, not a deduped tally."""
        pool = await self._pg()
        await pool.execute(
            "INSERT INTO incident_feedback (incident_id, user_id, vote) VALUES ($1, $2, $3)",
            incident_id,
            user_id,
            vote,
        )

    async def close(self) -> None:
        if self._pool is not None:
            await self._pool.close()
            self._pool = None
