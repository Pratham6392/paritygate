//! The public contract of the Messages API. Mirrors `v1_python/contract.py` value for value.

pub struct ModelPrice {
    pub input_per_token: f64,
    pub output_per_token: f64,
}

/// Sorted by name: error messages list models in this order.
pub const MODEL_PRICES: &[(&str, ModelPrice)] = &[
    ("pg-large", ModelPrice { input_per_token: 4.5, output_per_token: 22.5 }),
    ("pg-small", ModelPrice { input_per_token: 1.5, output_per_token: 7.5 }),
];
pub const DEFAULT_MODEL: &str = "pg-small";

pub const MAX_BODY_BYTES: usize = 256 * 1024;
pub const MAX_MESSAGES: usize = 64;
pub const MAX_CONTENT_CHARS: usize = 32_000;
pub const MAX_USER_ID_CHARS: usize = 128;
pub const VALID_ROLES: &[&str] = &["user", "assistant"];

pub const DEFAULT_MAX_TOKENS: i64 = 512;
pub const MIN_MAX_TOKENS: i64 = 1;
pub const MAX_MAX_TOKENS: i64 = 4096;

pub const DEFAULT_TEMPERATURE: f64 = 1.0;
pub const MIN_TEMPERATURE: f64 = 0.0;
pub const MAX_TEMPERATURE: f64 = 2.0;

/// Legacy rule: thinking needs headroom, so tiny budgets are silently raised.
pub const THINKING_MIN_MAX_TOKENS: i64 = 100;
pub const THINKING_BUMPED_MAX_TOKENS: i64 = 150;

pub const ANONYMOUS_USER_ID: &str = "anonymous";

pub const KNOWN_TOOLS: &[&str] = &["web_search", "calculator"];
/// Tools whose description is fetched from GET /internal/tool-config per request.
pub const DYNAMIC_TOOLS: &[&str] = &["web_search"];
pub const STATIC_TOOL_DESCRIPTIONS: &[(&str, &str)] =
    &[("calculator", "Evaluates an arithmetic expression and returns the result.")];

pub const CHARS_PER_TOKEN: usize = 4;

pub const TOP_LEVEL_FIELDS: &[&str] = &[
    "model", "system", "messages", "max_tokens", "temperature", "thinking_mode", "prompt_caching", "tools", "metadata",
];
pub const MESSAGE_FIELDS: &[&str] = &["role", "content"];
pub const METADATA_FIELDS: &[&str] = &["user_id"];

pub const THINKING_INSTRUCTION: &str = "Think step by step inside <thinking> tags before answering.";

// Internal protocol between the shadow proxy and the services.
pub const REQUEST_ID_HEADER: &str = "x-request-id";
pub const DEBUG_HEADER: &str = "x-paritygate-debug";
pub const DEBUG_HEADER_ENABLED: &str = "1";
pub const DEBUG_BODY_KEY: &str = "paritygate";
pub const MAX_REQUEST_ID_CHARS: usize = 64;

pub fn model_price(model: &str) -> Option<&'static ModelPrice> {
    MODEL_PRICES.iter().find(|(name, _)| *name == model).map(|(_, price)| price)
}

pub fn static_tool_description(name: &str) -> Option<&'static str> {
    STATIC_TOOL_DESCRIPTIONS.iter().find(|(tool, _)| *tool == name).map(|(_, description)| *description)
}

/// Same rule as v1's REQUEST_ID_PATTERN: ^[A-Za-z0-9_-]{1,64}$
pub fn is_valid_request_id(value: &str) -> bool {
    !value.is_empty()
        && value.len() <= MAX_REQUEST_ID_CHARS
        && value.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
}
