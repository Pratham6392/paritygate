"""Benchmark v1 vs v2 under identical load: throughput, latency and CPU cost.

Usage
  python -m tools.bench                          # 10s per service, concurrency 32
  python -m tools.bench --duration 20 --concurrency 64 --path /internal/replay

Both services call the same mock LLM, so wall-clock latency includes its
simulated delay. CPU seconds per 1k requests (read from `ps` for the service
process) is the cleanest "before vs after" number. For heavier load use
`hey`/`wrk` against the same URLs. The Python client can itself become the
bottleneck at high request rates.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import json
import statistics
import subprocess
import sys
import time
from dataclasses import dataclass
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
PID_DIR = ROOT / ".run" / "pids"
TARGETS = {"v1": "http://127.0.0.1:8001", "v2": "http://127.0.0.1:8002"}
LIVE_PATH = "/v1/messages"
REPLAY_PATH = "/internal/replay"
DEFAULT_DURATION_S = 10.0
DEFAULT_CONCURRENCY = 32
TIMEOUT_S = 10.0
MS_PER_S = 1000
SECONDS_PER_DAY = 86_400
REQUESTS_PER_UNIT = 1000
P99_CUT_INDEX = 98  # statistics.quantiles(n=100) -> 99 cut points

BENCH_REQUEST = {
    "system": "You are concise.  ",
    "prompt_caching": True,
    "thinking_mode": True,
    "max_tokens": 64,
    "tools": ["web_search", "calculator"],
    "messages": [{"role": "user", "content": "benchmark the gateway 🔥 please"}],
}
BENCH_REPLY = '<thinking>plan</thinking>Sure.<tool_call>{"name": "web_search", "arguments": {"query": "gateway 🔥"}}</tool_call>'


@dataclass
class Result:
    name: str
    requests: int
    errors: int
    elapsed_s: float
    latencies_ms: list[float]
    cpu_s: float | None

    def row(self) -> str:
        lat = sorted(self.latencies_ms) or [0.0]
        p99 = statistics.quantiles(lat, n=100)[P99_CUT_INDEX] if len(lat) >= 2 else lat[0]
        cpu = f"{REQUESTS_PER_UNIT * self.cpu_s / self.requests:.3f}" if self.cpu_s is not None and self.requests else "n/a"
        return (f"{self.name:<4} {self.requests / self.elapsed_s:>9.0f} {statistics.median(lat):>9.2f} {p99:>9.2f} "
                f"{cpu:>14} {self.errors:>7}")


def _cpu_seconds(service: str) -> float | None:
    """Cumulative CPU time of the service process, from `ps` (portable across macOS/Linux)."""
    try:
        pid = int((PID_DIR / f"{service}.pid").read_text())
        raw = subprocess.run(["ps", "-o", "time=", "-p", str(pid)], capture_output=True, text=True, check=True).stdout
    except (OSError, ValueError, subprocess.CalledProcessError):
        return None
    days, _, clock = raw.strip().rpartition("-")  # format: [[dd-]hh:]mm:ss[.ss]
    seconds = sum(float(part) * 60**power for power, part in enumerate(reversed(clock.split(":"))))
    return seconds + (int(days) * SECONDS_PER_DAY if days else 0)


def _payload(path: str) -> tuple[bytes, dict[str, str]]:
    body = json.dumps(BENCH_REQUEST).encode()
    if path == REPLAY_PATH:
        envelope = {"request_id": "bench", "raw_request_b64": base64.b64encode(body).decode(), "llm_reply": BENCH_REPLY}
        return json.dumps(envelope).encode(), {"content-type": "application/json"}
    return body, {"content-type": "application/json"}


async def _worker(client: httpx.AsyncClient, url: str, body: bytes, headers: dict, deadline: float, result: Result) -> None:
    while time.monotonic() < deadline:
        started = time.perf_counter()
        try:
            response = await client.post(url, content=body, headers=headers)
            ok = response.status_code == 200
        except httpx.HTTPError:
            ok = False
        result.latencies_ms.append((time.perf_counter() - started) * MS_PER_S)
        result.requests += 1
        result.errors += 0 if ok else 1


async def bench_one(name: str, path: str, duration_s: float, concurrency: int) -> Result:
    body, headers = _payload(path)
    result = Result(name, 0, 0, 0.0, [], None)
    cpu_before = _cpu_seconds(name)
    started = time.monotonic()
    limits = httpx.Limits(max_connections=concurrency, max_keepalive_connections=concurrency)
    async with httpx.AsyncClient(timeout=TIMEOUT_S, limits=limits) as client:
        url = TARGETS[name] + path
        await asyncio.gather(*(
            _worker(client, url, body, headers, started + duration_s, result) for _ in range(concurrency)
        ))
    result.elapsed_s = time.monotonic() - started
    cpu_after = _cpu_seconds(name)
    if cpu_before is not None and cpu_after is not None:
        result.cpu_s = cpu_after - cpu_before
    return result


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--duration", type=float, default=DEFAULT_DURATION_S)
    parser.add_argument("--concurrency", type=int, default=DEFAULT_CONCURRENCY)
    parser.add_argument("--path", choices=(LIVE_PATH, REPLAY_PATH), default=LIVE_PATH)
    args = parser.parse_args(argv)
    if args.duration <= 0 or args.concurrency <= 0:
        parser.error("--duration and --concurrency must be positive")
    if args.path == LIVE_PATH:
        print("note: the live path writes v1 billing rows; use --path /internal/replay for a side-effect-free run")

    print(f"{args.path}, {args.duration:.0f}s per service, concurrency {args.concurrency}\n")
    print(f"{'svc':<4} {'req/s':>9} {'p50 ms':>9} {'p99 ms':>9} {'cpu s/1k req':>14} {'errors':>7}")
    for name in TARGETS:
        result = asyncio.run(bench_one(name, args.path, args.duration, args.concurrency))
        print(result.row())
        if result.requests and result.errors == result.requests:
            print(f"error: every request to {name} failed — is `make up` running?", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
