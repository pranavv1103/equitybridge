from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.database import connect, initialize_database
from app.identity import IdentityService
from app.ledger import InsufficientFunds, JournalEntry, LedgerService
from app.settlement import SettlementService
from app.trading import IdempotencyConflict, InsufficientShares, InvestorNotVerified, OrderService


@pytest.fixture
def api_client(tmp_path, monkeypatch):
    database_path = tmp_path / "trading-api.sqlite3"
    initialize_database(database_path)
    identity = IdentityService(
        database_path,
        signing_secret=b"trading-api-test-secret-that-is-long-enough",
        admin_emails={"operations@example.test"},
    )
    ledger = LedgerService(database_path)
    order_service = OrderService(database_path, ledger)
    settlement_service = SettlementService(database_path, ledger)
    settlement_service = SettlementService(database_path, ledger)
    monkeypatch.setattr(main, "DATABASE_PATH", database_path)
    monkeypatch.setattr(main, "identity_service", identity)
    monkeypatch.setattr(main, "ledger_service", ledger)
    monkeypatch.setattr(main, "order_service", order_service)
    monkeypatch.setattr(main, "settlement_service", settlement_service)
    monkeypatch.setattr(main, "settlement_service", settlement_service)
    with TestClient(main.app) as client:
        yield client


def setup_market(tmp_path):
    database_path = tmp_path / "trading.sqlite3"
    initialize_database(database_path)
    identity = IdentityService(
        database_path,
        signing_secret=b"trading-test-signing-secret-long-enough",
        admin_emails={"operations@example.test"},
    )
    admin, _ = identity.register("operations@example.test", "OperationsPassword2026!")
    buyer, _ = identity.register("buyer@example.test", "BuyerPassword2026Long!")
    sellers = [
        identity.register(f"seller-{index}@example.test", f"SellerPassword2026{index}!")[0]
        for index in range(1, 4)
    ]
    for investor in [buyer, *sellers]:
        identity.request_verification(investor.id)
        identity.review_verification(
            actor_id=admin.id,
            target_id=investor.id,
            kyc_status="approved",
            accreditation_status="approved",
        )

    ledger = LedgerService(database_path)
    buyer_wallet = f"investor:{buyer.id}:USD"
    ledger.create_account("platform-cash", "Platform cash", normal_balance="debit", allow_overdraft=True)
    ledger.create_account(buyer_wallet, "Buyer wallet", normal_balance="credit")
    ledger.post_transaction(
        "opening-buyer-funds",
        "Synthetic opening funds",
        [JournalEntry("platform-cash", "debit", 100_000), JournalEntry(buyer_wallet, "credit", 100_000)],
    )
    for seller in sellers:
        ledger.create_account(f"investor:{seller.id}:USD", "Seller wallet", normal_balance="credit")

    service = OrderService(database_path, ledger)
    for seller in sellers:
        service.grant_shares(admin.id, seller.id, "NSTAR", 10, f"grant-{seller.id}")
    return service, ledger, buyer, sellers


def test_matching_uses_price_then_time_priority(tmp_path) -> None:
    service, _, buyer, sellers = setup_market(tmp_path)
    first_at_nine = service.place_order(sellers[0].id, "NSTAR", "sell", 900, 2, "ask-one")
    best_price_first = service.place_order(sellers[1].id, "NSTAR", "sell", 800, 2, "ask-two")
    best_price_second = service.place_order(sellers[2].id, "NSTAR", "sell", 800, 2, "ask-three")
    buy_order = service.place_order(buyer.id, "NSTAR", "buy", 1_000, 5, "bid-one")

    trades = service.list_trades(buyer.id, buy_order["order_id"])

    assert [trade["price_cents"] for trade in trades] == [800, 800, 900]
    assert [trade["seller_id"] for trade in trades] == [sellers[1].id, sellers[2].id, sellers[0].id]
    assert service.get_order(first_at_nine["order_id"])["remaining_quantity"] == 1
    assert service.get_order(best_price_first["order_id"])["status"] == "filled"
    assert service.get_order(best_price_second["order_id"])["status"] == "filled"
    assert buy_order["status"] == "filled"


