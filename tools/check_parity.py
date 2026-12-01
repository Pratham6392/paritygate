"""Inner loop (<1s): replay golden payloads through BOTH running services and diff checkpoints.

Usage
  python -m tools.check_parity                      # every case in tests/golden/cases
  python -m tools.check_parity path/to/case.json    # specific cases
  python -m tools.check_parity --quiet              # summary line only

Needs v1 and v2 running (`make up`). Both fetch tool config from the live mock,
so tool-config cheating is caught by `cargo test` and live traffic, not here.
Unlike the proxy, this prints the differing VALUES — it only ever sees synthetic data.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from typing import Any

import httpx

from proxy.shadow import ShadowError, build_replay_envelope, replay
from proxy.verifier import ABSENT, Divergence, RunSnapshot, first_divergence, value_at
from tools.golden import GOLDEN_REQUEST_ID, GoldenCase, GoldenCaseError, case_paths, load_case

DEFAULT_V1_URL = os.environ.get("PARITYGATE_V1_URL", "http://127.0.0.1:8001")
DEFAULT_V2_URL = os.environ.get("PARITYGATE_V2_URL", "http://127.0.0.1:8002")
TIMEOUT_S = 5.0
CONTEXT_CHARS = 30
MS_PER_S = 1000


def _excerpt(value: Any, index: int) -> str:
    if value is ABSENT:
        return "<absent>"
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    start = max(0, index - CONTEXT_CHARS)
    snippet = text[start : index + CONTEXT_CHARS]
    return ("…" if start else "") + json.dumps(snippet, ensure_ascii=False)[1:-1] + ("…" if index + CONTEXT_CHARS < len(text) else "")


def _describe(divergence: Divergence, v1: RunSnapshot, v2: RunSnapshot) -> str:
    header = (
        f"{divergence.stage} › {divergence.section} ({divergence.kind}) "
        f"first_diff_index={divergence.first_diff_index} length_delta={divergence.length_delta} "
        f"[{divergence.fingerprint_id}]"
    )
    index = divergence.first_diff_index
    return (
        f"{header}\n      v1: {_excerpt(value_at(v1, divergence), index)}"
        f"\n      v2: {_excerpt(value_at(v2, divergence), index)}"
    )


async def _check(client: httpx.AsyncClient, case: GoldenCase, v1_url: str, v2_url: str) -> tuple[bool, str]:
    envelope = build_replay_envelope(GOLDEN_REQUEST_ID, case.raw_request, case.llm_reply)
    try:
        v1, v2 = await asyncio.gather(
            replay(client, v1_url, envelope, TIMEOUT_S, label="v1"),
            replay(client, v2_url, envelope, TIMEOUT_S, label="v2"),
        )
    except ShadowError as error:
        return False, f"ERROR {case.name:<40} {error.detail} (is `make up` running?)"
    divergence = first_divergence(v1, v2)
    if divergence is None:
        return True, f"PASS  {case.name}"
    return False, f"FAIL  {case.name:<40} {_describe(divergence, v1, v2)}"


async def run(paths: list[str], v1_url: str, v2_url: str, quiet: bool) -> int:
    cases = [load_case(path) for path in case_paths(paths)]
    if not cases:
        print("no golden cases found", file=sys.stderr)
        return 1
    started = time.perf_counter()
    async with httpx.AsyncClient() as client:
        results = await asyncio.gather(*(_check(client, case, v1_url, v2_url) for case in cases))
    elapsed_ms = (time.perf_counter() - started) * MS_PER_S
    failures = [line for ok, line in results if not ok]
    for ok, line in results:
        if not quiet and (not ok or len(cases) <= 60):
            print(line)
    print(f"\n{len(cases) - len(failures)} passed, {len(failures)} failed in {elapsed_ms:.0f}ms")
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("cases", nargs="*", help="case files (default: all golden cases)")
    parser.add_argument("--v1", default=DEFAULT_V1_URL)
    parser.add_argument("--v2", default=DEFAULT_V2_URL)
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)
    try:
        return asyncio.run(run(args.cases, args.v1.rstrip("/"), args.v2.rstrip("/"), args.quiet))
    except GoldenCaseError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
