//! Stage 2 — settings: fill in defaults and resolve tool definitions.

use std::collections::HashMap;

use serde_json::{json, Value};

use crate::contract as c;
use crate::errors::GatewayError;
use crate::stages::validate::ValidatedRequest;
use crate::upstream::ToolConfigSource;

#[derive(Debug, Clone, PartialEq)]
pub struct ToolSpec {
    pub name: String,
    pub description: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct ResolvedSettings {
    pub model: String,
    pub max_tokens: i64,
    pub temperature: f64,
    pub thinking_mode: bool,
    pub prompt_caching: bool,
    pub tools: Vec<ToolSpec>,
    pub user_id: String,
}

fn resolve_max_tokens(requested: Option<i64>, thinking_mode: bool) -> i64 {
    let max_tokens = requested.unwrap_or(c::DEFAULT_MAX_TOKENS);
    // v1 legacy rule, kept for parity: no error, the budget is silently raised.
    if thinking_mode && max_tokens < c::THINKING_MIN_MAX_TOKENS {
        return c::THINKING_BUMPED_MAX_TOKENS;
    }
    max_tokens
}

async fn resolve_tools<T: ToolConfigSource>(names: &[String], tool_config: &T) -> Result<Vec<ToolSpec>, GatewayError> {
    let needs_remote_config = names.iter().any(|name| c::DYNAMIC_TOOLS.contains(&name.as_str()));
    // Fetched per request, exactly like v1: the description changes at runtime.
    let dynamic = if needs_remote_config { tool_config.fetch_descriptions().await? } else { HashMap::new() };

    names
        .iter()
        .map(|name| {
            let description = c::static_tool_description(name)
                .filter(|description| !description.is_empty())
                .or_else(|| dynamic.get(name).map(String::as_str))
                .filter(|description| !description.is_empty())
                .ok_or_else(|| GatewayError::upstream("tool_config_invalid", format!("tool config has no description for {name}")))?;
            Ok(ToolSpec { name: name.clone(), description: description.to_owned() })
        })
        .collect()
}

pub async fn resolve_settings<T: ToolConfigSource>(
    request: &ValidatedRequest,
    tool_config: &T,
) -> Result<ResolvedSettings, GatewayError> {
    let thinking_mode = request.thinking_mode == Some(true);
    Ok(ResolvedSettings {
        model: request.model.clone().unwrap_or_else(|| c::DEFAULT_MODEL.to_owned()),
        max_tokens: resolve_max_tokens(request.max_tokens, thinking_mode),
        temperature: request.temperature.unwrap_or(c::DEFAULT_TEMPERATURE),
        thinking_mode,
        prompt_caching: request.prompt_caching == Some(true),
        tools: resolve_tools(&request.tools, tool_config).await?,
        user_id: request.user_id.clone().unwrap_or_else(|| c::ANONYMOUS_USER_ID.to_owned()),
    })
}

pub fn settings_checkpoint(settings: &ResolvedSettings) -> Value {
    let tools: Vec<Value> =
        settings.tools.iter().map(|tool| json!({"name": tool.name, "description": tool.description})).collect();
    json!({
        "model": settings.model,
        "max_tokens": settings.max_tokens,
        "temperature": settings.temperature,
        "thinking_mode": settings.thinking_mode,
        "prompt_caching": settings.prompt_caching,
        "tools": tools,
        "user_id": settings.user_id,
    })
}
