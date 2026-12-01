"""The billing ledger. Only the live v1 path writes here — never replay, never v2."""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from v1_python.errors import BillingError

SQLITE_TIMEOUT_S = 5.0

_SCHEMA = """
CREATE TABLE IF NOT EXISTS billing_ledger (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at        REAL    NOT NULL,
    request_id        TEXT    NOT NULL UNIQUE,
    user_id           TEXT    NOT NULL,
    model             TEXT    NOT NULL,
    input_tokens      INTEGER NOT NULL,
    output_tokens     INTEGER NOT NULL,
    cost_microdollars INTEGER NOT NULL
)
"""


@dataclass(frozen=True)
class LedgerEntry:
    request_id: str
    user_id: str
    model: str
    input_tokens: int
    output_tokens: int
    cost_microdollars: int


class BillingLedger:
    def __init__(self, db_path: str):
        self._db_path = db_path
        Path(db_path).parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn, conn:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute(_SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._db_path, timeout=SQLITE_TIMEOUT_S)

    def record(self, entry: LedgerEntry) -> None:
        """Insert one row. A duplicate request_id is a bug upstream, so it fails loudly."""
        try:
            with closing(self._connect()) as conn, conn:
                conn.execute(
                    "INSERT INTO billing_ledger (created_at, request_id, user_id, model, input_tokens,"
                    " output_tokens, cost_microdollars) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        time.time(),
                        entry.request_id,
                        entry.user_id,
                        entry.model,
                        entry.input_tokens,
                        entry.output_tokens,
                        entry.cost_microdollars,
                    ),
                )
        except sqlite3.Error as exc:
            raise BillingError(f"could not write billing ledger: {type(exc).__name__}") from exc

    def stats(self) -> dict[str, int]:
        with closing(self._connect()) as conn:
            rows, total = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(cost_microdollars), 0) FROM billing_ledger"
            ).fetchone()
        return {"ledger_rows": rows, "total_cost_microdollars": total}
