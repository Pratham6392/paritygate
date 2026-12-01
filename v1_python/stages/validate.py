"""Stage 1 — validate: turn raw request bytes into a typed request or a 4xx error.

Checks run in a fixed, documented order (docs/contract.md) and the FIRST
failure wins, so both implementations report the same error for the same input.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from v1_python import contract as c
from v1_python.errors import HTTP_PAYLOAD_TOO_LARGE, RequestValidationError
from v1_python.strict_json import InvalidJson, loads_strict

ROOT_FIELD = "$"


@dataclass(frozen=True)
class Message:
    role: str
    content: str


@dataclass(frozen=True)
class ValidatedRequest:
    """A request whose every field has the right type and range. Unset optionals are None."""

    messages: tuple[Message, ...]
    model: str | None = None
    system: str | None = None
    max_tokens: int | None = None
    temperature: float | None = None
    thinking_mode: bool | None = None
    prompt_caching: bool | None = None
    tools: tuple[str, ...] = ()
    user_id: str | None = None


# ---------------------------------------------------------------- type helpers


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _wrong_type(field: str, expected: str) -> RequestValidationError:
    return RequestValidationError("invalid_type", field, f"{field} has the wrong type; expected {expected}")


def _reject_unknown_fields(obj: dict[str, Any], allowed: frozenset[str], prefix: str) -> None:
    unknown = sorted(set(obj) - allowed)
    if unknown:
        field = f"{prefix}{unknown[0]}"
        raise RequestValidationError("unknown_field", field, f"{field} is not a recognized field")


def _optional(obj: dict[str, Any], key: str, is_valid: Any, expected: str) -> Any:
    """Return obj[key] (or None when absent), raising invalid_type if present but wrong."""
    if key not in obj:
        return None
    value = obj[key]
    if not is_valid(value):
        raise _wrong_type(key, expected)
    return value


# ---------------------------------------------------------------- field rules


def _decode_body(raw_body: bytes) -> dict[str, Any]:
    if len(raw_body) > c.MAX_BODY_BYTES:
        raise RequestValidationError(
            "payload_too_large",
            ROOT_FIELD,
            f"request body exceeds {c.MAX_BODY_BYTES} bytes",
            status=HTTP_PAYLOAD_TOO_LARGE,
        )
    try:
        body = loads_strict(raw_body)
    except InvalidJson:
        raise RequestValidationError("invalid_json", ROOT_FIELD, "request body is not valid JSON") from None
    if not isinstance(body, dict):
        raise _wrong_type(ROOT_FIELD, "object")
    return body


def _validate_model(body: dict[str, Any]) -> str | None:
    model = _optional(body, "model", lambda v: isinstance(v, str), "string")
    if model is not None and model not in c.MODEL_PRICES:
        options = ", ".join(sorted(c.MODEL_PRICES))
        raise RequestValidationError("unknown_model", "model", f"model must be one of: {options}")
    return model


def _validate_message(index: int, item: Any) -> Message:
    prefix = f"messages[{index}]"
    if not isinstance(item, dict):
        raise _wrong_type(prefix, "object")
    _reject_unknown_fields(item, c.MESSAGE_FIELDS, f"{prefix}.")

    role_field, content_field = f"{prefix}.role", f"{prefix}.content"
    if "role" not in item:
        raise RequestValidationError("missing_field", role_field, f"{role_field} is required")
    if item["role"] not in c.VALID_ROLES:
        raise RequestValidationError("invalid_role", role_field, f"{role_field} must be 'user' or 'assistant'")
    if "content" not in item:
        raise RequestValidationError("missing_field", content_field, f"{content_field} is required")
    content = item["content"]
    if not isinstance(content, str):
        raise _wrong_type(content_field, "string")
    if not content.strip():
        raise RequestValidationError("empty_content", content_field, f"{content_field} must not be blank")
    if len(content) > c.MAX_CONTENT_CHARS:
        raise RequestValidationError(
            "content_too_long", content_field, f"{content_field} exceeds {c.MAX_CONTENT_CHARS} characters"
        )
    return Message(role=item["role"], content=content)


def _validate_messages(body: dict[str, Any]) -> tuple[Message, ...]:
    if "messages" not in body:
        raise RequestValidationError("missing_field", "messages", "messages is required")
    raw_messages = body["messages"]
    if not isinstance(raw_messages, list):
        raise _wrong_type("messages", "array")
    if not raw_messages:
        raise RequestValidationError("empty_messages", "messages", "messages must contain at least one message")
    if len(raw_messages) > c.MAX_MESSAGES:
        raise RequestValidationError(
            "too_many_messages", "messages", f"messages may contain at most {c.MAX_MESSAGES} messages"
        )
    messages = tuple(_validate_message(i, item) for i, item in enumerate(raw_messages))
    if messages[-1].role != "user":
        raise RequestValidationError("last_message_not_user", "messages", "the last message must have role 'user'")
    return messages


def _validate_max_tokens(body: dict[str, Any]) -> int | None:
    max_tokens = _optional(body, "max_tokens", _is_int, "integer")
    if max_tokens is not None and not c.MIN_MAX_TOKENS <= max_tokens <= c.MAX_MAX_TOKENS:
        raise RequestValidationError(
            "out_of_range", "max_tokens", f"max_tokens must be between {c.MIN_MAX_TOKENS} and {c.MAX_MAX_TOKENS}"
        )
    return max_tokens


def _validate_temperature(body: dict[str, Any]) -> float | None:
    temperature = _optional(body, "temperature", _is_number, "number")
    if temperature is None:
        return None
    if not c.MIN_TEMPERATURE <= temperature <= c.MAX_TEMPERATURE:
        raise RequestValidationError(
            "out_of_range",
            "temperature",
            f"temperature must be between {c.MIN_TEMPERATURE:.1f} and {c.MAX_TEMPERATURE:.1f}",
        )
    return float(temperature)


def _validate_tools(body: dict[str, Any]) -> tuple[str, ...]:
    tools = _optional(body, "tools", lambda v: isinstance(v, list), "array")
    if tools is None:
        return ()
    seen: list[str] = []
    for index, name in enumerate(tools):
        field = f"tools[{index}]"
        if not isinstance(name, str):
            raise _wrong_type(field, "string")
        if name not in c.KNOWN_TOOLS:
            raise RequestValidationError("unknown_tool", field, f"{field} is not a known tool")
        if name in seen:
            raise RequestValidationError("duplicate_tool", field, f"{field} duplicates an earlier tool")
        seen.append(name)
    return tuple(seen)


def _validate_user_id(body: dict[str, Any]) -> str | None:
    metadata = _optional(body, "metadata", lambda v: isinstance(v, dict), "object")
    if metadata is None:
        return None
    _reject_unknown_fields(metadata, c.METADATA_FIELDS, "metadata.")
    if "user_id" not in metadata:
        return None
    user_id = metadata["user_id"]
    if not isinstance(user_id, str):
        raise _wrong_type("metadata.user_id", "string")
    if not 1 <= len(user_id) <= c.MAX_USER_ID_CHARS:
        raise RequestValidationError(
            "out_of_range",
            "metadata.user_id",
            f"metadata.user_id must be between 1 and {c.MAX_USER_ID_CHARS} characters",
        )
    return user_id


# ---------------------------------------------------------------- entry point


def validate_request(raw_body: bytes) -> ValidatedRequest:
    """Validate raw bytes. Raises RequestValidationError on the first problem found."""
    body = _decode_body(raw_body)
    _reject_unknown_fields(body, c.TOP_LEVEL_FIELDS, "")
    model = _validate_model(body)
    system = _optional(body, "system", lambda v: isinstance(v, str), "string")
    messages = _validate_messages(body)
    max_tokens = _validate_max_tokens(body)
    temperature = _validate_temperature(body)
    thinking_mode = _optional(body, "thinking_mode", lambda v: isinstance(v, bool), "boolean")
    prompt_caching = _optional(body, "prompt_caching", lambda v: isinstance(v, bool), "boolean")
    tools = _validate_tools(body)
    user_id = _validate_user_id(body)
    return ValidatedRequest(
        messages=messages,
        model=model,
        system=system,
        max_tokens=max_tokens,
        temperature=temperature,
        thinking_mode=thinking_mode,
        prompt_caching=prompt_caching,
        tools=tools,
        user_id=user_id,
    )


def validate_checkpoint(request: ValidatedRequest) -> dict[str, Any]:
    return {"ok": True, "message_count": len(request.messages), "tool_count": len(request.tools)}


def validation_failure_checkpoint(error: RequestValidationError) -> dict[str, Any]:
    return {"ok": False, "code": error.code, "field": error.field}
