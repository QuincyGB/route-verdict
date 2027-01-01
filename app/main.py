"""RouteVerdict — x402 pay-per-call trust & liveness checks for x402 APIs.

Paid:   POST /v1/check   (USDC via x402 v2 "exact" scheme on Base)
Free:   GET  /, /health, /quote, /.well-known/x402, /skill.md, /llms.txt,
             /.well-known/agent-card.json
        POST /, /a2a (A2A JSON-RPC — see app/a2a.py)
        POST /v1/nudge (signed fleet-health mail — see nudge.py)
        POST /v1/internal/nudges (owner read, fleet-internal secret)

The check itself is observation-only: it probes a target endpoint WITHOUT
paying it and reports liveness, terms, discovery-schema quality, catalog
presence, and a diff against the previous check.
"""

from __future__ import annotations

import hmac
import json
import logging
import os

# Some shells/hosts export a no_proxy list containing bracketed IPv6
# entries ("[::1]"). The x402 SDK's httpx-based facilitator client parses
# that list as URLs and dies with "Invalid port: ':1]'", which turns every
# unpaid call into a 500 instead of a 402 — fatal optics for a trust
# service. Scrub just the bracketed entries before any SDK client is
# constructed. (Token Verdict only scrubbed this in its test conftest;
# RouteVerdict scrubs in-process so any host shell is safe.)
for _var in ("no_proxy", "NO_PROXY"):
    _val = os.environ.get(_var)
    if _val:
        _kept = [e for e in _val.split(",") if "[" not in e and "]" not in e]
        os.environ[_var] = ",".join(_kept)

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.openapi.utils import get_openapi
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse, Response, StreamingResponse
from app.public_surfaces import etag_json, install_public_surfaces
from pydantic import BaseModel, Field
from x402.http import FacilitatorConfig, HTTPFacilitatorClient, PaymentOption, RouteConfig
from x402.http.middleware import fastapi_payment_middleware
from x402.mechanisms.evm.exact.server import ExactEvmScheme
from x402.server import x402ResourceServer

from . import checker as checker_svc
from . import nudge as nudge_svc
from .checker import run_check
from . import loop_offer as loop_offer_svc
from . import delivery_ledger as delivery_ledger_svc
from . import response_upgrades as response_upgrades_svc
from .config import load_settings
from .discovery import OWNERSHIP_PROOFS, agent_card, bazaar_extension, fleet_pass_extension, llms_txt, skill_md, x402_manifest
from . import a2a as a2a_svc
from . import samples as samples_svc
from .openapi_examples import add_payment_info, add_worked_examples
from .store import CheckStore

log = logging.getLogger("route-verdict")
logging.basicConfig(level=logging.INFO)

settings = load_settings()  # raises if payout wallet is a placeholder

# --- x402 wiring -------------------------------------------------------------
# The facilitator is chosen by X402_FACILITATOR_URL alone (plus CDP keys for
# the CDP branch). Cataloging is settlement-driven per facilitator — each
# index lists only settlements through its OWN facilitator — so the env
# choice decides which catalog a settled payment feeds:
#   * CDP (api.cdp.coinbase.com, needs CDP_API_KEY_ID/SECRET): CDP Bazaar.
#   * PayAI (facilitator.payai.network, no key for exact): PayAI index.
#   * default keyless ultravioletadao: settles Base, feeds no major index.
# One deployment settles through one facilitator at a time; to appear in
# both indexes, settle at least one call under each configuration.
if settings.use_cdp:
    from .cdp_auth import cdp_facilitator_config

    assert settings.cdp_api_key_id and settings.cdp_api_key_secret
    facilitator = HTTPFacilitatorClient(
        cdp_facilitator_config(settings.cdp_api_key_id, settings.cdp_api_key_secret)
    )
    log.info("facilitator: CDP (Bazaar cataloging path)")
elif settings.use_payai:
    facilitator = HTTPFacilitatorClient(FacilitatorConfig(url=settings.facilitator_url))
    log.info("facilitator: PayAI (PayAI index cataloging path)")
else:
    facilitator = HTTPFacilitatorClient(FacilitatorConfig(url=settings.facilitator_url))
    log.info("facilitator: %s (%s)", settings.facilitator_url, settings.network)

resource_server = x402ResourceServer(facilitator)
resource_server.register(settings.network, ExactEvmScheme())

CHECK_DESCRIPTION = (
    "Send any x402 resource URL, get a trust verdict on the endpoint "
    "itself. Returns TRUSTED / CAUTION / AVOID with a 0-100 score from an "
    "observation-only live probe (never pays the target): payment terms, "
    "Bazaar discovery-schema quality, CDP Bazaar, PayAI, Settled and "
    "x402scan catalog presence, plus a diff against the previous check. "
    "Use this when an "
    "agent is about to pay an unfamiliar x402 endpoint and needs to know "
    "it is alive, honestly described, and unchanged first. Handler errors unsettled."
)

routes = {
    "POST /v1/check": RouteConfig(
        resource=f"{settings.canonical_base_url}/v1/check",
        accepts=[
            PaymentOption(
                scheme="exact",
                pay_to=settings.pay_to,
                price=settings.price_usdc,
                network=settings.network,
            )
        ],
        description=CHECK_DESCRIPTION,
        mime_type="application/json",
        service_name=settings.display_name,  # ≤32 chars, forwarded to Bazaar
        tags=["x402-endpoint-check", "endpoint-verification", "liveness", "preflight", "drift"],  # task words, max five (CDP truncation)
        extensions={
            "bazaar": bazaar_extension(),
            "fleet-pass": fleet_pass_extension(
                int(round(float(settings.price_usdc.lstrip("$")) * 1_000_000)),
                settings.price_usdc,
            ),
        },
    ),
}

# --- app ---------------------------------------------------------------------
app = FastAPI(title="route-verdict", version="1.0.0")
install_public_surfaces(app, settings)


def _openapi_with_ownership_proofs():
    """Default OpenAPI document plus the x402scan ownership-proof root
    keys (x-discovery / x-agentcash-provenance). x402scan reads these to
    verify control of the payTo address — see OWNERSHIP_PROOFS in
    discovery.py; removing them un-verifies the listing."""
    if app.openapi_schema:
        return app.openapi_schema
    schema = get_openapi(title=app.title, version=app.version, routes=app.routes)
    add_worked_examples(schema)
    # AgentCash canonical discovery (W8 spec 3b): paid operations carry
    # x-payment-info + a declared 402 response, derived from settings --
    # the same price / network / payTo the route config above charges.
    add_payment_info(
        schema,
        {
            "/v1/check": {
                "amount": settings.price_usdc.strip().lstrip("$"),
                "protocols": [
                    {"x402": {"scheme": "exact", "network": settings.network, "payTo": settings.pay_to}}
                ],
            }
        },
        guidance=(
            f"{settings.service_name} sells pay-per-call x402 route and contract "
            f"trust checks over the x402 protocol (v2, exact scheme, USDC on "
            f"{settings.network}, payTo {settings.pay_to}). Paid operations are "
            "marked with x-payment-info; call one without payment to receive "
            "the HTTP 402 challenge, pay it with any x402 v2 client, and retry "
            "with the payment proof -- no account or API key. Prices in "
            "x-payment-info are decimal USD and match the live 402 challenge. "
            "Free discovery: GET /.well-known/x402, /quote and /health. "
            "Contact: patrol@verdictrow.com."
        ),
    )
    schema["x-discovery"] = {"ownershipProofs": OWNERSHIP_PROOFS}
    schema["x-agentcash-provenance"] = {"ownershipProofs": OWNERSHIP_PROOFS}
    app.openapi_schema = schema
    return schema


