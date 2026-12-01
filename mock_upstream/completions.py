"""Generates deliberately messy, nondeterministic LLM replies.

Replies mix plain text, emojis, <thinking> blocks and <tool_call> blocks, and
occasionally contain the malformed output real models produce (unclosed tags,
truncated JSON). Calling twice with the same prompt gives different text —
which is exactly why the proxy must "run once, replay".
"""

from __future__ import annotations

import json
import random
import re

CHARS_PER_TOKEN = 4
TOOL_CALL_RATE = 0.6
MALFORMED_TOOL_CALL_RATE = 0.05
UNCLOSED_THINKING_RATE = 0.03
EMOJI_RATE = 0.35
QUERY_SNIPPET_CHARS = 48
MIN_CHUNK_CHARS, MAX_CHUNK_CHARS = 3, 12
MIN_SENTENCE_WORDS, MAX_SENTENCE_WORDS = 4, 14

WORDS = (
    "the gateway routes every request through four stages and records a checkpoint after each one "
    "latency budget token cache shadow replay parity rust python billing ledger verifier fingerprint "
    "migration agent golden test ratchet traffic cohort quirk rounding whitespace emoji unicode"
).split()
EMOJIS = ("🔥", "🚀", "✨", "😅", "🎉", "👍", "🤖", "🌍", "💡", "✅", "Ω", "é")
_LAST_USER_TURN = re.compile(r'<turn role="user">(.*?)</turn>', re.DOTALL)


def _sentence(rng: random.Random) -> str:
    words = rng.choices(WORDS, k=rng.randint(MIN_SENTENCE_WORDS, MAX_SENTENCE_WORDS))
    if rng.random() < EMOJI_RATE:
        words.insert(rng.randrange(len(words) + 1), rng.choice(EMOJIS))
    return " ".join(words).capitalize() + "."


def _query_from_prompt(prompt: str) -> str:
    turns = _LAST_USER_TURN.findall(prompt)
    return turns[-1][:QUERY_SNIPPET_CHARS] if turns else "latest news"


def _tool_call(rng: random.Random, prompt: str, tools: list[str]) -> str:
    name = rng.choice(tools)
    if name == "web_search":
        arguments = {"query": _query_from_prompt(prompt), "top_k": rng.randint(1, 5)}
    else:
        arguments = {"expression": f"{rng.randint(2, 99)} * {rng.randint(2, 99)}"}
    payload = json.dumps({"name": name, "arguments": arguments}, ensure_ascii=False)
    if rng.random() < MALFORMED_TOOL_CALL_RATE:
        payload = payload[: len(payload) // 2]
    return f"<tool_call>{payload}</tool_call>"


def _thinking_block(rng: random.Random) -> str:
    if rng.random() < UNCLOSED_THINKING_RATE:
        return f"<thinking>{_sentence(rng)}"
    return f"<thinking>{_sentence(rng)} {_sentence(rng)}</thinking>"


def generate_completion(rng: random.Random, prompt: str, max_tokens: int, thinking: bool, tools: list[str]) -> str:
    parts = []
    if thinking:
        parts.append(_thinking_block(rng))
    parts.append(_sentence(rng))
    if tools and rng.random() < TOOL_CALL_RATE:
        parts.append(_tool_call(rng, prompt, tools))
    parts.append(_sentence(rng))
    text = "\n".join(parts)
    # Like a real model, stop at the token budget — even mid-tag.
    return text[: max_tokens * CHARS_PER_TOKEN]


def split_into_chunks(rng: random.Random, text: str) -> list[str]:
    """Simulate a streamed reply: the service must reassemble these exactly."""
    chunks, position = [], 0
    while position < len(text):
        size = rng.randint(MIN_CHUNK_CHARS, MAX_CHUNK_CHARS)
        chunks.append(text[position : position + size])
        position += size
    return chunks
