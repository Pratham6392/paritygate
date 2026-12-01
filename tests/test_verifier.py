"""The blind verifier and the stores around it."""

import json

from proxy.features import cohort_tag, request_tags
from proxy.store import OUTCOME_MATCH, OUTCOME_MISMATCH, Comparison, ParityStore
from proxy.verifier import RunSnapshot, first_divergence

SECRET = "my password is hunter2"


def _snap(checkpoints, body=None, status=200):
    return RunSnapshot(status=status, body=body or {}, checkpoints=checkpoints)


def test_identical_runs_have_no_divergence():
    run = _snap({"validate": {"ok": True}, "settings": {"max_tokens": 1}})
    assert first_divergence(run, run) is None


def test_stops_at_first_stage_that_differs():
    v1 = _snap({"settings": {"max_tokens": 150}, "prompt_build": {"prompt": "a"}})
    v2 = _snap({"settings": {"max_tokens": 40}, "prompt_build": {"prompt": "b"}})
    divergence = first_divergence(v1, v2)
    assert (divergence.stage, divergence.section, divergence.kind) == ("settings", "max_tokens", "value")


def test_string_divergence_reports_index_and_length_delta():
    v1 = _snap({"output_parse": {"tool_calls": [{"arguments": "ab\\ud83d\\udd25"}]}})
    v2 = _snap({"output_parse": {"tool_calls": [{"arguments": "ab🔥"}]}})
    divergence = first_divergence(v1, v2)
    assert divergence.section == "tool_calls[*].arguments"
    assert (divergence.first_diff_index, divergence.length_delta) == (2, -11)


def test_integer_and_float_are_different_types():
    divergence = first_divergence(_snap({"settings": {"t": 1}}), _snap({"settings": {"t": 1.0}}))
    assert divergence.kind == "type"


def test_missing_stage_and_response_status():
    assert first_divergence(_snap({"validate": {}}), _snap({})).kind == "missing_in_v2"
    divergence = first_divergence(_snap({}, status=200), _snap({}, status=500))
    assert (divergence.stage, divergence.section) == ("response", "status")


def test_fingerprint_never_contains_user_text():
    v1 = _snap({"prompt_build": {"prompt": SECRET + " "}, "settings": {SECRET: 1}})
    v2 = _snap({"prompt_build": {"prompt": SECRET}, "settings": {SECRET: 1}})
    divergence = first_divergence(v1, v2)
    assert SECRET not in repr((divergence.stage, divergence.section, divergence.fingerprint_id))
    odd_key = first_divergence(_snap({"settings": {SECRET: 1}}), _snap({"settings": {SECRET: 2}}))
    assert odd_key.section == "<key>"


def test_feature_tags_are_booleans_only():
    raw = json.dumps({"system": "x  ", "tools": ["web_search"], "thinking_mode": True, "max_tokens": 40,
                      "messages": [{"role": "user", "content": SECRET + " 🔥"}]}).encode()
    tags = request_tags(raw)
    assert {"has_emoji", "has_tools", "has_web_search", "thinking_mode", "low_max_tokens", "system_trailing_ws"} <= tags
    assert not any(SECRET in tag for tag in tags)
    assert request_tags(b"{oops") == {"invalid_json"}
    assert cohort_tag("power") == {"cohort:power"} and cohort_tag("DROP TABLE") == set()


def test_store_metrics_roundtrip(tmp_path):
    store = ParityStore(str(tmp_path / "parity.db"))
    mismatch = first_divergence(_snap({"settings": {"a": 1}}), _snap({"settings": {"a": 2}}))
    store.record(Comparison(OUTCOME_MATCH, frozenset({"has_tools"})), now=1000.0)
    store.record(Comparison(OUTCOME_MISMATCH, frozenset({"has_tools"}), divergence=mismatch), now=1001.0)
    metrics = store.metrics(window_s=60, now=1010.0)
    assert metrics["window"]["parity_pct"] == 50.0
    assert metrics["top_fingerprints"][0]["fingerprint_id"] == mismatch.fingerprint_id
    assert metrics["tag_breakdown"] == [{"tag": "has_tools", "compared": 2, "matched": 1, "parity_pct": 50.0}]
    store.reset()
    assert store.metrics(window_s=60, now=1010.0)["all_time"]["compared"] == 0
    store.close()
