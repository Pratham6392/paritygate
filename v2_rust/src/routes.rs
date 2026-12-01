//! HTTP routes. Same surface as v1, minus billing: v2 is a shadow and never bills.
//!
//!   POST /v1/messages      live (calls the LLM; used for benchmarking)
//!   POST /internal/replay  shadow / inner loop: recorded LLM reply
//!   GET  /healthz

use std::sync::Arc;

use axum::body::Bytes;
use axum::extract::{DefaultBodyLimit, State};
use axum::http::{HeaderMap, StatusCode};
use axum::response::{IntoResponse, Response};
use axum::routing::{get, post};
use axum::{Json, Router};
use serde_json::{json, Value};

use crate::contract as c;
use crate::pipeline::{run_pipeline, PipelineOutcome};
use crate::replay::parse_replay_envelope;
use crate::upstream::{FixedCompletionSource, HttpCompletionSource, HttpToolConfigSource};

const SERVICE_NAME: &str = "v2_rust";
/// Transport limit, deliberately far above the contract's MAX_BODY_BYTES (enforced in
/// validate, so oversized bodies still get v1's JSON `payload_too_large`). It must also fit
/// a replay envelope: the proxy shadows bodies up to its own cap (at most 2 MiB, see
/// proxy/config.py MAX_SHADOWABLE_BODY_BYTES), and base64 inflates them by 4/3.
const TRANSPORT_BODY_LIMIT: usize = 4 * 1024 * 1024;

pub struct AppState {
    pub tool_config: HttpToolConfigSource,
    pub completion: HttpCompletionSource,
}

pub fn router(state: Arc<AppState>) -> Router {
    Router::new()
        .route("/v1/messages", post(create_message))
        .route("/internal/replay", post(replay))
        .route("/healthz", get(healthz))
        .layer(DefaultBodyLimit::max(TRANSPORT_BODY_LIMIT))
        .with_state(state)
}

fn json_response(status: u16, body: Value) -> Response {
    let status = StatusCode::from_u16(status).unwrap_or(StatusCode::INTERNAL_SERVER_ERROR);
    (status, Json(body)).into_response()
}

fn header<'a>(headers: &'a HeaderMap, name: &str) -> Option<&'a str> {
    headers.get(name).and_then(|value| value.to_str().ok())
}

fn resolve_request_id(candidate: Option<&str>) -> String {
    match candidate {
        Some(id) if c::is_valid_request_id(id) => id.to_owned(),
        _ => uuid::Uuid::new_v4().simple().to_string(),
    }
}

fn with_debug(outcome: PipelineOutcome) -> Value {
    let mut body = outcome.body;
    if let Value::Object(map) = &mut body {
        map.insert(c::DEBUG_BODY_KEY.into(), json!({"checkpoints": outcome.checkpoints, "llm_reply": outcome.llm_reply}));
    }
    body
}

async fn create_message(State(state): State<Arc<AppState>>, headers: HeaderMap, body: Bytes) -> Response {
    let request_id = resolve_request_id(header(&headers, c::REQUEST_ID_HEADER));
    let outcome = run_pipeline(&body, &request_id, &state.tool_config, &state.completion).await;
    let status = outcome.status;
    let debug = header(&headers, c::DEBUG_HEADER) == Some(c::DEBUG_HEADER_ENABLED);
    json_response(status, if debug { with_debug(outcome) } else { outcome.body })
}

async fn replay(State(state): State<Arc<AppState>>, body: Bytes) -> Response {
    let envelope = match parse_replay_envelope(&body) {
        Ok(envelope) => envelope,
        Err(error) => return json_response(error.status, error.to_body()),
    };
    let completion = FixedCompletionSource(envelope.llm_reply);
    let outcome = run_pipeline(&envelope.raw_request, &envelope.request_id, &state.tool_config, &completion).await;
    Json(json!({"status": outcome.status, "body": outcome.body, "checkpoints": outcome.checkpoints})).into_response()
}

async fn healthz() -> Json<Value> {
    Json(json!({"status": "ok", "service": SERVICE_NAME}))
}
