"""JSON decoding that accepts exactly what RFC 8259 (and serde_json) accepts.

Python's json module is more lenient than serde_json in a few ways. Each is
closed here so both implementations agree on what "valid JSON" means:

* NaN / Infinity literals            -> rejected
* numbers that overflow to infinity  -> rejected
* integers outside i64/u64           -> decoded as float (serde_json does the same)
* lone UTF-16 surrogates in strings  -> rejected
* nesting deeper than MAX_JSON_DEPTH -> rejected
"""

from __future__ import annotations

import json
import math
from typing import Any

# Well below serde_json's built-in recursion limit of 128.
MAX_JSON_DEPTH = 64
_I64_MIN = -(2**63)
_U64_MAX = 2**64 - 1
_SURROGATE_FIRST = 0xD800
_SURROGATE_LAST = 0xDFFF


class InvalidJson(ValueError):
    """Raised for any input that is not strict, UTF-8 encoded JSON."""


def _reject_constant(name: str) -> Any:
    raise InvalidJson(f"non-standard JSON constant {name}")


def _parse_float(literal: str) -> float:
    value = float(literal)
    if not math.isfinite(value):
        raise InvalidJson("number out of range")
    return value


def _parse_int(literal: str) -> int | float:
    value = int(literal)
    if _I64_MIN <= value <= _U64_MAX:
        return value
    return _parse_float(literal)


def _exceeds_depth(value: Any, limit: int) -> bool:
    """True when arrays/objects nest deeper than `limit`.

    Iterative on purpose: json.loads accepts nesting far deeper than Python's
    recursion limit, so a recursive walk would crash on hostile input.
    """
    stack = [(value, 0)]
    while stack:
        node, level = stack.pop()
        if isinstance(node, (list, dict)):
            level += 1
            if level > limit:
                return True
            stack.extend((child, level) for child in (node.values() if isinstance(node, dict) else node))
    return False


def _contains_lone_surrogate(value: Any) -> bool:
    if isinstance(value, str):
        return any(_SURROGATE_FIRST <= ord(char) <= _SURROGATE_LAST for char in value)
    if isinstance(value, list):
        return any(_contains_lone_surrogate(item) for item in value)
    if isinstance(value, dict):
        return any(_contains_lone_surrogate(k) or _contains_lone_surrogate(v) for k, v in value.items())
    return False


def loads_strict(raw: bytes | str) -> Any:
    """Decode UTF-8 JSON, raising InvalidJson for anything non-standard."""
    try:
        text = raw.decode("utf-8") if isinstance(raw, bytes) else raw
        value = json.loads(text, parse_constant=_reject_constant, parse_float=_parse_float, parse_int=_parse_int)
    except InvalidJson:
        raise
    except (UnicodeDecodeError, ValueError, RecursionError) as exc:
        raise InvalidJson(str(exc)) from exc
    if _exceeds_depth(value, MAX_JSON_DEPTH):
        raise InvalidJson(f"nesting deeper than {MAX_JSON_DEPTH} levels")
    if _contains_lone_surrogate(value):
        raise InvalidJson("string contains a lone UTF-16 surrogate")
    return value
