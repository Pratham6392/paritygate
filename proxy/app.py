"""The shadow proxy: the only thing clients talk to.

  client ──► proxy ──► v1 (live: LLM called once, billed)
                 └──(background)──► v2 /internal/replay (same bytes + recorded LLM reply)
                                    └──► blind verifier ──► SQLite ──► dashboard

Routes
  POST /v1/messages   forwarded to v1; response returned as soon as v1 answers
  GET  /api/metrics   dashboard data (?window=<seconds>)
  GET  /api/recent    latest per-request verdicts (?limit=, ?tag=, ?outcome=)
  GET  /api/comparisons/{request_id}   verdict for one request (404 while pending)
  POST /api/reset     clear comparison history
  GET  /dashboard     live parity dashboard
  GET  /healthz

Run: uvicorn proxy.app:app --port 8000
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response

from proxy.config import ProxyConfig
from proxy.shadow import PrimaryExchange, ShadowRunner
from proxy.store import MAX_RECENT, OUTCOMES, ParityStore
from proxy.verifier import RunSnapshot
from v1_python import contract as c

SERVICE_NAME = "proxy"
COHORT_HEADER = "x-paritygate-cohort"
DASHBOARD_FILE = Path(__file__).resolve().parent.parent / "dashboard" / "index.html"
DEFAULT_WINDOW_S = 300
DEFAULT_RECENT_LIMIT = 25
HTTP_NOT_FOUND = 404
_REQUEST_ID_RE = re.compile(c.REQUEST_ID_PATTERN)
_TAG_RE = re.compile(r"^[a-z0-9_:-]{1,64}$")
MIN_WINDOW_S, MAX_WINDOW_S = 10, 7 * 24 * 3600
BILLING_STATS_TIMEOUT_S = 1.0
HTTP_BAD_REQUEST = 400
HTTP_PAYLOAD_TOO_LARGE = 413
HTTP_BAD_GATEWAY = 502
MS_PER_S = 1000

logger = logging.getLogger(SERVICE_NAME)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    config = ProxyConfig.from_env()
    store = ParityStore(config.db_path)
    async with httpx.AsyncClient(timeout=config.primary_timeout_s) as client:
        app.state.config = config
        app.state.client = client
        app.state.store = store
        app.state.shadow = ShadowRunner(
            client, config.v2_url, store, config.shadow_timeout_s, config.max_inflight_shadow
        )
        yield
        await app.state.shadow.drain()
    store.close()


app = FastAPI(title="ParityGate shadow proxy", lifespan=lifespan)


def _error(status: int, code: str, message: str, request_id: str | None = None) -> JSONResponse:
    headers = {c.REQUEST_ID_HEADER: request_id} if request_id else None
    return JSONResponse(
        status_code=status,
        content={"type": "error", "error": {"type": "proxy_error", "code": code, "message": message}},
        headers=headers,
    )


def _split_debug(payload: Any) -> tuple[Any, dict[str, Any] | None]:
    """Remove v1's debug section so it never reaches the client."""
    if not isinstance(payload, dict):
        return payload, None
    body = dict(payload)
    debug = body.pop(c.DEBUG_BODY_KEY, None)
    valid = isinstance(debug, dict) and isinstance(debug.get("checkpoints"), dict)
    return body, debug if valid else None


