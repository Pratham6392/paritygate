//! The four-stage pipeline, shared by the live endpoint and replay.
//!
//! validate -> settings -> prompt_build -> [LLM] -> output_parse
//!
//! Every outcome, success or failure, carries the checkpoints recorded so far.

use serde_json::{json, Map, Value};

use crate::errors::{GatewayError, HTTP_OK};
use crate::pricing::count_tokens;
use crate::stages::output_parse::{output_checkpoint, parse_output, tool_calls_json, ParsedOutput};
use crate::stages::prompt_build::{build_prompt, prompt_checkpoint};
use crate::stages::settings::{resolve_settings, settings_checkpoint, ResolvedSettings};
use crate::stages::validate::{validate_checkpoint, validate_request, validation_failure_checkpoint, ValidatedRequest};
use crate::upstream::{CompletionSource, ToolConfigSource};

#[derive(Debug, Clone)]
pub struct PipelineOutcome {
    pub status: u16,
    pub body: Value,
    pub checkpoints: Map<String, Value>,
    pub llm_reply: Option<String>,
}

fn validate(raw: &[u8], checkpoints: &mut Map<String, Value>) -> Result<ValidatedRequest, GatewayError> {
    match validate_request(raw) {
        Ok(request) => {
            checkpoints.insert("validate".into(), validate_checkpoint(&request));
            Ok(request)
        }
        Err(error) => {
            checkpoints.insert("validate".into(), validation_failure_checkpoint(&error));
            Err(error)
        }
    }
}

fn response_body(request_id: &str, settings: &ResolvedSettings, parsed: &ParsedOutput) -> Value {
    json!({
        "id": format!("msg_{request_id}"),
        "type": "message",
        "model": settings.model,
        "content": [{"type": "text", "text": parsed.text}],
        "thinking": parsed.thinking,
        "tool_calls": tool_calls_json(&parsed.tool_calls),
        "warnings": parsed.warnings,
        "usage": {
            "input_tokens": parsed.usage.input_tokens,
            "output_tokens": parsed.usage.output_tokens,
            "cost_microdollars": parsed.usage.cost_microdollars,
        },
    })
}

async fn run_stages<T: ToolConfigSource, C: CompletionSource>(
    raw: &[u8],
    request_id: &str,
    tool_config: &T,
    completion: &C,
    checkpoints: &mut Map<String, Value>,
    llm_reply: &mut Option<String>,
) -> Result<Value, GatewayError> {
    let request = validate(raw, checkpoints)?;

    let settings = resolve_settings(&request, tool_config).await?;
    checkpoints.insert("settings".into(), settings_checkpoint(&settings));

    let prompt = build_prompt(&request, &settings);
    checkpoints.insert("prompt_build".into(), prompt_checkpoint(&prompt));

    let reply = llm_reply.insert(completion.complete(&prompt, &settings).await?);
    let parsed = parse_output(reply, &settings, count_tokens(&prompt));
    checkpoints.insert("output_parse".into(), output_checkpoint(&parsed));

    Ok(response_body(request_id, &settings, &parsed))
}

pub async fn run_pipeline<T: ToolConfigSource, C: CompletionSource>(
    raw: &[u8],
    request_id: &str,
    tool_config: &T,
    completion: &C,
) -> PipelineOutcome {
    let mut checkpoints = Map::new();
    let mut llm_reply = None;
    match run_stages(raw, request_id, tool_config, completion, &mut checkpoints, &mut llm_reply).await {
        Ok(body) => PipelineOutcome { status: HTTP_OK, body, checkpoints, llm_reply },
        Err(error) => PipelineOutcome { status: error.status, body: error.to_body(), checkpoints, llm_reply },
    }
}
