"""v1 — the legacy Python Messages API (live, billing).

Routes
  POST /v1/messages            live traffic: calls the LLM once and bills
  POST /internal/replay        shadow/inner-loop: recorded LLM reply, never bills
  GET  /internal/billing/stats ledger row count for the dashboard
  GET  /healthz

Run: uvicorn v1_python.app:app --port 8001
"""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from v1_python import contract as c
from v1_python.billing import BillingLedger
from v1_python.config import ServiceConfig
from v1_python.errors import BillingError, GatewayError
from v1_python.pipeline import PipelineDeps, PipelineOutcome, resolve_request_id, run_pipeline
from v1_python.replay import parse_replay_envelope
from v1_python.upstream import FixedCompletionSource, HttpCompletionSource, HttpToolConfigSource

SERVICE_NAME = "v1_python"
logger = logging.getLogger(SERVICE_NAME)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    config = ServiceConfig.from_env()
    async with httpx.AsyncClient(timeout=config.upstream_timeout_s) as client:
        app.state.ledger = BillingLedger(config.billing_db_path)
        app.state.tool_config = HttpToolConfigSource(client, config.upstream_url)
        app.state.live_completion = HttpCompletionSource(client, config.upstream_url)
        yield


app = FastAPI(title="ParityGate v1 (Python)", lifespan=lifespan)


def _with_debug(outcome: PipelineOutcome, body: dict[str, Any]) -> dict[str, Any]:
    return {**body, c.DEBUG_BODY_KEY: {"checkpoints": outcome.checkpoints, "llm_reply": outcome.llm_reply}}


async def _bill(ledger: BillingLedger, outcome: PipelineOutcome) -> None:
    if outcome.ledger_entry is not None:
        await asyncio.to_thread(ledger.record, outcome.ledger_entry)


@app.post("/v1/messages")
async def create_message(request: Request) -> JSONResponse:
    request_id = resolve_request_id(request.headers.get(c.REQUEST_ID_HEADER))
    deps = PipelineDeps(tool_config=app.state.tool_config, completion=app.state.live_completion)
    outcome = await run_pipeline(await request.body(), request_id, deps)

    status, body = outcome.status, outcome.body
    try:
        await _bill(app.state.ledger, outcome)
    except BillingError as error:
        logger.error("billing failed for request %s: %s", request_id, error.message)
        status, body = error.status, error.to_body()

    if request.headers.get(c.DEBUG_HEADER) == c.DEBUG_HEADER_ENABLED:
        body = _with_debug(outcome, body)
    return JSONResponse(status_code=status, content=body)


@app.post("/internal/replay")
async def replay(request: Request) -> JSONResponse:
    try:
        envelope = parse_replay_envelope(await request.body())
    except GatewayError as error:
        return JSONResponse(status_code=error.status, content=error.to_body())

    deps = PipelineDeps(tool_config=app.state.tool_config, completion=FixedCompletionSource(envelope.llm_reply))
    outcome = await run_pipeline(envelope.raw_request, envelope.request_id, deps)
    return JSONResponse(content={"status": outcome.status, "body": outcome.body, "checkpoints": outcome.checkpoints})


@app.get("/internal/billing/stats")
async def billing_stats() -> dict[str, int]:
    return await asyncio.to_thread(app.state.ledger.stats)


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok", "service": SERVICE_NAME}
