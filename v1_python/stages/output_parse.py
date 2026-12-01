"""Stage 4 — output_parse: split the raw LLM reply into text, thinking and tool calls, then price it."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from v1_python.pricing import cost_microdollars, count_tokens
from v1_python.stages.settings import ResolvedSettings
from v1_python.strict_json import InvalidJson, loads_strict

THINKING_OPEN_TAG = "<thinking>"
THINKING_PATTERN = re.compile(r"<thinking>(.*?)</thinking>", re.DOTALL)
TOOL_CALL_PATTERN = re.compile(r"<tool_call>(.*?)</tool_call>", re.DOTALL)

WARNING_UNCLOSED_THINKING = "unclosed_thinking"
WARNING_MALFORMED_TOOL_CALL = "malformed_tool_call"
WARNING_UNREQUESTED_TOOL_CALL = "unrequested_tool_call"


@dataclass(frozen=True)
class ToolCall:
    name: str
    arguments: str  # JSON text, exactly as v1 serializes it


@dataclass(frozen=True)
class Usage:
    input_tokens: int
    output_tokens: int
    cost_microdollars: int


@dataclass(frozen=True)
class ParsedOutput:
    text: str
    thinking: str | None
    tool_calls: tuple[ToolCall, ...]
    warnings: tuple[str, ...]
    usage: Usage


def _extract_thinking(reply: str, warnings: list[str]) -> str | None:
    match = THINKING_PATTERN.search(reply)
    if match:
        return match.group(1).strip()
    if THINKING_OPEN_TAG in reply:
        warnings.append(WARNING_UNCLOSED_THINKING)
    return None


def _parse_tool_call(body: str, allowed_names: set[str]) -> ToolCall | str:
    """Return a ToolCall, or the warning code explaining why the block was dropped."""
    try:
        payload = loads_strict(body)
    except InvalidJson:
        return WARNING_MALFORMED_TOOL_CALL
    if not isinstance(payload, dict):
        return WARNING_MALFORMED_TOOL_CALL
    name, arguments = payload.get("name"), payload.get("arguments")
    if not isinstance(name, str) or not isinstance(arguments, dict):
        return WARNING_MALFORMED_TOOL_CALL
    if name not in allowed_names:
        return WARNING_UNREQUESTED_TOOL_CALL
    # Legacy quirk, kept on purpose: json.dumps defaults to ensure_ascii=True,
    # so "🔥" is emitted as "\ud83d\udd25".
    return ToolCall(name=name, arguments=json.dumps(arguments, separators=(",", ":")))


def _extract_tool_calls(reply: str, allowed_names: set[str], warnings: list[str]) -> tuple[ToolCall, ...]:
    calls = []
    for body in TOOL_CALL_PATTERN.findall(reply):
        result = _parse_tool_call(body, allowed_names)
        if isinstance(result, ToolCall):
            calls.append(result)
        else:
            warnings.append(result)
    return tuple(calls)


def _visible_text(reply: str) -> str:
    without_thinking = THINKING_PATTERN.sub("", reply)
    return TOOL_CALL_PATTERN.sub("", without_thinking).strip()


def parse_output(reply: str, settings: ResolvedSettings, input_tokens: int) -> ParsedOutput:
    warnings: list[str] = []
    thinking = _extract_thinking(reply, warnings)
    tool_calls = _extract_tool_calls(reply, {tool.name for tool in settings.tools}, warnings)
    output_tokens = count_tokens(reply)
    usage = Usage(
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cost_microdollars=cost_microdollars(settings.model, input_tokens, output_tokens),
    )
    return ParsedOutput(
        text=_visible_text(reply),
        thinking=thinking,
        tool_calls=tool_calls,
        warnings=tuple(warnings),
        usage=usage,
    )


def output_checkpoint(parsed: ParsedOutput) -> dict[str, Any]:
    return {
        "text": parsed.text,
        "thinking": parsed.thinking,
        "tool_calls": [{"name": call.name, "arguments": call.arguments} for call in parsed.tool_calls],
        "warnings": list(parsed.warnings),
        "output_tokens": parsed.usage.output_tokens,
        "cost_microdollars": parsed.usage.cost_microdollars,
    }
