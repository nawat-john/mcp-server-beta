"""Read-only MCP server over Prometheus/Grafana - design doc section 4.1.

Every tool summarizes server-side. query_range never returns raw datapoints -
it reduces a series down to baseline / peak / the timestamp it started moving,
which is the whole point of the design doc's warning: a 10,000-point series
must not land in an agent's context.
"""

from __future__ import annotations

import argparse
import os
import re
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx
import yaml
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

load_dotenv()  # run standalone (`python metrics_server.py`), so load ../.env ourselves

mcp = FastMCP("mcp-metrics")

PROMETHEUS_URL = os.environ.get("PROMETHEUS_URL", "http://localhost:9090")
GRAFANA_URL = os.environ.get("GRAFANA_URL", "http://localhost:3000")
SLOS_PATH = Path(__file__).resolve().parent.parent / "config" / "slos.yaml"

_DURATION_RE = re.compile(r"^(\d+)(s|m|h|d|w)$")


def _parse_duration(duration: str) -> timedelta:
    m = _DURATION_RE.match(duration.strip())
    if not m:
        raise ValueError(f"unrecognized duration: {duration!r} (expected e.g. '5m', '3h', '1d')")
    n, unit = int(m.group(1)), m.group(2)
    seconds = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}[unit]
    return timedelta(seconds=n * seconds)


def _resolve_time(spec: str) -> str:
    """"now", "now-1h", or a pass-through RFC3339 timestamp -> RFC3339 for Prometheus."""
    spec = spec.strip()
    if spec == "now":
        return datetime.now(timezone.utc).isoformat()
    if spec.startswith("now-"):
        return (datetime.now(timezone.utc) - _parse_duration(spec[4:])).isoformat()
    return spec


def _fmt_ts(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%H:%M:%S")


async def _query_range(promql: str, start: str, end: str, step: str) -> list[dict]:
    async with httpx.AsyncClient(timeout=30) as client:
        resp = await client.get(
            f"{PROMETHEUS_URL}/api/v1/query_range",
            params={"query": promql, "start": _resolve_time(start), "end": _resolve_time(end), "step": step},
        )
        resp.raise_for_status()
        data = resp.json()
    if data["status"] != "success":
        raise RuntimeError(f"prometheus query failed: {data}")
    return data["data"]["result"]


def _summarize_series(values: list[list]) -> str:
    """[[ts, "value"], ...] -> a short natural-language description of what changed."""
    if not values:
        return "no data points in range"

    points = [(float(ts), float(v)) for ts, v in values]
    nums = [v for _, v in points]

    baseline_window = points[: max(1, len(points) // 5)]  # first 20% of the window as baseline
    baseline_vals = [v for _, v in baseline_window]
    baseline = statistics.median(baseline_vals)
    baseline_stdev = statistics.pstdev(baseline_vals) if len(baseline_vals) > 1 else 0.0

    current = nums[-1]
    peak_ts, peak_val = max(points, key=lambda p: abs(p[1] - baseline))
    move_threshold = max(3 * baseline_stdev, abs(baseline) * 0.1, 1e-9)

    if abs(current - baseline) < move_threshold and abs(peak_val - baseline) < move_threshold:
        return f"stable around {baseline:.3g} (min {min(nums):.3g}, max {max(nums):.3g}) across the window"

    deviation_start = next((ts for ts, v in points if abs(v - baseline) >= move_threshold), None)
    direction = "up" if current >= baseline else "down"
    msg = f"moved {direction} from baseline {baseline:.3g} to {current:.3g} (peak {peak_val:.3g} at {_fmt_ts(peak_ts)})"
    if deviation_start is not None:
        msg += f", started deviating at {_fmt_ts(deviation_start)}"
    return msg


def _load_slos() -> dict:
    if not SLOS_PATH.exists():
        return {}
    return yaml.safe_load(SLOS_PATH.read_text()) or {}


@mcp.tool()
async def query_range(promql: str, start: str, end: str, step: str) -> str:
    """Run a PromQL range query and return a compact natural-language summary, not raw datapoints."""
    series = await _query_range(promql, start, end, step)
    if not series:
        return f"no series matched `{promql}` in [{start}, {end}]"
    lines = []
    for s in series[:10]:  # cap so a high-cardinality query can't flood the response either
        label = ",".join(f'{k}="{v}"' for k, v in s["metric"].items()) or promql
        lines.append(f"{label}: {_summarize_series(s['values'])}")
    return "\n".join(lines)


@mcp.tool()
async def list_service_slos(service: str) -> str:
    """Return the current SLO / error budget for a service, if one is defined in config/slos.yaml."""
    slos = _load_slos().get(service)
    if not slos:
        return f"no SLO defined for {service}"

    lines = []
    for slo in slos:
        try:
            series = await _query_range(slo["burn_rate_promql"], start="now-1h", end="now", step="5m")
            # TODO: this reports the latest sample as a stand-in for real burn-rate math
            # (windowed multi-burn-rate alerting a la Google's SRE workbook).
            latest = series[0]["values"][-1][1] if series and series[0]["values"] else "unknown"
        except Exception as e:  # noqa: BLE001 - report the failure, don't crash the tool call
            latest = f"query failed ({e})"
        lines.append(f"{slo['name']}: target {slo['target']}, current burn rate {latest}")
    return "\n".join(lines)


@mcp.tool()
async def find_anomalies(service: str, window: str) -> str:
    """Scan a fixed set of golden-signal metrics for `service` and report any that moved.

    The PromQL below assumes fairly standard client-library metric names
    (http_request_duration_seconds_bucket, http_requests_total, ...) - adjust
    to match your actual instrumentation.
    """
    candidates = {
        "p99 latency": (
            f'histogram_quantile(0.99, sum(rate(http_request_duration_seconds_bucket'
            f'{{service="{service}"}}[5m])) by (le))'
        ),
        "error rate": (
            f'sum(rate(http_requests_total{{service="{service}",status=~"5.."}}[5m])) '
            f'/ sum(rate(http_requests_total{{service="{service}"}}[5m]))'
        ),
        "cpu": f'rate(process_cpu_seconds_total{{service="{service}"}}[5m])',
        "memory": f'process_resident_memory_bytes{{service="{service}"}}',
    }

    findings = []
    for label, promql in candidates.items():
        try:
            series = await _query_range(promql, start=f"now-{window}", end="now", step="1m")
        except Exception:  # noqa: BLE001 - one missing metric shouldn't sink the whole scan
            continue
        for s in series:
            summary = _summarize_series(s["values"])
            if "stable around" not in summary:
                findings.append(f"{label}: {summary}")

    return "\n".join(findings) if findings else f"no anomaly found across golden signals for {service} in {window}"


@mcp.tool()
def get_dashboard_url(service: str) -> str:
    """Return a Grafana link for a human to open."""
    return f"{GRAFANA_URL}/d/service-overview?var-service={service}"


@mcp.resource("metrics://slo/{service}")
def slo_definition(service: str) -> str:
    """SLO definition for a service."""
    slos = _load_slos().get(service)
    if not slos:
        return f"no SLO defined for {service}"
    return "\n".join(f"{s['name']}: target {s['target']}" for s in slos)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--transport", default="streamable-http")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8081)
    args = parser.parse_args()
    mcp.settings.host = args.host
    mcp.settings.port = args.port
    mcp.run(transport=args.transport)
