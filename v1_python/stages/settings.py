"""Stage 2 — settings: fill in defaults and resolve tool definitions."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

from v1_python import contract as c
from v1_python.errors import UpstreamError
from v1_python.stages.validate import ValidatedRequest


class ToolConfigSource(Protocol):
    """Where dynamic tool descriptions come from (HTTP in production, a fixture in tests)."""

    async def fetch_descriptions(self) -> dict[str, str]: ...


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str


@dataclass(frozen=True)
class ResolvedSettings:
    model: str
    max_tokens: int
    temperature: float
    thinking_mode: bool
    prompt_caching: bool
    tools: tuple[ToolSpec, ...]
    user_id: str


def _resolve_max_tokens(requested: int | None, thinking_mode: bool) -> int:
    max_tokens = c.DEFAULT_MAX_TOKENS if requested is None else requested
    # Legacy quirk, kept on purpose: no error, the budget is silently raised.
    if thinking_mode and max_tokens < c.THINKING_MIN_MAX_TOKENS:
        return c.THINKING_BUMPED_MAX_TOKENS
    return max_tokens


async def _resolve_tools(names: tuple[str, ...], tool_config: ToolConfigSource) -> tuple[ToolSpec, ...]:
    needs_remote_config = any(name in c.DYNAMIC_TOOLS for name in names)
    dynamic = await tool_config.fetch_descriptions() if needs_remote_config else {}

    specs = []
    for name in names:
        description = c.STATIC_TOOL_DESCRIPTIONS.get(name) or dynamic.get(name)
        if not description:
            raise UpstreamError("tool_config_invalid", f"tool config has no description for {name}")
        specs.append(ToolSpec(name=name, description=description))
    return tuple(specs)


async def resolve_settings(request: ValidatedRequest, tool_config: ToolConfigSource) -> ResolvedSettings:
    thinking_mode = request.thinking_mode is True
    return ResolvedSettings(
        model=request.model or c.DEFAULT_MODEL,
        max_tokens=_resolve_max_tokens(request.max_tokens, thinking_mode),
        temperature=c.DEFAULT_TEMPERATURE if request.temperature is None else request.temperature,
        thinking_mode=thinking_mode,
        prompt_caching=request.prompt_caching is True,
        tools=await _resolve_tools(request.tools, tool_config),
        user_id=request.user_id or c.ANONYMOUS_USER_ID,
    )


def settings_checkpoint(settings: ResolvedSettings) -> dict[str, Any]:
    return {
        "model": settings.model,
        "max_tokens": settings.max_tokens,
        "temperature": settings.temperature,
        "thinking_mode": settings.thinking_mode,
        "prompt_caching": settings.prompt_caching,
        "tools": [{"name": tool.name, "description": tool.description} for tool in settings.tools],
        "user_id": settings.user_id,
    }
