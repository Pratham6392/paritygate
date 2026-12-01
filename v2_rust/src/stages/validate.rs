//! Stage 1 — validate: raw bytes -> typed request, or the FIRST error in v1's documented order.

use serde_json::{json, Map, Value};

use crate::contract as c;
use crate::errors::{GatewayError, HTTP_PAYLOAD_TOO_LARGE};
use crate::strict_json::parse_strict;
use crate::text::{char_len, py_strip};

const ROOT_FIELD: &str = "$";

#[derive(Debug, Clone, PartialEq)]
pub struct Message {
    pub role: String,
    pub content: String,
}

/// A request whose every field has the right type and range. Unset optionals are None.
#[derive(Debug, Clone, Default, PartialEq)]
pub struct ValidatedRequest {
    pub messages: Vec<Message>,
    pub model: Option<String>,
    pub system: Option<String>,
    pub max_tokens: Option<i64>,
    pub temperature: Option<f64>,
    pub thinking_mode: Option<bool>,
    pub prompt_caching: Option<bool>,
    pub tools: Vec<String>,
    pub user_id: Option<String>,
}

type Result<T> = std::result::Result<T, GatewayError>;

// ---------------------------------------------------------------- helpers

fn is_integer(value: &Value) -> bool {
    value.is_i64() || value.is_u64()
}

fn reject_unknown_fields(obj: &Map<String, Value>, allowed: &[&str], prefix: &str) -> Result<()> {
    let mut unknown: Vec<&String> = obj.keys().filter(|key| !allowed.contains(&key.as_str())).collect();
    unknown.sort();
    match unknown.first() {
        Some(key) => {
            let field = format!("{prefix}{key}");
            Err(GatewayError::validation("unknown_field", &field, format!("{field} is not a recognized field")))
        }
        None => Ok(()),
    }
}

/// The value under `key` when present; invalid_type when present but failing `is_valid`.
fn optional<'a>(obj: &'a Map<String, Value>, key: &str, is_valid: fn(&Value) -> bool, expected: &str) -> Result<Option<&'a Value>> {
    match obj.get(key) {
        None => Ok(None),
        Some(value) if is_valid(value) => Ok(Some(value)),
        Some(_) => Err(GatewayError::wrong_type(key, expected)),
    }
}

// ---------------------------------------------------------------- field rules

fn decode_body(raw: &[u8]) -> Result<Map<String, Value>> {
    if raw.len() > c::MAX_BODY_BYTES {
        return Err(GatewayError::with_status(
            HTTP_PAYLOAD_TOO_LARGE,
            "payload_too_large",
            ROOT_FIELD,
            format!("request body exceeds {} bytes", c::MAX_BODY_BYTES),
        ));
    }
    match parse_strict(raw) {
        Err(_) => Err(GatewayError::validation("invalid_json", ROOT_FIELD, "request body is not valid JSON")),
        Ok(Value::Object(map)) => Ok(map),
        Ok(_) => Err(GatewayError::wrong_type(ROOT_FIELD, "object")),
    }
}

fn validate_model(body: &Map<String, Value>) -> Result<Option<String>> {
    let Some(model) = optional(body, "model", Value::is_string, "string")?.and_then(Value::as_str) else {
        return Ok(None);
    };
    if c::model_price(model).is_none() {
        let options: Vec<&str> = c::MODEL_PRICES.iter().map(|(name, _)| *name).collect();
        return Err(GatewayError::validation("unknown_model", "model", format!("model must be one of: {}", options.join(", "))));
    }
    Ok(Some(model.to_owned()))
}

fn validate_message(index: usize, item: &Value) -> Result<Message> {
    let prefix = format!("messages[{index}]");
    let Value::Object(obj) = item else {
        return Err(GatewayError::wrong_type(&prefix, "object"));
    };
    reject_unknown_fields(obj, c::MESSAGE_FIELDS, &format!("{prefix}."))?;

    let (role_field, content_field) = (format!("{prefix}.role"), format!("{prefix}.content"));
    let role = obj.get("role").ok_or_else(|| GatewayError::validation("missing_field", &role_field, format!("{role_field} is required")))?;
    let role = role.as_str().filter(|r| c::VALID_ROLES.contains(r)).ok_or_else(|| {
        GatewayError::validation("invalid_role", &role_field, format!("{role_field} must be 'user' or 'assistant'"))
    })?;
    let content = obj
        .get("content")
        .ok_or_else(|| GatewayError::validation("missing_field", &content_field, format!("{content_field} is required")))?;
    let content = content.as_str().ok_or_else(|| GatewayError::wrong_type(&content_field, "string"))?;
    if py_strip(content).is_empty() {
        return Err(GatewayError::validation("empty_content", &content_field, format!("{content_field} must not be blank")));
    }
    if char_len(content) > c::MAX_CONTENT_CHARS {
        return Err(GatewayError::validation(
            "content_too_long",
            &content_field,
            format!("{content_field} exceeds {} characters", c::MAX_CONTENT_CHARS),
        ));
    }
    Ok(Message { role: role.to_owned(), content: content.to_owned() })
}

