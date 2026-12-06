import pytest
from fastapi.testclient import TestClient

import app.main as main
from app.database import connect
from app.identity import IdentityService


@pytest.fixture
def client(tmp_path, monkeypatch):
    database_path = tmp_path / "identity.sqlite3"
    monkeypatch.setattr(main, "DATABASE_PATH", database_path)
    monkeypatch.setattr(
        main,
        "identity_service",
        IdentityService(
            database_path,
            signing_secret=b"test-signing-secret-that-is-long-enough",
            admin_emails={"operations@example.test"},
        ),
    )
    with TestClient(main.app) as test_client:
        yield test_client


def register(client: TestClient, email: str, password: str = "long-enough-password") -> dict:
    response = client.post(
        "/api/auth/register", json={"email": email, "password": password}
    )
    assert response.status_code == 201
    return response.json()


def test_registration_cannot_self_assign_admin_role(client: TestClient) -> None:
    response = client.post(
        "/api/auth/register",
        json={
            "email": "investor@example.test",
            "password": "long-enough-password",
            "role": "admin",
        },
    )

    assert response.status_code == 201
    assert response.json()["investor"]["role"] == "investor"
    assert response.json()["investor"]["kyc_status"] == "pending"
    assert response.json()["investor"]["accreditation_status"] == "pending"


def test_registration_login_and_me_endpoint(client: TestClient) -> None:
    registered = register(client, "person@example.test")
    login_response = client.post(
        "/api/auth/login",
        json={"email": "PERSON@example.test", "password": "long-enough-password"},
    )
    assert login_response.status_code == 200
    token = login_response.json()["access_token"]

    me_response = client.get(
        "/api/auth/me", headers={"Authorization": f"Bearer {token}"}
    )

    assert me_response.status_code == 200
    assert me_response.json()["id"] == registered["investor"]["id"]
    assert me_response.json()["email"] == "person@example.test"


def test_registration_sets_http_only_cookie_for_browser_session(client: TestClient) -> None:
    response = client.post(
        "/api/auth/register",
        json={"email": "cookie-user@example.test", "password": "long-enough-password"},
    )
    cookie = response.headers.get("set-cookie", "").lower()
    me_response = client.get("/api/auth/me")

    assert response.status_code == 201
    assert "httponly" in cookie
    assert "samesite=lax" in cookie
    assert me_response.status_code == 200
    assert me_response.json()["email"] == "cookie-user@example.test"


def test_invalid_login_and_missing_authentication_are_rejected(client: TestClient) -> None:
    register(client, "person@example.test")

    bad_login = client.post(
        "/api/auth/login",
        json={"email": "person@example.test", "password": "wrong-password"},
    )
    client.cookies.clear()
    unauthenticated = client.get("/api/auth/me")

    assert bad_login.status_code == 401
    assert unauthenticated.status_code == 401


def test_tampered_access_token_is_rejected(client: TestClient) -> None:
    registered = register(client, "person@example.test")
    token = registered["access_token"]
    header, payload, signature = token.split(".")
    tampered_signature = ("A" if signature[0] != "A" else "B") + signature[1:]

    response = client.get(
        "/api/auth/me",
        headers={"Authorization": f"Bearer {header}.{payload}.{tampered_signature}"},
    )

    assert response.status_code == 401


def test_investor_cannot_review_verification(client: TestClient) -> None:
    registered = register(client, "person@example.test")
    token = registered["access_token"]

    response = client.post(
        f"/api/admin/investors/{registered['investor']['id']}/review",
        headers={"Authorization": f"Bearer {token}"},
        json={"kyc_status": "approved", "accreditation_status": "approved"},
    )

    assert response.status_code == 403


def test_admin_can_review_only_submitted_simulated_verification(client: TestClient) -> None:
    admin = register(client, "operations@example.test")
    investor = register(client, "person@example.test")
    admin_headers = {"Authorization": f"Bearer {admin['access_token']}"}
    investor_headers = {"Authorization": f"Bearer {investor['access_token']}"}

    early_review = client.post(
        f"/api/admin/investors/{investor['investor']['id']}/review",
        headers=admin_headers,
        json={"kyc_status": "approved", "accreditation_status": "approved"},
    )
    request = client.post("/api/auth/verification", headers=investor_headers)
    reviewed = client.post(
        f"/api/admin/investors/{investor['investor']['id']}/review",
        headers=admin_headers,
        json={"kyc_status": "approved", "accreditation_status": "rejected"},
    )

    assert early_review.status_code == 409
    assert request.status_code == 202
    assert request.json()["kyc_status"] == "under_review"
    assert reviewed.status_code == 200
    assert reviewed.json()["kyc_status"] == "approved"
    assert reviewed.json()["accreditation_status"] == "rejected"

    with connect(main.DATABASE_PATH) as connection:
        audit = connection.execute(
            "SELECT action, actor_investor_id, target_investor_id FROM verification_audit ORDER BY audit_id"
        ).fetchall()

    assert [row["action"] for row in audit] == [
        "verification_submitted",
        "verification_reviewed",
    ]
    assert audit[1]["actor_investor_id"] == admin["investor"]["id"]
    assert audit[1]["target_investor_id"] == investor["investor"]["id"]


def test_unknown_review_status_is_rejected(client: TestClient) -> None:
    admin = register(client, "operations@example.test")
    investor = register(client, "person@example.test")
    client.post(
        "/api/auth/verification",
        headers={"Authorization": f"Bearer {investor['access_token']}"},
    )

    response = client.post(
        f"/api/admin/investors/{investor['investor']['id']}/review",
        headers={"Authorization": f"Bearer {admin['access_token']}"},
        json={"kyc_status": "under_review", "accreditation_status": "approved"},
    )

    assert response.status_code == 422


def test_duplicate_registration_does_not_create_another_account(client: TestClient) -> None:
    register(client, "person@example.test")

    duplicate = client.post(
        "/api/auth/register",
        json={"email": "PERSON@example.test", "password": "long-enough-password"},
    )

    assert duplicate.status_code == 409