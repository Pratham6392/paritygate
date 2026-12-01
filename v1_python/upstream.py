"""Clients for the two dependencies: the LLM and the internal tool-config endpoint.

Each has an HTTP implementation (production) and a fixed implementation used for
replay and tests. Every failure becomes a typed UpstreamError / ReplayError.
"""

from __future__ import annotations

from typing import Any, Protocol

import httpx

from v1_python.errors import ReplayError, UpstreamError
from v1_python.stages.settings import ResolvedSettings

HTTP_OK = 200
COMPLETE_PATH = "/v1/complete"
TOOL_CONFIG_PATH = "/internal/tool-config"


class CompletionSource(Protocol):
    async def complete(self, prompt: str, settings: ResolvedSettings) -> str: ...


# ---------------------------------------------------------------- tool config


def parse_tool_config(payload: Any) -> dict[str, str]:
    """Validate {"tools": {name: {"description": str, ...}}} and return name -> description."""
    tools = payload.get("tools") if isinstance(payload, dict) else None
    if not isinstance(tools, dict):
        raise UpstreamError("tool_config_invalid", "tool config response has no 'tools' object")
    descriptions = {}
    for name, entry in tools.items():
        description = entry.get("description") if isinstance(entry, dict) else None
        if not isinstance(description, str):
            raise UpstreamError("tool_config_invalid", f"tool config entry {name!r} has no description")
        descriptions[name] = description
    return descriptions


class HttpToolConfigSource:
    def __init__(self, client: httpx.AsyncClient, base_url: str):
        self._client = client
        self._url = f"{base_url}{TOOL_CONFIG_PATH}"

    async def fetch_descriptions(self) -> dict[str, str]:
        try:
            response = await self._client.get(self._url)
        except httpx.HTTPError as exc:
            raise UpstreamError("tool_config_unavailable", f"tool config request failed: {type(exc).__name__}") from exc
        if response.status_code != HTTP_OK:
            raise UpstreamError("tool_config_unavailable", f"tool config returned HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise UpstreamError("tool_config_invalid", "tool config response is not JSON") from exc
        return parse_tool_config(payload)


class StaticToolConfigSource:
    """Serves descriptions from memory. Used by golden tests."""

    def __init__(self, descriptions: dict[str, str]):
        self._descriptions = dict(descriptions)

    async def fetch_descriptions(self) -> dict[str, str]:
        return dict(self._descriptions)


# ---------------------------------------------------------------- completion


def parse_completion(payload: Any) -> str:
    """Validate {"chunks": [str, ...]} and join the streamed chunks."""
    chunks = payload.get("chunks") if isinstance(payload, dict) else None
    if not isinstance(chunks, list) or not all(isinstance(chunk, str) for chunk in chunks):
        raise UpstreamError("llm_bad_response", "LLM response must contain a 'chunks' list of strings")
    return "".join(chunks)


class HttpCompletionSource:
    def __init__(self, client: httpx.AsyncClient, base_url: str):
        self._client = client
        self._url = f"{base_url}{COMPLETE_PATH}"

    async def complete(self, prompt: str, settings: ResolvedSettings) -> str:
        request = {
            "model": settings.model,
            "prompt": prompt,
            "max_tokens": settings.max_tokens,
            "thinking": settings.thinking_mode,
            "tools": [tool.name for tool in settings.tools],
        }
        try:
            response = await self._client.post(self._url, json=request)
        except httpx.HTTPError as exc:
            raise UpstreamError("llm_unavailable", f"LLM request failed: {type(exc).__name__}") from exc
        if response.status_code != HTTP_OK:
            raise UpstreamError("llm_unavailable", f"LLM returned HTTP {response.status_code}")
        try:
            payload = response.json()
        except ValueError as exc:
            raise UpstreamError("llm_bad_response", "LLM response is not JSON") from exc
        return parse_completion(payload)


class FixedCompletionSource:
    """Returns a recorded reply instead of calling the LLM (Run Once, Replay)."""

    def __init__(self, reply: str | None):
        self._reply = reply

    async def complete(self, prompt: str, settings: ResolvedSettings) -> str:
        if self._reply is None:
            raise ReplayError("replay_missing_llm_reply", "request reached the LLM stage but no reply was recorded")
        return self._reply
