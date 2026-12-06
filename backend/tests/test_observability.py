import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

import app.main as main
from app.main import app


def test_readiness_checks_database_connectivity() -> None:
    with TestClient(app) as client:
        response = client.get("/api/health/ready")

    assert response.status_code == 200
    assert response.json() == {"status": "ready", "database": "ok"}


def test_readiness_rejects_uninitialized_database(tmp_path, monkeypatch) -> None:
    monkeypatch.setattr(main, "DATABASE_PATH", tmp_path / "empty.sqlite3")

    with pytest.raises(HTTPException) as error:
        main.readiness()

    assert error.value.status_code == 503


def test_api_responses_include_security_headers() -> None:
    with TestClient(app) as client:
        response = client.get("/api/health")

    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "strict-origin-when-cross-origin"


def test_metrics_endpoint_reports_http_requests() -> None:
    with TestClient(app) as client:
        client.get("/api/health")
        response = client.get("/api/metrics")

    assert response.status_code == 200
    assert "equitybridge_http_requests_total" in response.text
    assert 'path="/api/health"' in response.text


def test_registration_is_rate_limited() -> None:
    main.limiter.reset()
    response = None
    with TestClient(app) as client:
        for index in range(31):
            response = client.post(
                "/api/auth/register",
                json={
                    "email": f"rate-limit-{index}@example.test",
                    "password": "LongRateLimitPassword2026!",
                },
            )
            if response.status_code == 429:
                break
    main.limiter.reset()

    assert response is not None
    assert response.status_code == 429