@app.post("/v1/messages")
async def messages(request: Request) -> Response:
    config: ProxyConfig = app.state.config
    shadow: ShadowRunner = app.state.shadow
    raw_body = await request.body()
    if len(raw_body) > config.max_body_bytes:
        return _error(HTTP_PAYLOAD_TOO_LARGE, "payload_too_large", f"body exceeds {config.max_body_bytes} bytes")

    request_id = uuid.uuid4().hex
    cohort = request.headers.get(COHORT_HEADER)
    headers = {
        "content-type": request.headers.get("content-type", "application/json"),
        c.REQUEST_ID_HEADER: request_id,
        c.DEBUG_HEADER: c.DEBUG_HEADER_ENABLED,  # client-supplied debug headers are never forwarded
    }
    started = time.perf_counter()
    try:
        upstream = await app.state.client.post(f"{config.v1_url}/v1/messages", content=raw_body, headers=headers)
    except httpx.HTTPError as exc:
        logger.error("v1 unreachable: %s", type(exc).__name__)
        shadow.record_skipped(request_id, raw_body, cohort, "v1_unreachable")
        return _error(HTTP_BAD_GATEWAY, "primary_unavailable", "the primary service is unavailable", request_id)
    v1_latency_ms = (time.perf_counter() - started) * MS_PER_S

    try:
        payload = upstream.json()
    except ValueError:
        shadow.record_skipped(request_id, raw_body, cohort, "v1_non_json")
        return Response(
            upstream.content,
            status_code=upstream.status_code,
            media_type="application/octet-stream",
            headers={c.REQUEST_ID_HEADER: request_id},
        )

    body, debug = _split_debug(payload)
    if debug is None:
        shadow.record_skipped(request_id, raw_body, cohort, "v1_missing_debug")
    else:
        llm_reply = debug.get("llm_reply") if isinstance(debug.get("llm_reply"), str) else None
        exchange = PrimaryExchange(
            request_id=request_id,
            raw_body=raw_body,
            cohort=cohort,
            v1=RunSnapshot(status=upstream.status_code, body=body, checkpoints=debug["checkpoints"]),
            llm_reply=llm_reply,
            v1_latency_ms=v1_latency_ms,
        )
        shadow.submit(exchange)
    return JSONResponse(status_code=upstream.status_code, content=body, headers={c.REQUEST_ID_HEADER: request_id})


async def _billing_stats() -> dict[str, Any] | None:
    config: ProxyConfig = app.state.config
    try:
        response = await app.state.client.get(
            f"{config.v1_url}/internal/billing/stats", timeout=BILLING_STATS_TIMEOUT_S
        )
        return response.json() if response.is_success else None
    except (httpx.HTTPError, ValueError):
        return None


@app.get("/api/metrics")
async def metrics(window: int = DEFAULT_WINDOW_S) -> JSONResponse:
    if not MIN_WINDOW_S <= window <= MAX_WINDOW_S:
        return _error(HTTP_BAD_REQUEST, "invalid_window", f"window must be between {MIN_WINDOW_S} and {MAX_WINDOW_S}")
    data, billing = await asyncio.gather(asyncio.to_thread(app.state.store.metrics, window), _billing_stats())
    return JSONResponse(content={**data, "billing": billing})


@app.get("/api/recent")
async def recent(limit: int = DEFAULT_RECENT_LIMIT, tag: str | None = None, outcome: str | None = None) -> JSONResponse:
    """The newest comparisons for the dashboard's live feed, optionally filtered by tag and/or outcome."""
    if not 1 <= limit <= MAX_RECENT:
        return _error(HTTP_BAD_REQUEST, "invalid_limit", f"limit must be between 1 and {MAX_RECENT}")
    if tag is not None and not _TAG_RE.fullmatch(tag):
        return _error(HTTP_BAD_REQUEST, "invalid_tag", "tag is malformed")
    if outcome is not None and outcome not in OUTCOMES:
        return _error(HTTP_BAD_REQUEST, "invalid_outcome", f"outcome must be one of: {', '.join(OUTCOMES)}")
    rows = await asyncio.to_thread(app.state.store.recent, limit, tag, outcome)
    return JSONResponse(content={"comparisons": rows})


@app.get("/api/comparisons/{request_id}")
async def comparison(request_id: str) -> JSONResponse:
    """The verdict for one proxied request. 404 while the shadow comparison is still running."""
    if not _REQUEST_ID_RE.fullmatch(request_id):
        return _error(HTTP_BAD_REQUEST, "invalid_request_id", "request id is malformed")
    row = await asyncio.to_thread(app.state.store.find, request_id)
    if row is None:
        return _error(HTTP_NOT_FOUND, "comparison_pending", "no verdict recorded for this request yet")
    return JSONResponse(content={"comparison": row})


@app.post("/api/reset")
async def reset() -> dict[str, str]:
    await asyncio.to_thread(app.state.store.reset)
    return {"status": "reset"}


@app.get("/dashboard")
async def dashboard() -> FileResponse:
    return FileResponse(DASHBOARD_FILE, media_type="text/html")


@app.get("/")
async def root() -> RedirectResponse:
    return RedirectResponse("/dashboard")


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok", "service": SERVICE_NAME}
