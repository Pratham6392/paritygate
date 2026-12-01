"""Privacy-safe feature tags: booleans about a request, never its content.

Tags let the dashboard slice parity by traffic shape ("is it only failing when
tools AND emojis are present?") without storing what anyone typed.
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterable

LOW_MAX_TOKENS_THRESHOLD = 100
COHORT_PATTERN = re.compile(r"^[a-z0-9_-]{1,32}$")
COHORT_TAG_PREFIX = "cohort:"

# Pictographic blocks that cover the emojis real users send.
_EMOJI_RANGES = (
    (0x1F000, 0x1FAFF),  # mahjong .. symbols & pictographs extended-A
    (0x2600, 0x27BF),  # misc symbols, dingbats
    (0x2B00, 0x2BFF),  # arrows & stars
)


def _is_emoji(char: str) -> bool:
    code = ord(char)
    return any(low <= code <= high for low, high in _EMOJI_RANGES)


def _texts(body: dict[str, Any]) -> Iterable[str]:
    if isinstance(body.get("system"), str):
        yield body["system"]
    messages = body.get("messages")
    if isinstance(messages, list):
        for message in messages:
            if isinstance(message, dict) and isinstance(message.get("content"), str):
                yield message["content"]


def _shape_tags(body: dict[str, Any]) -> set[str]:
    tags = set()
    system, tools, max_tokens = body.get("system"), body.get("tools"), body.get("max_tokens")
    messages = body.get("messages")
    if isinstance(system, str):
        tags.add("has_system")
        if system != system.rstrip():
            tags.add("system_trailing_ws")
    if isinstance(tools, list) and tools:
        tags.add("has_tools")
        if "web_search" in tools:
            tags.add("has_web_search")
    if body.get("thinking_mode") is True:
        tags.add("thinking_mode")
    if body.get("prompt_caching") is True:
        tags.add("prompt_caching")
    if isinstance(max_tokens, int) and not isinstance(max_tokens, bool) and max_tokens < LOW_MAX_TOKENS_THRESHOLD:
        tags.add("low_max_tokens")
    if isinstance(messages, list) and len(messages) > 1:
        tags.add("multi_turn")
    return tags


def _text_tags(body: dict[str, Any]) -> set[str]:
    tags = set()
    for text in _texts(body):
        if any(_is_emoji(char) for char in text):
            tags.add("has_emoji")
        if not text.isascii():
            tags.add("non_ascii")
    return tags


def request_tags(raw_body: bytes) -> set[str]:
    try:
        body = json.loads(raw_body)
    except (ValueError, RecursionError):
        return {"invalid_json"}
    if not isinstance(body, dict):
        return {"invalid_shape"}
    return _shape_tags(body) | _text_tags(body)


def reply_tags(llm_reply: str | None) -> set[str]:
    if llm_reply is None:
        return set()
    tags = set()
    if "<tool_call>" in llm_reply:
        tags.add("reply_tool_call")
    if "<thinking>" in llm_reply:
        tags.add("reply_thinking")
    if any(_is_emoji(char) for char in llm_reply):
        tags.add("reply_emoji")
    return tags


def cohort_tag(header_value: str | None) -> set[str]:
    if header_value and COHORT_PATTERN.match(header_value):
        return {COHORT_TAG_PREFIX + header_value}
    return set()
