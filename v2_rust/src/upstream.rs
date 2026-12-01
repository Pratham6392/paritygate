//! Clients for the LLM and the internal tool-config endpoint.
//!
//! Each dependency is a trait with an HTTP implementation (production) and a
//! fixed implementation (replay and tests). Failures become typed GatewayErrors.

use std::collections::HashMap;
use std::future::Future;

use serde_json::{json, Value};

use crate::errors::GatewayError;
use crate::stages::settings::ResolvedSettings;

pub const COMPLETE_PATH: &str = "/v1/complete";
pub const TOOL_CONFIG_PATH: &str = "/internal/tool-config";

pub trait ToolConfigSource: Send + Sync {
    fn fetch_descriptions(&self) -> impl Future<Output = Result<HashMap<String, String>, GatewayError>> + Send;
}

pub trait CompletionSource: Send + Sync {
    fn complete(&self, prompt: &str, settings: &ResolvedSettings) -> impl Future<Output = Result<String, GatewayError>> + Send;
}

// ---------------------------------------------------------------- tool config

/// Validate {"tools": {name: {"description": str, ...}}} and return name -> description.
pub fn parse_tool_config(payload: &Value) -> Result<HashMap<String, String>, GatewayError> {
    let tools = payload
        .get("tools")
        .and_then(Value::as_object)
        .ok_or_else(|| GatewayError::upstream("tool_config_invalid", "tool config response has no 'tools' object"))?;
    tools
        .iter()
        .map(|(name, entry)| {
            let description = entry.get("description").and_then(Value::as_str).ok_or_else(|| {
                GatewayError::upstream("tool_config_invalid", format!("tool config entry '{name}' has no description"))
            })?;
            Ok((name.clone(), description.to_owned()))
        })
        .collect()
}

#[derive(Clone)]
pub struct HttpToolConfigSource {
    client: reqwest::Client,
    url: String,
}

impl HttpToolConfigSource {
    pub fn new(client: reqwest::Client, base_url: &str) -> Self {
        Self { client, url: format!("{base_url}{TOOL_CONFIG_PATH}") }
    }
}

impl ToolConfigSource for HttpToolConfigSource {
    async fn fetch_descriptions(&self) -> Result<HashMap<String, String>, GatewayError> {
        let response = self.client.get(&self.url).send().await.map_err(|_| {
            GatewayError::upstream("tool_config_unavailable", "tool config request failed")
        })?;
        if !response.status().is_success() {
            return Err(GatewayError::upstream(
                "tool_config_unavailable",
                format!("tool config returned HTTP {}", response.status().as_u16()),
            ));
        }
        let payload: Value = response
            .json()
            .await
            .map_err(|_| GatewayError::upstream("tool_config_invalid", "tool config response is not JSON"))?;
        parse_tool_config(&payload)
    }
}

/// Serves descriptions from memory. Used by golden tests.
pub struct StaticToolConfigSource(pub HashMap<String, String>);

impl ToolConfigSource for StaticToolConfigSource {
    async fn fetch_descriptions(&self) -> Result<HashMap<String, String>, GatewayError> {
        Ok(self.0.clone())
    }
}

// ---------------------------------------------------------------- completion

/// Validate {"chunks": [str, ...]} and join the streamed chunks.
pub fn parse_completion(payload: &Value) -> Result<String, GatewayError> {
    let bad = || GatewayError::upstream("llm_bad_response", "LLM response must contain a 'chunks' list of strings");
    let chunks = payload.get("chunks").and_then(Value::as_array).ok_or_else(bad)?;
    chunks.iter().map(|chunk| chunk.as_str().ok_or_else(bad)).collect()
}

#[derive(Clone)]
pub struct HttpCompletionSource {
    client: reqwest::Client,
    url: String,
}

impl HttpCompletionSource {
    pub fn new(client: reqwest::Client, base_url: &str) -> Self {
        Self { client, url: format!("{base_url}{COMPLETE_PATH}") }
    }
}

impl CompletionSource for HttpCompletionSource {
    async fn complete(&self, prompt: &str, settings: &ResolvedSettings) -> Result<String, GatewayError> {
        let tools: Vec<&str> = settings.tools.iter().map(|tool| tool.name.as_str()).collect();
        let request = json!({
            "model": settings.model,
            "prompt": prompt,
            "max_tokens": settings.max_tokens,
            "thinking": settings.thinking_mode,
            "tools": tools,
        });
        let response = self
            .client
            .post(&self.url)
            .json(&request)
            .send()
            .await
            .map_err(|_| GatewayError::upstream("llm_unavailable", "LLM request failed"))?;
        if !response.status().is_success() {
            return Err(GatewayError::upstream("llm_unavailable", format!("LLM returned HTTP {}", response.status().as_u16())));
        }
        let payload: Value =
            response.json().await.map_err(|_| GatewayError::upstream("llm_bad_response", "LLM response is not JSON"))?;
        parse_completion(&payload)
    }
}

/// Returns a recorded reply instead of calling the LLM (Run Once, Replay).
pub struct FixedCompletionSource(pub Option<String>);

impl CompletionSource for FixedCompletionSource {
    async fn complete(&self, _prompt: &str, _settings: &ResolvedSettings) -> Result<String, GatewayError> {
        self.0.clone().ok_or_else(|| {
            GatewayError::replay("replay_missing_llm_reply", "request reached the LLM stage but no reply was recorded")
        })
    }
}
