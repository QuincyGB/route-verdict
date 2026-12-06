"""Next-20 item 13: every priced route's 402 challenge carries the
Fleet Pass value line — the pass math at the moment of the challenge.

The line lives in the challenge's `fleet-pass` extension (info.
description), NOT in resource.description (451 chars today; CDP
caps descriptions at 500). The challenge must stay a valid x402 v2
challenge: accepts[] untouched, body mirrors header.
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


def test_402_challenge_carries_fleet_pass_math():
    challenge = _challenge()
    ext = challenge["extensions"]["fleet-pass"]["info"]
    line = ext["description"]
    # $0.03 list: $5 -> 166 calls, $20 -> 666 calls (balance debits
    # list price per call; terms from stall-row fleetpass registry).
    assert "Fleet Pass" in line
    assert "$5" in line and "90-day" in line
    assert "166 calls" in line and "666" in line
    assert "x-fleet-pass" in line
    assert ext["buy"].startswith("POST https://stall-row")
    assert ext["pass_price_usd"] == "5.00"
    assert ext["expiry_days"] == 90


def test_402_challenge_shape_unchanged():
    challenge = _challenge()
    assert challenge["x402Version"] == 2
    accept = challenge["accepts"][0]
    assert accept["scheme"] == "exact"
    assert accept["amount"] == "30000"
    # resource description stays under the CDP 500-char cap
    assert len(challenge["resource"]["description"]) <= 500
    assert "bazaar" in challenge["extensions"]
