from concurrent.futures import ThreadPoolExecutor
from contextlib import closing

import pytest

from app.ledger import (
    IdempotencyConflict,
    InsufficientFunds,
    InvalidReservationState,
    JournalEntry,
    LedgerService,
    UnbalancedTransaction,
)
from app.database import connect


def funded_ledger(tmp_path) -> LedgerService:
    ledger = LedgerService(tmp_path / "ledger.sqlite3")
    ledger.create_account("investor-1", "Investor wallet", normal_balance="credit")
    ledger.create_account(
        "platform-cash", "Platform cash", normal_balance="debit", allow_overdraft=True
    )
    ledger.post_transaction(
        "opening-funds",
        "Synthetic opening funds",
        [
            JournalEntry("platform-cash", "debit", 10_000),
            JournalEntry("investor-1", "credit", 10_000),
        ],
    )
    return ledger


def test_posted_journal_is_balanced_and_idempotent(tmp_path) -> None:
    ledger = funded_ledger(tmp_path)
    entries = [
        JournalEntry("investor-1", "debit", 1_250),
        JournalEntry("platform-cash", "credit", 1_250),
    ]

    first_id = ledger.post_transaction("trade-1", "Simulated trade", entries)
    replay_id = ledger.post_transaction("trade-1", "Simulated trade", entries)

    assert replay_id == first_id
    assert ledger.balance_cents("investor-1") == 8_750


def test_transaction_scoped_posting_rolls_back_with_caller_transaction(tmp_path) -> None:
    ledger = funded_ledger(tmp_path)
    entries = [
        JournalEntry("investor-1", "debit", 1_000),
        JournalEntry("platform-cash", "credit", 1_000),
    ]

    with closing(connect(ledger.database_path)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        ledger.post_transaction_in_transaction(
            connection, "caller-rollback", "Caller-owned transaction", entries
        )
        connection.rollback()

    assert ledger.balance_cents("investor-1") == 10_000


def test_transaction_scoped_reservation_rolls_back_with_caller_transaction(tmp_path) -> None:
    ledger = funded_ledger(tmp_path)

    with closing(connect(ledger.database_path)) as connection:
        connection.execute("BEGIN IMMEDIATE")
        ledger.reserve_in_transaction(
            connection, "investor-1", 2_500, "caller-reservation"
        )
        connection.rollback()

    assert ledger.available_cents("investor-1") == 10_000


def test_idempotency_key_cannot_be_reused_for_different_entries(tmp_path) -> None:
    ledger = funded_ledger(tmp_path)
    ledger.create_account("other", "Other account", normal_balance="credit")
    ledger.post_transaction(
        "same-key",
        "First transaction",
        [
            JournalEntry("platform-cash", "debit", 100),
            JournalEntry("investor-1", "credit", 100),
        ],
    )

    with pytest.raises(IdempotencyConflict):
        ledger.post_transaction(
            "same-key",
            "Different transaction",
            [
                JournalEntry("platform-cash", "debit", 100),
                JournalEntry("other", "credit", 100),
            ],
        )


def test_unbalanced_or_nonpositive_transactions_are_rejected(tmp_path) -> None:
    ledger = funded_ledger(tmp_path)

    with pytest.raises(UnbalancedTransaction):
        ledger.post_transaction(
            "unbalanced",
            "Invalid transaction",
            [
                JournalEntry("platform-cash", "debit", 101),
                JournalEntry("investor-1", "credit", 100),
            ],
        )

    with pytest.raises(ValueError):
        ledger.post_transaction(
            "zero",
            "Invalid amount",
            [
                JournalEntry("platform-cash", "debit", 0),
                JournalEntry("investor-1", "credit", 0),
            ],
        )


def test_reservations_reduce_available_balance_and_release_idempotently(tmp_path) -> None:
    ledger = funded_ledger(tmp_path)

    reservation_id = ledger.reserve("investor-1", 4_000, "order-1")
    replay_id = ledger.reserve("investor-1", 4_000, "order-1")

    assert replay_id == reservation_id
    assert ledger.balance_cents("investor-1") == 10_000
    assert ledger.available_cents("investor-1") == 6_000
    assert ledger.release_reservation(reservation_id) == "released"
    assert ledger.release_reservation(reservation_id) == "released"
    assert ledger.available_cents("investor-1") == 10_000


def test_reservation_cannot_exceed_available_balance(tmp_path) -> None:
    ledger = funded_ledger(tmp_path)
    ledger.reserve("investor-1", 7_000, "order-a")

    with pytest.raises(InsufficientFunds):
        ledger.reserve("investor-1", 3_001, "order-b")


def test_journal_cannot_spend_funds_held_by_an_active_reservation(tmp_path) -> None:
    ledger = funded_ledger(tmp_path)
    ledger.reserve("investor-1", 9_000, "order-held")

    with pytest.raises(InsufficientFunds):
        ledger.post_transaction(
            "unreserved-spend",
            "Attempted spend against held funds",
            [
                JournalEntry("investor-1", "debit", 2_000),
                JournalEntry("platform-cash", "credit", 2_000),
            ],
        )

    assert ledger.balance_cents("investor-1") == 10_000
    assert ledger.available_cents("investor-1") == 1_000


def test_reservation_key_cannot_be_reused_for_a_different_amount(tmp_path) -> None:
    ledger = funded_ledger(tmp_path)
    ledger.reserve("investor-1", 1_000, "same-order-key")

    with pytest.raises(IdempotencyConflict):
        ledger.reserve("investor-1", 2_000, "same-order-key")


def test_capture_reservation_posts_once_and_closes_the_hold(tmp_path) -> None:
    ledger = funded_ledger(tmp_path)
    reservation_id = ledger.reserve("investor-1", 4_000, "order-to-capture")

    transaction_id = ledger.consume_reservation(
        reservation_id,
        "capture-order-to-capture",
        "platform-cash",
        "Simulated order fill",
    )
    replay_id = ledger.consume_reservation(
        reservation_id,
        "capture-order-to-capture",
        "platform-cash",
        "Simulated order fill",
    )

    assert replay_id == transaction_id
    assert ledger.balance_cents("investor-1") == 6_000
    assert ledger.available_cents("investor-1") == 6_000
    assert ledger.balance_cents("platform-cash") == 6_000
    with pytest.raises(InvalidReservationState):
        ledger.release_reservation(reservation_id)


def test_concurrent_reservations_cannot_oversubscribe_account(tmp_path) -> None:
    ledger = funded_ledger(tmp_path)

    def try_reserve(index: int) -> bool:
        try:
            ledger.reserve("investor-1", 1_000, f"concurrent-{index}")
            return True
        except InsufficientFunds:
            return False

    with ThreadPoolExecutor(max_workers=20) as executor:
        results = list(executor.map(try_reserve, range(20)))

    assert sum(results) == 10
    assert ledger.available_cents("investor-1") == 0