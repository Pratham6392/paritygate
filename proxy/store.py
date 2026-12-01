"""SQLite storage for comparison results and the metrics the dashboard reads.

The schema has no column that can hold user text: only outcomes, structural
fingerprints, latencies and feature tags drawn from a fixed vocabulary.
"""

from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from proxy.verifier import Divergence

OUTCOME_MATCH = "match"
OUTCOME_MISMATCH = "mismatch"
OUTCOME_SHADOW_ERROR = "shadow_error"  # v2 unreachable / crashed: not counted in parity
OUTCOME_SKIPPED = "skipped"  # nothing comparable (e.g. v1's upstream failed)
OUTCOME_DROPPED = "dropped"  # shadow queue full: load shedding, never slows live traffic
OUTCOMES = (OUTCOME_MATCH, OUTCOME_MISMATCH, OUTCOME_SHADOW_ERROR, OUTCOME_SKIPPED, OUTCOME_DROPPED)

TIMELINE_BUCKET_S = 10
TOP_FINGERPRINTS_LIMIT = 10
TOP_TAGS_PER_FINGERPRINT = 4
PERCENT = 100.0
SQLITE_TIMEOUT_S = 5.0

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS comparisons (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at       REAL    NOT NULL,
    outcome          TEXT    NOT NULL CHECK (outcome IN ({", ".join(f"'{o}'" for o in OUTCOMES)})),
    detail           TEXT,
    fingerprint_id   TEXT,
    stage            TEXT,
    section          TEXT,
    kind             TEXT,
    first_diff_index INTEGER,
    length_delta     INTEGER,
    v1_status        INTEGER,
    v2_status        INTEGER,
    v1_latency_ms    REAL,
    v2_latency_ms    REAL
);
CREATE INDEX IF NOT EXISTS idx_comparisons_created ON comparisons (created_at);
CREATE INDEX IF NOT EXISTS idx_comparisons_fingerprint ON comparisons (fingerprint_id);
CREATE TABLE IF NOT EXISTS comparison_tags (
    comparison_id INTEGER NOT NULL REFERENCES comparisons (id) ON DELETE CASCADE,
    tag           TEXT    NOT NULL,
    PRIMARY KEY (comparison_id, tag)
);
"""


@dataclass(frozen=True)
class Comparison:
    outcome: str
    tags: frozenset[str] = field(default_factory=frozenset)
    detail: str | None = None
    divergence: Divergence | None = None
    v1_status: int | None = None
    v2_status: int | None = None
    v1_latency_ms: float | None = None
    v2_latency_ms: float | None = None

    def __post_init__(self) -> None:
        if self.outcome not in OUTCOMES:
            raise ValueError(f"unknown outcome {self.outcome!r}")
        if (self.outcome == OUTCOME_MISMATCH) != (self.divergence is not None):
            raise ValueError("a divergence is required for mismatches and forbidden otherwise")


def _parity_pct(matched: int, compared: int) -> float | None:
    return round(PERCENT * matched / compared, 2) if compared else None


class ParityStore:
    """Thread-safe wrapper around one SQLite connection (call from asyncio.to_thread)."""

    def __init__(self, db_path: str):
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._conn = sqlite3.connect(db_path, timeout=SQLITE_TIMEOUT_S, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        with self._lock, self._conn:
            self._conn.execute("PRAGMA journal_mode=WAL")
            self._conn.execute("PRAGMA foreign_keys=ON")
            self._conn.executescript(_SCHEMA)

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------ writes

    def record(self, comparison: Comparison, now: float | None = None) -> None:
        d = comparison.divergence
        row = (
            time.time() if now is None else now,
            comparison.outcome,
            comparison.detail,
            d.fingerprint_id if d else None,
            d.stage if d else None,
            d.section if d else None,
            d.kind if d else None,
            d.first_diff_index if d else None,
            d.length_delta if d else None,
            comparison.v1_status,
            comparison.v2_status,
            comparison.v1_latency_ms,
            comparison.v2_latency_ms,
        )
        with self._lock, self._conn:
            cursor = self._conn.execute(
                "INSERT INTO comparisons (created_at, outcome, detail, fingerprint_id, stage, section, kind,"
                " first_diff_index, length_delta, v1_status, v2_status, v1_latency_ms, v2_latency_ms)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                row,
            )
            self._conn.executemany(
                "INSERT INTO comparison_tags (comparison_id, tag) VALUES (?, ?)",
                [(cursor.lastrowid, tag) for tag in sorted(comparison.tags)],
            )

    def reset(self) -> None:
        with self._lock, self._conn:
            self._conn.execute("DELETE FROM comparison_tags")
            self._conn.execute("DELETE FROM comparisons")

    # ------------------------------------------------------------ reads

    def _query(self, sql: str, params: tuple[Any, ...] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def outcome_counts(self, since: float) -> dict[str, Any]:
        rows = self._query(
            "SELECT outcome, COUNT(*) AS n FROM comparisons WHERE created_at >= ? GROUP BY outcome", (since,)
        )
        counts = {outcome: 0 for outcome in OUTCOMES}
        counts.update({row["outcome"]: row["n"] for row in rows})
        compared = counts[OUTCOME_MATCH] + counts[OUTCOME_MISMATCH]
        return {**counts, "compared": compared, "parity_pct": _parity_pct(counts[OUTCOME_MATCH], compared)}

    def fingerprint_tags(self, fingerprint_id: str, since: float, limit: int = -1) -> list[dict[str, Any]]:
        """Tag counts among one fingerprint's mismatches, most frequent first (limit -1 = all)."""
        rows = self._query(
            "SELECT t.tag, COUNT(*) AS n FROM comparison_tags t JOIN comparisons c ON c.id = t.comparison_id"
            " WHERE c.fingerprint_id = ? AND c.created_at >= ? GROUP BY t.tag ORDER BY n DESC, t.tag LIMIT ?",
            (fingerprint_id, since, limit),
        )
        return [{"tag": row["tag"], "count": row["n"]} for row in rows]

    def top_fingerprints(self, since: float, limit: int = TOP_FINGERPRINTS_LIMIT) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT fingerprint_id, stage, section, kind,"
            "  SUM(CASE WHEN created_at >= ? THEN 1 ELSE 0 END) AS count_window,"
            "  COUNT(*) AS count_total, MAX(created_at) AS last_seen,"
            "  AVG(length_delta) AS avg_length_delta, MIN(first_diff_index) AS min_first_diff_index"
            " FROM comparisons WHERE outcome = ? GROUP BY fingerprint_id"
            " ORDER BY count_window DESC, count_total DESC LIMIT ?",
            (since, OUTCOME_MISMATCH, limit),
        )
        return [
            {
                **dict(row),
                "avg_length_delta": round(row["avg_length_delta"] or 0, 2),
                "top_tags": self.fingerprint_tags(row["fingerprint_id"], since, TOP_TAGS_PER_FINGERPRINT),
            }
            for row in rows
        ]

    def tag_breakdown(self, since: float) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT t.tag, COUNT(*) AS compared,"
            "  SUM(CASE WHEN c.outcome = ? THEN 1 ELSE 0 END) AS matched"
            " FROM comparison_tags t JOIN comparisons c ON c.id = t.comparison_id"
            " WHERE c.created_at >= ? AND c.outcome IN (?, ?) GROUP BY t.tag ORDER BY t.tag",
            (OUTCOME_MATCH, since, OUTCOME_MATCH, OUTCOME_MISMATCH),
        )
        return [{**dict(row), "parity_pct": _parity_pct(row["matched"], row["compared"])} for row in rows]

    def timeline(self, since: float) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT CAST(created_at / ? AS INTEGER) * ? AS bucket_start, COUNT(*) AS compared,"
            "  SUM(CASE WHEN outcome = ? THEN 1 ELSE 0 END) AS matched"
            " FROM comparisons WHERE created_at >= ? AND outcome IN (?, ?)"
            " GROUP BY bucket_start ORDER BY bucket_start",
            (TIMELINE_BUCKET_S, TIMELINE_BUCKET_S, OUTCOME_MATCH, since, OUTCOME_MATCH, OUTCOME_MISMATCH),
        )
        return [{**dict(row), "parity_pct": _parity_pct(row["matched"], row["compared"])} for row in rows]

    def shadow_error_details(self, since: float) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT outcome, detail, COUNT(*) AS count FROM comparisons"
            " WHERE created_at >= ? AND outcome IN (?, ?, ?) GROUP BY outcome, detail ORDER BY count DESC",
            (since, OUTCOME_SHADOW_ERROR, OUTCOME_SKIPPED, OUTCOME_DROPPED),
        )
        return [dict(row) for row in rows]

    def metrics(self, window_s: int, now: float | None = None) -> dict[str, Any]:
        now = time.time() if now is None else now
        since = now - window_s
        return {
            "generated_at": now,
            "window_s": window_s,
            "window": self.outcome_counts(since),
            "all_time": self.outcome_counts(0.0),
            "top_fingerprints": self.top_fingerprints(since),
            "tag_breakdown": self.tag_breakdown(since),
            "timeline": self.timeline(since),
            "non_compared": self.shadow_error_details(since),
            "timeline_bucket_s": TIMELINE_BUCKET_S,
        }
