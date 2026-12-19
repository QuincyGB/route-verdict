"""Unit tests for the Settled + x402scan catalog-presence extension
(2026-12-18, deploy-all2 item 9). MockTransport only — zero network.

Semantics pinned here mirror the fleet catalogue watchdog's production
reads (fleet-checker/catalogue_watch.py): a failed lookup is "unknown",
never "not listed"; a Settled record with a non-live status is a stale
record, reported not_listed with the status named.
"""

import asyncio

import httpx

from app.catalog import settled_presence, x402scan_presence
from app.checker import _comparables

URL = "https://target.example.com/v1/thing"
PAY_TO = "0x1111111111111111111111111111111111111111"


def client(handler):
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def run(coro):
    return asyncio.run(coro)


def test_settled_live_record_is_listed():
    def handler(request):
        assert request.url.host == "settled.tools"
        assert request.url.path == "/v1/peek"
        return httpx.Response(
            200,
            json={"url": URL, "status": "live", "quality": 79,
                  "last_probe_at": "2026-12-18T00:00:00Z"},
        )

    out = run(settled_presence(client(handler), URL))
    assert out["status"] == "listed"
    assert "quality 79" in out["detail"]


def test_settled_not_indexed_is_not_listed():
    def handler(request):
        return httpx.Response(200, json={"error": "not_indexed"})

    out = run(settled_presence(client(handler), URL))
    assert out["status"] == "not_listed"


def test_settled_stale_record_is_not_listed_and_names_status():
    def handler(request):
        return httpx.Response(200, json={"url": URL, "status": "degraded"})

    out = run(settled_presence(client(handler), URL))
    assert out["status"] == "not_listed"
    assert "degraded" in out["detail"]


def test_settled_5xx_is_unknown_never_not_listed():
    def handler(request):
        return httpx.Response(503, text="upstream down")

    out = run(settled_presence(client(handler), URL))
    assert out["status"] == "unknown"


def test_settled_transport_failure_is_unknown():
    def handler(request):
        raise httpx.ConnectError("boom", request=request)

    out = run(settled_presence(client(handler), URL))
    assert out["status"] == "unknown"


def test_settled_ambiguous_body_is_unknown():
    def handler(request):
        return httpx.Response(200, json={"something": "else"})

    out = run(settled_presence(client(handler), URL))
    assert out["status"] == "unknown"


def test_x402scan_listed_via_recipient_page():
    def handler(request):
        assert request.url.host == "www.x402scan.com"
        assert PAY_TO in str(request.url)
        page = ('<html>\\"resource\\":\\"%s\\",\\"method\\":\\"POST\\"</html>'
                % URL)
        return httpx.Response(200, text=page)

    out = run(x402scan_presence(client(handler), PAY_TO, URL))
    assert out["status"] == "listed"


def test_x402scan_absent_is_not_listed_with_count():
    def handler(request):
        page = ('<html>\\"resource\\":\\"https://other.example.com/v1/x\\",'
                '\\"method\\":\\"POST\\"</html>')
        return httpx.Response(200, text=page)

    out = run(x402scan_presence(client(handler), PAY_TO, URL))
    assert out["status"] == "not_listed"
    assert "lists 1 resources" in out["detail"]


def test_x402scan_http_failure_is_unknown():
    def handler(request):
        return httpx.Response(503, text="nope")

    out = run(x402scan_presence(client(handler), PAY_TO, URL))
    assert out["status"] == "unknown"


def test_x402scan_without_payto_is_unknown():
    def handler(request):  # pragma: no cover — must not be called
        raise AssertionError("no request expected without a payTo")

    out = run(x402scan_presence(client(handler), None, URL))
    assert out["status"] == "unknown"


def test_comparables_tolerates_pre_extension_stored_results():
    """Stored checks from before the extension have no settled/x402scan
    catalog entries; _comparables must read them as "unknown" so the
    first post-extension diff reports the new fields instead of
    crashing on the old record shape."""
    legacy = {
        "liveness": {"alive": True},
        "terms": {"amount_units": "30000", "asset": "a", "pay_to": "p",
                  "network": "n"},
        "schema_quality": {"score": 100},
        "catalog": {
            "cdp_bazaar": {"status": "listed"},
            "payai": {"status": "listed"},
        },
    }
    comp = _comparables(legacy)
    assert comp["settled_listing"] == "unknown"
    assert comp["x402scan_listing"] == "unknown"
    assert comp["cdp_listing"] == "listed"