def test_partial_fill_and_cancel_release_only_unfilled_cash_hold(tmp_path) -> None:
    service, ledger, buyer, sellers = setup_market(tmp_path)
    service.place_order(sellers[0].id, "NSTAR", "sell", 500, 2, "partial-ask")
    buy_order = service.place_order(buyer.id, "NSTAR", "buy", 700, 5, "partial-bid")
    wallet = f"investor:{buyer.id}:USD"

    assert buy_order["status"] == "partially_filled"
    assert buy_order["remaining_quantity"] == 3
    assert ledger.available_cents(wallet) == 96_900
    assert service.cancel_order(buyer.id, buy_order["order_id"])["status"] == "cancelled"
    assert ledger.available_cents(wallet) == 99_000


def test_order_idempotency_replays_and_conflicting_reuse_is_rejected(tmp_path) -> None:
    service, _, _, sellers = setup_market(tmp_path)
    first = service.place_order(sellers[0].id, "NSTAR", "sell", 1_000, 2, "same-order")
    replay = service.place_order(sellers[0].id, "NSTAR", "sell", 1_000, 2, "same-order")

    assert replay["order_id"] == first["order_id"]
    with pytest.raises(IdempotencyConflict):
        service.place_order(sellers[0].id, "NSTAR", "sell", 1_100, 2, "same-order")


def test_concurrent_orders_cannot_reserve_more_shares_than_owned(tmp_path) -> None:
    service, _, _, sellers = setup_market(tmp_path)
    seller = sellers[0]

    def try_order(index: int) -> bool:
        try:
            service.place_order(seller.id, "NSTAR", "sell", 1_000, 1, f"sell-{index}")
            return True
        except InsufficientShares:
            return False

    with ThreadPoolExecutor(max_workers=20) as executor:
        results = list(executor.map(try_order, range(20)))

    assert sum(results) == 10
    position = service.list_positions(seller.id)[0]
    assert position["available_shares"] == 0
    assert position["reserved_shares"] == 10


def test_http_order_flow_funds_matches_and_transfers_positions(api_client: TestClient) -> None:
    admin = api_client.post(
        "/api/auth/register",
        json={"email": "operations@example.test", "password": "OperationsPassword2026!"},
    ).json()
    buyer = api_client.post(
        "/api/auth/register",
        json={"email": "buyer@example.test", "password": "BuyerPassword2026Long!"},
    ).json()
    seller = api_client.post(
        "/api/auth/register",
        json={"email": "seller@example.test", "password": "SellerPassword2026Long!"},
    ).json()
    admin_headers = {"Authorization": f"Bearer {admin['access_token']}"}
    buyer_headers = {"Authorization": f"Bearer {buyer['access_token']}"}
    seller_headers = {"Authorization": f"Bearer {seller['access_token']}"}

    for investor in (buyer, seller):
        api_client.post(
            "/api/auth/verification",
            headers={"Authorization": f"Bearer {investor['access_token']}"},
        )
        reviewed = api_client.post(
            f"/api/admin/investors/{investor['investor']['id']}/review",
            headers=admin_headers,
            json={"kyc_status": "approved", "accreditation_status": "approved"},
        )
        assert reviewed.status_code == 200

    funding = api_client.post(
        f"/api/admin/investors/{buyer['investor']['id']}/funds",
        headers={**admin_headers, "Idempotency-Key": "fund-buyer"},
        json={"amount_cents": 10_000},
    )
    api_client.post(
        f"/api/admin/investors/{seller['investor']['id']}/funds",
        headers={**admin_headers, "Idempotency-Key": "fund-seller"},
        json={"amount_cents": 100},
    )
    grant = api_client.post(
        f"/api/admin/investors/{seller['investor']['id']}/positions",
        headers={**admin_headers, "Idempotency-Key": "grant-seller"},
        json={"symbol": "NSTAR", "quantity": 3},
    )
    ask = api_client.post(
        "/api/orders",
        headers={**seller_headers, "Idempotency-Key": "seller-ask"},
        json={"symbol": "NSTAR", "side": "sell", "limit_price_cents": 500, "quantity": 2},
    )
    bid = api_client.post(
        "/api/orders",
        headers={**buyer_headers, "Idempotency-Key": "buyer-bid"},
        json={"symbol": "NSTAR", "side": "buy", "limit_price_cents": 600, "quantity": 1},
    )

    assert funding.status_code == 200
    assert funding.json()["available_cents"] == 10_000
    assert grant.status_code == 200
    assert ask.status_code == 201
    assert bid.status_code == 201
    assert bid.json()["status"] == "filled"
    assert bid.json()["remaining_quantity"] == 0
    trades = api_client.get(
        f"/api/orders/{bid.json()['order_id']}/trades", headers=buyer_headers
    ).json()["items"]
    assert trades[0]["settlement_status"] == "pending"
    denied = api_client.get("/api/admin/settlements", headers=buyer_headers)
    settlement_run = api_client.post(
        "/api/admin/settlements/process", headers=admin_headers
    )
    reconciliation = api_client.get(
        "/api/admin/reconciliation", headers=admin_headers
    )
    positions = api_client.get("/api/portfolio/positions", headers=buyer_headers).json()["items"]
    balance = api_client.get("/api/portfolio/balance", headers=buyer_headers).json()
    assert denied.status_code == 403
    assert settlement_run.status_code == 200
    assert settlement_run.json()["items"][0]["state"] == "settled"
    assert reconciliation.status_code == 200
    assert reconciliation.json()["balanced"] is True
    assert trades[0]["price_cents"] == 500
    assert positions[0]["total_shares"] == 1
    assert balance["available_cents"] == 9_500


