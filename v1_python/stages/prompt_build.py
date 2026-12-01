"""Stage 3 — prompt_build: render the request into the single prompt string the LLM sees."""

from __future__ import annotations

from typing import Any

from v1_python import contract as c
from v1_python.pricing import count_tokens
from v1_python.stages.settings import ResolvedSettings
from v1_python.stages.validate import ValidatedRequest


def _render_system(system: str, prompt_caching: bool) -> str:
    # Legacy quirk, kept on purpose: trailing whitespace is stripped ONLY when caching.
    text = system.rstrip() if prompt_caching else system
    return f"<system>{text}</system>"


def build_prompt(request: ValidatedRequest, settings: ResolvedSettings) -> str:
    lines: list[str] = []
    if request.system is not None:
        lines.append(_render_system(request.system, settings.prompt_caching))
    if settings.tools:
        lines.append("<tools>")
        lines.extend(f"- {tool.name}: {tool.description}" for tool in settings.tools)
        lines.append("</tools>")
    if settings.thinking_mode:
        lines.append(f"<instructions>{c.THINKING_INSTRUCTION}</instructions>")
    lines.extend(f'<turn role="{message.role}">{message.content}</turn>' for message in request.messages)
    lines.append('<turn role="assistant">')
    return "\n".join(lines)


def prompt_checkpoint(prompt: str) -> dict[str, Any]:
    return {"prompt": prompt, "input_tokens": count_tokens(prompt)}