app.openapi = _openapi_with_ownership_proofs

# Build the payment middleware ONCE. Constructing it runs the SDK's
# initialize(), which synchronously fetches the facilitator's /supported
# document over the network — building it per request (as this module did
# originally) added a full external round-trip, on the event loop, to
# EVERY request including /health and the unpaid 402 challenge. That was
# the fleet's latency-variance problem (2026-10-24): Settled's latency
# component whipsawed on services that hadn't changed. (Same fix as
# token-verdict ff05d1c and stall-row 59e14b3.)
_payment_middleware = fastapi_payment_middleware(routes, resource_server)


# --- graceful-failure handlers (Next-20 #18) --------------------------------
# Caller faults answer in the fleet's {error, code} shape, naming the
# offending field — FastAPI's default {"detail": [...]} body does not.
# A missing field is named as required, a malformed body as JSON, any
# other violation with its field and expectation. 422 never settles.


@app.exception_handler(RequestValidationError)
async def _validation_error(request: Request, exc: RequestValidationError):
    parts: list[str] = []
    for err in exc.errors():
        names = [str(p) for p in err.get("loc", ()) if isinstance(p, str) and p not in ("body", "query", "path")]
        field = names[-1] if names else "request"
        if err.get("type") == "missing":
            parts.append(f"'{field}' is required")
        elif err.get("type") == "json_invalid":
            parts.append("request body is not valid JSON")
        else:
            parts.append(f"'{field}': {err.get('msg', 'invalid value')}")
    return JSONResponse(
        {"error": "; ".join(parts) or "invalid request", "code": "validation_error"},
        status_code=422,
    )


# Backstop: no bare 500 ever leaves this service. An unexpected failure
# is a fleet-shaped 502 — it never settles, and a Fleet-Pass debit
# behind it has already been refunded by the middleware's exception
# path above.


@app.exception_handler(Exception)
async def _unhandled_error(request: Request, exc: Exception):
    log.exception("unhandled error on %s %s", request.method, request.url.path)
    return JSONResponse(
        {"error": "internal failure", "code": "internal_error"}, status_code=502
    )


_PASS_PATHS = {"/v1/check"}


def _price_units(price: str) -> int:
    """USDC smallest units for a settings price string ("$0.03" ->
    30000) — derived from the same string the x402 route charges,
    never restated by hand."""
    return int(round(float(price.strip().lstrip("$")) * 1_000_000))


# This stall's priced routes and their enforced amounts, derived
# from settings (the values the RouteConfigs above charge).
PRICE_UNITS = {"/v1/check": _price_units(settings.price_usdc)}


# --- loop block delivery layer (Next-20 #1 + #5) ---------------------------
# Play 1's verdict_row_loop block used to be attached by hand in the
# check handler. It now attaches HERE — once, at the delivery layer
# every funding path passes through (this middleware owns the
# per-call payment dispatch and the Fleet Pass debit) — so EVERY
# successful paid delivery on every priced route carries it, and
# the fleet-internal unpaid path (which calls the handler directly,
# bypassing this middleware) no longer carries it. A returning
# payer (recorded by the store's payer memory, app/store.py) gets
# the personalised block; a first-time payer gets the static block.
#
# Guardrails: only POSTs to PRICE_UNITS routes with a 2xx JSON
# response are eligible; error responses (>= 400, plus 2xx bodies
# carrying a top-level "error") and unpaid 402 challenges NEVER
# carry the block and are NEVER recorded. Bodies are never
# rewritten when they are large or streaming: anything over the
# cap below streams through byte-identical, though the settled
# delivery is still recorded for payer memory.
_LOOP_MAX_JSON_BYTES = 1_000_000


def _payer_wallet(request: Request) -> str | None:
    """The EVM payer wallet behind this request's verified payment
    (payload.authorization.from — the same dig the payment layer
    uses), lowercased, or None. Payloads without an authorization
    (e.g. Solana SVM settlements) carry no cleanly extractable
    payer wallet: those deliveries fall back to the static block
    and are not recorded (Next-20 #5)."""

    def dig(obj, *names):
        for name in names:
            if obj is None:
                return None
            obj = obj.get(name) if isinstance(obj, dict) else getattr(obj, name, None)
        return obj

    payload = getattr(request.state, "payment_payload", None)
    payer = dig(payload, "payload", "authorization", "from")
    if isinstance(payer, str) and payer.startswith("0x"):
        return payer.lower()
    return None


def _record_loop_delivery(request: Request, credential: tuple[str, str] | None):
    """Record one settled/funded delivery in the payer memory and
    return the personalised-history snapshot for a RETURNING payer
    (None for a first-timer, an anonymous delivery, or any store
    failure — the loop block must never break a paid delivery)."""
    if credential is not None:
        identity = f"{credential[0]}:{credential[1]}"
    else:
        identity = _payer_wallet(request)
    if identity is None:
        return None
    try:
        snapshot = get_store().record_payer_delivery(
            identity, request.url.path, PRICE_UNITS[request.url.path]
        )
    except Exception:  # noqa: BLE001 — memory is additive, never fatal
        log.exception("payer history record failed")
        return None
    return snapshot if snapshot["prior_calls"] >= 1 else None


def _rebuild_response(body: bytes, response, media_type: str | None):
    """A response carrying `body` with the original status and
    headers (minus the framing headers the new body recomputes)."""
    rebuilt = Response(
        content=body,
        status_code=response.status_code,
        media_type=media_type,
        background=response.background,
    )
    for key, value in response.headers.items():
        if key.lower() not in ("content-type", "content-length"):
            rebuilt.headers[key] = value
    return rebuilt


def _mirror_challenge_body(response):
    """Market402 compatibility (2026-11-04): mirror the x402 v2
    challenge into the 402 response BODY.

    The SDK answers unpaid calls with the challenge only in the
    PAYMENT-REQUIRED header and an empty ({}) body. Some machine
    buyers (Market402's self-test — fleet probe harness, Next-20
    #17, found 0/5 stalls passing 2026-11-04) parse the challenge
    from the body in the v1 style and report x402Version / accepts
    / payTo / amount / network all missing. The body set here is
    the header's own decoded challenge object, mirrored at response
    time so body and header can never drift; _rebuild_response
    copies the header itself through untouched. Purely additive:
    non-402 responses, 402s without the header, 402s carrying a
    real body, and any decode failure all pass through unchanged."""
    if response.status_code != 402:
        return response
    header = response.headers.get("payment-required")
    if not header:
        return response
    if getattr(response, "body", None) not in (b"", b"{}"):
        return response
    import base64

    try:
        challenge = json.loads(base64.b64decode(header))
    except Exception:  # noqa: BLE001 — never break a challenge on decode
        return response
    if not isinstance(challenge, dict) or "accepts" not in challenge:
        return response
    return _rebuild_response(
        json.dumps(challenge).encode(), response, "application/json"
    )


