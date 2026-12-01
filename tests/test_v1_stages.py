"""Unit tests for the v1 pipeline stages, including the five deliberate legacy quirks."""

import asyncio
import json

import pytest

from v1_python import contract as c
from v1_python.errors import RequestValidationError, UpstreamError
from v1_python.pricing import cost_microdollars, count_tokens
from v1_python.stages.output_parse import parse_output
from v1_python.stages.prompt_build import build_prompt
from v1_python.stages.settings import resolve_settings
from v1_python.stages.validate import validate_request
from v1_python.strict_json import InvalidJson, loads_strict
from v1_python.upstream import StaticToolConfigSource, parse_completion, parse_tool_config

TOOL_CONFIG = StaticToolConfigSource({"web_search": "Searches the web."})


def _body(**fields):
    return json.dumps({"messages": [{"role": "user", "content": "hi"}], **fields}).encode()


def _settings(**fields):
    return asyncio.run(resolve_settings(validate_request(_body(**fields)), TOOL_CONFIG))


def _error_code(raw: bytes) -> tuple[str, str]:
    with pytest.raises(RequestValidationError) as info:
        validate_request(raw)
    return info.value.code, info.value.field


# ---------------------------------------------------------------- strict JSON


@pytest.mark.parametrize("raw", ["NaN", "[Infinity]", "1e999", '"\\ud83d"', b"\xff", "[" * 65 + "]" * 65])
def test_strict_json_rejects_what_serde_rejects(raw):
    with pytest.raises(InvalidJson):
        loads_strict(raw)


def test_strict_json_turns_huge_integers_into_floats():
    assert isinstance(loads_strict(str(2**70)), float)


# ---------------------------------------------------------------- validate


def test_validate_accepts_minimal_request():
    request = validate_request(_body())
    assert request.messages[0].content == "hi" and request.tools == ()


@pytest.mark.parametrize(
    "raw, expected",
    [
        (b"", ("invalid_json", "$")),
        (b'"text"', ("invalid_type", "$")),
        (_body(zeta=1, alpha=2), ("unknown_field", "alpha")),
        (_body(model=3), ("invalid_type", "model")),
        (_body(model="gpt"), ("unknown_model", "model")),
        (b'{"messages": {}}', ("invalid_type", "messages")),
        (_body(max_tokens=4097), ("out_of_range", "max_tokens")),
        (_body(max_tokens=1.0), ("invalid_type", "max_tokens")),
        (_body(temperature=False), ("invalid_type", "temperature")),
        (_body(thinking_mode="yes"), ("invalid_type", "thinking_mode")),
        (_body(tools="calculator"), ("invalid_type", "tools")),
        (_body(tools=[1]), ("invalid_type", "tools[0]")),
        (_body(metadata={"user_id": ""}), ("out_of_range", "metadata.user_id")),
        (_body(metadata={"email": "x"}), ("unknown_field", "metadata.email")),
        (b'{"messages": [{"role": "user"}]}', ("missing_field", "messages[0].content")),
        (b'{"messages": [{"role": "user", "content": "hi", "name": "x"}]}', ("unknown_field", "messages[0].name")),
    ],
)
def test_validate_reports_first_error(raw, expected):
    assert _error_code(raw) == expected


def test_validate_rejects_oversized_body():
    code, _ = _error_code(b" " * (c.MAX_BODY_BYTES + 1))
    assert code == "payload_too_large"


def test_validate_rejects_too_many_messages():
    messages = [{"role": "user", "content": "x"}] * (c.MAX_MESSAGES + 1)
    assert _error_code(json.dumps({"messages": messages}).encode())[0] == "too_many_messages"


# ---------------------------------------------------------------- settings (quirk 2, quirk 4)


def test_settings_defaults():
    settings = _settings()
    assert (settings.model, settings.max_tokens, settings.temperature, settings.user_id) == (
        c.DEFAULT_MODEL, c.DEFAULT_MAX_TOKENS, c.DEFAULT_TEMPERATURE, c.ANONYMOUS_USER_ID,
    )


def test_quirk_thinking_silently_bumps_small_max_tokens():
    assert _settings(thinking_mode=True, max_tokens=40).max_tokens == c.THINKING_BUMPED_MAX_TOKENS
    assert _settings(thinking_mode=True, max_tokens=100).max_tokens == 100
    assert _settings(thinking_mode=False, max_tokens=40).max_tokens == 40


def test_quirk_web_search_description_is_fetched_dynamically():
    assert _settings(tools=["web_search"]).tools[0].description == "Searches the web."


def test_missing_dynamic_description_is_an_upstream_error():
    request = validate_request(_body(tools=["web_search"]))
    with pytest.raises(UpstreamError):
        asyncio.run(resolve_settings(request, StaticToolConfigSource({})))


# ---------------------------------------------------------------- prompt_build (quirk 3)


def test_quirk_system_trailing_whitespace_stripped_only_when_caching():
    for caching, expected in ((True, "<system>Be brief.</system>"), (False, "<system>Be brief.  \n</system>")):
        raw = _body(system="Be brief.  \n", prompt_caching=caching)
        request = validate_request(raw)
        prompt = build_prompt(request, asyncio.run(resolve_settings(request, TOOL_CONFIG)))
        assert prompt.startswith(expected)


# ---------------------------------------------------------------- output_parse (quirk 1)


def test_quirk_tool_arguments_are_ascii_escaped():
    reply = '<tool_call>{"name": "web_search", "arguments": {"query": "fire 🔥"}}</tool_call>'
    parsed = parse_output(reply, _settings(tools=["web_search"]), input_tokens=0)
    assert parsed.tool_calls[0].arguments == '{"query":"fire \\ud83d\\udd25"}'


def test_output_parse_collects_warnings_in_order():
    reply = '<thinking>cut<tool_call>{bad</tool_call><tool_call>{"name": "web_search", "arguments": {}}</tool_call>'
    parsed = parse_output(reply, _settings(tools=["calculator"]), input_tokens=0)
    assert parsed.warnings == ("unclosed_thinking", "malformed_tool_call", "unrequested_tool_call")
    assert parsed.tool_calls == ()


# ---------------------------------------------------------------- pricing (quirk 5)


def test_count_tokens_uses_code_points():
    assert count_tokens("") == 0
    assert count_tokens("🔥🔥🔥🔥🔥") == 2  # 5 code points, 20 bytes


def test_quirk_cost_uses_bankers_rounding():
    # 3 * 1.5 + 0 = 4.5 -> 4 (half to even); 5 * 1.5 = 7.5 -> 8
    assert cost_microdollars("pg-small", 3, 0) == 4
    assert cost_microdollars("pg-small", 5, 0) == 8


# ---------------------------------------------------------------- upstream parsing


def test_upstream_payload_validation():
    assert parse_completion({"chunks": ["a", "b"]}) == "ab"
    for bad in ({}, {"chunks": "ab"}, {"chunks": [1]}, []):
        with pytest.raises(UpstreamError):
            parse_completion(bad)
    with pytest.raises(UpstreamError):
        parse_tool_config({"tools": {"web_search": {}}})
