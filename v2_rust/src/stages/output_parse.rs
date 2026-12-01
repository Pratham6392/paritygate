//! Stage 4 — output_parse: split the raw LLM reply into text, thinking and tool calls, then price it.

use std::sync::LazyLock;

use regex::Regex;
use serde_json::{json, Value};

use crate::pricing::{cost_microdollars, count_tokens};
use crate::py_json::dumps_compact;
use crate::stages::settings::ResolvedSettings;
use crate::strict_json::parse_strict;
use crate::text::py_strip;

const THINKING_OPEN_TAG: &str = "<thinking>";
static THINKING_PATTERN: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?s)<thinking>(.*?)</thinking>").unwrap());
static TOOL_CALL_PATTERN: LazyLock<Regex> = LazyLock::new(|| Regex::new(r"(?s)<tool_call>(.*?)</tool_call>").unwrap());

pub const WARNING_UNCLOSED_THINKING: &str = "unclosed_thinking";
pub const WARNING_MALFORMED_TOOL_CALL: &str = "malformed_tool_call";
pub const WARNING_UNREQUESTED_TOOL_CALL: &str = "unrequested_tool_call";

#[derive(Debug, Clone, PartialEq)]
pub struct ToolCall {
    pub name: String,
    /// JSON text, serialized exactly as v1 does.
    pub arguments: String,
}

#[derive(Debug, Clone, PartialEq)]
pub struct Usage {
    pub input_tokens: i64,
    pub output_tokens: i64,
    pub cost_microdollars: i64,
}

#[derive(Debug, Clone, PartialEq)]
pub struct ParsedOutput {
    pub text: String,
    pub thinking: Option<String>,
    pub tool_calls: Vec<ToolCall>,
    pub warnings: Vec<&'static str>,
    pub usage: Usage,
}

fn extract_thinking(reply: &str, warnings: &mut Vec<&'static str>) -> Option<String> {
    if let Some(captures) = THINKING_PATTERN.captures(reply) {
        return Some(py_strip(&captures[1]).to_owned());
    }
    if reply.contains(THINKING_OPEN_TAG) {
        warnings.push(WARNING_UNCLOSED_THINKING);
    }
    None
}

/// A ToolCall, or the warning code explaining why the block was dropped.
fn parse_tool_call(body: &str, allowed: &[&str]) -> Result<ToolCall, &'static str> {
    let payload = parse_strict(body.as_bytes()).map_err(|_| WARNING_MALFORMED_TOOL_CALL)?;
    let name = payload.get("name").and_then(Value::as_str).ok_or(WARNING_MALFORMED_TOOL_CALL)?;
    let arguments = payload.get("arguments").filter(|a| a.is_object()).ok_or(WARNING_MALFORMED_TOOL_CALL)?;
    if !allowed.contains(&name) {
        return Err(WARNING_UNREQUESTED_TOOL_CALL);
    }
    // Byte-exact with v1's json.dumps: ASCII-only escapes and Python float repr.
    Ok(ToolCall { name: name.to_owned(), arguments: dumps_compact(arguments) })
}

fn extract_tool_calls(reply: &str, allowed: &[&str], warnings: &mut Vec<&'static str>) -> Vec<ToolCall> {
    let mut calls = Vec::new();
    for captures in TOOL_CALL_PATTERN.captures_iter(reply) {
        match parse_tool_call(&captures[1], allowed) {
            Ok(call) => calls.push(call),
            Err(warning) => warnings.push(warning),
        }
    }
    calls
}

fn visible_text(reply: &str) -> String {
    let without_thinking = THINKING_PATTERN.replace_all(reply, "");
    py_strip(&TOOL_CALL_PATTERN.replace_all(&without_thinking, "")).to_owned()
}

pub fn parse_output(reply: &str, settings: &ResolvedSettings, input_tokens: i64) -> ParsedOutput {
    let mut warnings = Vec::new();
    let thinking = extract_thinking(reply, &mut warnings);
    let allowed: Vec<&str> = settings.tools.iter().map(|tool| tool.name.as_str()).collect();
    let tool_calls = extract_tool_calls(reply, &allowed, &mut warnings);
    let output_tokens = count_tokens(reply);
    let usage = Usage {
        input_tokens,
        output_tokens,
        cost_microdollars: cost_microdollars(&settings.model, input_tokens, output_tokens),
    };
    ParsedOutput { text: visible_text(reply), thinking, tool_calls, warnings, usage }
}

pub fn tool_calls_json(calls: &[ToolCall]) -> Value {
    Value::Array(calls.iter().map(|call| json!({"name": call.name, "arguments": call.arguments})).collect())
}

pub fn output_checkpoint(parsed: &ParsedOutput) -> Value {
    json!({
        "text": parsed.text,
        "thinking": parsed.thinking,
        "tool_calls": tool_calls_json(&parsed.tool_calls),
        "warnings": parsed.warnings,
        "output_tokens": parsed.usage.output_tokens,
        "cost_microdollars": parsed.usage.cost_microdollars,
    })
}
