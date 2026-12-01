"""Mock upstream: a fake LLM plus the internal tool-config service.

Routes
  POST /v1/complete                  randomized LLM reply, delivered as chunks
  GET  /internal/tool-config         current web_search description (+ revision)
  POST /internal/tool-config/rotate  switch to the next description revision
  GET  /healthz

Environment
  MOCK_MIN_LATENCY_MS / MOCK_MAX_LATENCY_MS  simulated LLM latency (default 2..15)
  MOCK_FAILURE_RATE                          fraction of 503s from /v1/complete (default 0)

Run: uvicorn mock_upstream.app:app --port 8003
"""

from __future__ import annotations

import asyncio
import os
import random
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from mock_upstream.completions import generate_completion, split_into_chunks

SERVICE_NAME = "mock_upstream"
HTTP_UNPROCESSABLE = 422
HTTP_UNAVAILABLE = 503
MS_PER_S = 1000

WEB_SEARCH_DESCRIPTIONS = (
    "Searches the public web and returns the top results with titles and URLs.",
    "Searches the web and returns ranked snippets — prefer sources from the last year.",
    "Web search (rev 3): returns up to top_k results; cite every source you rely on.",
)


def _env_float(name: str, default: float, low: float, high: float) -> float:
    raw = os.environ.get(name)
    value = default if raw is None else float(raw)
    if not low <= value <= high:
        raise ValueError(f"{name} must be between {low} and {high}, got {value}")
    return value


MIN_LATENCY_MS = _env_float("MOCK_MIN_LATENCY_MS", 2, 0, 60_000)
MAX_LATENCY_MS = _env_float("MOCK_MAX_LATENCY_MS", 15, MIN_LATENCY_MS, 60_000)
FAILURE_RATE = _env_float("MOCK_FAILURE_RATE", 0.0, 0.0, 1.0)

app = FastAPI(title="ParityGate mock upstream")
app.state.tool_config_revision = 1
_rng = random.Random()


def _invalid(message: str) -> JSONResponse:
    return JSONResponse(status_code=HTTP_UNPROCESSABLE, content={"error": message})


def _parse_complete_request(payload: Any) -> tuple[str, int, bool, list[str]] | str:
    """Return the typed fields, or an error message."""
    if not isinstance(payload, dict):
        return "body must be an object"
    prompt, max_tokens = payload.get("prompt"), payload.get("max_tokens")
    thinking, tools = payload.get("thinking", False), payload.get("tools", [])
    if not isinstance(prompt, str):
        return "prompt must be a string"
    if not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or max_tokens < 1:
        return "max_tokens must be a positive integer"
    if not isinstance(thinking, bool):
        return "thinking must be a boolean"
    if not isinstance(tools, list) or not all(isinstance(tool, str) for tool in tools):
        return "tools must be a list of strings"
    return prompt, max_tokens, thinking, tools


@app.post("/v1/complete")
async def complete(request: Request) -> JSONResponse:
    try:
        payload = await request.json()
    except ValueError:
        return _invalid("body is not JSON")
    parsed = _parse_complete_request(payload)
    if isinstance(parsed, str):
        return _invalid(parsed)
    prompt, max_tokens, thinking, tools = parsed

    await asyncio.sleep(_rng.uniform(MIN_LATENCY_MS, MAX_LATENCY_MS) / MS_PER_S)
    if _rng.random() < FAILURE_RATE:
        return JSONResponse(status_code=HTTP_UNAVAILABLE, content={"error": "simulated overload"})

    text = generate_completion(_rng, prompt, max_tokens, thinking, tools)
    return JSONResponse(content={"chunks": split_into_chunks(_rng, text)})


def _tool_config_body() -> dict[str, Any]:
    revision = app.state.tool_config_revision
    description = WEB_SEARCH_DESCRIPTIONS[(revision - 1) % len(WEB_SEARCH_DESCRIPTIONS)]
    return {"tools": {"web_search": {"description": description, "revision": revision}}}


@app.get("/internal/tool-config")
async def tool_config() -> dict[str, Any]:
    return _tool_config_body()


@app.post("/internal/tool-config/rotate")
async def rotate_tool_config() -> dict[str, Any]:
    app.state.tool_config_revision += 1
    return _tool_config_body()


@app.get("/healthz")
async def healthz() -> dict[str, str]:
    return {"status": "ok", "service": SERVICE_NAME}
