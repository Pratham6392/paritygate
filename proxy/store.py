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
MAX_RECENT = 200

_SCHEMA = f"""
CREATE TABLE IF NOT EXISTS comparisons (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at       REAL    NOT NULL,
    request_id       TEXT,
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
# Columns added after the first release, created on older databases by _migrate().
_ADDED_COLUMNS = {"request_id": "TEXT"}
_POST_MIGRATION_SQL = "CREATE INDEX IF NOT EXISTS idx_comparisons_request ON comparisons (request_id);"
# One row per comparison with its tags folded into a comma-separated string.
_ROW_SELECT = (
    "SELECT c.id, c.created_at, c.request_id, c.outcome, c.detail, c.fingerprint_id, c.stage, c.section, c.kind,"
    " c.first_diff_index, c.length_delta, c.v1_status, c.v2_status, c.v1_latency_ms, c.v2_latency_ms,"
    " (SELECT GROUP_CONCAT(t.tag, ',') FROM comparison_tags t WHERE t.comparison_id = c.id) AS tags"
    " FROM comparisons c"
)


@dataclass(frozen=True)
class Comparison:
    outcome: str
    tags: frozenset[str] = field(default_factory=frozenset)
    request_id: str | None = None  # random correlation id minted by the proxy, never user data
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
            self._migrate()
            self._conn.executescript(_POST_MIGRATION_SQL)

    def _migrate(self) -> None:
        """Add columns introduced after a database was created. Existing rows keep NULL."""
        existing = {row["name"] for row in self._conn.execute("PRAGMA table_info(comparisons)")}
        for column, sql_type in _ADDED_COLUMNS.items():
            if column not in existing:
                self._conn.execute(f"ALTER TABLE comparisons ADD COLUMN {column} {sql_type}")

    def close(self) -> None:
        with self._lock:
            self._conn.close()

    # ------------------------------------------------------------ writes

    def record(self, comparison: Comparison, now: float | None = None) -> None:
        d = comparison.divergence
        row = (
            time.time() if now is None else now,
            comparison.request_id,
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
                "INSERT INTO comparisons (created_at, request_id, outcome, detail, fingerprint_id, stage, section,"
                " kind, first_diff_index, length_delta, v1_status, v2_status, v1_latency_ms, v2_latency_ms)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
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

    @staticmethod
    def _comparison_row(row: sqlite3.Row) -> dict[str, Any]:
        record = dict(row)
        record["tags"] = sorted(record["tags"].split(",")) if record["tags"] else []
        return record

    def recent(self, limit: int, tag: str | None = None, outcome: str | None = None) -> list[dict[str, Any]]:
        """The newest comparisons first, optionally only those with a tag and/or an outcome."""
        if not 1 <= limit <= MAX_RECENT:
            raise ValueError(f"limit must be between 1 and {MAX_RECENT}")
        if outcome is not None and outcome not in OUTCOMES:
            raise ValueError(f"unknown outcome {outcome!r}")
        clauses, params = [], []
        if tag is not None:
            clauses.append("EXISTS (SELECT 1 FROM comparison_tags f WHERE f.comparison_id = c.id AND f.tag = ?)")
            params.append(tag)
        if outcome is not None:
            clauses.append("c.outcome = ?")
            params.append(outcome)
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._query(f"{_ROW_SELECT}{where} ORDER BY c.id DESC LIMIT ?", (*params, limit))
        return [self._comparison_row(row) for row in rows]

    def find(self, request_id: str) -> dict[str, Any] | None:
        """The comparison for one proxied request, or None while it is still in flight."""
        rows = self._query(f"{_ROW_SELECT} WHERE c.request_id = ? ORDER BY c.id DESC LIMIT 1", (request_id,))
        return self._comparison_row(rows[0]) if rows else None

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
                # A fingerprint not seen in the window still shows what it used to hit.
                "top_tags": self.fingerprint_tags(
                    row["fingerprint_id"], since if row["count_window"] else 0.0, TOP_TAGS_PER_FINGERPRINT
                ),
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
