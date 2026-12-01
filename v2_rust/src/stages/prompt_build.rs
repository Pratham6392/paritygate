//! Stage 3 — prompt_build: render the request into the single prompt string the LLM sees.

use serde_json::{json, Value};

use crate::contract as c;
use crate::pricing::count_tokens;
use crate::stages::settings::ResolvedSettings;
use crate::stages::validate::ValidatedRequest;
use crate::text::py_rstrip;

fn render_system(system: &str, prompt_caching: bool) -> String {
    // v1 legacy rule, kept for parity: trailing whitespace is stripped ONLY when caching,
    // using Python's whitespace set (which includes U+001C..U+001F).
    let text = if prompt_caching { py_rstrip(system) } else { system };
    format!("<system>{text}</system>")
}

pub fn build_prompt(request: &ValidatedRequest, settings: &ResolvedSettings) -> String {
    let mut lines: Vec<String> = Vec::new();
    if let Some(system) = &request.system {
        lines.push(render_system(system, settings.prompt_caching));
    }
    if !settings.tools.is_empty() {
        lines.push("<tools>".to_owned());
        lines.extend(settings.tools.iter().map(|tool| format!("- {}: {}", tool.name, tool.description)));
        lines.push("</tools>".to_owned());
    }
    if settings.thinking_mode {
        lines.push(format!("<instructions>{}</instructions>", c::THINKING_INSTRUCTION));
    }
    lines.extend(request.messages.iter().map(|m| format!("<turn role=\"{}\">{}</turn>", m.role, m.content)));
    lines.push("<turn role=\"assistant\">".to_owned());
    lines.join("\n")
}

pub fn prompt_checkpoint(prompt: &str) -> Value {
    json!({"prompt": prompt, "input_tokens": count_tokens(prompt)})
}
