"""Typed errors raised by the pipeline. Each maps to one HTTP status and error body."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

HTTP_BAD_REQUEST = 400
HTTP_PAYLOAD_TOO_LARGE = 413
HTTP_UNPROCESSABLE = 422
HTTP_INTERNAL_ERROR = 500
HTTP_BAD_GATEWAY = 502


@dataclass
class GatewayError(Exception):
    """Base error: carries everything needed to render the HTTP error body."""

    status: int
    code: str
    message: str
    field: str | None = None
    error_type: str = "api_error"

    def to_body(self) -> dict[str, Any]:
        return {
            "type": "error",
            "error": {"type": self.error_type, "code": self.code, "field": self.field, "message": self.message},
        }


class RequestValidationError(GatewayError):
    def __init__(self, code: str, field: str, message: str, status: int = HTTP_BAD_REQUEST):
        super().__init__(status=status, code=code, message=message, field=field, error_type="invalid_request_error")


class UpstreamError(GatewayError):
    """A dependency (LLM or tool-config service) failed or answered nonsense."""

    def __init__(self, code: str, message: str):
        super().__init__(status=HTTP_BAD_GATEWAY, code=code, message=message, error_type="upstream_error")


class ReplayError(GatewayError):
    """The replay envelope itself is unusable (never the user's fault)."""

    def __init__(self, code: str, message: str):
        super().__init__(status=HTTP_UNPROCESSABLE, code=code, message=message, error_type="replay_error")


class BillingError(GatewayError):
    def __init__(self, message: str):
        super().__init__(status=HTTP_INTERNAL_ERROR, code="billing_unavailable", message=message)
