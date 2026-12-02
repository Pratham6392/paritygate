"""Per-request verdicts: store queries, legacy-database migration and the dashboard API routes."""

import sqlite3

import pytest
from fastapi.testclient import TestClient

from proxy.store import OUTCOME_MATCH, OUTCOME_MISMATCH, OUTCOME_SKIPPED, Comparison, ParityStore
from proxy.verifier import RunSnapshot, first_divergence

DIVERGENCE = first_divergence(
    RunSnapshot(200, {}, {"settings": {"max_tokens": 150}}), RunSnapshot(200, {}, {"settings": {"max_tokens": 40}})
)


@pytest.fixture
def store(tmp_path):
    store = ParityStore(str(tmp_path / "parity.db"))
    yield store
    store.close()


def test_recent_is_newest_first_with_tags(store):
    store.record(Comparison(OUTCOME_MATCH, frozenset({"has_tools", "has_emoji"}), "req1"), now=1.0)
    store.record(Comparison(OUTCOME_MISMATCH, frozenset(), "req2", divergence=DIVERGENCE), now=2.0)
    rows = store.recent(10)
    assert [row["request_id"] for row in rows] == ["req2", "req1"]
    assert rows[1]["tags"] == ["has_emoji", "has_tools"] and rows[0]["tags"] == []
    assert rows[0]["section"] == "max_tokens"


def test_recent_filters_by_tag_and_outcome(store):
    store.record(Comparison(OUTCOME_MATCH, frozenset({"cohort:playground"}), "mine"), now=1.0)
    store.record(Comparison(OUTCOME_MISMATCH, frozenset({"cohort:power"}), "bug", divergence=DIVERGENCE), now=2.0)
    store.record(Comparison(OUTCOME_MATCH, frozenset({"cohort:power"}), "other"), now=3.0)
    assert [r["request_id"] for r in store.recent(10, tag="cohort:playground")] == ["mine"]
    assert [r["request_id"] for r in store.recent(10, outcome=OUTCOME_MISMATCH)] == ["bug"]
    assert store.recent(10, tag="cohort:power", outcome=OUTCOME_MATCH)[0]["request_id"] == "other"
    with pytest.raises(ValueError):
        store.recent(10, outcome="maybe")


def test_recent_rejects_bad_limits(store):
    for limit in (0, 10_000):
        with pytest.raises(ValueError):
            store.recent(limit)


def test_find_returns_latest_verdict_or_none(store):
    assert store.find("missing") is None
    store.record(Comparison(OUTCOME_SKIPPED, request_id="req1", detail="v1_server_error"))
    assert store.find("req1")["outcome"] == OUTCOME_SKIPPED


def test_legacy_database_gains_request_id_column(tmp_path):
    path = tmp_path / "legacy.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE comparisons (id INTEGER PRIMARY KEY AUTOINCREMENT, created_at REAL NOT NULL,"
                     " outcome TEXT NOT NULL, detail TEXT, fingerprint_id TEXT, stage TEXT, section TEXT, kind TEXT,"
                     " first_diff_index INTEGER, length_delta INTEGER, v1_status INTEGER, v2_status INTEGER,"
                     " v1_latency_ms REAL, v2_latency_ms REAL)")
        conn.execute("INSERT INTO comparisons (created_at, outcome) VALUES (1.0, 'match')")
    store = ParityStore(str(path))
    store.record(Comparison(OUTCOME_MATCH, request_id="new"), now=2.0)
    assert [row["request_id"] for row in store.recent(10)] == ["new", None]
    store.close()


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setenv("PARITYGATE_PARITY_DB", str(tmp_path / "api.db"))
    from proxy.app import app

    with TestClient(app) as client:
        yield client


def test_comparison_route_states(client):
    assert client.get("/api/comparisons/not valid!").status_code == 400
    pending = client.get("/api/comparisons/abc123")
    assert pending.status_code == 404 and pending.json()["error"]["code"] == "comparison_pending"
    client.app.state.store.record(Comparison(OUTCOME_MATCH, request_id="abc123"))
    assert client.get("/api/comparisons/abc123").json()["comparison"]["outcome"] == OUTCOME_MATCH


def test_recent_route_validates_limit(client):
    assert client.get("/api/recent?limit=0").status_code == 400
    assert client.get("/api/recent?limit=5").json() == {"comparisons": []}
    assert client.get("/api/recent?tag=DROP TABLE").status_code == 400
    assert client.get("/api/recent?outcome=maybe").status_code == 400
    assert client.get("/api/recent?tag=cohort:playground&outcome=match").status_code == 200
