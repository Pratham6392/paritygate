"""Regression tests for hostile input, flaky dependencies and operational edge cases."""

import asyncio
import json
import sqlite3

import httpx
import pytest

from proxy.config import MAX_SHADOWABLE_BODY_BYTES, ProxyConfig
from proxy.shadow import PrimaryExchange, ShadowRunner, server_error_detail
from proxy.store import OUTCOME_SHADOW_ERROR, ParityStore
from proxy.verifier import RunSnapshot, first_divergence
from tools.check_parity import _describe
from v1_python.billing import BillingLedger, LedgerEntry
from v1_python.errors import RequestValidationError
from v1_python.stages.validate import validate_request
from v1_python.strict_json import InvalidJson, loads_strict

DEEPER_THAN_PYTHON_RECURSION = 5000


# ---------------------------------------------------------------- deep nesting


def test_nesting_deeper_than_recursion_limit_is_invalid_json_not_a_crash():
    deep = "[" * DEEPER_THAN_PYTHON_RECURSION + "]" * DEEPER_THAN_PYTHON_RECURSION
    with pytest.raises(InvalidJson):
        loads_strict(deep)
    with pytest.raises(RequestValidationError) as info:
        validate_request(deep.encode())
    assert info.value.code == "invalid_json"


# ---------------------------------------------------------------- check_parity output


def test_check_parity_describes_a_key_missing_on_one_side():
    v1 = RunSnapshot(200, {}, {"settings": {"max_tokens": 150}})
    v2 = RunSnapshot(200, {}, {"settings": {}})
    text = _describe(first_divergence(v1, v2), v1, v2)
    assert "missing_in_v2" in text and "v2: <absent>" in text


# ---------------------------------------------------------------- body size limits


def test_proxy_refuses_a_body_limit_v2_could_not_replay():
    with pytest.raises(ValueError, match="could not be replayed"):
        ProxyConfig.from_env({"PARITYGATE_PROXY_MAX_BODY_BYTES": str(MAX_SHADOWABLE_BODY_BYTES + 1)})
    assert ProxyConfig.from_env({}).max_body_bytes <= MAX_SHADOWABLE_BODY_BYTES


# ---------------------------------------------------------------- v2 dependency failures


def _replay_answering(status: int, body: dict) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"status": status, "body": body, "checkpoints": {"validate": {"ok": True}}})

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def _exchange() -> PrimaryExchange:
    raw = json.dumps({"messages": [{"role": "user", "content": "hi"}]}).encode()
    v1 = RunSnapshot(200, {"type": "message"}, {"validate": {"ok": True}, "settings": {}})
    return PrimaryExchange("rid", raw, None, v1, "reply", v1_latency_ms=1.0)


def test_v2_upstream_failure_is_a_shadow_error_not_a_mismatch(tmp_path):
    upstream_error = {"type": "error", "error": {"code": "tool_config_unavailable", "message": "boom"}}

    async def run():
        async with _replay_answering(502, upstream_error) as client:
            runner = ShadowRunner(client, "http://v2", ParityStore(str(tmp_path / "p.db")), 1.0, 4)
            return await runner._compare(_exchange())

    comparison = asyncio.run(run())
    assert comparison.outcome == OUTCOME_SHADOW_ERROR
    assert comparison.detail == "v2_server_error:tool_config_unavailable"


def test_server_error_detail_never_stores_free_text():
    assert server_error_detail({"error": {"code": "my password is hunter2"}}) == "v2_server_error"
    assert server_error_detail("not a dict") == "v2_server_error"


# ---------------------------------------------------------------- billing ledger


def _entry(request_id: str = "same-id") -> LedgerEntry:
    return LedgerEntry(request_id, "user_1", "pg-small", 10, 5, 53)


def test_reused_request_id_is_billed_per_call_not_rejected(tmp_path):
    ledger = BillingLedger(str(tmp_path / "billing.db"))
    ledger.record(_entry())
    ledger.record(_entry())
    assert ledger.stats() == {"ledger_rows": 2, "total_cost_microdollars": 106}


def test_legacy_ledger_with_unique_request_id_is_migrated_without_data_loss(tmp_path):
    path = str(tmp_path / "billing.db")
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE billing_ledger (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at REAL NOT NULL,"
            " request_id TEXT NOT NULL UNIQUE, user_id TEXT NOT NULL, model TEXT NOT NULL,"
            " input_tokens INTEGER NOT NULL, output_tokens INTEGER NOT NULL, cost_microdollars INTEGER NOT NULL)"
        )
        conn.execute("INSERT INTO billing_ledger VALUES (1, 0.0, 'same-id', 'u', 'pg-small', 1, 1, 9)")
    conn.close()

    ledger = BillingLedger(path)
    ledger.record(_entry())  # would have raised IntegrityError -> HTTP 500 before the fix
    assert ledger.stats() == {"ledger_rows": 2, "total_cost_microdollars": 62}
