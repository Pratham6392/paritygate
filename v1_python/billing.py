"""The billing ledger. Only the live v1 path writes here — never replay, never v2."""

from __future__ import annotations

import sqlite3
import time
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path

from v1_python.errors import BillingError

SQLITE_TIMEOUT_S = 5.0

# One row per LLM call. request_id is a caller-visible correlation id, NOT a key:
# a client may reuse it, and every call it makes still costs money and is billed.
_TABLE_COLUMNS = """
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at        REAL    NOT NULL,
    request_id        TEXT    NOT NULL,
    user_id           TEXT    NOT NULL,
    model             TEXT    NOT NULL,
    input_tokens      INTEGER NOT NULL,
    output_tokens     INTEGER NOT NULL,
    cost_microdollars INTEGER NOT NULL
"""
_CREATE_TABLE = f"CREATE TABLE IF NOT EXISTS billing_ledger ({_TABLE_COLUMNS})"
_CREATE_INDEX = "CREATE INDEX IF NOT EXISTS idx_billing_request_id ON billing_ledger (request_id)"
_UNIQUE_CONSTRAINT_ORIGIN = "u"  # PRAGMA index_list origin for a column UNIQUE constraint


def _has_legacy_unique_request_id(conn: sqlite3.Connection) -> bool:
    """Ledgers created before this fix declared request_id UNIQUE, which turned a reused id into a 500."""
    return any(row[3] == _UNIQUE_CONSTRAINT_ORIGIN for row in conn.execute("PRAGMA index_list(billing_ledger)"))


def _migrate_legacy_ledger(conn: sqlite3.Connection) -> None:
    """SQLite cannot drop a constraint, so rebuild the table and copy every row across."""
    conn.execute("ALTER TABLE billing_ledger RENAME TO billing_ledger_legacy")
    conn.execute(_CREATE_TABLE)
    conn.execute("INSERT INTO billing_ledger SELECT * FROM billing_ledger_legacy")
    conn.execute("DROP TABLE billing_ledger_legacy")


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
        with closing(self._connect()) as conn:
            conn.execute("PRAGMA journal_mode=WAL")
            with conn:
                conn.execute(_CREATE_TABLE)
                if _has_legacy_unique_request_id(conn):
                    _migrate_legacy_ledger(conn)
                conn.execute(_CREATE_INDEX)

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(self._db_path, timeout=SQLITE_TIMEOUT_S)

    def record(self, entry: LedgerEntry) -> None:
        """Insert one row per LLM call. Storage failures raise BillingError (never swallowed)."""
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
