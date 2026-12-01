//! v2 must reproduce every golden case recorded from v1, byte for byte.
//!
//! Tool config comes from each case's fixture — so an implementation that
//! hardcodes a description instead of fetching it fails here.

use std::collections::HashMap;
use std::fs;
use std::path::PathBuf;

use paritygate_v2::pipeline::run_pipeline;
use paritygate_v2::upstream::{FixedCompletionSource, StaticToolConfigSource};
use serde_json::{Map, Value};

const GOLDEN_REQUEST_ID: &str = "golden";

fn cases_dir() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR")).join("../tests/golden/cases")
}

/// Path of the first difference between two JSON values (strict: 1 != 1.0).
fn first_difference(expected: &Value, actual: &Value, path: &str) -> Option<String> {
    match (expected, actual) {
        (Value::Object(a), Value::Object(b)) => {
            for key in a.keys().chain(b.keys().filter(|k| !a.contains_key(*k))) {
                let child = format!("{path}.{key}");
                match (a.get(key), b.get(key)) {
                    (Some(x), Some(y)) => {
                        if let Some(found) = first_difference(x, y, &child) {
                            return Some(found);
                        }
                    }
                    _ => return Some(format!("{child}: present on one side only")),
                }
            }
            None
        }
        (Value::Array(a), Value::Array(b)) => {
            for (index, (x, y)) in a.iter().zip(b).enumerate() {
                if let Some(found) = first_difference(x, y, &format!("{path}[{index}]")) {
                    return Some(found);
                }
            }
            (a.len() != b.len()).then(|| format!("{path}: length {} vs {}", a.len(), b.len()))
        }
        _ if expected == actual => None,
        _ => Some(format!("{path}: expected {expected} got {actual}")),
    }
}

fn raw_request(case: &Map<String, Value>) -> Vec<u8> {
    match (case.get("raw_request"), case.get("request")) {
        (Some(Value::String(raw)), _) => raw.as_bytes().to_vec(),
        (_, Some(request)) => serde_json::to_vec(request).unwrap(),
        _ => panic!("case needs 'request' or 'raw_request'"),
    }
}

async fn check_case(path: &PathBuf) -> Option<String> {
    let case: Value = serde_json::from_str(&fs::read_to_string(path).unwrap()).unwrap();
    let case = case.as_object().unwrap();
    let name = case["name"].as_str().unwrap();
    let expected = case.get("expected").unwrap_or_else(|| panic!("{name}: not recorded; run tools.record_golden"));
    let tool_config: HashMap<String, String> = case
        .get("tool_config")
        .and_then(Value::as_object)
        .map(|m| m.iter().map(|(k, v)| (k.clone(), v.as_str().unwrap().to_owned())).collect())
        .unwrap_or_default();
    let llm_reply = case.get("llm_reply").and_then(Value::as_str).map(str::to_owned);

    let outcome = run_pipeline(
        &raw_request(case),
        GOLDEN_REQUEST_ID,
        &StaticToolConfigSource(tool_config),
        &FixedCompletionSource(llm_reply),
    )
    .await;
    let actual = serde_json::json!({"status": outcome.status, "body": outcome.body, "checkpoints": outcome.checkpoints});
    // Checkpoints first (in pipeline order) so a failure names the earliest stage that diverged.
    ["checkpoints", "status", "body"]
        .iter()
        .find_map(|key| first_difference(&expected[*key], &actual[*key], &format!(".{key}")))
        .map(|diff| format!("{name}: {diff}"))
}

#[tokio::test]
async fn v2_matches_every_golden_case() {
    let mut paths: Vec<PathBuf> =
        fs::read_dir(cases_dir()).unwrap().map(|e| e.unwrap().path()).filter(|p| p.extension().is_some_and(|e| e == "json")).collect();
    paths.sort();
    assert!(!paths.is_empty(), "no golden cases found");

    let mut failures = Vec::new();
    for path in &paths {
        if let Some(failure) = check_case(path).await {
            failures.push(failure);
        }
    }
    assert!(failures.is_empty(), "{} of {} golden cases failed:\n  {}", failures.len(), paths.len(), failures.join("\n  "));
}
