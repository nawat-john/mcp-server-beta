"""Persists Incident state so a paused (awaiting-approval) incident survives a
restart - it can sit in AWAITING_APPROVAL for up to 30 minutes, so this cannot
live in memory alone (design doc section 6.3).

TODO: back this with Postgres (see docker-compose.yml's `db` service). The
JSON-file implementation below is only good enough for local development.
"""

from __future__ import annotations

from pathlib import Path

from core.models import Incident


class IncidentStore:
    def __init__(self, path: str | Path = "./.sentinel_state"):
        self.path = Path(path)
        self.path.mkdir(parents=True, exist_ok=True)

    def _file(self, incident_id: str) -> Path:
        return self.path / f"{incident_id}.json"

    async def save(self, incident: Incident) -> None:
        self._file(incident.id).write_text(incident.model_dump_json(indent=2))

    async def load(self, incident_id: str) -> Incident:
        return Incident.model_validate_json(self._file(incident_id).read_text())
