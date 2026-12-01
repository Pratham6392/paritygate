"""Traffic blaster: sends a steady stream of messy requests through the proxy.

Usage
  python -m traffic.generator                       # 20 rps, both cohorts, forever
  python -m traffic.generator --cohort power --rps 5
  python -m traffic.generator --duration 30 --seed 42

Run one generator per cohort in two terminals and stop one to "pause a cohort".
"""

from __future__ import annotations

import argparse
import asyncio
import random
import statistics
import sys
import time
from dataclasses import dataclass, field

import httpx

from traffic.requests import COHORTS, build_request_body

DEFAULT_TARGET = "http://127.0.0.1:8000"
DEFAULT_RPS = 20.0
MAX_RPS = 2000.0
MAX_IN_FLIGHT = 256
REQUEST_TIMEOUT_S = 15.0
REPORT_EVERY_S = 5.0
COHORT_HEADER = "x-paritygate-cohort"
ALL_COHORTS = "all"
MS_PER_S = 1000
P95_CUT_INDEX = 18  # statistics.quantiles(n=20) returns 19 cut points; the last one is p95


@dataclass
class Stats:
    sent: int = 0
    ok: int = 0
    client_errors: int = 0
    server_errors: int = 0
    transport_errors: int = 0
    latencies_ms: list[float] = field(default_factory=list)

    def record(self, status: int | None, latency_ms: float) -> None:
        if status is None:
            self.transport_errors += 1
            return
        self.latencies_ms.append(latency_ms)
        if status < 400:
            self.ok += 1
        elif status < 500:
            self.client_errors += 1
        else:
            self.server_errors += 1

    def report_and_reset_latency(self) -> str:
        latencies, self.latencies_ms = self.latencies_ms, []
        p50 = statistics.median(latencies) if latencies else 0.0
        p95 = statistics.quantiles(latencies, n=20)[P95_CUT_INDEX] if len(latencies) >= 2 else p50
        return (
            f"sent={self.sent} 2xx={self.ok} 4xx={self.client_errors} 5xx={self.server_errors} "
            f"transport_err={self.transport_errors} p50={p50:.1f}ms p95={p95:.1f}ms"
        )


def _parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--target", default=DEFAULT_TARGET, help="proxy base URL")
    parser.add_argument("--rps", type=float, default=DEFAULT_RPS, help="requests per second")
    parser.add_argument("--cohort", choices=[ALL_COHORTS, *COHORTS], default=ALL_COHORTS)
    parser.add_argument("--duration", type=float, default=0, help="seconds to run; 0 = until Ctrl-C")
    parser.add_argument("--seed", type=int, default=None, help="seed for reproducible traffic")
    args = parser.parse_args(argv)
    if not 0 < args.rps <= MAX_RPS:
        parser.error(f"--rps must be in (0, {MAX_RPS}]")
    if args.duration < 0:
        parser.error("--duration must be >= 0")
    return args


async def _send_one(client: httpx.AsyncClient, url: str, cohort: str, body: bytes, stats: Stats) -> None:
    started = time.perf_counter()
    try:
        response = await client.post(
            url, content=body, headers={"content-type": "application/json", COHORT_HEADER: cohort}
        )
        status: int | None = response.status_code
    except httpx.HTTPError:
        status = None
    stats.record(status, (time.perf_counter() - started) * MS_PER_S)


async def run(args: argparse.Namespace) -> Stats:
    rng = random.Random(args.seed)
    cohorts = list(COHORTS) if args.cohort == ALL_COHORTS else [args.cohort]
    url = f"{args.target.rstrip('/')}/v1/messages"
    stats, in_flight = Stats(), set()
    interval = 1.0 / args.rps
    started = next_send = next_report = time.monotonic()

    async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_S) as client:
        while not args.duration or time.monotonic() - started < args.duration:
            now = time.monotonic()
            if now >= next_report:
                print(f"[traffic:{args.cohort}] {stats.report_and_reset_latency()}", flush=True)
                next_report = now + REPORT_EVERY_S
            if len(in_flight) >= MAX_IN_FLIGHT:  # back-pressure instead of unbounded tasks
                await asyncio.wait(in_flight, return_when=asyncio.FIRST_COMPLETED)
                continue
            cohort = rng.choice(cohorts)
            body = build_request_body(rng, COHORTS[cohort])
            task = asyncio.create_task(_send_one(client, url, cohort, body, stats))
            in_flight.add(task)
            task.add_done_callback(in_flight.discard)
            stats.sent += 1
            next_send += interval
            await asyncio.sleep(max(0.0, next_send - time.monotonic()))
        if in_flight:
            await asyncio.wait(in_flight)
    print(f"[traffic:{args.cohort}] done: {stats.report_and_reset_latency()}", flush=True)
    return stats


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(sys.argv[1:] if argv is None else argv)
    try:
        stats = asyncio.run(run(args))
    except KeyboardInterrupt:
        print("\n[traffic] stopped", flush=True)
        return 0
    return 1 if stats.sent and stats.transport_errors == stats.sent else 0


if __name__ == "__main__":
    sys.exit(main())
