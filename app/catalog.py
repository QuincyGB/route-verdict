"""Catalog-presence lookups: is a resource listed, and does it get paid?

The CDP/PayAI lookups mirror exactly the verification steps documented in
~/workspace/platform-signups/x402-bazaar.md (2026-10-15, re-verified
2026-10-21):

- CDP Bazaar: GET https://api.cdp.coinbase.com/platform/v2/x402/discovery/
  merchant?payTo=<wallet> — public, no keys. The merchant endpoint is the
  reliable check (the /discovery/resources and /discovery/search filters
  silently ignore their params, cdp-sdk issue #765). A resource counts as
  listed when one of the merchant's resources matches the checked URL.
- PayAI: GET https://facilitator.payai.network/discovery/listing-status
  ?resource=<url> — 404 means "no catalog row", i.e. not listed.

The Settled/x402scan lookups (added 2026-12-18, deploy-all2) reuse the
read patterns the fleet's own catalogue watchdog runs in production
(fleet-checker/catalogue_watch.py), verified live the same day:

- Settled: GET https://settled.tools/v1/peek?url=<url> — the index's own
  per-URL read. {"error": "not_indexed"} means no record at all; a record
  whose status is not "live" is a stale index entry, not a live listing.
- x402scan: GET https://www.x402scan.com/recipient/<payTo>/resources —
  there is no per-URL lookup; the recipient page's RSC payload carries
  "resource" entries, matched exactly (after normalisation) against the
  checked URL, the same extraction the watchdog performs.

A failed lookup (network error, 5xx, unparseable body) is reported as
"unknown" — never as "not listed". Absence of evidence is not evidence
of absence, and this service does not fabricate zeros.
"""

from __future__ import annotations

import re

import httpx

CDP_MERCHANT_URL = "https://api.cdp.coinbase.com/platform/v2/x402/discovery/merchant"
PAYAI_LISTING_STATUS_URL = "https://facilitator.payai.network/discovery/listing-status"
SETTLED_PEEK_URL = "https://settled.tools/v1/peek"
X402SCAN_RECIPIENT_URL = "https://www.x402scan.com/recipient/{pay_to}/resources"

_ACTIVITY_INT_KEYS = ("l30DaysUniquePayers", "uniquePayers30d", "unique_payers_30d", "uniquePayers")
_CALLS_INT_KEYS = ("l30DaysTotalCalls", "totalCalls30d", "total_calls_30d", "totalCalls")
_LAST_KEYS = ("lastCalledAt", "last_called_at", "lastActivityAt", "lastActivity")


def _unknown(detail: str) -> dict:
    return {
        "status": "unknown",
        "unique_payers_30d": None,
        "total_calls_30d": None,
        "last_called_at": None,
        "detail": detail,
    }


def _first(mapping: dict, keys: tuple[str, ...]):
    for k in keys:
        if k in mapping and mapping[k] is not None:
            return mapping[k]
    return None


def _activity(entry: dict) -> dict:
    payers = _first(entry, _ACTIVITY_INT_KEYS)
    calls = _first(entry, _CALLS_INT_KEYS)
    last = _first(entry, _LAST_KEYS)
    return {
        "unique_payers_30d": int(payers) if isinstance(payers, (int, float)) else None,
        "total_calls_30d": int(calls) if isinstance(calls, (int, float)) else None,
        "last_called_at": str(last) if last is not None else None,
    }


def _norm_url(url: str) -> str:
    return url.rstrip("/").lower()


async def cdp_bazaar_presence(
    client: httpx.AsyncClient, pay_to: str | None, resource_url: str
) -> dict:
    """Is resource_url cataloged in the CDP Bazaar under this payTo?"""
    if not pay_to:
        return _unknown("No payTo could be parsed from the challenge, so the CDP merchant lookup cannot run.")
    try:
        resp = await client.get(CDP_MERCHANT_URL, params={"payTo": pay_to})
    except Exception as e:  # noqa: BLE001 — ANY lookup failure is "unknown"
        # (Next-20 #18: a non-HTTPError transport/harness failure used
        # to escape run_check and surface as an opaque 502; the
        # contract for this lookup is failed = unknown, never a crash.)
        return _unknown(f"CDP merchant lookup failed: {e}")
    if resp.status_code != 200:
        return _unknown(f"CDP merchant lookup returned HTTP {resp.status_code}.")
    try:
        body = resp.json()
    except ValueError:
        return _unknown("CDP merchant lookup returned a non-JSON body.")
    resources = body.get("resources") if isinstance(body, dict) else None
    if not isinstance(resources, list):
        return _unknown("CDP merchant lookup returned an unexpected shape.")
    for entry in resources:
        if not isinstance(entry, dict):
            continue
        entry_url = entry.get("resource")
        if isinstance(entry_url, str) and _norm_url(entry_url) == _norm_url(resource_url):
            return {"status": "listed", **_activity(entry), "detail": "Resource found in the CDP Bazaar under its payTo wallet."}
    total = (body.get("pagination") or {}).get("total")
    return {
        "status": "not_listed",
        "unique_payers_30d": None,
        "total_calls_30d": None,
        "last_called_at": None,
        "detail": f"payTo wallet has {total if total is not None else len(resources)} CDP Bazaar resources; this URL is not among them.",
    }


