"""Golden cases: frozen (request, LLM reply, tool config) -> expected v1 output.

File format (tests/golden/cases/<name>.json):
  {
    "name": str, "description": str,
    "request": {...}            # or "raw_request": "<exact body text>" for malformed input
    "llm_reply": str | null,    # canned LLM output (null when validation fails first)
    "tool_config": {"web_search": "<description>"},
    "expected": {"status": int, "body": {...}, "checkpoints": {...}}   # recorded from v1
  }

Golden cases are append-only: CI rejects edits to, or deletion of, an existing case.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from proxy.verifier import RunSnapshot

ROOT = Path(__file__).resolve().parent.parent
CASES_DIR = ROOT / "tests" / "golden" / "cases"
GOLDEN_REQUEST_ID = "golden"


class GoldenCaseError(ValueError):
    pass


@dataclass(frozen=True)
class GoldenCase:
    path: Path
    name: str
    raw_request: bytes
    llm_reply: str | None
    tool_config: dict[str, str]
    expected: RunSnapshot | None
    document: dict[str, Any]


def _raw_request(doc: dict[str, Any], path: Path) -> bytes:
    if "raw_request" in doc and "request" in doc:
        raise GoldenCaseError(f"{path.name}: use either 'request' or 'raw_request', not both")
    if isinstance(doc.get("raw_request"), str):
        return doc["raw_request"].encode("utf-8")
    if "request" in doc:
        return json.dumps(doc["request"], ensure_ascii=False).encode("utf-8")
    raise GoldenCaseError(f"{path.name}: missing 'request' or 'raw_request'")


def _expected(doc: dict[str, Any], path: Path) -> RunSnapshot | None:
    expected = doc.get("expected")
    if expected is None:
        return None
    if not isinstance(expected, dict) or not {"status", "body", "checkpoints"} <= set(expected):
        raise GoldenCaseError(f"{path.name}: 'expected' needs status, body and checkpoints")
    return RunSnapshot(status=expected["status"], body=expected["body"], checkpoints=expected["checkpoints"])


def load_case(path: Path) -> GoldenCase:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise GoldenCaseError(f"{path}: cannot read case ({exc})") from exc
    if not isinstance(doc, dict) or not isinstance(doc.get("name"), str):
        raise GoldenCaseError(f"{path.name}: case must be an object with a 'name'")
    llm_reply = doc.get("llm_reply")
    if llm_reply is not None and not isinstance(llm_reply, str):
        raise GoldenCaseError(f"{path.name}: 'llm_reply' must be a string or null")
    tool_config = doc.get("tool_config", {})
    if not isinstance(tool_config, dict) or not all(isinstance(v, str) for v in tool_config.values()):
        raise GoldenCaseError(f"{path.name}: 'tool_config' must map tool names to descriptions")
    return GoldenCase(path, doc["name"], _raw_request(doc, path), llm_reply, tool_config, _expected(doc, path), doc)


def case_paths(paths: list[str] | None = None) -> list[Path]:
    if paths:
        return [Path(p) for p in paths]
    return sorted(CASES_DIR.glob("*.json"))
