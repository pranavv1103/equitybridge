import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from app.database import connect
from app.ledger import JournalEntry, LedgerService
from app.trading import OrderService


class SettlementService:
    def __init__(
        self,
        database_path: Path,
        ledger: LedgerService,
        *,
        max_attempts: int = 5,
        retry_base_seconds: int = 2,
    ):
        if max_attempts < 1 or retry_base_seconds < 1:
            raise ValueError("Settlement retry settings must be positive")
        self.database_path = Path(database_path)
        self.ledger = ledger
        self.max_attempts = max_attempts
        self.retry_base_seconds = retry_base_seconds

    def settle_trade(
        self,
        trade_id: str,
        *,
        fail_before_commit: bool = False,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        timestamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        timestamp_text = timestamp.isoformat(timespec="microseconds")
        with closing(connect(self.database_path)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                job = connection.execute(
                    "SELECT * FROM settlement_jobs WHERE trade_id = ?", (trade_id,)
                ).fetchone()
                if job is None:
                    raise KeyError("Settlement job not found")
                if job["state"] in ("settled", "dead_letter"):
                    connection.commit()
                    return dict(job)

                trade = connection.execute(
                    "SELECT * FROM trades WHERE trade_id = ?", (trade_id,)
                ).fetchone()
                if trade is None:
                    raise KeyError("Trade not found")
                if fail_before_commit:
                    raise RuntimeError("Injected settlement failure")

                amount_cents = trade["quantity"] * trade["price_cents"]
                settlement_transaction_id = self.ledger.post_transaction_in_transaction(
                    connection,
                    f"settlement:{trade_id}",
                    f"Settlement for {trade['company_symbol']} trade {trade_id}",
                    [
                        JournalEntry("settlement-clearing", "debit", amount_cents),
                        JournalEntry(
                            f"investor:{trade['seller_id']}:USD", "credit", amount_cents
                        ),
                    ],
                )
                OrderService._transfer_shares_on(
                    connection,
                    trade["seller_id"],
                    trade["buyer_id"],
                    trade["company_symbol"],
                    trade["quantity"],
                )
                connection.execute(
                    "UPDATE trades SET settlement_status = 'settled', settled_at = ? WHERE trade_id = ?",
                    (timestamp_text, trade_id),
                )
                connection.execute(
                    """
                    UPDATE settlement_jobs
                    SET state = 'settled', settlement_transaction_id = ?,
                        last_error = NULL, updated_at = ?
                    WHERE trade_id = ?
                    """,
                    (settlement_transaction_id, timestamp_text, trade_id),
                )
                connection.commit()
                return self.get_job(trade_id)
            except Exception as error:
                connection.rollback()
                self._record_failure(trade_id, str(error), timestamp)
                return self.get_job(trade_id)

    def process_pending(
        self,
        *,
        limit: int = 100,
        now: datetime | None = None,
        fail_trade_ids: set[str] | None = None,
    ) -> list[dict[str, Any]]:
        if not 1 <= limit <= 500:
            raise ValueError("Batch size must be between 1 and 500")
        timestamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        timestamp_text = timestamp.isoformat(timespec="microseconds")
        with closing(connect(self.database_path)) as connection:
            rows = connection.execute(
                """
                SELECT trade_id FROM settlement_jobs
                WHERE state IN ('pending', 'retry') AND next_attempt_at <= ?
                ORDER BY created_at, trade_id LIMIT ?
                """,
                (timestamp_text, limit),
            ).fetchall()
        fail_ids = fail_trade_ids or set()
        return [
            self.settle_trade(
                row["trade_id"],
                fail_before_commit=row["trade_id"] in fail_ids,
                now=timestamp,
            )
            for row in rows
        ]

    def retry_dead_letter(
        self, trade_id: str, *, now: datetime | None = None
    ) -> dict[str, Any]:
        timestamp_text = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat(
            timespec="microseconds"
        )
        with closing(connect(self.database_path)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                job = connection.execute(
                    "SELECT state FROM settlement_jobs WHERE trade_id = ?", (trade_id,)
                ).fetchone()
                if job is None:
                    raise KeyError("Settlement job not found")
                if job["state"] != "dead_letter":
                    raise ValueError("Only dead-letter jobs can be manually retried")
                connection.execute(
                    """
                    UPDATE settlement_jobs
                    SET state = 'retry', attempt_count = 0, next_attempt_at = ?,
                        last_error = NULL, updated_at = ?
                    WHERE trade_id = ?
                    """,
                    (timestamp_text, timestamp_text, trade_id),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise
        return self.get_job(trade_id)

    def get_job(self, trade_id: str) -> dict[str, Any]:
        with closing(connect(self.database_path)) as connection:
            row = connection.execute(
                "SELECT * FROM settlement_jobs WHERE trade_id = ?", (trade_id,)
            ).fetchone()
        if row is None:
            raise KeyError("Settlement job not found")
        return dict(row)

    def list_jobs(
        self,
        *,
        state: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        if state is not None and state not in ("pending", "retry", "settled", "dead_letter"):
            raise ValueError("Unknown settlement state")
        with closing(connect(self.database_path)) as connection:
            if state:
                rows = connection.execute(
                    "SELECT * FROM settlement_jobs WHERE state = ? ORDER BY created_at, trade_id LIMIT ? OFFSET ?",
                    (state, limit, offset),
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM settlement_jobs ORDER BY created_at, trade_id LIMIT ? OFFSET ?",
                    (limit, offset),
                ).fetchall()
        return [dict(row) for row in rows]

    def reconcile(self) -> dict[str, Any]:
        with closing(connect(self.database_path)) as connection:
            pending_cash = connection.execute(
                """
                SELECT COALESCE(SUM(t.quantity * t.price_cents), 0)
                FROM settlement_jobs j JOIN trades t ON t.trade_id = j.trade_id
                WHERE j.state != 'settled'
                """
            ).fetchone()[0]
            open_sells = connection.execute(
                """
                SELECT investor_id, company_symbol, SUM(remaining_quantity) AS shares
                FROM orders WHERE side = 'sell' AND status IN ('open', 'partially_filled')
                GROUP BY investor_id, company_symbol
                """
            ).fetchall()
            pending_sells = connection.execute(
                """
                SELECT t.seller_id AS investor_id, t.company_symbol,
                       SUM(t.quantity) AS shares
                FROM settlement_jobs j JOIN trades t ON t.trade_id = j.trade_id
                WHERE j.state != 'settled'
                GROUP BY t.seller_id, t.company_symbol
                """
            ).fetchall()
            positions = connection.execute(
                "SELECT investor_id, company_symbol, reserved_shares FROM share_positions"
            ).fetchall()

        expected_reserved: dict[tuple[str, str], int] = {}
        for row in (*open_sells, *pending_sells):
            key = (row["investor_id"], row["company_symbol"])
            expected_reserved[key] = expected_reserved.get(key, 0) + row["shares"]
        actual_reserved = {
            (row["investor_id"], row["company_symbol"]): row["reserved_shares"]
            for row in positions
        }
        discrepancies = []
        for key in sorted(set(expected_reserved) | set(actual_reserved)):
            expected = expected_reserved.get(key, 0)
            actual = actual_reserved.get(key, 0)
            if expected != actual:
                discrepancies.append(
                    {
                        "investor_id": key[0],
                        "company_symbol": key[1],
                        "expected_reserved_shares": expected,
                        "actual_reserved_shares": actual,
                    }
                )

        actual_clearing_cash = self.ledger.balance_cents("settlement-clearing")
        return {
            "pending_cash_cents": pending_cash,
            "clearing_cash_cents": actual_clearing_cash,
            "share_discrepancies": discrepancies,
            "balanced": actual_clearing_cash == pending_cash and not discrepancies,
        }

    def _record_failure(self, trade_id: str, message: str, now: datetime) -> None:
        timestamp_text = now.isoformat(timespec="microseconds")
        with closing(connect(self.database_path)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                job = connection.execute(
                    "SELECT state, attempt_count FROM settlement_jobs WHERE trade_id = ?",
                    (trade_id,),
                ).fetchone()
                if job is None:
                    raise KeyError("Settlement job not found")
                if job["state"] == "settled":
                    connection.commit()
                    return
                attempts = job["attempt_count"] + 1
                state = "dead_letter" if attempts >= self.max_attempts else "retry"
                delay_seconds = min(self.retry_base_seconds * (2 ** (attempts - 1)), 300)
                next_attempt = (now + timedelta(seconds=delay_seconds)).isoformat(
                    timespec="microseconds"
                )
                connection.execute(
                    """
                    UPDATE settlement_jobs
                    SET state = ?, attempt_count = ?, next_attempt_at = ?,
                        last_error = ?, updated_at = ?
                    WHERE trade_id = ?
                    """,
                    (state, attempts, next_attempt, message[:500], timestamp_text, trade_id),
                )
                connection.commit()
            except Exception:
                connection.rollback()
                raise