"""Gigbotic service-token exempt path (Next-20 Round 2 item 7):
a POST /v1/check carrying the configured ROUTEVERDICT_SERVICE_TOKEN
in the x-service-token header runs the real check without x402
payment — the Gigbotic job runner cannot settle USDC. Everything
else behaves EXACTLY as today:

  * token unset (or empty) in settings -> path disabled, 402 flow;
  * no token header -> 402;
  * wrong token -> 402;
  * token presented to any other route -> no exemption there;
  * exempt deliveries are ledgered locally under the
    "gigbotic-service" channel at amount 0, never in payer memory
    and never in the hub delivery ledger (no paid revenue).
"""

import pytest
from fastapi.testclient import TestClient

import app.main as main
from app import delivery_ledger as delivery_ledger_svc
from app.config import load_settings
from app.store import CheckStore

TOKEN = "test-service-token-0123456789abcdef"
BODY = {"resource_url": "https://target.example.com/v1/thing"}


@pytest.fixture()
def client(tmp_path, monkeypatch):
    store = CheckStore(str(tmp_path / "checks.db"))
    monkeypatch.setattr(main, "_store", store)
    hub_calls = []

    async def fake_record(payload):  # pragma: no cover - must not run
        hub_calls.append(payload)
        return {"recorded": True}

    monkeypatch.setattr(delivery_ledger_svc, "record_delivery", fake_record)

    async def fake_run_check(resource_url, store_, check_timeout=None):
        return {
            "resource_url": resource_url,
            "verdict": "TRUSTED",
            "score": 99,
            "checked_at": "2026-12-06T00:00:00Z",
        }

    monkeypatch.setattr(main, "run_check", fake_run_check)
    c = TestClient(main.app, raise_server_exceptions=False)
    c.store = store
    c.hub_calls = hub_calls
    return c


def _set_token(value):
    object.__setattr__(main.settings, "service_token", value)


def test_correct_token_runs_check_without_payment(client):
    _set_token(TOKEN)
    r = client.post(
        "/v1/check", json=BODY, headers={main.SERVICE_TOKEN_HEADER: TOKEN}
    )
    assert r.status_code == 200
    body = r.json()
    assert body["verdict"] == "TRUSTED"
    assert body["resource_url"] == BODY["resource_url"]
    assert r.headers.get("x-delivery-channel") == "gigbotic-service"


def test_exempt_delivery_ledgered_distinctly_not_as_revenue(client):
    _set_token(TOKEN)
    r = client.post(
        "/v1/check", json=BODY, headers={main.SERVICE_TOKEN_HEADER: TOKEN}
    )
    assert r.status_code == 200
    rows = client.store.list_service_deliveries(channel="gigbotic-service")
    assert len(rows) == 1
    assert rows[0]["route"] == "/v1/check"
    assert rows[0]["resource_url"] == BODY["resource_url"]
    assert rows[0]["amount_units"] == 0
    # No hub delivery-ledger record (that ledger is payment-backed
    # only) and no payer-memory entry (not a payer).
    assert client.hub_calls == []
    assert client.store.payer_history("gigbotic-service:runner") is None


def test_no_token_still_402(client):
    _set_token(TOKEN)
    r = client.post("/v1/check", json=BODY)
    assert r.status_code == 402
    assert client.store.service_delivery_count() == 0


def test_wrong_token_still_402(client):
    _set_token(TOKEN)
    r = client.post(
        "/v1/check",
        json=BODY,
        headers={main.SERVICE_TOKEN_HEADER: "wrong-token"},
    )
    assert r.status_code == 402
    assert client.store.service_delivery_count() == 0


def test_token_unset_disables_path_even_with_header(client):
    _set_token(None)
    r = client.post(
        "/v1/check", json=BODY, headers={main.SERVICE_TOKEN_HEADER: TOKEN}
    )
    assert r.status_code == 402
    assert client.store.service_delivery_count() == 0


def test_token_does_not_exempt_other_routes(client):
    _set_token(TOKEN)
    object.__setattr__(main.settings, "fleet_internal_secret", "fleet-secret")
    r = client.post(
        "/v1/internal/check",
        json=BODY,
        headers={main.SERVICE_TOKEN_HEADER: TOKEN},
    )
    assert r.status_code == 403


def test_failed_check_is_not_ledgered(client, monkeypatch):
    _set_token(TOKEN)

    async def failing_run_check(resource_url, store_, check_timeout=None):
        raise ValueError("bad url")

    monkeypatch.setattr(main, "run_check", failing_run_check)
    r = client.post(
        "/v1/check", json=BODY, headers={main.SERVICE_TOKEN_HEADER: TOKEN}
    )
    assert r.status_code == 422
    assert client.store.service_delivery_count() == 0


# --- config wiring ---------------------------------------------------


def test_config_token_unset_by_default(monkeypatch):
    monkeypatch.delenv("ROUTEVERDICT_SERVICE_TOKEN", raising=False)
    assert load_settings().service_token is None


def test_config_token_empty_env_is_disabled(monkeypatch):
    monkeypatch.setenv("ROUTEVERDICT_SERVICE_TOKEN", "   ")
    assert load_settings().service_token is None


def test_config_token_read_from_env(monkeypatch):
    monkeypatch.setenv("ROUTEVERDICT_SERVICE_TOKEN", "abc123")
    assert load_settings().service_token == "abc123"