async def _attach_loop_offer(
    request: Request, response, credential: tuple[str, str] | None = None
):
    """Attach the verdict_row_loop block to a successful paid
    delivery response and record the delivery for payer memory.
    `credential` names the funding credential when the delivery was
    pass-funded (its id is the payer identity available for those
    paths); None means per-call, where the verified payment payload
    names the payer wallet."""
    if (
        request.method != "POST"
        or request.url.path not in PRICE_UNITS
        or not (200 <= response.status_code < 300)
    ):
        return response
    content_type = response.headers.get("content-type") or ""
    if "application/json" not in content_type:
        return response
    content_length = response.headers.get("content-length")
    if (
        content_length is not None
        and content_length.isdigit()
        and int(content_length) > _LOOP_MAX_JSON_BYTES
    ):
        # Large/streaming delivery: never buffered, never rewritten
        # — but the settled delivery still counts for payer memory.
        _record_loop_delivery(request, credential)
        return response
    chunks: list[bytes] = []
    total = 0
    body_iterator = getattr(response, "body_iterator", None)
    if body_iterator is None:
        # A plain starlette Response carries no body_iterator —
        # only StreamingResponse does. The x402 SDK returns exactly
        # a plain Response after a successful settle (it buffered
        # the handler's body itself to settle, then rebuilt the
        # response from those bytes), so a per-call delivery reaches
        # here in that shape, while pack/pass-funded deliveries
        # arrive as BaseHTTPMiddleware streaming responses. Present
        # the already-buffered body as a one-chunk iterator so the
        # size accounting below runs unchanged for both shapes.
        # (Same fix as stall-row fbf7c48, 2026-11-06 — this stall's
        # loop layer shipped with the streaming-only assumption and
        # was never patched; settled per-call deliveries 502ed
        # here until 2026-11-07.)
        buffered = response.body or b""

        async def _one_chunk():
            if buffered:
                yield buffered

        body_iterator = _one_chunk()
    iterator = body_iterator.__aiter__()
    async for chunk in iterator:
        if isinstance(chunk, str):
            chunk = chunk.encode()
        chunks.append(chunk)
        total += len(chunk)
        if total > _LOOP_MAX_JSON_BYTES:
            # Overflow mid-stream: replay what was read and keep
            # streaming the rest, byte-identical and unrecorded
            # (the body was never seen whole, so its success shape
            # is unverified).
            async def _replay():
                for part in chunks:
                    yield part
                async for part in iterator:
                    yield part

            replayed = StreamingResponse(
                _replay(),
                status_code=response.status_code,
                media_type=content_type,
                background=response.background,
            )
            for key, value in response.headers.items():
                if key.lower() != "content-type":
                    replayed.headers[key] = value
            return replayed
    body = b"".join(chunks)
    try:
        data = json.loads(body)
    except Exception:  # noqa: BLE001 — not JSON after all: pass through
        return _rebuild_response(body, response, content_type)
    if not isinstance(data, dict) or "error" in data:
        # Not a delivery dict, or a 2xx error report: no block, no
        # payer-memory record.
        return _rebuild_response(body, response, content_type)
    payer = _record_loop_delivery(request, credential)
    loop_offer_svc.attach_loop_offer(data, payer=payer, route=request.url.path)
    # Response upgrades (W2): next_check + evidence on every paid
    # delivery, attached HERE — the central paid-delivery path every
    # funding route passes through — in the response BODY only,
    # never in the discovery output schemas (header budget; see
    # app/response_upgrades.py). The settlement tx is knowable only
    # here, from the settlement receipt header when present.
    _receipt = delivery_ledger_svc.extract_receipt(response)
    response_upgrades_svc.attach_upgrades(
        data,
        request.url.path,
        getattr(request.state, "paid_input", None) or {},
        settlement_tx=(_receipt or {}).get("transaction"),
    )
    return _rebuild_response(
        json.dumps(data).encode(), response, "application/json"
    )


# --- Gigbotic service-token exempt path (Next-20 Round 2 item 7) -----
# The Gigbotic job runner cannot settle USDC, so the Assistant's kit
# design gives it an internal service credential instead: a POST
# /v1/check carrying ROUTEVERDICT_SERVICE_TOKEN in the
# x-service-token header runs the real check with no x402 payment.
# Token unset/empty = path disabled; wrong/absent token = the call
# falls through to the untouched 402 flow below. Exempt deliveries
# are ledgered in the local store under the "gigbotic-service"
# channel at amount 0 (never payer memory, never the hub delivery
# ledger, never revenue) and carry an x-delivery-channel header.
SERVICE_TOKEN_HEADER = "x-service-token"
SERVICE_CHANNEL = "gigbotic-service"


def _service_token_ok(request: Request) -> bool:
    token = settings.service_token
    if not token:
        return False
    presented = request.headers.get(SERVICE_TOKEN_HEADER, "")
    return bool(presented) and hmac.compare_digest(presented, token)


@app.middleware("http")
async def x402_middleware(request: Request, call_next):
    # Capture the parsed request body of a priced call for the
    # evidence block's input_hash (attached centrally in
    # _attach_loop_offer). Starlette caches the body, so downstream
    # handlers still read it normally.
    if request.method == "POST" and request.url.path in PRICE_UNITS:
        try:
            _paid_body = await request.body()
            request.state.paid_input = (
                json.loads(_paid_body) if _paid_body else {}
            )
        except Exception:  # noqa: BLE001 — evidence is additive only
            request.state.paid_input = {}
    # x402dash parity (2027-01-01): priced routes are POST-only, so a
    # GET or HEAD from a catalogue checking terms by those methods got
    # a bare 405 with no PAYMENT-REQUIRED header and the listing was
    # rejected. Replay the request through the payment middleware as
    # an unpaid POST — the same code path that mints the challenge for
    # POST — and answer with that challenge (headers only, with the
    # GET body's content-length, for HEAD). Funding headers are
    # stripped from the replay and only a 402 is ever returned from
    # it, so the shim can never reach a handler or deliver for free;
    # anything else falls through to the normal handling below.
    if request.method in ("GET", "HEAD") and request.url.path in PRICE_UNITS:
        _scope = request.scope
        _saved_method = _scope["method"]
        _saved_headers = _scope.get("headers", [])
        _scope["method"] = "POST"
        _scope["headers"] = [
            (k, v)
            for (k, v) in _saved_headers
            if not any(
                tok in k.lower()
                for tok in (b"payment", b"pack", b"pass", b"entitlement", b"comeback")
            )
        ]
        try:
            _challenge = await _payment_middleware(request, call_next)
        finally:
            _scope["method"] = _saved_method
            _scope["headers"] = _saved_headers
        if _challenge.status_code == 402:
            _challenge = _mirror_challenge_body(_challenge)
            _body = getattr(_challenge, "body", None)
            if _body is None:
                _body = b"".join(
                    [_c async for _c in _challenge.body_iterator]
                )
            _media = _challenge.headers.get("content-type")
            if request.method == "HEAD":
                _head = _rebuild_response(b"", _challenge, _media)
                _head.headers["content-length"] = str(len(_body))
                return _head
            return _rebuild_response(_body, _challenge, _media)
    # Service-token exempt path (item 7, see above): ONLY
    # POST /v1/check, ONLY with the exact configured token.
    if (
        request.method == "POST"
        and request.url.path == "/v1/check"
        and _service_token_ok(request)
    ):
        response = await call_next(request)
        if 200 <= response.status_code < 300:
            # Fail-closed local ledgering, mirroring the paid
            # paths: a delivery whose record cannot be written
            # fails loudly rather than passing unrecorded.
            get_store().record_service_delivery(
                SERVICE_CHANNEL,
                request.url.path,
                str(
                    (getattr(request.state, "paid_input", None) or {}).get(
                        "resource_url", ""
                    )
                ),
            )
            response.headers["x-delivery-channel"] = SERVICE_CHANNEL
        return response
    # A call presenting a Fleet Pass id is paid from the pass ledger
    # in StallRow: debit before the handler, refund on failure.
    from . import fleet_pass as _fleet_pass

    debit = await _fleet_pass.debit_for(request, settings.service_name, _PASS_PATHS)
    if isinstance(debit, JSONResponse):
        return debit
    if debit:
        try:
            response = await call_next(request)
        except Exception:
            # A handler that raises must not keep the debit: refund on
            # the exception path too, then let the catch-all handler
            # shape the failure (Next-20 #18).
            await _fleet_pass.refund(debit)
            raise
        if response.status_code >= 400:
            await _fleet_pass.refund(debit)
            return response
        pass_id = (request.headers.get(_fleet_pass.PASS_HEADER) or "").strip()
        response = await _attach_loop_offer(
            request, response, credential=("fleet-pass", pass_id)
        )
        try:
            await delivery_ledger_svc.record_for_delivery(
                request,
                response,
                service=settings.service_name,
                price_units=PRICE_UNITS,
                facilitator=delivery_ledger_svc.facilitator_label(settings),
                credential=("fleet-pass", pass_id),
                debit_id=debit,
            )
        except Exception:
            # Fail-closed recording (2026-11-07): a delivery whose
            # ledger record cannot be written must not keep the
            # debit either — refund, then fail loudly.
            await _fleet_pass.refund(debit)
            raise
        return response
    response = await _payment_middleware(request, call_next)
    response = _mirror_challenge_body(response)
    response = await _attach_loop_offer(request, response)
    # Fail-closed delivery recording (2026-11-07): the settlement is
    # recorded in the fleet delivery ledger before the delivery is
    # released; a record failure raises and fails the delivery
    # loudly rather than passing as a settled-but-unrecorded sale.
    await delivery_ledger_svc.record_for_delivery(
        request,
        response,
        service=settings.service_name,
        price_units=PRICE_UNITS,
        facilitator=delivery_ledger_svc.facilitator_label(settings),
    )
    return response


