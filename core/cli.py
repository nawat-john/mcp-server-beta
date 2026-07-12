"""`sentinel investigate --alert "..." --service "..."` (Sprint 1) and
`sentinel killswitch on|off|status` (Sprint 4, design doc section 10.4) -
the operator interface for the two things that don't need the full agent
stack spun up.
"""

from __future__ import annotations

import argparse
import asyncio

from dotenv import load_dotenv

from core import killswitch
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


async def _killswitch(action: str) -> None:
    try:
        if action == "status":
            print("read-only (writes disabled)" if await killswitch.is_readonly() else "writes enabled")
        else:
            await killswitch.set_readonly(action == "on")
            print(f"kill switch {'engaged - writes disabled' if action == 'on' else 'released - writes enabled'}")
    finally:
        await killswitch.close()


def main() -> None:
    load_dotenv()  # killswitch doesn't go through core.bootstrap.build_orchestrator, which normally does this

    parser = argparse.ArgumentParser(prog="sentinel")
    sub = parser.add_subparsers(dest="command", required=True)

    investigate = sub.add_parser("investigate", help="run the fan-out + synthesize pipeline for one alert")
    investigate.add_argument("--alert", required=True)
    investigate.add_argument("--service", required=True)

    killswitch_cmd = sub.add_parser("killswitch", help="engage/release the read-only kill switch")
    killswitch_cmd.add_argument("action", choices=["on", "off", "status"])

    args = parser.parse_args()
    if args.command == "investigate":
        asyncio.run(_investigate(args.alert, args.service))
    elif args.command == "killswitch":
        asyncio.run(_killswitch(args.action))


if __name__ == "__main__":
    main()
