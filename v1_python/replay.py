"""The replay envelope: how the shadow proxy hands a recorded exchange to a service.

{"request_id": str, "raw_request_b64": str, "llm_reply": str | null}

The raw request travels as base64 so the exact bytes (even invalid UTF-8) are replayed.
"""

from __future__ import annotations

import base64
import binascii
from dataclasses import dataclass

from v1_python.errors import ReplayError
from v1_python.pipeline import is_valid_request_id
from v1_python.strict_json import InvalidJson, loads_strict

ENVELOPE_ERROR = "invalid_replay_envelope"


@dataclass(frozen=True)
class ReplayEnvelope:
    request_id: str
    raw_request: bytes
    llm_reply: str | None


def parse_replay_envelope(raw: bytes) -> ReplayEnvelope:
    try:
        payload = loads_strict(raw)
    except InvalidJson:
        raise ReplayError(ENVELOPE_ERROR, "envelope is not valid JSON") from None
    if not isinstance(payload, dict):
        raise ReplayError(ENVELOPE_ERROR, "envelope must be a JSON object")

    request_id = payload.get("request_id")
    if not isinstance(request_id, str) or not is_valid_request_id(request_id):
        raise ReplayError(ENVELOPE_ERROR, "request_id is missing or malformed")

    encoded = payload.get("raw_request_b64")
    if not isinstance(encoded, str):
        raise ReplayError(ENVELOPE_ERROR, "raw_request_b64 must be a string")
    try:
        raw_request = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError):
        raise ReplayError(ENVELOPE_ERROR, "raw_request_b64 is not valid base64") from None

    llm_reply = payload.get("llm_reply")
    if llm_reply is not None and not isinstance(llm_reply, str):
        raise ReplayError(ENVELOPE_ERROR, "llm_reply must be a string or null")

    return ReplayEnvelope(request_id=request_id, raw_request=raw_request, llm_reply=llm_reply)
