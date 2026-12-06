from fastapi.testclient import TestClient

from app.main import app


def test_company_catalog_is_seeded_and_paginated() -> None:
    with TestClient(app) as client:
        response = client.get("/api/companies", params={"limit": 2, "offset": 1})

    assert response.status_code == 200
    payload = response.json()
    assert payload["total"] == 8
    assert len(payload["items"]) == 2
    assert payload["limit"] == 2
    assert payload["offset"] == 1


def test_search_and_sector_filters_can_be_combined() -> None:
    with TestClient(app) as client:
        response = client.get(
            "/api/companies",
            params={"search": "terra", "sector": "Climate technology"},
        )

    assert response.status_code == 200
    assert [company["symbol"] for company in response.json()["items"]] == ["TFLX"]


def test_catalog_sort_is_stable_and_uses_integer_cents() -> None:
    with TestClient(app) as client:
        response = client.get("/api/companies", params={"sort": "price_asc"})

    assert response.status_code == 200
    prices = [item["share_price_cents"] for item in response.json()["items"]]
    assert prices == sorted(prices)
    assert all(isinstance(price, int) for price in prices)


def test_company_detail_returns_404_for_unknown_symbol() -> None:
    with TestClient(app) as client:
        response = client.get("/api/companies/NOPE")

    assert response.status_code == 404


def test_health_endpoint() -> None:
    with TestClient(app) as client:
        response = client.get("/api/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


def test_cors_allows_alternate_local_frontend_port() -> None:
    with TestClient(app) as client:
        response = client.get(
            "/api/companies",
            headers={"Origin": "http://localhost:3001"},
        )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://localhost:3001"


def test_cors_preflight_allows_idempotent_order_requests() -> None:
    with TestClient(app) as client:
        response = client.options(
            "/api/orders",
            headers={
                "Origin": "http://localhost:3001",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type,idempotency-key",
            },
        )

    assert response.status_code == 200
    allowed_headers = response.headers["access-control-allow-headers"].lower()
    assert "idempotency-key" in allowed_headers
    assert "authorization" in allowed_headers