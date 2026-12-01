//! Typed pipeline errors. Each maps to one HTTP status and the same error body v1 renders.

use serde_json::{json, Value};

pub const HTTP_OK: u16 = 200;
pub const HTTP_BAD_REQUEST: u16 = 400;
pub const HTTP_PAYLOAD_TOO_LARGE: u16 = 413;
pub const HTTP_UNPROCESSABLE: u16 = 422;
pub const HTTP_BAD_GATEWAY: u16 = 502;

#[derive(Debug, Clone, PartialEq)]
pub struct GatewayError {
    pub status: u16,
    pub error_type: &'static str,
    pub code: String,
    pub field: Option<String>,
    pub message: String,
}

impl GatewayError {
    pub fn validation(code: &str, field: &str, message: impl Into<String>) -> Self {
        Self::with_status(HTTP_BAD_REQUEST, code, field, message)
    }

    pub fn with_status(status: u16, code: &str, field: &str, message: impl Into<String>) -> Self {
        Self {
            status,
            error_type: "invalid_request_error",
            code: code.to_owned(),
            field: Some(field.to_owned()),
            message: message.into(),
        }
    }

    /// A dependency (LLM or tool-config service) failed or answered nonsense.
    pub fn upstream(code: &str, message: impl Into<String>) -> Self {
        Self { status: HTTP_BAD_GATEWAY, error_type: "upstream_error", code: code.to_owned(), field: None, message: message.into() }
    }

    /// The replay envelope itself is unusable.
    pub fn replay(code: &str, message: impl Into<String>) -> Self {
        Self { status: HTTP_UNPROCESSABLE, error_type: "replay_error", code: code.to_owned(), field: None, message: message.into() }
    }

    pub fn wrong_type(field: &str, expected: &str) -> Self {
        Self::validation("invalid_type", field, format!("{field} has the wrong type; expected {expected}"))
    }

    pub fn to_body(&self) -> Value {
        json!({
            "type": "error",
            "error": {"type": self.error_type, "code": self.code, "field": self.field, "message": self.message},
        })
    }
}
