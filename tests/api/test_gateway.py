import pytest

from app.gateway import create_app
from app.infra.settings import get_settings


def test_request_id(client):
    assert len(client.get("/healthz").headers["x-request-id"]) == 32
    kept = client.get("/healthz", headers={"X-Request-ID": "abc-1"})
    assert kept.headers["x-request-id"] == "abc-1"
    replaced = client.get("/healthz", headers={"X-Request-ID": "bad id!"})
    assert len(replaced.headers["x-request-id"]) == 32


def test_errors_have_a_request_id_too(client):
    assert client.get("/nothing").headers["x-request-id"]


@pytest.mark.parametrize("modules", [["bidding"], ["accounts", "catalog"]])
def test_a_process_can_serve_some_modules_only(monkeypatch, modules):
    monkeypatch.setattr(get_settings(), "modules", modules)
    paths = create_app().openapi()["paths"]
    assert ("/auctions/{auction_id}/bids" in paths) == ("bidding" in modules)
    assert ("/auth/login" in paths) == ("accounts" in modules)