async def payai_presence(client: httpx.AsyncClient, resource_url: str) -> dict:
    """Does PayAI's index hold a catalog row for resource_url?"""
    try:
        resp = await client.get(PAYAI_LISTING_STATUS_URL, params={"resource": resource_url})
    except Exception as e:  # noqa: BLE001 — ANY lookup failure is "unknown"
        return _unknown(f"PayAI listing-status lookup failed: {e}")
    if resp.status_code == 404:
        return {
            "status": "not_listed",
            "unique_payers_30d": None,
            "total_calls_30d": None,
            "last_called_at": None,
            "detail": "PayAI reports no catalog row for this resource (it catalogs only its own facilitator's settlements).",
        }
    if resp.status_code != 200:
        return _unknown(f"PayAI listing-status returned HTTP {resp.status_code}.")
    try:
        body = resp.json()
    except ValueError:
        return _unknown("PayAI listing-status returned a non-JSON body.")
    if not isinstance(body, dict):
        return _unknown("PayAI listing-status returned an unexpected shape.")
    return {"status": "listed", **_activity(body), "detail": "PayAI holds a catalog row for this resource."}


def _not_listed(detail: str) -> dict:
    return {
        "status": "not_listed",
        "unique_payers_30d": None,
        "total_calls_30d": None,
        "last_called_at": None,
        "detail": detail,
    }


async def settled_presence(client: httpx.AsyncClient, resource_url: str) -> dict:
    """Does Settled's index hold a live record for resource_url?

    Semantics mirror the fleet catalogue watchdog's peek fallback:
    not_indexed -> not listed; status "live" -> listed; a record with
    any other status is a stale index entry and counts as not listed
    (with the status named in the detail); transport failure, HTTP
    5xx, or an unparseable/ambiguous body -> "unknown".
    """
    try:
        resp = await client.get(SETTLED_PEEK_URL, params={"url": resource_url})
    except Exception as e:  # noqa: BLE001 — ANY lookup failure is "unknown"
        return _unknown(f"Settled peek failed: {e}")
    if resp.status_code >= 500:
        return _unknown(f"Settled peek returned HTTP {resp.status_code}.")
    try:
        body = resp.json()
    except ValueError:
        return _unknown("Settled peek returned a non-JSON body.")
    if not isinstance(body, dict):
        return _unknown("Settled peek returned an unexpected shape.")
    if body.get("error") == "not_indexed":
        return _not_listed("Settled has no index record for this resource.")
    status = body.get("status")
    if status == "live":
        quality = body.get("quality")
        last_probe = body.get("last_probe_at")
        bits = []
        if quality is not None:
            bits.append(f"quality {quality}")
        if last_probe is not None:
            bits.append(f"last probed {last_probe}")
        suffix = f" ({', '.join(bits)})" if bits else ""
        return {
            "status": "listed",
            "unique_payers_30d": None,
            "total_calls_30d": None,
            "last_called_at": None,
            "detail": f"Settled holds a live index record for this resource{suffix}.",
        }
    if status:
        return _not_listed(
            f"Settled holds an index record for this resource with status "
            f"'{status}' — a stale record, not a live listing."
        )
    return _unknown("Settled peek returned an ambiguous body (no status, no not_indexed error).")


async def x402scan_presence(
    client: httpx.AsyncClient, pay_to: str | None, resource_url: str
) -> dict:
    """Is resource_url on its payTo's x402scan recipient resources page?

    x402scan offers no per-URL lookup; the fleet catalogue watchdog
    reads the recipient page and matches "resource" entries in its RSC
    payload. An unreadable page is "unknown" — never "not listed".
    """
    if not pay_to:
        return _unknown("No payTo could be parsed from the challenge, so the x402scan recipient lookup cannot run.")
    try:
        resp = await client.get(X402SCAN_RECIPIENT_URL.format(pay_to=pay_to))
    except Exception as e:  # noqa: BLE001 — ANY lookup failure is "unknown"
        return _unknown(f"x402scan recipient lookup failed: {e}")
    if resp.status_code != 200:
        return _unknown(f"x402scan recipient lookup returned HTTP {resp.status_code}.")
    text = resp.text.replace('\\"', '"')
    found = {_norm_url(u) for u in re.findall(r'"resource"\s*:\s*"([^"]+)"', text)}
    if _norm_url(resource_url) in found:
        return {
            "status": "listed",
            "unique_payers_30d": None,
            "total_calls_30d": None,
            "last_called_at": None,
            "detail": "Resource appears on its payTo's x402scan recipient resources page.",
        }
    return _not_listed(
        f"x402scan's recipient page for this payTo lists {len(found)} resources; this URL is not among them."
    )
