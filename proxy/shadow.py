"""Shadow execution: replay a finished v1 exchange against v2 and record the verdict.

Runs entirely off the live path. If v2 is slow, down or saturated, live
traffic is unaffected: comparisons are dropped or marked shadow_error instead.
"""

from __future__ import annotations

import asyncio
import base64
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

import httpx

from proxy.features import cohort_tag, reply_tags, request_tags
from proxy.store import (
    OUTCOME_DROPPED,
    OUTCOME_MATCH,
    OUTCOME_MISMATCH,
    OUTCOME_SHADOW_ERROR,
    OUTCOME_SKIPPED,
    Comparison,
    ParityStore,
)
from proxy.verifier import RunSnapshot, first_divergence

logger = logging.getLogger("proxy.shadow")

REPLAY_PATH = "/internal/replay"
HTTP_OK = 200
FIRST_SERVER_ERROR = 500
MS_PER_S = 1000
# Error codes are echoed into stored details only if they look like schema codes, never free text.
_SAFE_ERROR_CODE = re.compile(r"^[a-z][a-z0-9_]{0,47}$")


def server_error_detail(body: Any) -> str:
    """`v2_server_error:<code>` when the body carries a well-formed error code, else a generic detail."""
    error = body.get("error") if isinstance(body, dict) else None
    code = error.get("code") if isinstance(error, dict) else None
    if isinstance(code, str) and _SAFE_ERROR_CODE.match(code):
        return f"v2_server_error:{code}"
    return "v2_server_error"


@dataclass(frozen=True)
class PrimaryExchange:
    """Everything the live v1 call produced that the shadow comparison needs."""

    request_id: str
    raw_body: bytes
    cohort: str | None
    v1: RunSnapshot
    llm_reply: str | None
    v1_latency_ms: float

    def tags(self) -> frozenset[str]:
        return frozenset(request_tags(self.raw_body) | reply_tags(self.llm_reply) | cohort_tag(self.cohort))


class ShadowError(Exception):
    """v2 could not produce a comparable result. `detail` is a fixed, text-free code."""

    def __init__(self, detail: str):
        super().__init__(detail)
        self.detail = detail


def build_replay_envelope(request_id: str, raw_body: bytes, llm_reply: str | None) -> dict[str, Any]:
    return {
        "request_id": request_id,
        "raw_request_b64": base64.b64encode(raw_body).decode("ascii"),
        "llm_reply": llm_reply,
    }


def parse_replay_result(payload: Any, label: str = "v2") -> RunSnapshot:
    """Validate a /internal/replay response: {"status": int, "body": {...}, "checkpoints": {...}}."""
    if not isinstance(payload, dict):
        raise ShadowError(f"{label}_bad_replay_payload")
    status, body, checkpoints = payload.get("status"), payload.get("body"), payload.get("checkpoints")
    if not isinstance(status, int) or not isinstance(body, dict) or not isinstance(checkpoints, dict):
        raise ShadowError(f"{label}_bad_replay_payload")
    return RunSnapshot(status=status, body=body, checkpoints=checkpoints)


async def replay(
    client: httpx.AsyncClient, base_url: str, envelope: dict[str, Any], timeout_s: float, label: str = "v2"
) -> RunSnapshot:
    """POST the envelope to a service's replay endpoint. Raises ShadowError (detail prefixed by label)."""
    try:
        response = await client.post(f"{base_url}{REPLAY_PATH}", json=envelope, timeout=timeout_s)
    except httpx.TimeoutException:
        raise ShadowError(f"{label}_timeout") from None
    except httpx.HTTPError:
        raise ShadowError(f"{label}_unreachable") from None
    if response.status_code != HTTP_OK:
        raise ShadowError(f"{label}_http_{response.status_code}")
    try:
        payload = response.json()
    except ValueError:
        raise ShadowError(f"{label}_bad_replay_payload") from None
    return parse_replay_result(payload, label)


class ShadowRunner:
    def __init__(self, client: httpx.AsyncClient, v2_url: str, store: ParityStore, timeout_s: float, max_inflight: int):
        self._client = client
        self._v2_url = v2_url
        self._store = store
        self._timeout_s = timeout_s
        self._slots = asyncio.Semaphore(max_inflight)
        self._tasks: set[asyncio.Task[None]] = set()

    def submit(self, exchange: PrimaryExchange) -> None:
        """Schedule a comparison without blocking the caller."""
        if self._slots.locked():
            dropped = Comparison(OUTCOME_DROPPED, exchange.tags(), exchange.request_id, detail="shadow_queue_full")
            self._spawn(self._save(dropped))
            return
        self._spawn(self._run(exchange))

    def record_skipped(self, request_id: str, raw_body: bytes, cohort: str | None, detail: str) -> None:
        tags = frozenset(request_tags(raw_body) | cohort_tag(cohort))
        self._spawn(self._save(Comparison(OUTCOME_SKIPPED, tags, request_id, detail=detail)))

    async def drain(self) -> None:
        """Wait for in-flight comparisons (called on shutdown)."""
        if self._tasks:
            await asyncio.gather(*self._tasks, return_exceptions=True)

    def _spawn(self, coroutine: Any) -> None:
        task = asyncio.create_task(coroutine)
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _save(self, comparison: Comparison) -> None:
        try:
            await asyncio.to_thread(self._store.record, comparison)
        except Exception:  # storage must never crash the proxy
            logger.exception("failed to record comparison")

    async def _run(self, exchange: PrimaryExchange) -> None:
        async with self._slots:
            await self._save(await self._compare(exchange))

    async def _compare(self, exchange: PrimaryExchange) -> Comparison:
        tags = exchange.tags()
        base = {
            "tags": tags,
            "request_id": exchange.request_id,
            "v1_status": exchange.v1.status,
            "v1_latency_ms": exchange.v1_latency_ms,
        }
        if exchange.v1.status >= FIRST_SERVER_ERROR:
            return Comparison(OUTCOME_SKIPPED, detail="v1_server_error", **base)

        envelope = build_replay_envelope(exchange.request_id, exchange.raw_body, exchange.llm_reply)
        started = time.perf_counter()
        try:
            v2 = await replay(self._client, self._v2_url, envelope, self._timeout_s)
        except ShadowError as error:
            return Comparison(OUTCOME_SHADOW_ERROR, detail=error.detail, **base)
        v2_latency_ms = (time.perf_counter() - started) * MS_PER_S
        if v2.status >= FIRST_SERVER_ERROR:
            # A dependency failed during replay (e.g. tool-config blipped). That says nothing about
            # port correctness, so it is not a parity mismatch — but parity_gate still fails on it.
            return Comparison(
                OUTCOME_SHADOW_ERROR, detail=server_error_detail(v2.body), v2_status=v2.status,
                v2_latency_ms=v2_latency_ms, **base,
            )

        divergence = first_divergence(exchange.v1, v2)
        outcome = OUTCOME_MISMATCH if divergence else OUTCOME_MATCH
        return Comparison(outcome, divergence=divergence, v2_status=v2.status, v2_latency_ms=v2_latency_ms, **base)
