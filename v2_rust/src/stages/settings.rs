//! Stage 2 — settings: fill in defaults and resolve tool definitions.

use serde_json::{json, Value};

use crate::contract as c;
use crate::errors::GatewayError;
use crate::stages::validate::ValidatedRequest;
use crate::upstream::ToolConfigSource;

const WEB_SEARCH_DESCRIPTION: &str = "Searches the public web and returns the top results with titles and URLs.";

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

fn resolve_tools(names: &[String]) -> Result<Vec<ToolSpec>, GatewayError> {
    names
        .iter()
        .map(|name| {
            let description = c::static_tool_description(name)
                .or((name == "web_search").then_some(WEB_SEARCH_DESCRIPTION))
                .ok_or_else(|| GatewayError::upstream("tool_config_invalid", format!("tool config has no description for {name}")))?;
            Ok(ToolSpec { name: name.clone(), description: description.to_owned() })
        })
        .collect()
}

pub async fn resolve_settings<T: ToolConfigSource>(
    request: &ValidatedRequest,
    _tool_config: &T,
) -> Result<ResolvedSettings, GatewayError> {
    Ok(ResolvedSettings {
        model: request.model.clone().unwrap_or_else(|| c::DEFAULT_MODEL.to_owned()),
        max_tokens: request.max_tokens.unwrap_or(c::DEFAULT_MAX_TOKENS),
        temperature: request.temperature.unwrap_or(c::DEFAULT_TEMPERATURE),
        thinking_mode: request.thinking_mode == Some(true),
        prompt_caching: request.prompt_caching == Some(true),
        tools: resolve_tools(&request.tools)?,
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
