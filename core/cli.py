"""`sentinel investigate --alert "..." --service "..."` - Sprint 1 CLI (design doc section 14)."""

from __future__ import annotations

import argparse
import asyncio

from core.bootstrap import build_orchestrator


async def _investigate(alert: str, service: str) -> None:
    orchestrator = build_orchestrator()
    try:
        incident = await orchestrator.investigate(alert, service, dry=True)
        print(f"incident {incident.id} [{incident.state.value}]")
        for e in incident.evidence:
            print(f"\n[{e.agent}] ({e.confidence})\n{e.finding}")
    finally:
        await orchestrator.close()  # each MCP session is a live connection - don't leak it


def main() -> None:
    parser = argparse.ArgumentParser(prog="sentinel")
    sub = parser.add_subparsers(dest="command", required=True)

    investigate = sub.add_parser("investigate", help="run the fan-out + synthesize pipeline for one alert")
    investigate.add_argument("--alert", required=True)
    investigate.add_argument("--service", required=True)

    args = parser.parse_args()
    if args.command == "investigate":
        asyncio.run(_investigate(args.alert, args.service))


if __name__ == "__main__":
    main()