fn validate_messages(body: &Map<String, Value>) -> Result<Vec<Message>> {
    let raw = body.get("messages").ok_or_else(|| GatewayError::validation("missing_field", "messages", "messages is required"))?;
    let items = raw.as_array().ok_or_else(|| GatewayError::wrong_type("messages", "array"))?;
    if items.is_empty() {
        return Err(GatewayError::validation("empty_messages", "messages", "messages must contain at least one message"));
    }
    if items.len() > c::MAX_MESSAGES {
        return Err(GatewayError::validation(
            "too_many_messages",
            "messages",
            format!("messages may contain at most {} messages", c::MAX_MESSAGES),
        ));
    }
    let messages = items.iter().enumerate().map(|(i, item)| validate_message(i, item)).collect::<Result<Vec<_>>>()?;
    if messages.last().map(|m| m.role.as_str()) != Some("user") {
        return Err(GatewayError::validation("last_message_not_user", "messages", "the last message must have role 'user'"));
    }
    Ok(messages)
}

fn validate_max_tokens(body: &Map<String, Value>) -> Result<Option<i64>> {
    let Some(value) = optional(body, "max_tokens", is_integer, "integer")? else {
        return Ok(None);
    };
    match value.as_i64().filter(|n| (c::MIN_MAX_TOKENS..=c::MAX_MAX_TOKENS).contains(n)) {
        Some(n) => Ok(Some(n)),
        None => Err(GatewayError::validation(
            "out_of_range",
            "max_tokens",
            format!("max_tokens must be between {} and {}", c::MIN_MAX_TOKENS, c::MAX_MAX_TOKENS),
        )),
    }
}

fn validate_temperature(body: &Map<String, Value>) -> Result<Option<f64>> {
    let Some(value) = optional(body, "temperature", Value::is_number, "number")? else {
        return Ok(None);
    };
    let temperature = value.as_f64().unwrap_or(f64::INFINITY);
    if !(c::MIN_TEMPERATURE..=c::MAX_TEMPERATURE).contains(&temperature) {
        return Err(GatewayError::validation(
            "out_of_range",
            "temperature",
            format!("temperature must be between {:.1} and {:.1}", c::MIN_TEMPERATURE, c::MAX_TEMPERATURE),
        ));
    }
    Ok(Some(temperature))
}

fn optional_bool(body: &Map<String, Value>, key: &str) -> Result<Option<bool>> {
    Ok(optional(body, key, Value::is_boolean, "boolean")?.and_then(Value::as_bool))
}

fn validate_tools(body: &Map<String, Value>) -> Result<Vec<String>> {
    let Some(tools) = optional(body, "tools", Value::is_array, "array")?.and_then(Value::as_array) else {
        return Ok(Vec::new());
    };
    let mut seen: Vec<String> = Vec::with_capacity(tools.len());
    for (index, item) in tools.iter().enumerate() {
        let field = format!("tools[{index}]");
        let name = item.as_str().ok_or_else(|| GatewayError::wrong_type(&field, "string"))?;
        if !c::KNOWN_TOOLS.contains(&name) {
            return Err(GatewayError::validation("unknown_tool", &field, format!("{field} is not a known tool")));
        }
        if seen.iter().any(|existing| existing == name) {
            return Err(GatewayError::validation("duplicate_tool", &field, format!("{field} duplicates an earlier tool")));
        }
        seen.push(name.to_owned());
    }
    Ok(seen)
}

fn validate_user_id(body: &Map<String, Value>) -> Result<Option<String>> {
    let Some(metadata) = optional(body, "metadata", Value::is_object, "object")?.and_then(Value::as_object) else {
        return Ok(None);
    };
    reject_unknown_fields(metadata, c::METADATA_FIELDS, "metadata.")?;
    let Some(user_id) = metadata.get("user_id") else {
        return Ok(None);
    };
    let user_id = user_id.as_str().ok_or_else(|| GatewayError::wrong_type("metadata.user_id", "string"))?;
    if !(1..=c::MAX_USER_ID_CHARS).contains(&char_len(user_id)) {
        return Err(GatewayError::validation(
            "out_of_range",
            "metadata.user_id",
            format!("metadata.user_id must be between 1 and {} characters", c::MAX_USER_ID_CHARS),
        ));
    }
    Ok(Some(user_id.to_owned()))
}

// ---------------------------------------------------------------- entry point

/// Validate raw bytes in v1's fixed order; the first failure wins.
pub fn validate_request(raw: &[u8]) -> Result<ValidatedRequest> {
    let body = decode_body(raw)?;
    reject_unknown_fields(&body, c::TOP_LEVEL_FIELDS, "")?;
    let model = validate_model(&body)?;
    let system = optional(&body, "system", Value::is_string, "string")?.and_then(Value::as_str).map(str::to_owned);
    let messages = validate_messages(&body)?;
    let max_tokens = validate_max_tokens(&body)?;
    let temperature = validate_temperature(&body)?;
    let thinking_mode = optional_bool(&body, "thinking_mode")?;
    let prompt_caching = optional_bool(&body, "prompt_caching")?;
    let tools = validate_tools(&body)?;
    let user_id = validate_user_id(&body)?;
    Ok(ValidatedRequest { messages, model, system, max_tokens, temperature, thinking_mode, prompt_caching, tools, user_id })
}

pub fn validate_checkpoint(request: &ValidatedRequest) -> Value {
    json!({"ok": true, "message_count": request.messages.len(), "tool_count": request.tools.len()})
}

pub fn validation_failure_checkpoint(error: &GatewayError) -> Value {
    json!({"ok": false, "code": error.code, "field": error.field})
}
