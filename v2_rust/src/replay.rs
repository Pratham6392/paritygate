//! The replay envelope the shadow proxy sends:
//! {"request_id": str, "raw_request_b64": str, "llm_reply": str | null}

use base64::engine::general_purpose::STANDARD;
use base64::Engine;
use serde_json::Value;

use crate::contract::is_valid_request_id;
use crate::errors::GatewayError;
use crate::strict_json::parse_strict;

const ENVELOPE_ERROR: &str = "invalid_replay_envelope";

#[derive(Debug, Clone, PartialEq)]
pub struct ReplayEnvelope {
    pub request_id: String,
    pub raw_request: Vec<u8>,
    pub llm_reply: Option<String>,
}

fn invalid(message: &str) -> GatewayError {
    GatewayError::replay(ENVELOPE_ERROR, message)
}

pub fn parse_replay_envelope(raw: &[u8]) -> Result<ReplayEnvelope, GatewayError> {
    let payload = parse_strict(raw).map_err(|_| invalid("envelope is not valid JSON"))?;
    let obj = payload.as_object().ok_or_else(|| invalid("envelope must be a JSON object"))?;

    let request_id = obj
        .get("request_id")
        .and_then(Value::as_str)
        .filter(|id| is_valid_request_id(id))
        .ok_or_else(|| invalid("request_id is missing or malformed"))?;
    let encoded = obj.get("raw_request_b64").and_then(Value::as_str).ok_or_else(|| invalid("raw_request_b64 must be a string"))?;
    let raw_request = STANDARD.decode(encoded).map_err(|_| invalid("raw_request_b64 is not valid base64"))?;
    let llm_reply = match obj.get("llm_reply") {
        None | Some(Value::Null) => None,
        Some(Value::String(reply)) => Some(reply.clone()),
        Some(_) => return Err(invalid("llm_reply must be a string or null")),
    };
    Ok(ReplayEnvelope { request_id: request_id.to_owned(), raw_request, llm_reply })
}
