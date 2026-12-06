import sqlite3
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, Sequence
from uuid import uuid4

from app.database import connect


Side = Literal["debit", "credit"]


@dataclass(frozen=True)
class JournalEntry:
    account_id: str
    side: Side
    amount_cents: int


class UnbalancedTransaction(ValueError):
    pass


class IdempotencyConflict(ValueError):
    pass


class InsufficientFunds(ValueError):
    pass


class InvalidReservationState(ValueError):
    pass


class LedgerService:
    def __init__(self, database_path: Path):
        self.database_path = Path(database_path)
        self.initialize()

    def initialize(self) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(connect(self.database_path)) as connection:
            with connection:
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS ledger_accounts (
                        account_id TEXT PRIMARY KEY,
                        name TEXT NOT NULL,
                        normal_balance TEXT NOT NULL CHECK (normal_balance IN ('debit', 'credit')),
                        allow_overdraft INTEGER NOT NULL DEFAULT 0 CHECK (allow_overdraft IN (0, 1)),
                        currency TEXT NOT NULL DEFAULT 'USD' CHECK (currency = 'USD')
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS ledger_transactions (
                        transaction_id TEXT PRIMARY KEY,
                        idempotency_key TEXT NOT NULL UNIQUE,
                        description TEXT NOT NULL,
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS ledger_entries (
                        entry_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        transaction_id TEXT NOT NULL REFERENCES ledger_transactions(transaction_id),
                        account_id TEXT NOT NULL REFERENCES ledger_accounts(account_id),
                        side TEXT NOT NULL CHECK (side IN ('debit', 'credit')),
                        amount_cents INTEGER NOT NULL CHECK (amount_cents > 0)
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS ix_ledger_entries_account
                    ON ledger_entries(account_id)
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS fund_reservations (
                        reservation_id TEXT PRIMARY KEY,
                        idempotency_key TEXT NOT NULL UNIQUE,
                        account_id TEXT NOT NULL REFERENCES ledger_accounts(account_id),
                        amount_cents INTEGER NOT NULL CHECK (amount_cents > 0),
                        state TEXT NOT NULL CHECK (state IN ('active', 'released', 'consumed')),
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        released_at TEXT,
                        consumed_at TEXT,
                        consumption_transaction_id TEXT REFERENCES ledger_transactions(transaction_id)
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS ix_fund_reservations_active_account
                    ON fund_reservations(account_id, state)
                    """
                )

    def create_account(
        self,
        account_id: str,
        name: str,
        *,
        normal_balance: Side,
        allow_overdraft: bool = False,
    ) -> None:
        if not account_id.strip() or not name.strip():
            raise ValueError("Account ID and name are required")
        if normal_balance not in ("debit", "credit"):
            raise ValueError("Normal balance must be debit or credit")

        with closing(connect(self.database_path)) as connection:
            with connection:
                existing = connection.execute(
                    "SELECT name, normal_balance, allow_overdraft FROM ledger_accounts WHERE account_id = ?",
                    (account_id,),
                ).fetchone()
                expected = (name, normal_balance, int(allow_overdraft))
                if existing and tuple(existing) != expected:
                    raise ValueError("Account ID already exists with different attributes")
                connection.execute(
                    """
                    INSERT OR IGNORE INTO ledger_accounts (
                        account_id, name, normal_balance, allow_overdraft
                    ) VALUES (?, ?, ?, ?)
                    """,
                    (account_id, name, normal_balance, int(allow_overdraft)),
                )

    def post_transaction(
        self,
        idempotency_key: str,
        description: str,
        entries: Sequence[JournalEntry],
    ) -> str:
        normalized = self._validate_transaction(idempotency_key, description, entries)
        with closing(connect(self.database_path)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                transaction_id = self.post_transaction_in_transaction(
                    connection, idempotency_key, description, normalized
                )
                connection.commit()
                return transaction_id
            except Exception:
                connection.rollback()
                raise

    def post_transaction_in_transaction(
        self,
        connection: sqlite3.Connection,
        idempotency_key: str,
        description: str,
        entries: Sequence[JournalEntry],
    ) -> str:
        normalized = self._validate_transaction(idempotency_key, description, entries)
        replay = self._find_replay(connection, idempotency_key, normalized)
        if replay:
            return replay

        account_ids = {entry.account_id for entry in normalized}
        placeholders = ",".join("?" for _ in account_ids)
        accounts = connection.execute(
            f"SELECT account_id, normal_balance, allow_overdraft FROM ledger_accounts WHERE account_id IN ({placeholders})",
            tuple(account_ids),
        ).fetchall()
        if len(accounts) != len(account_ids):
            raise ValueError("Every journal entry must reference an existing account")

        entries_by_account: dict[str, list[JournalEntry]] = defaultdict(list)
        for entry in normalized:
            entries_by_account[entry.account_id].append(entry)
        for account in accounts:
            account_id = account["account_id"]
            balance = self._balance_on(connection, account_id, account["normal_balance"])
            delta = sum(
                entry.amount_cents
                if entry.side == account["normal_balance"]
                else -entry.amount_cents
                for entry in entries_by_account[account_id]
            )
            active_holds = self._active_holds_on(connection, account_id)
            if not account["allow_overdraft"] and balance + delta < active_holds:
                raise InsufficientFunds("Transaction would spend reserved or unavailable funds")

        transaction_id = uuid4().hex
        connection.execute(
            "INSERT INTO ledger_transactions (transaction_id, idempotency_key, description) VALUES (?, ?, ?)",
            (transaction_id, idempotency_key, description),
        )
        connection.executemany(
            "INSERT INTO ledger_entries (transaction_id, account_id, side, amount_cents) VALUES (?, ?, ?, ?)",
            [
                (transaction_id, entry.account_id, entry.side, entry.amount_cents)
                for entry in normalized
            ],
        )
        return transaction_id

    def balance_cents(self, account_id: str) -> int:
        with closing(connect(self.database_path)) as connection:
            account = self._account_on(connection, account_id)
            return self._balance_on(connection, account_id, account["normal_balance"])

    def available_cents(self, account_id: str) -> int:
        with closing(connect(self.database_path)) as connection:
            account = self._account_on(connection, account_id)
            balance = self._balance_on(connection, account_id, account["normal_balance"])
            return balance - self._active_holds_on(connection, account_id)

    def reserve(self, account_id: str, amount_cents: int, idempotency_key: str) -> str:
        with closing(connect(self.database_path)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                reservation_id = self.reserve_in_transaction(
                    connection, account_id, amount_cents, idempotency_key
                )
                connection.commit()
                return reservation_id
            except Exception:
                connection.rollback()
                raise

    def reserve_in_transaction(
        self,
        connection: sqlite3.Connection,
        account_id: str,
        amount_cents: int,
        idempotency_key: str,
    ) -> str:
        self._validate_amount(amount_cents)
        if not idempotency_key.strip():
            raise ValueError("Idempotency key is required")

        existing = connection.execute(
            "SELECT reservation_id, account_id, amount_cents FROM fund_reservations WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        if existing:
            if existing["account_id"] != account_id or existing["amount_cents"] != amount_cents:
                raise IdempotencyConflict("Reservation key was used with different details")
            return existing["reservation_id"]

        account = self._account_on(connection, account_id)
        balance = self._balance_on(connection, account_id, account["normal_balance"])
        held = self._active_holds_on(connection, account_id)
        if not account["allow_overdraft"] and amount_cents > balance - held:
            raise InsufficientFunds("Reservation exceeds available funds")

        reservation_id = uuid4().hex
        connection.execute(
            """
            INSERT INTO fund_reservations (
                reservation_id, idempotency_key, account_id, amount_cents, state
            ) VALUES (?, ?, ?, ?, 'active')
            """,
            (reservation_id, idempotency_key, account_id, amount_cents),
        )
        return reservation_id

    def release_reservation(self, reservation_id: str) -> str:
        with closing(connect(self.database_path)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                result = self.release_reservation_in_transaction(connection, reservation_id)
                connection.commit()
                return result
            except Exception:
                connection.rollback()
                raise

    def release_reservation_in_transaction(
        self, connection: sqlite3.Connection, reservation_id: str
    ) -> str:
        reservation = connection.execute(
            "SELECT state FROM fund_reservations WHERE reservation_id = ?",
            (reservation_id,),
        ).fetchone()
        if reservation is None:
            raise KeyError("Reservation not found")
        if reservation["state"] == "active":
            connection.execute(
                "UPDATE fund_reservations SET state = 'released', released_at = CURRENT_TIMESTAMP WHERE reservation_id = ?",
                (reservation_id,),
            )
        elif reservation["state"] != "released":
            raise InvalidReservationState("Only active reservations can be released")
        return "released"

    def resize_reservation_in_transaction(
        self,
        connection: sqlite3.Connection,
        reservation_id: str,
        amount_cents: int,
        consumption_transaction_id: str | None = None,
    ) -> None:
        if isinstance(amount_cents, bool) or not isinstance(amount_cents, int) or amount_cents < 0:
            raise ValueError("Reservation amount cannot be negative")
        reservation = connection.execute(
            "SELECT state FROM fund_reservations WHERE reservation_id = ?",
            (reservation_id,),
        ).fetchone()
        if reservation is None:
            raise KeyError("Reservation not found")
        if reservation["state"] != "active":
            raise InvalidReservationState("Only active reservations can be resized")
        if amount_cents == 0:
            connection.execute(
                """
                UPDATE fund_reservations
                SET state = 'consumed', consumed_at = CURRENT_TIMESTAMP,
                    consumption_transaction_id = ?
                WHERE reservation_id = ?
                """,
                (consumption_transaction_id, reservation_id),
            )
            return
        connection.execute(
            "UPDATE fund_reservations SET amount_cents = ? WHERE reservation_id = ?",
            (amount_cents, reservation_id),
        )

    def consume_reservation(
        self,
        reservation_id: str,
        idempotency_key: str,
        counterparty_account_id: str,
        description: str,
    ) -> str:
        if not idempotency_key.strip() or not description.strip():
            raise ValueError("Idempotency key and description are required")

        with closing(connect(self.database_path)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                reservation = connection.execute(
                    """
                    SELECT account_id, amount_cents, state, consumption_transaction_id
                    FROM fund_reservations
                    WHERE reservation_id = ?
                    """,
                    (reservation_id,),
                ).fetchone()
                if reservation is None:
                    raise KeyError("Reservation not found")

                account = self._account_on(connection, reservation["account_id"])
                debit_side: Side = "debit" if account["normal_balance"] == "credit" else "credit"
                credit_side: Side = "credit" if debit_side == "debit" else "debit"
                entries = self._validate_transaction(
                    idempotency_key,
                    description,
                    [
                        JournalEntry(
                            reservation["account_id"], debit_side, reservation["amount_cents"]
                        ),
                        JournalEntry(counterparty_account_id, credit_side, reservation["amount_cents"]),
                    ],
                )

                if reservation["state"] == "consumed":
                    transaction_id = reservation["consumption_transaction_id"]
                    if transaction_id and self._find_replay(connection, idempotency_key, entries) == transaction_id:
                        connection.commit()
                        return transaction_id
                    raise InvalidReservationState("Reservation was already consumed")
                if reservation["state"] != "active":
                    raise InvalidReservationState("Only active reservations can be consumed")

                existing = connection.execute(
                    "SELECT transaction_id FROM ledger_transactions WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if existing:
                    raise IdempotencyConflict("Transaction key is already in use")

                account_ids = {entry.account_id for entry in entries}
                placeholders = ",".join("?" for _ in account_ids)
                accounts = connection.execute(
                    f"SELECT account_id, normal_balance, allow_overdraft FROM ledger_accounts WHERE account_id IN ({placeholders})",
                    tuple(account_ids),
                ).fetchall()
                if len(accounts) != len(account_ids):
                    raise ValueError("Every journal entry must reference an existing account")

                connection.execute(
                    "UPDATE fund_reservations SET state = 'consumed', consumed_at = CURRENT_TIMESTAMP WHERE reservation_id = ?",
                    (reservation_id,),
                )
                entries_by_account: dict[str, list[JournalEntry]] = defaultdict(list)
                for entry in entries:
                    entries_by_account[entry.account_id].append(entry)
                for ledger_account in accounts:
                    account_id = ledger_account["account_id"]
                    balance = self._balance_on(
                        connection, account_id, ledger_account["normal_balance"]
                    )
                    delta = sum(
                        entry.amount_cents
                        if entry.side == ledger_account["normal_balance"]
                        else -entry.amount_cents
                        for entry in entries_by_account[account_id]
                    )
                    holds = self._active_holds_on(connection, account_id)
                    if not ledger_account["allow_overdraft"] and balance + delta < holds:
                        raise InsufficientFunds("Capture would spend reserved or unavailable funds")

                transaction_id = uuid4().hex
                connection.execute(
                    "INSERT INTO ledger_transactions (transaction_id, idempotency_key, description) VALUES (?, ?, ?)",
                    (transaction_id, idempotency_key, description),
                )
                connection.executemany(
                    "INSERT INTO ledger_entries (transaction_id, account_id, side, amount_cents) VALUES (?, ?, ?, ?)",
                    [
                        (transaction_id, entry.account_id, entry.side, entry.amount_cents)
                        for entry in entries
                    ],
                )
                connection.execute(
                    "UPDATE fund_reservations SET consumption_transaction_id = ? WHERE reservation_id = ?",
                    (transaction_id, reservation_id),
                )
                connection.commit()
                return transaction_id
            except Exception:
                connection.rollback()
                raise

    @staticmethod
    def _validate_transaction(
        idempotency_key: str,
        description: str,
        entries: Sequence[JournalEntry],
    ) -> tuple[JournalEntry, ...]:
        if not idempotency_key.strip():
            raise ValueError("Idempotency key is required")
        if not description.strip():
            raise ValueError("Transaction description is required")
        if len(entries) < 2:
            raise UnbalancedTransaction("A transaction requires at least two entries")

        normalized = tuple(entries)
        for entry in normalized:
            if not entry.account_id.strip() or entry.side not in ("debit", "credit"):
                raise ValueError("Journal entries require an account and a valid side")
            LedgerService._validate_amount(entry.amount_cents)

        debits = sum(entry.amount_cents for entry in normalized if entry.side == "debit")
        credits = sum(entry.amount_cents for entry in normalized if entry.side == "credit")
        if debits != credits:
            raise UnbalancedTransaction("Journal debits must equal credits")
        return normalized

    @staticmethod
    def _validate_amount(amount_cents: int) -> None:
        if isinstance(amount_cents, bool) or not isinstance(amount_cents, int) or amount_cents <= 0:
            raise ValueError("Amount must be a positive integer number of cents")

    @staticmethod
    def _account_on(connection: sqlite3.Connection, account_id: str) -> sqlite3.Row:
        account = connection.execute(
            "SELECT account_id, normal_balance, allow_overdraft FROM ledger_accounts WHERE account_id = ?",
            (account_id,),
        ).fetchone()
        if account is None:
            raise KeyError(f"Account not found: {account_id}")
        return account

    @staticmethod
    def _balance_on(connection: sqlite3.Connection, account_id: str, normal_balance: str) -> int:
        row = connection.execute(
            """
            SELECT COALESCE(SUM(CASE WHEN side = ? THEN amount_cents ELSE -amount_cents END), 0)
            FROM ledger_entries
            WHERE account_id = ?
            """,
            (normal_balance, account_id),
        ).fetchone()
        return row[0]

    @staticmethod
    def _active_holds_on(connection: sqlite3.Connection, account_id: str) -> int:
        row = connection.execute(
            "SELECT COALESCE(SUM(amount_cents), 0) FROM fund_reservations WHERE account_id = ? AND state = 'active'",
            (account_id,),
        ).fetchone()
        return row[0]

    @staticmethod
    def _find_replay(
        connection: sqlite3.Connection,
        idempotency_key: str,
        entries: tuple[JournalEntry, ...],
    ) -> str | None:
        transaction = connection.execute(
            "SELECT transaction_id FROM ledger_transactions WHERE idempotency_key = ?",
            (idempotency_key,),
        ).fetchone()
        if transaction is None:
            return None

        stored = connection.execute(
            "SELECT account_id, side, amount_cents FROM ledger_entries WHERE transaction_id = ?",
            (transaction["transaction_id"],),
        ).fetchall()
        requested_signature = sorted(
            (entry.account_id, entry.side, entry.amount_cents) for entry in entries
        )
        stored_signature = sorted(
            (entry["account_id"], entry["side"], entry["amount_cents"])
            for entry in stored
        )
        if stored_signature != requested_signature:
            raise IdempotencyConflict("Transaction key was used with different entries")
        return transaction["transaction_id"]