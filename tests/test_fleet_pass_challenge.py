"""Next-20 item 13, trimmed 2026-12-14 for the default-aiohttp
header budget: the priced route's 402 challenge carries the compact
Fleet Pass extension (product/buy/price/header only); full terms
remain on StallRow's fleet-pass and discovery surfaces. The
challenge must stay a valid x402 v2 challenge: accepts[] untouched,
body mirrors header.
"""

import base64
import json

from fastapi.testclient import TestClient

from app import main


def _challenge():
    client = TestClient(main.app, raise_server_exceptions=False)
    r = client.post(
        "/v1/check", json={"resource_url": "https://target.example.com/v1/thing"}
    )
    assert r.status_code == 402, r.text
    header = r.headers.get("payment-required")
    assert header, "payment-required header missing"
    challenge = json.loads(base64.b64decode(header))
    assert r.json() == challenge, "body must mirror header challenge"
    return challenge


def test_402_challenge_carries_compact_fleet_pass():
    challenge = _challenge()
    assert challenge["extensions"]["fleet-pass"]["info"] == {
        "product": "Fleet Pass",
        "buy": "POST https://stall-row-production.up.railway.app/v1/fleet-pass",
        "pass_price_usd": "5.00",
        "header": "x-fleet-pass",
    }


def test_402_challenge_shape_unchanged():
    challenge = _challenge()
    assert challenge["x402Version"] == 2
    accept = challenge["accepts"][0]
    assert accept["scheme"] == "exact"
    assert accept["amount"] == "30000"
    # resource description stays under the CDP 500-char cap
    assert len(challenge["resource"]["description"]) <= 500
    assert "bazaar" in challenge["extensions"]
