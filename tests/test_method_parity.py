"""x402dash parity (2027-01-01): GET and HEAD on a priced route must
answer with the same 402 challenge an unpaid POST returns.

x402dash checks terms with GET/HEAD; the routes are POST-only, so it
got a bare 405 with no PAYMENT-REQUIRED header and rejected the
listing. The middleware shim replays GET/HEAD through the payment
middleware as an unpaid POST and returns that challenge. This test
pins the fixture: identical terms across methods, no HEAD body, POST
behaviour unchanged, free routes untouched, and the shim fail-closed
against funding headers (a GET carrying a payment header must still
get the 402, never a delivery).
"""

import pytest
from fastapi.testclient import TestClient

from app import main

PATH = "/v1/check"
PAYLOAD = {"resource_url": "https://target.example.com/v1/thing"}


@pytest.fixture(scope="module")
def client():
    return TestClient(main.app, raise_server_exceptions=False)


def test_get_and_head_match_post_challenge(client):
    post = client.post(PATH, json=PAYLOAD)
    assert post.status_code == 402, (post.status_code, post.text)
    post_header = post.headers.get("payment-required")
    assert post_header, "POST challenge header missing"

    get = client.get(PATH)
    assert get.status_code == 402, (get.status_code, get.text)
    assert get.headers.get("payment-required") == post_header, (
        "GET challenge differs from POST"
    )
    assert get.content == post.content, "GET body differs from POST"

    head = client.head(PATH)
    assert head.status_code == 402, head.status_code
    assert head.headers.get("payment-required") == post_header, (
        "HEAD challenge differs from POST"
    )
    assert head.content == b"", "HEAD returned a body"
    assert head.headers.get("content-length") == str(len(get.content)), (
        "HEAD content-length is not the GET body length"
    )


def test_free_route_untouched(client):
    r = client.get("/health")
    assert r.status_code == 200, (r.status_code, r.text)


def test_get_with_payment_header_still_gets_challenge(client):
    r = client.get(PATH, headers={"x-payment": "bogus-payment-proof"})
    assert r.status_code == 402, (r.status_code, r.text)
    assert r.headers.get("payment-required"), "challenge header missing"