def test_expired_sell_order_releases_shares_before_matching(tmp_path) -> None:
    service, _, buyer, sellers = setup_market(tmp_path)
    seller = sellers[0]
    sell_order = service.place_order(seller.id, "NSTAR", "sell", 500, 2, "expiring-ask")
    with closing(connect(service.database_path)) as connection:
        with connection:
            connection.execute(
                "UPDATE orders SET expires_at = ? WHERE order_id = ?",
                ("2000-01-01T00:00:00+00:00", sell_order["order_id"]),
            )

    buy_order = service.place_order(buyer.id, "NSTAR", "buy", 600, 1, "after-expiry-bid")

    assert service.get_order(sell_order["order_id"])["status"] == "expired"
    assert buy_order["status"] == "open"
    assert service.list_positions(seller.id)[0]["reserved_shares"] == 0


def test_unverified_investor_cannot_open_an_order(tmp_path) -> None:
    service, _, _, _ = setup_market(tmp_path)
    identity = IdentityService(
        service.database_path,
        signing_secret=b"another-test-secret-that-is-long-enough",
    )
    unverified, _ = identity.register("new-investor@example.test", "NewInvestorPassword2026!")

    with pytest.raises(InvestorNotVerified):
        service.place_order(unverified.id, "NSTAR", "buy", 500, 1, "unverified-order")


def test_insufficient_buying_power_does_not_create_an_order(tmp_path) -> None:
    service, _, buyer, _ = setup_market(tmp_path)

    with pytest.raises(InsufficientFunds):
        service.place_order(buyer.id, "NSTAR", "buy", 1_000, 101, "too-large-bid")

    assert service.list_orders(buyer.id) == []


def test_trade_settlement_is_pending_and_redelivery_transfers_once(tmp_path) -> None:
    service, ledger, buyer, sellers = setup_market(tmp_path)
    seller = sellers[0]
    settlements = SettlementService(service.database_path, ledger)
    service.place_order(seller.id, "NSTAR", "sell", 500, 1, "settle-ask")
    buy_order = service.place_order(buyer.id, "NSTAR", "buy", 600, 1, "settle-bid")
    trade = service.list_trades(buyer.id, buy_order["order_id"])[0]

    assert trade["settlement_status"] == "pending"
    assert service.list_positions(buyer.id) == []
    assert ledger.balance_cents("settlement-clearing") == 500
    assert ledger.balance_cents(f"investor:{seller.id}:USD") == 0

    first = settlements.settle_trade(trade["trade_id"])
    replay = settlements.settle_trade(trade["trade_id"])

    assert first["state"] == "settled"
    assert replay["state"] == "settled"
    assert service.list_positions(buyer.id)[0]["total_shares"] == 1
    assert ledger.balance_cents(f"investor:{seller.id}:USD") == 500
    assert ledger.balance_cents("settlement-clearing") == 0