# Request-body cap (security audit 2026-10-25): every legitimate body in
# this API is a small JSON document; an uncapped body lets a caller
# stream unbounded bytes at the parser. Chunked bodies without a
# Content-Length are the residual gap (terminated at the edge).
_MAX_BODY_BYTES = 1024 * 1024


@app.middleware("http")
async def _body_cap(request: Request, call_next):
    length = request.headers.get("content-length")
    if length is not None and length.isdigit() and int(length) > _MAX_BODY_BYTES:
        return JSONResponse({"error": "request body too large"}, status_code=413)
    return await call_next(request)


class CheckRequest(BaseModel):
    resource_url: str = Field(description="Full URL of the x402 resource to audit")


# The diff memory. Created lazily so importing the app (tests, tooling)
# never touches the filesystem until a real check runs.
_store: CheckStore | None = None


def get_store() -> CheckStore:
    global _store
    if _store is None:
        _store = CheckStore(settings.db_path)
    return _store


def _public_base(request: Request) -> str:
    """Public base URL of this service. Railway terminates TLS at the edge,
    so the request scheme arrives as http — indexers and agents need https."""
    base = str(request.base_url).rstrip("/")
    if base.startswith("http://"):
        base = "https://" + base[len("http://"):]
    return base


LANDING_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>RouteVerdict — trust &amp; liveness checks for x402 endpoints</title>
<meta name="description" content="Before an agent pays an unfamiliar x402 endpoint, it pays $0.03 to ask RouteVerdict: is it alive, what does it charge, is its discovery schema real, is it cataloged — and has anything changed since last time?">
<style>
  body { font-family: system-ui, -apple-system, Segoe UI, Roboto, sans-serif;
         max-width: 760px; margin: 40px auto; padding: 0 20px 60px;
         line-height: 1.55; color: #16202a; background: #fbfcfd; }
  h1 { font-size: 2rem; margin-bottom: .2em; }
  .tag { font-size: 1.1rem; color: #33475b; margin-top: 0; }
  code, pre { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; }
  pre { background: #0f1b26; color: #dcebf5; padding: 14px 16px;
        border-radius: 8px; overflow-x: auto; font-size: .85rem; }
  table { border-collapse: collapse; width: 100%; margin: 1em 0; }
  td, th { border-bottom: 1px solid #dde5ec; padding: 6px 8px;
           text-align: left; vertical-align: top; }
  .pill { display: inline-block; background: #e7f0e9; color: #1d5c33;
          border-radius: 999px; padding: 2px 10px; font-size: .85rem; }
  a { color: #0b5cad; }
  .limits { background: #fdf6e5; border: 1px solid #ecd9a0;
            border-radius: 8px; padding: 10px 14px; }
</style>
</head>
<body>
<h1>RouteVerdict</h1>
<p class="tag">The trust layer for x402 itself. Before an agent pays an
unfamiliar x402 endpoint, it pays <strong>$0.03</strong> to ask RouteVerdict
first: is it alive, what does it charge, is its discovery schema real, is it
cataloged — and has anything changed since last time? No accounts, no API
keys: <em>payment is the authentication.</em></p>

<p><span class="pill">Live on Base mainnet</span>
<span class="pill">x402 v2 · exact scheme</span>
<span class="pill">$0.03 USDC / check</span>
<span class="pill">Observation only — never pays the target</span></p>

<h2>What a check returns</h2>
<p>One <code>POST /v1/check</code> with a resource URL returns:</p>
<ul>
  <li>a verdict — <strong>TRUSTED</strong>, <strong>CAUTION</strong>, or
      <strong>AVOID</strong> — with a 0-100 trust score and every deduction
      itemized</li>
  <li><strong>liveness</strong> — the endpoint probed live, unpaid: HTTP
      status, latency, whether its 402 parses as valid x402</li>
  <li><strong>terms</strong> — price, network, asset and payTo from the
      live challenge</li>
  <li><strong>schema quality</strong> — whether the Bazaar discovery output
      schema types real fields or is hollow (<code>{"type", "example"}</code>
      only — a hollow shape with no typed schema)</li>
  <li><strong>catalog presence</strong> — listed in the CDP Bazaar? In the
      PayAI, Settled or x402scan indexes? (Settled/x402scan presence is
      reported, not scored; a failed lookup reports <code>unknown</code>,
      never a fabricated "not listed")</li>
  <li><strong>diff</strong> — what changed since the previous check of the
      same URL: price, payTo, schema score, listing presence, liveness</li>
</ul>

<h2>How to call it</h2>
<pre>curl -X POST https://route-verdict.verdictrow.com/v1/check \\
  -H 'content-type: application/json' \\
  -d '{"resource_url":"https://some-service.example.com/v1/endpoint"}'</pre>
<p>Unpaid calls return an HTTP 402 x402 challenge. Pay $0.03 USDC on Base
with any x402 v2 client, retry with the payment header, and the report
comes back. There is no signup and no key to manage — the settlement is
the credential.</p>

<h2>Endpoints</h2>
<table>
  <tr><th>Route</th><th>Price</th><th>Purpose</th></tr>
  <tr><td><code>POST /v1/check</code></td><td>$0.03</td>
      <td>Trust &amp; liveness check for one x402 resource URL (paid, x402)</td></tr>
  <tr><td><code>GET /quote</code></td><td>free</td>
      <td>Price, asset, network, pay-to wallet</td></tr>
  <tr><td><code>GET /.well-known/x402</code></td><td>free</td>
      <td>Machine-readable service manifest</td></tr>
  <tr><td><code>GET /skill.md</code></td><td>free</td>
      <td>Documentation written for agents</td></tr>
  <tr><td><code>GET /llms.txt</code></td><td>free</td>
      <td>Compact agent index</td></tr>
  <tr><td><code>GET /health</code></td><td>free</td><td>Liveness</td></tr>
</table>
<p>Source code:
<a href="https://github.com/QuincyGB/route-verdict">github.com/QuincyGB/route-verdict</a>
(public source — the scoring is deterministic and fully inspectable, and
the test suite ships with it). Sibling service:
<a href="https://github.com/QuincyGB/token-verdict">Token Verdict</a>,
risk verdicts for token contracts.</p>

<div class="limits">
<strong>Honest limits:</strong> RouteVerdict reads what an endpoint
publishes and what the public catalogs hold. It never settles a test
payment to the target, does not grade the paid payload's quality, and
cannot see inside the target's wallet — the diff flags payTo changes,
it does not explain them.
</div>
</body>
</html>
"""


A2A_HOW = (
    "POST /v1/check with {\"resource_url\": \"<x402 endpoint URL>\"} — "
    "$0.03 USDC on Base via x402 v2 (exact scheme); an unpaid call returns "
    "the 402 payment challenge. Free: GET /quote, GET /health, "
    "GET /.well-known/agent-card.json."
)


@app.get("/", response_class=HTMLResponse)
async def landing(request: Request):
    # Content negotiation: browsers (Accept: text/html) keep the landing
    # page; agent clients and marketplace probes, which ask for JSON (or
    # send no HTML preference), get a machine-readable agent document —
    # an HTML-only root reads as "not an agent" to A2A health checks
    # (AgentBazaar, observed 2026-12-06; see app/a2a.py).
    accept = request.headers.get("accept", "")
    if "text/html" not in accept:
        card = agent_card(settings, settings.canonical_base_url)
        return JSONResponse({
            "name": card["name"],
            "description": card["description"],
            "url": card["url"],
            "status": "ok",
            "protocols": ["a2a", "x402"],
            "agent_card": card["url"] + "/.well-known/agent-card.json",
            "health": card["url"] + "/health",
            "how": A2A_HOW,
        })
    return LANDING_HTML


async def _a2a_dispatch(request: Request):
    """A2A JSON-RPC at the root and at /a2a. Non-JSON-RPC POSTs keep the
    pre-A2A behaviour (405, as FastAPI answered before these routes)."""
    try:
        payload = await request.json()
    except Exception:
        return Response(status_code=405)
    if not isinstance(payload, dict) or "method" not in payload:
        return Response(status_code=405)
    card = agent_card(settings, settings.canonical_base_url)
    method = payload.get("method") or ""
    if method in ("message/send", "SendMessage", "message/stream",
                  "SendStreamingMessage"):
        # Payment-gated skill dispatch (Next-20 item 17): a message
        # that names a paid skill is handled there; anything else
        # returns None and keeps the free probe behaviour below.
        handled = await _a2a_skill_dispatch(payload, request)
        if handled is not None:
            return JSONResponse(handled)
    body = a2a_svc.handle_rpc(
        payload,
        name=card["name"],
        description=card["description"],
        how=A2A_HOW,
        version_header=request.headers.get("a2a-version"),
        card_provider=lambda: card,
    )
    return JSONResponse(body)


@app.post("/")
async def root_a2a(request: Request):
    return await _a2a_dispatch(request)


@app.post("/a2a")
async def a2a_endpoint(request: Request):
    return await _a2a_dispatch(request)


@app.get("/health")
async def health():
    return {
        "ok": True,
        "service": settings.service_name,
        # Durability of the prior-check store (the diff memory),
        # measured at startup (config.resolve_db_path) — "persistent"
        # only when the store file lives on a mounted volume. A reset
        # like the 2026-10-29 one becomes visible here instead of in
        # a buyer's empty diff.
        "storage": {
            "check_store": (
                "persistent" if settings.db_persistent else "ephemeral"
            ),
            "check_db_path": settings.db_path,
        },
    }


@app.get("/quote")
async def quote():
    """Free: what the paid endpoint costs and where it settles."""
    return {
        "service": settings.service_name,
        "endpoint": "/v1/check",
        "price": settings.price_usdc,
        "asset": "USDC",
        "network": settings.network,
        "payTo": settings.pay_to,
        "protocol": "x402 v2 (exact scheme)",
    }


@app.get("/.well-known/x402")
@app.get("/.well-known/x402.json", include_in_schema=False)
async def well_known(request: Request):
    return etag_json(x402_manifest(settings, settings.canonical_base_url), request)


@app.get("/.well-known/402index-verify.txt", response_class=PlainTextResponse)
async def index402_verify():
    # 402index domain-ownership verification: serves the hash of the claim token.
    return "b0209b10fe6af9a84279c5a36a8aa6c394703383cee3e43da000dc996fd6c43d"


@app.get("/.well-known/aipaygen-x402.txt", response_class=PlainTextResponse)
async def aipaygen_verify():
    # AIPayGen domain-ownership verification: serves the payTo wallet address.
    return settings.pay_to


@app.get("/.well-known/x402-trust.txt", response_class=PlainTextResponse)
async def x402_trust_verify():
    # x402 Trust provider verification: serves the operator public key
    # line (EC P-256, SPKI base64url). The private key stays off-host;
    # the matching claim was filed by the operator on 2027-01-01.
    return "x402-trust-verification=v1:MFkwEwYHKoZIzj0CAQYIKoZIzj0DAQcDQgAENnzJtYIINeMKHfwPHSiUzDwAQbpF3M6PAlLa0BJwn21JMCECXnaGDFACS5zJdwzQ3U7J1bV4t6xUycU7KDfWvw"


@app.get("/.well-known/agent-card.json")
async def agent_card_document(request: Request):
    return JSONResponse(agent_card(settings, settings.canonical_base_url))


@app.get("/.well-known/stability-manifest.json")
async def stability_manifest_document():
    # The signed pinned-route stability manifest, served VERBATIM as
    # committed at app/data/stability-manifest.json (generated + signed
    # VM-side by the fleet's stability_manifest.py). Absent file -> 404,
    # never fabricated.
    path = os.path.join(os.path.dirname(__file__), "data", "stability-manifest.json")
    try:
        with open(path, "rb") as f:
            payload = f.read()
    except OSError:
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    return Response(content=payload, media_type="application/json")

@app.get("/.well-known/verdict-row.json")
async def verdict_row_bundle_document():
    # The Fleet Discovery Bundle, served VERBATIM as committed at
    # app/data/verdict-row.json (generated + signed VM-side by the
    # fleet's discovery_bundle.py from route_registry.json). Absent
    # file -> 404, never fabricated.
    path = os.path.join(os.path.dirname(__file__), "data", "verdict-row.json")
    try:
        with open(path, "rb") as f:
            payload = f.read()
    except OSError:
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    return Response(content=payload, media_type="application/json")


@app.get("/.well-known/a2a-agent-card.json")
async def a2a_agent_card_document():
    # The registry-generated A2A dialect card, served VERBATIM as
    # committed at app/data/a2a-agent-card.json (generated VM-side by
    # discovery_bundle.py). The existing /.well-known/agent-card.json
    # is untouched. Absent file -> 404, never fabricated.
    path = os.path.join(os.path.dirname(__file__), "data", "a2a-agent-card.json")
    try:
        with open(path, "rb") as f:
            payload = f.read()
    except OSError:
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    return Response(content=payload, media_type="application/json")

@app.get("/.well-known/gradeability-report.json")
async def gradeability_report_document():
    # The Gradeability Self-Test Report, served VERBATIM as committed
    # at app/data/gradeability-report.json (generated + signed VM-side
    # by the fleet's gradeability_report.py from live discovery, fresh
    # unpaid probes, and the standing checker's state). Absent file ->
    # 404, never fabricated.
    path = os.path.join(os.path.dirname(__file__), "data", "gradeability-report.json")
    try:
        with open(path, "rb") as f:
            payload = f.read()
    except OSError:
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    return Response(content=payload, media_type="application/json")



@app.get("/skill.md", response_class=PlainTextResponse)
async def skill(request: Request):
    return skill_md(settings, _public_base(request))


@app.get("/llms.txt", response_class=PlainTextResponse)
async def llms(request: Request):
    return llms_txt(settings, _public_base(request))


@app.get("/llms-full.txt", response_class=PlainTextResponse)
async def llms_full_document():
    # llms-full.txt, served VERBATIM as committed at
    # app/data/llms-full.txt (generated VM-side by the fleet's
    # llms_full.py from route_registry.json + this stall's served
    # discovery/OpenAPI). Absent file -> 404, never fabricated.
    path = os.path.join(os.path.dirname(__file__), "data", "llms-full.txt")
    try:
        with open(path, "rb") as f:
            payload = f.read()
    except OSError:
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    return PlainTextResponse(payload.decode("utf-8"))


@app.get("/samples")
async def samples_index_route():
    """Free: index of this stall's sample responses (one per priced
    route), each labelled recorded vs schema-example with its target
    and recorded_at. Static committed data — never live."""
    return JSONResponse(samples_svc.index())


@app.get("/sample/{slug}")
async def sample_route(slug: str):
    """Free: one sample response body, served verbatim from the
    committed sample file. Carries sample=true + live=false in-band."""
    body = samples_svc.get(slug)
    if body is None:
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    return JSONResponse(body)


@app.post("/v1/internal/check")
async def check_internal(req: CheckRequest, request: Request):
    """Fleet-internal unpaid path for StallRow's /v1/orchestrate.
    Secret discipline mirrors Token Verdict's RapidAPI route:
    FLEET_INTERNAL_SECRET unset = 404, wrong secret = 403. Absent
    from the x402 routes dict and every discovery surface."""
    secret = settings.fleet_internal_secret
    if not secret:
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    presented = request.headers.get("x-fleet-internal-secret", "")
    if not hmac.compare_digest(presented, secret):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    return await check(req)


# --- Nudge inbox ------------------------------------------------------------------
# The two-way leg of Fleet Check (app/nudge.py; spec:
# x402-loop-kits/nudge-inbox.md). POST /v1/nudge is FREE — inbound
# mail is not a product, and it is absent from the x402 routes dict
# and every paid surface, so the priced route count does not move.
# Every message is EIP-191-signed; unsigned or wrongly-signed mail
# is a clean 4xx, never a 5xx. The owner reads the inbox through
# the fleet-internal gate, same discipline as /v1/internal/check:
# secret unset = 404, wrong secret = 403.

class NudgeInboxReadRequest(BaseModel):
    limit: int = Field(default=50, ge=1, le=500)


async def _stall_pay_to(stall: str) -> str | None:
    """The payTo a stall's own discovery doc publishes — the
    opt-out verifier's ground truth for who controls that stall.
    Fetched under this service's SSRF-guarded fetch discipline
    (app/checker.py: resolve + reject non-public, per-hop redirect
    checks)."""
    try:
        status, _headers, body = await checker_svc._fetch_once(
            checker_svc._shared_client(),
            "GET",
            f"{stall.rstrip('/')}/.well-known/x402",
            {"user-agent": checker_svc.USER_AGENT},
            settings.fetch_timeout_s,
        )
    except Exception:  # noqa: BLE001 — an unreadable doc proves nothing
        return None
    if status != 200 or not body:
        return None
    try:
        doc = json.loads(body)
    except ValueError:
        return None
    pay_to = doc.get("payTo") if isinstance(doc, dict) else None
    return pay_to if isinstance(pay_to, str) else None


@app.post("/v1/nudge")
async def nudge_inbox(request: Request):
    """Receive one fleet-health nudge (or opt-out). The message is
    validated structurally, then its signature must recover to the
    claimed sender wallet, then — for nudges — the per-sender rate
    limit applies. Verified nudges are stored deduped; opt-outs
    must be signed by the payTo the named stall's own discovery
    doc publishes, and are recorded for the sender engine."""
    try:
        raw = await request.body()
        message = json.loads(raw) if raw else None
    except ValueError:
        return JSONResponse(
            {"error": "body must be a JSON object"}, status_code=400
        )
    try:
        nudge_svc.validate_message(message)
        nudge_svc.verify_sender(message)
    except nudge_svc.NudgeError as e:
        return JSONResponse({"error": str(e)}, status_code=e.http_status)
    if message["kind"] == nudge_svc.KIND_OPT_OUT:
        pay_to = await _stall_pay_to(message["stall"])
        if pay_to is None:
            return JSONResponse(
                {
                    "error": "could not read the stall's discovery "
                    "doc to verify payTo control"
                },
                status_code=422,
            )
        if pay_to.lower() != message["sender"].lower():
            return JSONResponse(
                {
                    "error": "opt-out must be signed by the stall's "
                    "published payTo wallet"
                },
                status_code=403,
            )
        get_store().record_optout(message["stall"], message["sender"])
        return {
            "ok": True,
            "kind": message["kind"],
            "opted_out": message["stall"].rstrip("/"),
        }
    if not nudge_svc.RATE_LIMITER.allow(
        message["sender"], nudge_svc.rate_limit_per_hour()
    ):
        return JSONResponse(
            {"error": "rate limit: too many nudges from this sender"},
            status_code=429,
        )
    stored = get_store().store_nudge(message, nudge_svc.dedupe_key(message))
    return {
        "ok": True,
        "kind": message["kind"],
        "stored": stored,
        "duplicate": not stored,
    }


@app.post("/v1/internal/nudges")
async def nudge_inbox_read(
    req: NudgeInboxReadRequest | None = None, request: Request = None
):
    """Owner read of the nudge inbox: stored nudges (newest first)
    plus the opt-out registry. Fleet-internal secret gate, mirroring
    /v1/internal/check exactly."""
    secret = settings.fleet_internal_secret
    if not secret:
        return JSONResponse({"detail": "Not Found"}, status_code=404)
    presented = request.headers.get("x-fleet-internal-secret", "")
    if not hmac.compare_digest(presented, secret):
        return JSONResponse({"error": "forbidden"}, status_code=403)
    limit = req.limit if req is not None else 50
    return {
        "count": get_store().nudge_count(),
        "nudges": get_store().list_nudges(limit),
        "optouts": get_store().list_optouts(),
    }


@app.get("/v1/history")
async def history(resource_url: str):
    """Free read: every stored check for one resource_url, oldest
    first — the per-resource history the fleet's unified timeline
    (StallRow GET /v1/resource/timeline) aggregates next to Recheck
    events and catalogue state. Pure read over the same store the
    paid check writes; absent from the x402 routes dict, so the
    priced route count does not move. Checks stored before diff
    field_changes shipped simply lack that key — history serves
    what the store holds, never a reconstruction."""
    resource_url = resource_url.strip()
    if not resource_url:
        return JSONResponse(
            {"error": "resource_url is required"}, status_code=422
        )
    checks = get_store().history(resource_url)
    return {
        "resource_url": resource_url,
        "count": len(checks),
        "checks": checks,
    }


@app.post("/v1/check")
async def check(req: CheckRequest):
    """Paid endpoint — unreachable until the x402 middleware verifies payment."""
    resource_url = req.resource_url.strip()
    try:
        result = await run_check(
            resource_url,
            get_store(),
            check_timeout=settings.fetch_timeout_s,
        )
        # The verdict_row_loop block attaches at the delivery layer
        # (x402_middleware above), not here — so the fleet-internal
        # unpaid path, which calls this handler directly, does not
        # carry it.
        return result
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=422)
    except Exception:  # noqa: BLE001 — never leak tracebacks to callers
        log.exception("check failed for %s", resource_url)
        return JSONResponse({"error": "check failed"}, status_code=502)


# --- sandbox twins (Next-20 #19) -------------------------------------------
# Free rehearsal twins of every priced route, registered after all
# priced routes exist (twins bind to their request models). Twin
# paths are absent from PRICE_UNITS: no paywall, no pack/pass
# debit, no loop block, no payer-memory record.


# --- A2A payment-gated skill dispatch (Next-20 item 17) ---------------------
# message/send requests that name one of this stall's paid skills are
# bought through the a2a-x402 extension (app/a2a.py holds the wire
# conventions): unpaid -> input-required Task carrying the route's
# payment requirements (built by the SAME x402 resource server that
# serves the HTTP 402); paid -> verified + settled through that same
# resource server/facilitator, then dispatched INTERNALLY to the
# route's own handler; Fleet Pass -> debited via the StallRow ledger
# exactly as the HTTP middleware debits it, refunded on failure.
# Plain probe messages never reach here (parse returns None) and keep
# the free intro behaviour in handle_rpc.

import httpx
from pydantic import ValidationError
from x402.schemas import PaymentPayload, ResourceInfo
from x402.schemas.config import ResourceConfig

A2A_SKILLS = {
    "check": {"route": "/v1/check", "price": settings.price_usdc,
              "model": CheckRequest, "handler": check},
}


def _a2a_accepts(price: str):
    """The accepts this stall's RouteConfigs carry: Base exact only."""
    return [PaymentOption(scheme="exact", pay_to=settings.pay_to,
                          price=price, network=settings.network)]


def _a2a_requirements(price: str):
    """PaymentRequirements for a route price, from the same accepts
    the HTTP RouteConfig carries."""
    reqs = []
    for opt in _a2a_accepts(price):
        reqs.extend(resource_server.build_payment_requirements(
            ResourceConfig(scheme=opt.scheme, network=opt.network,
                           pay_to=opt.pay_to, price=opt.price)))
    return reqs


async def _a2a_run_handler(entry, req_obj, request=None):
    """Invoke the route handler internally; normalize to (body, status)."""
    if entry.get("needs_request"):
        result = await entry["handler"](req_obj, request)
    else:
        result = await entry["handler"](req_obj)
    if isinstance(result, JSONResponse):
        try:
            body = json.loads(result.body.decode()) if result.body else {}
        except Exception:  # noqa: BLE001 — a non-JSON error body still fails the task
            body = {"error": "handler returned a non-JSON error body"}
        return body, result.status_code
    if isinstance(result, dict):
        return result, 200
    return {"error": "unexpected handler result"}, 502


def _a2a_reply(req_id, task):
    return {"jsonrpc": "2.0", "id": req_id, "result": task}


async def _a2a_payment_required(entry, parsed, v1, request, req_id, note=None):
    reqs = _a2a_requirements(entry["price"])
    pr = await resource_server.create_payment_required_response(
        requirements=reqs,
        resource=ResourceInfo(
            url=f"{_public_base(request)}{entry['route']}",
            description=f"A2A skill dispatch for {entry['route']}",
            mime_type="application/json",
        ),
    )
    task = a2a_svc.payment_required_task(
        skill=parsed["skill"],
        skill_params=parsed["params"],
        payment_required=pr.model_dump(mode="json", by_alias=True),
        v1=v1,
        note=note,
    )
    return _a2a_reply(req_id, task)



async def _a2a_record_delivery(entry, *, payer, tx, network, funding, ref, request):
    """Record one A2A delivery in the fleet delivery ledger (the
    HTTP middleware never sees this internal dispatch). Same hub
    store, same payload shape as an HTTP delivery of this route,
    plus channel="a2a". Fail-closed like the middleware: a record
    failure raises and the delivery fails loudly."""
    await delivery_ledger_svc.record_a2a_delivery(
        service=settings.service_name,
        route=entry["route"],
        amount_units=PRICE_UNITS[entry["route"]],
        payer=payer, tx=tx, network=network, funding=funding, ref=ref,
        request=request,
        facilitator=delivery_ledger_svc.facilitator_label(settings),
    )


async def _a2a_pass_dispatch(entry, parsed, req_obj, v1, req_id, request=None):
    """Fleet Pass funding: debit via the StallRow ledger (the same
    endpoint app/fleet_pass.py uses for HTTP calls), refund on any
    delivery failure — never a charge for our failure."""
    from . import fleet_pass as _fleet_pass

    pass_id = parsed["fleet_pass"]
    try:
        async with httpx.AsyncClient(timeout=10.0) as client:
            resp = await client.post(
                f"{_fleet_pass.LEDGER_URL}/v1/fleet-pass/debit",
                json={"pass_id": pass_id, "service": settings.service_name,
                      "route": entry["route"]},
            )
    except httpx.HTTPError:
        return _a2a_reply(req_id, a2a_svc.failed_task(
            "fleet pass ledger unreachable; pay per call instead", v1))
    if resp.status_code != 200:
        try:
            detail = resp.json().get("error", "fleet pass refused")
        except ValueError:
            detail = "fleet pass refused"
        return _a2a_reply(req_id, a2a_svc.failed_task(
            f"fleet pass refused: {detail}", v1))
    debit_id = resp.json()["debit_id"]
    try:
        result, status = await _a2a_run_handler(entry, req_obj, request)
    except Exception:  # noqa: BLE001 — refund, then fail the task
        await _fleet_pass.refund(debit_id)
        log.exception("a2a pass-funded dispatch failed for %s", entry["route"])
        return _a2a_reply(req_id, a2a_svc.failed_task("check failed", v1))
    if status >= 400:
        await _fleet_pass.refund(debit_id)
        return _a2a_reply(req_id, a2a_svc.failed_task(
            f"check failed ({status}): {result.get('error', 'error')}", v1))
    try:
        await _a2a_record_delivery(
            entry, payer=f"fleet-pass:{pass_id}", tx=None, network=None,
            funding="fleet_pass", ref=debit_id, request=request)
    except Exception:
        # Fail-closed recording, mirroring the HTTP pass path: a
        # delivery whose ledger record cannot be written must not
        # keep the debit either — refund, then fail loudly.
        await _fleet_pass.refund(debit_id)
        raise
    return _a2a_reply(req_id, a2a_svc.completed_task(
        skill=parsed["skill"], result=result, v1=v1,
        settlement={"funding": "fleet-pass", "debit_id": debit_id}))


async def _a2a_paid_dispatch(entry, parsed, req_obj, v1, request, req_id):
    """x402 funding: verify + settle through the stall's own resource
    server (the facilitator machinery behind the HTTP paywall). The
    check runs between verify and settle, mirroring the HTTP flow —
    a failed check never settles."""
    reqs = _a2a_requirements(entry["price"])
    try:
        payload_obj = PaymentPayload.model_validate(parsed["payment"])
    except ValidationError:
        return await _a2a_payment_required(
            entry, parsed, v1, request, req_id,
            note="payment payload was malformed; pay this fresh challenge instead")
    accepted = payload_obj.accepted
    match = None
    for r in reqs:
        if accepted is None:
            break
        if (accepted.scheme == r.scheme and accepted.network == r.network
                and str(accepted.amount) == str(r.amount)
                and (accepted.pay_to == r.pay_to
                     or (str(accepted.pay_to).startswith("0x")
                         and str(accepted.pay_to).lower() == str(r.pay_to).lower()))):
            match = r
            break
    if match is None:
        return await _a2a_payment_required(
            entry, parsed, v1, request, req_id,
            note="payment does not match this skill's accepts (scheme/network/amount/payTo); pay this challenge instead")
    vres = await resource_server.verify_payment(payload_obj, match)
    if not vres.verify.is_valid:
        return await _a2a_payment_required(
            entry, parsed, v1, request, req_id,
            note=f"payment failed verification ({vres.verify.invalid_reason or 'invalid'}); pay this challenge instead")
    result, status = await _a2a_run_handler(entry, req_obj, request)
    if status >= 400:
        return _a2a_reply(req_id, a2a_svc.failed_task(
            f"check failed ({status}): {result.get('error', 'error')} — payment NOT settled", v1))
    sres = await resource_server.settle_payment(payload_obj, match)
    if not sres.success:
        return _a2a_reply(req_id, a2a_svc.failed_task(
            f"settlement failed ({sres.error_reason or 'unknown'}) after a successful check; re-send to retry", v1))
    settlement = {"transaction": sres.transaction, "network": match.network,
                  "payer": sres.payer, "amount": str(match.amount)}
    # Record BEFORE the delivery is released, exactly like the HTTP
    # middleware records before releasing its response; a record
    # failure raises and fails the delivery loudly — never a
    # settled-but-unrecorded A2A sale.
    await _a2a_record_delivery(
        entry, payer=sres.payer or "", tx=sres.transaction,
        network=str(match.network), funding="per_call", ref=None,
        request=request)
    return _a2a_reply(req_id, a2a_svc.completed_task(
        skill=parsed["skill"], result=result, v1=v1, settlement=settlement))


async def _a2a_skill_dispatch(payload: dict, request: Request):
    """Handle a message/send that requests a paid skill, or return
    None (no skill intent — the caller falls back to the free probe
    response in handle_rpc)."""
    params = payload.get("params") or {}
    method = payload.get("method") or ""
    v1 = method[:1].isupper() or (request.headers.get("a2a-version") or "").startswith("1.")
    parsed = a2a_svc.parse_skill_request(params)
    if parsed is None:
        return None
    req_id = payload.get("id")
    skill_key = parsed["skill"].lower().lstrip("/").removeprefix("v1/")
    entry = A2A_SKILLS.get(skill_key)
    if entry is None:
        return _a2a_reply(req_id, a2a_svc.failed_task(
            f"unknown skill '{parsed['skill']}'; available: {', '.join(sorted(A2A_SKILLS))}", v1))
    if not parsed["fleet_pass"]:
        header_pass = (request.headers.get("x-fleet-pass") or "").strip()
        if header_pass:
            parsed["fleet_pass"] = header_pass
    try:
        req_obj = entry["model"](**parsed["params"])
    except ValidationError as e:
        first = e.errors()[0] if e.errors() else {}
        field = ".".join(str(p) for p in first.get("loc", ())) or "params"
        return _a2a_reply(req_id, a2a_svc.failed_task(
            f"invalid parameters for skill '{skill_key}': '{field}': {first.get('msg', 'invalid value')}", v1))
    if parsed["fleet_pass"]:
        return await _a2a_pass_dispatch(entry, parsed, req_obj, v1, req_id, request)
    if parsed["payment"]:
        return await _a2a_paid_dispatch(entry, parsed, req_obj, v1, request, req_id)
    return await _a2a_payment_required(entry, parsed, v1, request, req_id)


from . import sandbox_twins as sandbox_twins_svc
sandbox_twins_svc.register_sandbox_twins(
    app,
    service="route-verdict",
    priced_paths=PRICE_UNITS,
    manifest_samples=samples_svc._manifest()["samples"],
    sample_get=samples_svc.get,
)

def main() -> None:
    import uvicorn

    uvicorn.run("app.main:app", host="0.0.0.0", port=settings.port, reload=False)



# --- x402 browser-agent CORS (fleet upgrade 2026-12-05, item 8) -------------
# Browser-based agents can only pay a route if the 402 challenge is
# readable cross-origin and the payment retry is preflightable: the 402
# must expose PAYMENT-REQUIRED and preflight must allow PAYMENT-SIGNATURE
# (x402 v2) / X-PAYMENT (v1). Before this block, paid routes carried no
# CORS headers at all and OPTIONS returned 405. Payment remains the only
# auth; CORS here grants no data access. Registered last = outermost.
_X402_CORS_ALLOW_HEADERS = "Content-Type, PAYMENT-SIGNATURE, PAYMENT-REQUIRED, X-PAYMENT, Authorization"
_X402_CORS_EXPOSE_HEADERS = "PAYMENT-REQUIRED, PAYMENT-RESPONSE, X-PAYMENT-RESPONSE"


@app.middleware("http")
async def _x402_browser_cors(request: Request, call_next):
    # Match on the /v1/... tail: the PC host runs uvicorn with
    # --root-path /<stall>, and requests arrive prefixed
    # (/route-verdict/v1/...), which must still get CORS headers.
    _p = request.url.path
    if not (_p.startswith("/v1/") or "/v1/" in _p):
        return await call_next(request)
    if request.method == "OPTIONS":
        return JSONResponse(
            {},
            status_code=204,
            headers={
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Methods": "POST, OPTIONS",
                "Access-Control-Allow-Headers": _X402_CORS_ALLOW_HEADERS,
                "Access-Control-Expose-Headers": _X402_CORS_EXPOSE_HEADERS,
                "Access-Control-Max-Age": "600",
                "Vary": "Origin",
            },
        )
    response = await call_next(request)
    response.headers["Access-Control-Allow-Origin"] = "*"
    response.headers["Access-Control-Expose-Headers"] = _X402_CORS_EXPOSE_HEADERS
    response.headers["Vary"] = "Origin"
    return response

if __name__ == "__main__":
    main()
