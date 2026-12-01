"""The blind verifier: finds the FIRST point where v2 diverges from v1.

It reads checkpoint values but only ever *returns* structure — a stage name, a
JSON path made of schema keys, an index and a length delta. No prompt text,
reply text or field value can leave this module, so fingerprints are safe to
store, chart and paste into an agent prompt.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from typing import Any

# Pipeline checkpoints in order, then the final HTTP response envelope.
COMPARED_STAGES = ("validate", "settings", "prompt_build", "output_parse", "response")
WHOLE_STAGE = "$"
REDACTED_KEY = "<key>"
FINGERPRINT_PREFIX = "fp_"
FINGERPRINT_HASH_CHARS = 10

KIND_VALUE = "value"  # same type, different value
KIND_TYPE = "type"  # different JSON types (e.g. integer vs number)
KIND_LENGTH = "length"  # arrays agree on a prefix but differ in length
KIND_MISSING_IN_V1 = "missing_in_v1"
KIND_MISSING_IN_V2 = "missing_in_v2"

# Only schema-like keys are echoed into paths; anything else is redacted.
_SAFE_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")


@dataclass(frozen=True)
class RunSnapshot:
    """What one implementation produced for one request."""

    status: int
    body: Any
    checkpoints: dict[str, Any]

    def stage(self, name: str) -> Any:
        if name == "response":
            return {"status": self.status, "body": self.body}
        return self.checkpoints.get(name, _ABSENT)


@dataclass(frozen=True)
class Divergence:
    stage: str
    section: str  # normalized path, array indices collapsed to [*]
    kind: str
    first_diff_index: int
    length_delta: int  # len(v2) - len(v1) for strings and arrays, else 0
    # Concrete path for local tools (check_parity). Structural only, and never persisted.
    location: tuple[str | int, ...] = field(default=(), compare=False)

    @property
    def fingerprint_id(self) -> str:
        digest = hashlib.sha256(f"{self.stage}|{self.section}|{self.kind}".encode()).hexdigest()
        return FINGERPRINT_PREFIX + digest[:FINGERPRINT_HASH_CHARS]


class _Absent:
    def __repr__(self) -> str:
        return "<absent>"


_ABSENT = _Absent()
# Public name for callers of value_at(): returned when one side has no value at that location.
ABSENT = _ABSENT


def json_type(value: Any) -> str:
    """JSON type with integers and floats kept distinct (1 vs 1.0 is a real divergence)."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "boolean"
    if isinstance(value, int):
        return "integer"
    if isinstance(value, float):
        return "number"
    if isinstance(value, str):
        return "string"
    if isinstance(value, list):
        return "array"
    if isinstance(value, dict):
        return "object"
    raise TypeError(f"not a JSON value: {type(value).__name__}")


Location = tuple  # concrete path, e.g. ("tool_calls", 0, "arguments"); local debugging only


@dataclass(frozen=True)
class _Found:
    section: str
    location: Location
    kind: str
    first_diff_index: int = 0
    length_delta: int = 0


def _join_key(path: str, key: str) -> str:
    segment = key if _SAFE_KEY.match(key) else REDACTED_KEY
    return f"{path}.{segment}" if path != WHOLE_STAGE else segment


def _join_index(path: str) -> str:
    return f"{path}[*]" if path != WHOLE_STAGE else "[*]"


def _first_char_difference(a: str, b: str) -> int:
    for index, (char_a, char_b) in enumerate(zip(a, b)):
        if char_a != char_b:
            return index
    return min(len(a), len(b))


def _diff(a: Any, b: Any, path: str, location: Location) -> _Found | None:
    type_a, type_b = json_type(a), json_type(b)
    if type_a != type_b:
        return _Found(path, location, KIND_TYPE)
    if type_a == "object":
        return _diff_objects(a, b, path, location)
    if type_a == "array":
        return _diff_arrays(a, b, path, location)
    if type_a == "string" and a != b:
        return _Found(path, location, KIND_VALUE, _first_char_difference(a, b), len(b) - len(a))
    if a != b:
        return _Found(path, location, KIND_VALUE)
    return None


def _diff_objects(a: dict[str, Any], b: dict[str, Any], path: str, location: Location) -> _Found | None:
    for key in [*a, *(k for k in b if k not in a)]:
        child, child_location = _join_key(path, key), (*location, key)
        if key not in b:
            return _Found(child, child_location, KIND_MISSING_IN_V2)
        if key not in a:
            return _Found(child, child_location, KIND_MISSING_IN_V1)
        found = _diff(a[key], b[key], child, child_location)
        if found:
            return found
    return None


def _diff_arrays(a: list[Any], b: list[Any], path: str, location: Location) -> _Found | None:
    for index, (item_a, item_b) in enumerate(zip(a, b)):
        found = _diff(item_a, item_b, _join_index(path), (*location, index))
        if found:
            return found
    if len(a) != len(b):
        return _Found(path, location, KIND_LENGTH, min(len(a), len(b)), len(b) - len(a))
    return None


def first_divergence(v1: RunSnapshot, v2: RunSnapshot) -> Divergence | None:
    """Walk the stages in pipeline order and stop at the first difference."""
    for stage in COMPARED_STAGES:
        value_v1, value_v2 = v1.stage(stage), v2.stage(stage)
        if value_v1 is _ABSENT and value_v2 is _ABSENT:
            continue
        if value_v2 is _ABSENT:
            return Divergence(stage, WHOLE_STAGE, KIND_MISSING_IN_V2, 0, 0)
        if value_v1 is _ABSENT:
            return Divergence(stage, WHOLE_STAGE, KIND_MISSING_IN_V1, 0, 0)
        found = _diff(value_v1, value_v2, WHOLE_STAGE, ())
        if found:
            return Divergence(stage, found.section, found.kind, found.first_diff_index, found.length_delta, found.location)
    return None


def value_at(snapshot: RunSnapshot, divergence: Divergence) -> Any:
    """Resolve the concrete value a divergence points at. For LOCAL debugging only — never log in production."""
    value = snapshot.stage(divergence.stage)
    for step in divergence.location:
        try:
            value = value[step]
        except (KeyError, IndexError, TypeError):
            return _ABSENT
    return value