def test_failed_settlement_retries_without_partial_transfer_and_reconciles(tmp_path) -> None:
    service, ledger, buyer, sellers = setup_market(tmp_path)
    seller = sellers[0]
    settlement = SettlementService(service.database_path, ledger, retry_base_seconds=2)
    service.place_order(seller.id, "NSTAR", "sell", 500, 1, "retry-ask")
    buy_order = service.place_order(buyer.id, "NSTAR", "buy", 600, 1, "retry-bid")
    trade = service.list_trades(buyer.id, buy_order["order_id"])[0]
    now = datetime.now(timezone.utc)

    failed = settlement.settle_trade(trade["trade_id"], fail_before_commit=True, now=now)

    assert failed["state"] == "retry"
    assert failed["attempt_count"] == 1
    assert ledger.balance_cents("settlement-clearing") == 500
    assert ledger.balance_cents(f"investor:{seller.id}:USD") == 0
    assert service.list_positions(buyer.id) == []
    assert service.list_positions(seller.id)[0]["reserved_shares"] == 1

    results = settlement.process_pending(now=now + timedelta(seconds=3))
    replay = settlement.process_pending(now=now + timedelta(seconds=4))
    reconciliation = settlement.reconcile()

    assert results[0]["state"] == "settled"
    assert replay == []
    assert ledger.balance_cents(f"investor:{seller.id}:USD") == 500
    assert service.list_positions(buyer.id)[0]["total_shares"] == 1
    assert reconciliation["balanced"] is True


def test_settlement_dead_letter_can_be_manually_requeued(tmp_path) -> None:
    service, ledger, buyer, sellers = setup_market(tmp_path)
    settlement = SettlementService(
        service.database_path, ledger, max_attempts=2, retry_base_seconds=1
    )
    service.place_order(sellers[0].id, "NSTAR", "sell", 500, 1, "dead-letter-ask")
    buy_order = service.place_order(buyer.id, "NSTAR", "buy", 500, 1, "dead-letter-bid")
    trade = service.list_trades(buyer.id, buy_order["order_id"])[0]
    now = datetime.now(timezone.utc)

    settlement.settle_trade(trade["trade_id"], fail_before_commit=True, now=now)
    failed_again = settlement.settle_trade(
        trade["trade_id"], fail_before_commit=True, now=now + timedelta(seconds=2)
    )
    assert failed_again["state"] == "dead_letter"
    assert failed_again["attempt_count"] == 2

    requeued = settlement.retry_dead_letter(trade["trade_id"], now=now + timedelta(seconds=3))
    settled = settlement.settle_trade(trade["trade_id"], now=now + timedelta(seconds=3))

    assert requeued["state"] == "retry"
    assert settled["state"] == "settled"


def test_concurrent_settlement_redelivery_transfers_cash_and_shares_once(tmp_path) -> None:
    service, ledger, buyer, sellers = setup_market(tmp_path)
    seller = sellers[0]
    settlement = SettlementService(service.database_path, ledger)
    service.place_order(seller.id, "NSTAR", "sell", 500, 1, "concurrent-settle-ask")
    buy_order = service.place_order(
        buyer.id, "NSTAR", "buy", 500, 1, "concurrent-settle-bid"
    )
    trade = service.list_trades(buyer.id, buy_order["order_id"])[0]

    with ThreadPoolExecutor(max_workers=10) as executor:
        results = list(executor.map(lambda _: settlement.settle_trade(trade["trade_id"]), range(10)))

    assert all(result["state"] == "settled" for result in results)
    assert ledger.balance_cents(f"investor:{seller.id}:USD") == 500
    assert ledger.balance_cents("settlement-clearing") == 0
    assert service.list_positions(buyer.id)[0]["total_shares"] == 1