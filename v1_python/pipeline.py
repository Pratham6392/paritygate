"""The four-stage Messages pipeline, shared by the live endpoint and replay.

validate -> settings -> prompt_build -> [LLM] -> output_parse

Each stage records a checkpoint. The pipeline never raises: every outcome,
success or failure, comes back as a PipelineOutcome with the checkpoints so far.
"""

from __future__ import annotations

import re
import uuid
from dataclasses import dataclass
from typing import Any

from v1_python import contract as c
from v1_python.billing import LedgerEntry
from v1_python.errors import GatewayError, RequestValidationError
from v1_python.pricing import count_tokens
from v1_python.stages.output_parse import ParsedOutput, output_checkpoint, parse_output
from v1_python.stages.prompt_build import build_prompt, prompt_checkpoint
from v1_python.stages.settings import ResolvedSettings, ToolConfigSource, resolve_settings, settings_checkpoint
from v1_python.stages.validate import (
    ValidatedRequest,
    validate_checkpoint,
    validate_request,
    validation_failure_checkpoint,
)
from v1_python.upstream import CompletionSource

HTTP_OK = 200
_REQUEST_ID_RE = re.compile(c.REQUEST_ID_PATTERN)


@dataclass(frozen=True)
class PipelineDeps:
    tool_config: ToolConfigSource
    completion: CompletionSource


@dataclass(frozen=True)
class PipelineOutcome:
    status: int
    body: dict[str, Any]
    checkpoints: dict[str, Any]
    llm_reply: str | None
    ledger_entry: LedgerEntry | None  # set only on success

    @property
    def ok(self) -> bool:
        return self.status == HTTP_OK


def is_valid_request_id(value: str | None) -> bool:
    return value is not None and _REQUEST_ID_RE.fullmatch(value) is not None


def resolve_request_id(candidate: str | None) -> str:
    """Use the caller's id when well-formed, otherwise mint one."""
    return candidate if is_valid_request_id(candidate) else uuid.uuid4().hex


def _validate(raw_body: bytes, checkpoints: dict[str, Any]) -> ValidatedRequest:
    try:
        request = validate_request(raw_body)
    except RequestValidationError as error:
        checkpoints["validate"] = validation_failure_checkpoint(error)
        raise
    checkpoints["validate"] = validate_checkpoint(request)
    return request


def _response_body(request_id: str, settings: ResolvedSettings, parsed: ParsedOutput) -> dict[str, Any]:
    return {
        "id": f"msg_{request_id}",
        "type": "message",
        "model": settings.model,
        "content": [{"type": "text", "text": parsed.text}],
        "thinking": parsed.thinking,
        "tool_calls": [{"name": call.name, "arguments": call.arguments} for call in parsed.tool_calls],
        "warnings": list(parsed.warnings),
        "usage": {
            "input_tokens": parsed.usage.input_tokens,
            "output_tokens": parsed.usage.output_tokens,
            "cost_microdollars": parsed.usage.cost_microdollars,
        },
    }


def _ledger_entry(request_id: str, settings: ResolvedSettings, parsed: ParsedOutput) -> LedgerEntry:
    return LedgerEntry(
        request_id=request_id,
        user_id=settings.user_id,
        model=settings.model,
        input_tokens=parsed.usage.input_tokens,
        output_tokens=parsed.usage.output_tokens,
        cost_microdollars=parsed.usage.cost_microdollars,
    )


async def run_pipeline(raw_body: bytes, request_id: str, deps: PipelineDeps) -> PipelineOutcome:
    checkpoints: dict[str, Any] = {}
    llm_reply: str | None = None
    try:
        request = _validate(raw_body, checkpoints)

        settings = await resolve_settings(request, deps.tool_config)
        checkpoints["settings"] = settings_checkpoint(settings)

        prompt = build_prompt(request, settings)
        checkpoints["prompt_build"] = prompt_checkpoint(prompt)

        llm_reply = await deps.completion.complete(prompt, settings)
        parsed = parse_output(llm_reply, settings, input_tokens=count_tokens(prompt))
        checkpoints["output_parse"] = output_checkpoint(parsed)
    except GatewayError as error:
        return PipelineOutcome(error.status, error.to_body(), checkpoints, llm_reply, ledger_entry=None)

    return PipelineOutcome(
        status=HTTP_OK,
        body=_response_body(request_id, settings, parsed),
        checkpoints=checkpoints,
        llm_reply=llm_reply,
        ledger_entry=_ledger_entry(request_id, settings, parsed),
    )
