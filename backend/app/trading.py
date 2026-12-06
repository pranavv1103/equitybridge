import sqlite3
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Literal
from uuid import uuid4

from app.database import connect
from app.identity import InvestorNotFound
from app.ledger import IdempotencyConflict, InsufficientFunds, JournalEntry, LedgerService


OrderSide = Literal["buy", "sell"]
OPEN_STATUSES = ("open", "partially_filled")
MAX_ORDER_QUANTITY = 1_000_000
MAX_LIMIT_PRICE_CENTS = 10_000_000_000


class InvestorNotVerified(ValueError):
    pass


class InsufficientShares(ValueError):
    pass


class OrderNotFound(KeyError):
    pass


class OrderConflict(ValueError):
    pass


class OrderService:
    def __init__(self, database_path: Path, ledger: LedgerService):
        self.database_path = Path(database_path)
        self.ledger = ledger
        self.initialize()
        self.ledger.create_account(
            "settlement-clearing",
            "Simulated settlement clearing",
            normal_balance="credit",
        )

    def initialize(self) -> None:
        self.database_path.parent.mkdir(parents=True, exist_ok=True)
        with closing(connect(self.database_path)) as connection:
            with connection:
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS share_positions (
                        investor_id TEXT NOT NULL REFERENCES investors(investor_id),
                        company_symbol TEXT NOT NULL REFERENCES companies(symbol),
                        total_shares INTEGER NOT NULL CHECK (total_shares >= 0),
                        reserved_shares INTEGER NOT NULL DEFAULT 0 CHECK (reserved_shares >= 0),
                        PRIMARY KEY (investor_id, company_symbol),
                        CHECK (reserved_shares <= total_shares)
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS share_grants (
                        grant_id TEXT PRIMARY KEY,
                        idempotency_key TEXT NOT NULL UNIQUE,
                        actor_investor_id TEXT NOT NULL REFERENCES investors(investor_id),
                        target_investor_id TEXT NOT NULL REFERENCES investors(investor_id),
                        company_symbol TEXT NOT NULL REFERENCES companies(symbol),
                        quantity INTEGER NOT NULL CHECK (quantity > 0),
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS orders (
                        sequence_id INTEGER PRIMARY KEY AUTOINCREMENT,
                        order_id TEXT NOT NULL UNIQUE,
                        investor_id TEXT NOT NULL REFERENCES investors(investor_id),
                        company_symbol TEXT NOT NULL REFERENCES companies(symbol),
                        side TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
                        limit_price_cents INTEGER NOT NULL CHECK (limit_price_cents > 0),
                        quantity INTEGER NOT NULL CHECK (quantity > 0),
                        remaining_quantity INTEGER NOT NULL CHECK (remaining_quantity >= 0),
                        status TEXT NOT NULL CHECK (status IN ('open', 'partially_filled', 'filled', 'cancelled', 'expired')),
                        idempotency_key TEXT NOT NULL,
                        cash_reservation_id TEXT REFERENCES fund_reservations(reservation_id),
                        created_at TEXT NOT NULL,
                        expires_at TEXT NOT NULL,
                        UNIQUE (investor_id, idempotency_key)
                    )
                    """
                )
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS ix_orders_book
                    ON orders(company_symbol, side, status, limit_price_cents, sequence_id)
                    """
                )
                connection.execute(
                    """
                    CREATE INDEX IF NOT EXISTS ix_orders_owner
                    ON orders(investor_id, sequence_id DESC)
                    """
                )
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS trades (
                        trade_sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                        trade_id TEXT NOT NULL UNIQUE,
                        idempotency_key TEXT NOT NULL UNIQUE,
                        buy_order_id TEXT NOT NULL REFERENCES orders(order_id),
                        sell_order_id TEXT NOT NULL REFERENCES orders(order_id),
                        buyer_id TEXT NOT NULL REFERENCES investors(investor_id),
                        seller_id TEXT NOT NULL REFERENCES investors(investor_id),
                        company_symbol TEXT NOT NULL REFERENCES companies(symbol),
                        quantity INTEGER NOT NULL CHECK (quantity > 0),
                        price_cents INTEGER NOT NULL CHECK (price_cents > 0),
                        ledger_transaction_id TEXT NOT NULL UNIQUE REFERENCES ledger_transactions(transaction_id),
                        settlement_status TEXT NOT NULL DEFAULT 'pending' CHECK (settlement_status IN ('pending', 'settled')),
                        settled_at TEXT,
                        created_at TEXT NOT NULL
                    )
                    """
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS ix_trades_buyer ON trades(buyer_id, trade_sequence DESC)"
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS ix_trades_seller ON trades(seller_id, trade_sequence DESC)"
                )
                trade_columns = {
                    row["name"] for row in connection.execute("PRAGMA table_info(trades)")
                }
                if "settlement_status" not in trade_columns:
                    connection.execute(
                        "ALTER TABLE trades ADD COLUMN settlement_status TEXT NOT NULL DEFAULT 'settled'"
                    )
                if "settled_at" not in trade_columns:
                    connection.execute("ALTER TABLE trades ADD COLUMN settled_at TEXT")
                connection.execute(
                    """
                    CREATE TABLE IF NOT EXISTS settlement_jobs (
                        trade_id TEXT PRIMARY KEY REFERENCES trades(trade_id),
                        state TEXT NOT NULL CHECK (state IN ('pending', 'retry', 'settled', 'dead_letter')),
                        attempt_count INTEGER NOT NULL DEFAULT 0 CHECK (attempt_count >= 0),
                        next_attempt_at TEXT NOT NULL,
                        last_error TEXT,
                        settlement_transaction_id TEXT UNIQUE REFERENCES ledger_transactions(transaction_id),
                        created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                        updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                    )
                    """
                )
                connection.execute(
                    "CREATE INDEX IF NOT EXISTS ix_settlement_jobs_due ON settlement_jobs(state, next_attempt_at, created_at)"
                )

    def grant_shares(
        self,
        actor_id: str,
        investor_id: str,
        symbol: str,
        quantity: int,
        idempotency_key: str,
    ) -> dict[str, int | str]:
        self._validate_quantity(quantity)
        self._validate_key(idempotency_key)
        normalized_symbol = symbol.strip().upper()
        with closing(connect(self.database_path)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                actor = self._investor_on(connection, actor_id)
                target = self._investor_on(connection, investor_id)
                if actor["role"] != "admin":
                    raise PermissionError("Administrator access is required")
                self._require_verified(target)

                existing = connection.execute(
                    "SELECT actor_investor_id, target_investor_id, company_symbol, quantity, grant_id FROM share_grants WHERE idempotency_key = ?",
                    (idempotency_key,),
                ).fetchone()
                if existing:
                    expected = (actor_id, investor_id, normalized_symbol, quantity)
                    if tuple(existing[:4]) != expected:
                        raise IdempotencyConflict("Share grant key was used with different details")
                    position = self._position_on(connection, investor_id, normalized_symbol)
                    connection.commit()
                    return position

                company = connection.execute(
                    "SELECT available_shares FROM companies WHERE symbol = ?", (normalized_symbol,)
                ).fetchone()
                if company is None:
                    raise KeyError("Company not found")
                if quantity > company["available_shares"]:
                    raise InsufficientShares("Grant exceeds unallocated synthetic inventory")

                connection.execute(
                    "UPDATE companies SET available_shares = available_shares - ? WHERE symbol = ?",
                    (quantity, normalized_symbol),
                )
                connection.execute(
                    """
                    INSERT INTO share_positions (investor_id, company_symbol, total_shares)
                    VALUES (?, ?, ?)
                    ON CONFLICT(investor_id, company_symbol)
                    DO UPDATE SET total_shares = total_shares + excluded.total_shares
                    """,
                    (investor_id, normalized_symbol, quantity),
                )
                connection.execute(
                    """
                    INSERT INTO share_grants (
                        grant_id, idempotency_key, actor_investor_id,
                        target_investor_id, company_symbol, quantity
                    ) VALUES (?, ?, ?, ?, ?, ?)
                    """,
                    (uuid4().hex, idempotency_key, actor_id, investor_id, normalized_symbol, quantity),
                )
                position = self._position_on(connection, investor_id, normalized_symbol)
                connection.commit()
                return position
            except Exception:
                connection.rollback()
                raise

    def place_order(
        self,
        investor_id: str,
        symbol: str,
        side: OrderSide,
        limit_price_cents: int,
        quantity: int,
        idempotency_key: str,
        *,
        expires_in_hours: int = 24,
    ) -> dict[str, object]:
        self._validate_key(idempotency_key)
        self._validate_quantity(quantity)
        if isinstance(limit_price_cents, bool) or not isinstance(limit_price_cents, int):
            raise ValueError("Limit price must be an integer number of cents")
        if not 0 < limit_price_cents <= MAX_LIMIT_PRICE_CENTS:
            raise ValueError("Limit price is outside the supported range")
        if side not in ("buy", "sell"):
            raise ValueError("Order side must be buy or sell")
        if not 1 <= expires_in_hours <= 168:
            raise ValueError("Order expiration must be between 1 and 168 hours")

        normalized_symbol = symbol.strip().upper()
        now = datetime.now(timezone.utc)
        now_text = now.isoformat(timespec="microseconds")
        expires_text = (now + timedelta(hours=expires_in_hours)).isoformat(timespec="microseconds")
        with closing(connect(self.database_path)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                self._expire_open_orders_on(connection, now_text)
                existing = connection.execute(
                    "SELECT * FROM orders WHERE investor_id = ? AND idempotency_key = ?",
                    (investor_id, idempotency_key),
                ).fetchone()
                if existing:
                    requested = (normalized_symbol, side, limit_price_cents, quantity)
                    stored = (
                        existing["company_symbol"], existing["side"],
                        existing["limit_price_cents"], existing["quantity"],
                    )
                    if stored != requested:
                        raise IdempotencyConflict("Order key was used with different details")
                    connection.commit()
                    return dict(existing)

                investor = self._investor_on(connection, investor_id)
                self._require_verified(investor)
                company = connection.execute(
                    "SELECT symbol FROM companies WHERE symbol = ?", (normalized_symbol,)
                ).fetchone()
                if company is None:
                    raise KeyError("Company not found")

                order_id = uuid4().hex
                cash_reservation_id = None
                if side == "buy":
                    cash_reservation_id = self.ledger.reserve_in_transaction(
                        connection,
                        f"investor:{investor_id}:USD",
                        limit_price_cents * quantity,
                        f"order-cash:{investor_id}:{idempotency_key}",
                    )
                else:
                    position = connection.execute(
                        "SELECT total_shares, reserved_shares FROM share_positions WHERE investor_id = ? AND company_symbol = ?",
                        (investor_id, normalized_symbol),
                    ).fetchone()
                    if position is None or quantity > position["total_shares"] - position["reserved_shares"]:
                        raise InsufficientShares("Order exceeds available share inventory")
                    connection.execute(
                        "UPDATE share_positions SET reserved_shares = reserved_shares + ? WHERE investor_id = ? AND company_symbol = ?",
                        (quantity, investor_id, normalized_symbol),
                    )

                connection.execute(
                    """
                    INSERT INTO orders (
                        order_id, investor_id, company_symbol, side,
                        limit_price_cents, quantity, remaining_quantity, status,
                        idempotency_key, cash_reservation_id, created_at, expires_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, 'open', ?, ?, ?, ?)
                    """,
                    (
                        order_id, investor_id, normalized_symbol, side,
                        limit_price_cents, quantity, quantity, idempotency_key,
                        cash_reservation_id, now_text, expires_text,
                    ),
                )
                self._match_order_on(connection, order_id, now_text)
                result = connection.execute(
                    "SELECT * FROM orders WHERE order_id = ?", (order_id,)
                ).fetchone()
                connection.commit()
                return dict(result)
            except Exception:
                connection.rollback()
                raise

    def cancel_order(self, investor_id: str, order_id: str) -> dict[str, object]:
        with closing(connect(self.database_path)) as connection:
            connection.execute("BEGIN IMMEDIATE")
            try:
                order = connection.execute(
                    "SELECT * FROM orders WHERE order_id = ?", (order_id,)
                ).fetchone()
                if order is None or order["investor_id"] != investor_id:
                    raise OrderNotFound("Order not found")
                if order["status"] in OPEN_STATUSES:
                    self._release_order_holds_on(connection, order)
                    connection.execute(
                        "UPDATE orders SET status = 'cancelled' WHERE order_id = ?",
                        (order_id,),
                    )
                result = connection.execute(
                    "SELECT * FROM orders WHERE order_id = ?", (order_id,)
                ).fetchone()
                connection.commit()
                return dict(result)
            except Exception:
                connection.rollback()
                raise

    def get_order(self, order_id: str) -> dict[str, object]:
        with closing(connect(self.database_path)) as connection:
            row = connection.execute(
                "SELECT * FROM orders WHERE order_id = ?", (order_id,)
            ).fetchone()
        if row is None:
            raise OrderNotFound("Order not found")
        return dict(row)

    def list_orders(self, investor_id: str, *, limit: int = 50, offset: int = 0) -> list[dict[str, object]]:
        with closing(connect(self.database_path)) as connection:
            rows = connection.execute(
                "SELECT * FROM orders WHERE investor_id = ? ORDER BY sequence_id DESC LIMIT ? OFFSET ?",
                (investor_id, limit, offset),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_positions(self, investor_id: str) -> list[dict[str, object]]:
        with closing(connect(self.database_path)) as connection:
            rows = connection.execute(
                """
                SELECT p.company_symbol, c.name AS company_name, p.total_shares,
                       p.reserved_shares, p.total_shares - p.reserved_shares AS available_shares
                FROM share_positions p
                JOIN companies c ON c.symbol = p.company_symbol
                WHERE p.investor_id = ? AND p.total_shares > 0
                ORDER BY c.name COLLATE NOCASE
                """,
                (investor_id,),
            ).fetchall()
        return [dict(row) for row in rows]

    def list_trades(self, investor_id: str, order_id: str) -> list[dict[str, object]]:
        with closing(connect(self.database_path)) as connection:
            order = connection.execute(
                "SELECT investor_id FROM orders WHERE order_id = ?", (order_id,)
            ).fetchone()
            if order is None or order["investor_id"] != investor_id:
                raise OrderNotFound("Order not found")
            rows = connection.execute(
                """
                  SELECT trade_id, buy_order_id, sell_order_id, buyer_id, seller_id,
                      company_symbol, quantity, price_cents, settlement_status, settled_at, created_at
                FROM trades
                WHERE buy_order_id = ? OR sell_order_id = ?
                ORDER BY trade_sequence
                """,
                (order_id, order_id),
            ).fetchall()
        return [dict(row) for row in rows]

    def _match_order_on(
        self, connection: sqlite3.Connection, incoming_order_id: str, now_text: str
    ) -> None:
        incoming = connection.execute(
            "SELECT * FROM orders WHERE order_id = ?", (incoming_order_id,)
        ).fetchone()
        if incoming is None:
            return
        if incoming["side"] == "buy":
            opposite_side = "sell"
            price_operator = "<="
            ordering = "limit_price_cents ASC, sequence_id ASC"
        else:
            opposite_side = "buy"
            price_operator = ">="
            ordering = "limit_price_cents DESC, sequence_id ASC"

        candidates = connection.execute(
            f"""
            SELECT * FROM orders
            WHERE company_symbol = ? AND side = ? AND status IN ('open', 'partially_filled')
              AND limit_price_cents {price_operator} ? AND investor_id != ?
              AND expires_at > ?
            ORDER BY {ordering}
            """,
            (
                incoming["company_symbol"], opposite_side,
                incoming["limit_price_cents"], incoming["investor_id"], now_text,
            ),
        ).fetchall()

        for resting in candidates:
            incoming = connection.execute(
                "SELECT * FROM orders WHERE order_id = ?", (incoming_order_id,)
            ).fetchone()
            if incoming["remaining_quantity"] == 0:
                break
            if incoming["status"] not in OPEN_STATUSES:
                break
            quantity = min(incoming["remaining_quantity"], resting["remaining_quantity"])
            if quantity <= 0:
                continue
            buy_order = incoming if incoming["side"] == "buy" else resting
            sell_order = resting if incoming["side"] == "buy" else incoming
            execution_price = resting["limit_price_cents"]
            transaction_amount = execution_price * quantity
            trade_id = uuid4().hex
            transaction_idempotency_key = f"order-trade:{trade_id}"

            new_buy_remaining = buy_order["remaining_quantity"] - quantity
            self.ledger.resize_reservation_in_transaction(
                connection,
                buy_order["cash_reservation_id"],
                buy_order["limit_price_cents"] * new_buy_remaining,
            )
            buy_wallet = f"investor:{buy_order['investor_id']}:USD"
            ledger_transaction_id = self.ledger.post_transaction_in_transaction(
                connection,
                transaction_idempotency_key,
                f"Simulated {buy_order['company_symbol']} trade",
                [
                    JournalEntry(buy_wallet, "debit", transaction_amount),
                    JournalEntry("settlement-clearing", "credit", transaction_amount),
                ],
            )
            if new_buy_remaining == 0:
                connection.execute(
                    "UPDATE fund_reservations SET consumption_transaction_id = ? WHERE reservation_id = ?",
                    (ledger_transaction_id, buy_order["cash_reservation_id"]),
                )

            self._update_remaining_on(connection, buy_order, new_buy_remaining)
            self._update_remaining_on(
                connection, sell_order, sell_order["remaining_quantity"] - quantity
            )
            connection.execute(
                """
                INSERT INTO trades (
                    trade_id, idempotency_key, buy_order_id, sell_order_id,
                    buyer_id, seller_id, company_symbol, quantity, price_cents,
                    ledger_transaction_id, settlement_status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    trade_id, transaction_idempotency_key, buy_order["order_id"],
                    sell_order["order_id"], buy_order["investor_id"],
                    sell_order["investor_id"], buy_order["company_symbol"],
                    quantity, execution_price, ledger_transaction_id, now_text,
                ),
            )
            connection.execute(
                "INSERT INTO settlement_jobs (trade_id, state, next_attempt_at) VALUES (?, 'pending', ?)",
                (trade_id, now_text),
            )

    def _expire_open_orders_on(self, connection: sqlite3.Connection, now_text: str) -> None:
        expired = connection.execute(
            "SELECT * FROM orders WHERE status IN ('open', 'partially_filled') AND expires_at <= ?",
            (now_text,),
        ).fetchall()
        for order in expired:
            self._release_order_holds_on(connection, order)
            connection.execute(
                "UPDATE orders SET status = 'expired' WHERE order_id = ?",
                (order["order_id"],),
            )

    def _release_order_holds_on(
        self, connection: sqlite3.Connection, order: sqlite3.Row
    ) -> None:
        if order["side"] == "buy":
            self.ledger.release_reservation_in_transaction(
                connection, order["cash_reservation_id"]
            )
            return
        connection.execute(
            """
            UPDATE share_positions
            SET reserved_shares = reserved_shares - ?
            WHERE investor_id = ? AND company_symbol = ? AND reserved_shares >= ?
            """,
            (
                order["remaining_quantity"], order["investor_id"],
                order["company_symbol"], order["remaining_quantity"],
            ),
        )

    @staticmethod
    def _update_remaining_on(
        connection: sqlite3.Connection, order: sqlite3.Row, remaining: int
    ) -> None:
        status = "filled" if remaining == 0 else "partially_filled"
        connection.execute(
            "UPDATE orders SET remaining_quantity = ?, status = ? WHERE order_id = ?",
            (remaining, status, order["order_id"]),
        )

    @staticmethod
    def _transfer_shares_on(
        connection: sqlite3.Connection,
        seller_id: str,
        buyer_id: str,
        symbol: str,
        quantity: int,
    ) -> None:
        cursor = connection.execute(
            """
            UPDATE share_positions
            SET total_shares = total_shares - ?, reserved_shares = reserved_shares - ?
            WHERE investor_id = ? AND company_symbol = ?
              AND total_shares >= ? AND reserved_shares >= ?
            """,
            (quantity, quantity, seller_id, symbol, quantity, quantity),
        )
        if cursor.rowcount != 1:
            raise InsufficientShares("Seller no longer has the reserved shares")
        connection.execute(
            """
            INSERT INTO share_positions (investor_id, company_symbol, total_shares)
            VALUES (?, ?, ?)
            ON CONFLICT(investor_id, company_symbol)
            DO UPDATE SET total_shares = total_shares + excluded.total_shares
            """,
            (buyer_id, symbol, quantity),
        )

    @staticmethod
    def _require_verified(investor: sqlite3.Row) -> None:
        if (
            investor["role"] != "investor"
            or investor["kyc_status"] != "approved"
            or investor["accreditation_status"] != "approved"
        ):
            raise InvestorNotVerified("Both simulated verification checks must be approved")

    @staticmethod
    def _investor_on(connection: sqlite3.Connection, investor_id: str) -> sqlite3.Row:
        investor = connection.execute(
            "SELECT * FROM investors WHERE investor_id = ?", (investor_id,)
        ).fetchone()
        if investor is None:
            raise InvestorNotFound("Investor account not found")
        return investor

    @staticmethod
    def _position_on(
        connection: sqlite3.Connection, investor_id: str, symbol: str
    ) -> dict[str, int | str]:
        row = connection.execute(
            """
            SELECT p.investor_id, p.company_symbol, p.total_shares,
                   p.reserved_shares, p.total_shares - p.reserved_shares AS available_shares
            FROM share_positions p
            WHERE p.investor_id = ? AND p.company_symbol = ?
            """,
            (investor_id, symbol),
        ).fetchone()
        if row is None:
            raise KeyError("Share position not found")
        return dict(row)

    @staticmethod
    def _validate_quantity(quantity: int) -> None:
        if isinstance(quantity, bool) or not isinstance(quantity, int) or not 0 < quantity <= MAX_ORDER_QUANTITY:
            raise ValueError("Quantity must be a positive integer within the supported range")

    @staticmethod
    def _validate_key(idempotency_key: str) -> None:
        if not idempotency_key.strip() or len(idempotency_key) > 120:
            raise ValueError("A valid idempotency key is required")