from datetime import timedelta

import jwt
import pytest

from app.infra.clock import utcnow
from app.infra.settings import get_settings

ACCOUNT = {"email": "Asha@Example.com", "password": "correct horse", "role": "buyer"}


def test_register_login_and_me(client):
    created = client.post("/auth/register", json=ACCOUNT)
    assert created.status_code == 201
    assert created.json()["email"] == "asha@example.com"
    assert "password" not in created.text

    login = client.post("/auth/login", json={**ACCOUNT, "email": "ASHA@example.com"})
    token = login.json()["access_token"]
    me = client.get("/me", headers={"Authorization": f"Bearer {token}"})
    assert me.json() == {"user_id": created.json()["id"], "role": "buyer", "balance": 0}


def test_duplicate_email_is_a_conflict_in_any_case(client):
    client.post("/auth/register", json=ACCOUNT)
    again = client.post("/auth/register", json={**ACCOUNT, "email": "ASHA@EXAMPLE.COM"})
    assert again.status_code == 409


def test_nobody_can_register_as_admin(client):
    assert client.post("/auth/register", json={**ACCOUNT, "role": "admin"}).status_code == 422


def test_wrong_password_and_unknown_email_look_the_same(client):
    client.post("/auth/register", json=ACCOUNT)
    wrong = client.post("/auth/login", json={**ACCOUNT, "password": "nope nope"})
    unknown = client.post("/auth/login", json={**ACCOUNT, "email": "x@example.com"})
    assert wrong.status_code == unknown.status_code == 401
    assert wrong.json() == unknown.json()


def _token(**overrides) -> str:
    claims = {
        "sub": "1",
        "role": "buyer",
        "iss": "live-auction-platform",
        "exp": utcnow() + timedelta(hours=1),
    } | overrides
    return jwt.encode(claims, get_settings().jwt_secret, algorithm="HS256")


BAD_TOKENS = {
    "garbage": lambda: "not-a-token",
    "expired": lambda: _token(exp=utcnow() - timedelta(seconds=1)),
    "wrong issuer": lambda: _token(iss="someone-else"),
    "unknown role": lambda: _token(role="superuser"),
    "wrong key": lambda: jwt.encode({"sub": "1", "role": "admin"}, "k" * 32, algorithm="HS256"),
    "unsigned": lambda: jwt.encode({"sub": "1", "role": "admin"}, None, algorithm="none"),
}


@pytest.mark.parametrize("name", BAD_TOKENS)
def test_bad_tokens_are_rejected(client, name):
    response = client.get("/me", headers={"Authorization": f"Bearer {BAD_TOKENS[name]()}"})
    assert response.status_code == 401


def test_missing_token_is_401(client):
    assert client.get("/me").status_code == 401
