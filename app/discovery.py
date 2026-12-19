"""Agent-discovery surfaces: x402 manifest, skill.md, llms.txt.

Indexers (x402scan, Bazaar, agentic.market) read these alongside the
live 402 responses, so they must stay consistent with main.py pricing.
RouteVerdict practices what it sells: the output schema below types
EVERY field of the check response — the hollow {"type", "example"}
outputs this service grades other endpoints down for are not shipped
here. A test validates the shipped example against the schema.
"""

from __future__ import annotations

import copy
import json

from .config import Settings
from .nudge import nudge_extension


# x402 v2 "exact"-scheme asset for USDC on Base mainnet (6 decimals) — the
# real ERC-20 contract address, matching the asset the x402 SDK puts in
# the live 402 payment-required challenge. The manifest must mirror the
# challenge exactly or directory validators reject the mismatch.
# Verified 2026-12-10: pinned x402 2.25.0 FastAPI middleware returns
# handler responses >=400 without settling (and cancels on handler
# exception); Fleet-Pass debits refund on >=400/exception in main.py.
# Narrow claim only -- post-settlement ledger/transport failures differ.
HANDLER_ERRORS_UNSETTLED = " Handler errors unsettled."

USDC_ASSET = "0x833589fCD6eDb6E08f4c7C32D4f71b54bdA02913"

# x402scan ownership proof: an EIP-191 personal_sign of this service's bare
# origin URL ("https://route-verdict-production.up.railway.app") by the payTo
# wallet, signed by the owner on 2026-10-24. Published in the manifest below
# and in the OpenAPI x-discovery / x-agentcash-provenance root keys (see
# main.py) so x402scan can verify control of the payment address. This is
# publish-and-verify: the proofs must stay published permanently — removing
# them un-verifies the x402scan listing. DO NOT REMOVE.
OWNERSHIP_PROOFS = [
    "0x8c2ed7029c8144956320b45dc4deb1ad0eccbd23cb7ee02ce0851b8ebea592386af46d9687b85f62424f96374763d3419b48a3107f0a54f4c70c36ba19ba518c1c",
    # ops payTo, EIP-191 bare origin https://route-verdict-production.up.railway.app (2026-12-10, appended)
    "0xd192c25cf705917ac3cd48b8b09f4a0062bc607e41c8ad78a32a5c512537c0bc0ce68d4bc789c3b96b233bcf29439ea821de3c43fca37658b93fe9826af890581b",
    # ops payTo, EIP-191 bare origin https://route-verdict.verdictrow.com (2026-12-10, appended)
    "0xa1d7f045d955bff3713f6cbe2d870bc9ed36884ccb1fe98f977aeb33ea0ac17c13dd119ee27a551c6bfd7aebf099258139b2148117247105579263a5026731ab1c",
]


def _price_to_units(price_usdc: str) -> str:
    """'$0.03' -> '30000' (USDC smallest units, 6 decimals)."""
    return str(int(round(float(price_usdc.replace("$", "").strip()) * 1_000_000)))


# --- Bazaar discovery schemas -------------------------------------------------

CHECK_INPUT_SCHEMA = {
    "type": "object",
    "required": ["resource_url"],
    "properties": {
        "resource_url": {
            "type": "string",
            "description": "Full URL of the x402 resource to audit, e.g. https://service.example.com/v1/endpoint",
        },
    },
}

_REASON_ITEM = {
    "type": "object",
    "required": ["name", "deduction", "detail"],
    "properties": {
        "name": {"type": "string"},
        "deduction": {"type": "integer", "minimum": 0},
        "detail": {"type": "string"},
    },
}

_DEDUCTION_ITEM = {
    "type": "object",
    "required": ["name", "points", "detail"],
    "properties": {
        "name": {"type": "string"},
        "points": {"type": "integer", "minimum": 0},
        "detail": {"type": "string"},
    },
}

_PRESENCE = {
    "type": "object",
    "required": ["status", "unique_payers_30d", "total_calls_30d", "last_called_at", "detail"],
    "properties": {
        "status": {"type": "string", "enum": ["listed", "not_listed", "unknown"]},
        "unique_payers_30d": {"type": ["integer", "null"]},
        "total_calls_30d": {"type": ["integer", "null"]},
        "last_called_at": {"type": ["string", "null"]},
        "detail": {"type": "string"},
    },
}

CHECK_OUTPUT_SCHEMA = {
    "type": "object",
    "required": [
        "resource_url", "checked_at", "verdict", "score", "reasons",
        "liveness", "terms", "schema_quality", "catalog", "diff",
    ],
    "properties": {
        "resource_url": {"type": "string"},
        "checked_at": {"type": "string", "description": "ISO-8601 timestamp of the probe"},
        "verdict": {"type": "string", "enum": ["TRUSTED", "CAUTION", "AVOID"]},
        "score": {
            "type": "number",
            "minimum": 0,
            "maximum": 100,
            "description": "Trust score: 100 (fully trusted) to 0, from the itemized deductions in reasons",
        },
        "reasons": {"type": "array", "items": _REASON_ITEM},
        "liveness": {
            "type": "object",
            "required": ["alive", "http_status", "latency_ms", "method", "x402_valid", "parse_error"],
            "properties": {
                "alive": {"type": "boolean", "description": "The endpoint returned an HTTP response at all"},
                "http_status": {"type": ["integer", "null"]},
                "latency_ms": {"type": ["integer", "null"]},
                "method": {"type": ["string", "null"], "enum": ["GET", "POST", None]},
                "x402_valid": {"type": "boolean", "description": "The response parses as a valid x402 challenge"},
                "parse_error": {"type": ["string", "null"]},
            },
        },
        "terms": {
            "type": "object",
            "required": ["found", "price_usdc", "amount_units", "network", "asset", "pay_to", "scheme", "x402_version"],
            "properties": {
                "found": {"type": "boolean"},
                "price_usdc": {"type": ["string", "null"], "description": "Formatted price like $0.02 for known assets; null when asset decimals are unknown"},
                "amount_units": {"type": ["string", "null"], "description": "Price in asset smallest units, exactly as published"},
                "network": {"type": ["string", "null"]},
                "asset": {"type": ["string", "null"]},
                "pay_to": {"type": ["string", "null"]},
                "scheme": {"type": ["string", "null"]},
                "x402_version": {"type": ["integer", "null"]},
            },
        },
        "schema_quality": {
            "type": "object",
            "required": ["extension_present", "hollow", "score", "deductions"],
            "properties": {
                "extension_present": {"type": "boolean"},
                "hollow": {"type": ["boolean", "null"], "description": "True when the output is example-only/untyped; null when no extension exists"},
                "score": {"type": ["integer", "null"], "description": "0-100; null when no extension exists"},
                "deductions": {"type": "array", "items": _DEDUCTION_ITEM},
            },
        },
        "catalog": {
            "type": "object",
            # settled/x402scan (added 2026-12-18) are always present in
            # live responses but deliberately stay out of "required"
            # and out of CHECK_OUTPUT_EXAMPLE: Settled's extractor drops
            # published samples over ~1.45 KB and the pre-extension
            # example already sits at 1,432 B, so the sample cannot
            # grow without degrading it. The fields are documented
            # here as properties so consumers know the full shape.
            "required": ["cdp_bazaar", "payai"],
            "properties": {
                "cdp_bazaar": _PRESENCE,
                "payai": _PRESENCE,
                "settled": _PRESENCE,
                "x402scan": _PRESENCE,
            },
        },
        "diff": {
            "type": "object",
            "required": ["prior_check", "prior_checked_at", "changes", "summary"],
            "properties": {
                "prior_check": {"type": "boolean"},
                "prior_checked_at": {"type": ["string", "null"]},
                "changes": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "required": ["field", "before", "after", "detail"],
                        "properties": {
                            "field": {"type": "string"},
                            "before": {"type": ["string", "null"]},
                            "after": {"type": ["string", "null"]},
                            "detail": {"type": "string"},
                        },
                    },
                },
                "summary": {"type": "string"},
            },
        },
    },
}

CHECK_INPUT_EXAMPLE = {
    "resource_url": "https://token-verdict.verdictrow.com/v1/verdict",
}

CHECK_OUTPUT_EXAMPLE = {
    "resource_url": "https://token-verdict.verdictrow.com/v1/verdict",
    "checked_at": "2026-10-21T20:00:00+00:00",
    "verdict": "TRUSTED",
    "score": 85.0,
    "reasons": [
        {
            "name": "not listed in CDP Bazaar",
            "deduction": 10,
            "detail": "payTo wallet has 0 CDP Bazaar resources; this URL is not among them.",
        },
        {
            "name": "not listed in PayAI index",
            "deduction": 5,
            "detail": "PayAI reports no catalog row for this resource (it catalogs only its own facilitator's settlements).",
        },
    ],
    "liveness": {
        "alive": True,
        "http_status": 402,
        "latency_ms": 312,
        "method": "GET",
        "x402_valid": True,
        "parse_error": None,
    },
    "terms": {
        "found": True,
        "price_usdc": "$0.02",
        "amount_units": "20000",
        "network": "eip155:8453",
        "asset": USDC_ASSET,
        "pay_to": "0xb33552AD6a8Db13Da464674C40b90A82f80C79D5",
        "scheme": "exact",
        "x402_version": 2,
    },
    "schema_quality": {
        "extension_present": True,
        "hollow": False,
        "score": 100,
        "deductions": [],
    },
    "catalog": {
        "cdp_bazaar": {
            "status": "not_listed",
            "unique_payers_30d": None,
            "total_calls_30d": None,
            "last_called_at": None,
            "detail": "payTo wallet has 0 CDP Bazaar resources; this URL is not among them.",
        },
        "payai": {
            "status": "not_listed",
            "unique_payers_30d": None,
            "total_calls_30d": None,
            "last_called_at": None,
            "detail": "PayAI reports no catalog row for this resource.",
        },
    },
    "diff": {
        "prior_check": False,
        "prior_checked_at": None,
        "changes": [],
        "summary": "no prior check on record",
    },
}


def _challenge_capped_schema(schema: dict, max_property_levels: int = 2) -> dict:
    """C2 challenge-only schema (2026-12-14 header budget): nested
    description strings stripped and schema nesting capped at two
    property levels (properties/required beyond the cap dropped).
    Top-level names, types and required survive, the example stays
    full, and the full constant remains in the manifest/OpenAPI and
    other discovery surfaces."""
    def strip(node):
        if isinstance(node, dict):
            return {k: strip(v) for k, v in node.items()
                    if not (k == "description" and isinstance(v, str))}
        if isinstance(node, list):
            return [strip(v) for v in node]
        return copy.deepcopy(node)

    def walk(node, level):
        if not isinstance(node, dict):
            return node
        capped = level >= max_property_levels and "properties" in node
        out = {}
        for key, value in node.items():
            if key == "properties":
                if level >= max_property_levels:
                    continue
                out[key] = {n: walk(v, level + 1) for n, v in value.items()}
            elif key == "required" and capped:
                continue
            elif isinstance(value, dict):
                out[key] = walk(value, level)
            else:
                out[key] = copy.deepcopy(value)
        return out

    return walk(strip(schema), 0)


def fleet_pass_extension(price_units: int, price_display: str) -> dict:
    """Fleet Pass pointer for the 402 challenge (Next-20 item 13).

    Challenge-only header budget (2026-12-14, /v1/check is this
    stall's only priced route): product/buy/pass_price_usd/header
    only, without the long value/call-count/entitlement prose. The
    pass still works and is still advertised; full terms remain on
    StallRow's fleet-pass and discovery surfaces. price_units/
    price_display stay in the signature for call-site compatibility;
    payment terms themselves are in accepts.
    """
    _ = (price_units, price_display)
    return {
        "info": {
            "product": "Fleet Pass",
            "buy": "POST https://stall-row.verdictrow.com/v1/fleet-pass",
            "pass_price_usd": "5.00",
            "header": "x-fleet-pass",
        }
    }


def bazaar_extension() -> dict:
    """The x402 Bazaar discovery extension for POST /v1/check, in the
    canonical v2 shape: `info` carries the values (example input AND a
    full example output with its typed schema); `schema` is the JSON
    Schema OF THE INFO OBJECT (properties input/output), which is what
    facilitator-side validators check the info against. Mirrors the
    output of the SDK's declare_discovery_extension for a body route,
    with info.input.method present at rest."""
    return {
        "info": {
            "input": {
                "type": "http",
                "method": "POST",
                "bodyType": "json",
                "body": CHECK_INPUT_EXAMPLE,
            },
            "output": {
                "type": "json",
                "example": CHECK_OUTPUT_EXAMPLE,
                # C2 challenge-only: descriptions stripped, two
                # property levels; full schema in manifest/OpenAPI.
                "schema": _challenge_capped_schema(CHECK_OUTPUT_SCHEMA),
            },
        },
        "schema": {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "type": "object",
            "properties": {
                "input": {
                    "type": "object",
                    "properties": {
                        "type": {"type": "string", "const": "http"},
                        "method": {"type": "string", "enum": ["POST", "PUT", "PATCH"]},
                        "bodyType": {"type": "string", "enum": ["json", "form-data", "text"]},
                        "body": CHECK_INPUT_SCHEMA,
                    },
                    "required": ["type", "method", "bodyType", "body"],
                    "additionalProperties": False,
                },
                "output": {
                    "type": "object",
                    "properties": {
                        "type": {"type": "string"},
                        # A: meta-schema does not repeat the output schema.
                        "example": {"type": "object"},
                        "schema": {"type": "object"},
                    },
                    "required": ["type"],
                },
            },
            "required": ["input"],
        },
    }


def x402_manifest(settings: Settings, base_url: str) -> dict:
    # accepts[] mirrors the live 402 challenge so directory validators
    # (Agent Bazaar, x402scan) accept the manifest.
    accepts = [
        {
            "scheme": "exact",
            "network": settings.network,
            "amount": _price_to_units(settings.price_usdc),
            "asset": USDC_ASSET,
            "payTo": settings.pay_to,
            "maxTimeoutSeconds": 300,
        }
    ]
    manifest = {
        "x402Version": 2,
        "service": settings.service_name,
        "description": (
            "Trust checks for x402 endpoints: send any paid resource URL, "
            "get a TRUSTED / CAUTION / AVOID verdict with a 0-100 score, "
            "an itemized deduction list, catalog presence in the CDP "
            "Bazaar, PayAI, Settled and x402scan indexes, and a diff "
            "against the last check. "
            f"No API key, no signup, {settings.price_usdc} USDC per check. "
            "Use this when an agent, monitor, or inspector needs to "
            "verify an x402 route before paying it or relying on it."
        ),
        "network": settings.network,
        "payTo": settings.pay_to,
        "ownershipProofs": OWNERSHIP_PROOFS,
        # The nudge inbox: this stall accepts signed fleet-health
        # nudges (app/nudge.py; spec in x402-loop-kits).
        # A top-level extension, NOT a resource — inbound mail is
        # free and the priced route count does not move.
        "extensions": {"nudge": nudge_extension(base_url), "mcp": dict(MCP_SERVER), "quickstart": dict(QUICKSTART), "gradeability": gradeability_extension(base_url), "verdict_row": verdict_row_extension(base_url)},
        "resources": [
            {
                "resource": f"{base_url}/v1/check",
                "method": "POST",
                "price": settings.price_usdc,
                "scheme": "exact",
                "mimeType": "application/json",
                "description": (
                    'Trust & liveness check for one x402 resource URL: live 402 probe (the probe sends no payment to the target), terms, discovery-schema quality, catalog presence, diff. Use this when auditing an unfamiliar x402 endpoint before paying or relying on it.'
                ),
                "tags": ["x402-endpoint-check", "endpoint-verification", "liveness", "preflight", "drift"],
                "accepts": accepts,
                "inputSchema": {**CHECK_INPUT_SCHEMA, "example": CHECK_INPUT_EXAMPLE},
                "outputSchema": {**CHECK_OUTPUT_SCHEMA, "example": CHECK_OUTPUT_EXAMPLE},
            },
            {
                "resource": f"{base_url}/quote",
                "method": "GET",
                "price": "$0.00",
                "description": "Free price quote for the paid endpoint",
            },
        ],
    }
    for _r in manifest["resources"]:
        if _r.get("price") not in (None, "$0.00"):
            _r["description"] += HANDLER_ERRORS_UNSETTLED
    return manifest



# --- agent card -------------------------------------------------------------
# The A2A-style card served at /.well-known/agent-card.json. It is
# DERIVED from the x402 manifest above — same resources, same prices,
# same payTo — so the card can never drift from the discovery doc the
# directories already read. Skills mirror the priced routes; the
# services[] entries carry each route's endpoint + atomic amount in
# the shape card verifiers (including the fleet's own
# /v1/agent-card-verify on StallRow) read. No capability is claimed
# that the service does not have: no streaming, no A2A task push
# notifications. The one extension declared is a2a-x402: the service
# does take payment via the x402 protocol (the live 402 on every priced
# route), and the declaration follows the a2a-x402 v0.1 spec exactly
# (google-agentic-commerce/a2a-x402, spec §3) so card checkers such as
# PayAPI Market's free check can confirm it.

CARD_NAME = "RouteVerdict"

# a2a-x402 v0.1 extension declaration (spec §2/§3: canonical URI,
# recommended required: true for monetized skills).
A2A_X402_EXTENSION = {
    "uri": "https://github.com/google-a2a/a2a-x402/v0.1",
    "description": "Supports payments using the x402 protocol for on-chain settlement.",
    "required": True,
}
CARD_PROVIDER = {"organization": "Verdict Row", "url": "https://github.com/QuincyGB", "email": "patrol@verdictrow.com"}

# The MCP server for this stall: a stdio wrapper (source-only — run by
# the caller's own MCP host, not hosted here). Canonical reference is
# the repo and its server.json manifest.
MCP_SERVER = {
    "name": "io.github.QuincyGB/route-verdict-mcp",
    "title": "RouteVerdict MCP server",
    "transport": "stdio",
    "repository": "https://github.com/QuincyGB/route-verdict-mcp",
    "manifest": "https://github.com/QuincyGB/route-verdict-mcp/blob/main/server.json",
}

# The Inspector Quickstart Pack: one page per language (curl /
# Python / TypeScript), hosted canonically on StallRow at
# /quickstart/<lang>. Every stall links the same canonical pages;
# the URLs are absolute because the pack lives on StallRow's origin
# no matter which stall's discovery doc a reader started from.
QUICKSTART = {
    "title": "Inspector Quickstart Pack",
    "curl": "https://stall-row.verdictrow.com/quickstart/curl",
    "python": "https://stall-row.verdictrow.com/quickstart/python",
    "typescript": "https://stall-row.verdictrow.com/quickstart/typescript",
}

# The Gradeability Self-Test Report: a free public page publishing this
# stall's latest self-test (listed price vs live 402 amount per priced
# route, challenge parse, spec checks, last standing-checker result).
# Committed at app/data/gradeability-report.json, served verbatim at
# /.well-known/gradeability-report.json; linked from the manifest
# extensions, the agent card, skill.md and llms.txt.
GRADEABILITY_REPORT_PATH = "/.well-known/gradeability-report.json"


def gradeability_extension(base_url: str) -> dict:
    return {
        "title": "Gradeability Self-Test Report",
        "report": f"{base_url}{GRADEABILITY_REPORT_PATH}",
    }


# The Fleet Discovery Bundle + the registry-generated A2A dialect card:
# committed at app/data/verdict-row.json and app/data/a2a-agent-card.json
# (generated + bundle signed VM-side by the fleet's discovery_bundle.py
# FROM route_registry.json), served verbatim at
# /.well-known/verdict-row.json and /.well-known/a2a-agent-card.json;
# linked from the manifest extensions, the agent card, skill.md and
# llms.txt. The bundle is ONE signed index of all five stalls — one
# fetch walks the entire row. The A2A card sits ALONGSIDE the existing
# /.well-known/agent-card.json (already A2A-shaped; its path/shape are
# unchanged) for readers that look for an explicitly-named A2A card.
VERDICT_ROW_BUNDLE_PATH = "/.well-known/verdict-row.json"
A2A_AGENT_CARD_PATH = "/.well-known/a2a-agent-card.json"
LLMS_FULL_PATH = "/llms-full.txt"


def verdict_row_extension(base_url: str) -> dict:
    return {
        "title": "Verdict Row Fleet Discovery Bundle + A2A agent card",
        "bundle": f"{base_url}{VERDICT_ROW_BUNDLE_PATH}",
        "a2a_agent_card": f"{base_url}{A2A_AGENT_CARD_PATH}",
    }



def _skill_name(path: str) -> str:
    return path.rstrip("/").rsplit("/", 1)[-1].replace("-", " ").title()


def agent_card(settings: Settings, base_url: str) -> dict:
    manifest = x402_manifest(settings, base_url)
    skills: list[dict] = []
    services: list[dict] = []
    for r in manifest["resources"]:
        if r.get("method") != "POST":
            continue  # free reads (the quote) are not skills
        resource = r["resource"]
        path = resource[len(base_url):] if resource.startswith(base_url) else resource
        base_accept = next(
            (a for a in r.get("accepts") or [] if a.get("network") == settings.network),
            None,
        )
        skills.append(
            {
                "id": path.strip("/").replace("/", "-"),
                "name": _skill_name(path),
                "description": r["description"],
                "tags": r.get("tags") or [],
                "examples": (
                    [json.dumps(CHECK_INPUT_EXAMPLE)]
                    if path == "/v1/check"
                    else []
                ),
                "inputModes": ["application/json"],
                "outputModes": ["application/json"],
            }
        )
        entry = {"name": path, "endpoint": resource}
        if base_accept is not None:
            entry["amount"] = str(base_accept["amount"])
        services.append(entry)
    return {
        "protocolVersion": "0.3.0",
        "agentGalaxySlug": "route-verdict",
        "name": CARD_NAME,
        "description": manifest["description"],
        "url": base_url,
        "provider": CARD_PROVIDER,
        "contactEmail": "patrol@verdictrow.com",
        "version": "1.0.0",
        "documentationUrl": f"{base_url}/llms.txt",
        "capabilities": {
            "streaming": False,
            "pushNotifications": False,
            "stateTransitionHistory": False,
            "extensions": [dict(A2A_X402_EXTENSION)],
        },
        "defaultInputModes": ["application/json"],
        "defaultOutputModes": ["application/json"],
        "skills": skills,
        "services": services,
        "x402": {
            "version": 2,
            "scheme": "exact",
            "discovery": f"{base_url}/.well-known/x402",
            "payTo": settings.pay_to,
            "network": settings.network,
            "asset": USDC_ASSET,
        },
        "mcp": dict(MCP_SERVER),
        "quickstart": dict(QUICKSTART),
        "gradeability": gradeability_extension(base_url),

        "verdict_row": verdict_row_extension(base_url),
    }


def skill_md(settings: Settings, base_url: str) -> str:
    return f"""# {settings.service_name} — trust & liveness checks for x402 endpoints (x402)

Send any x402 resource URL, get a trust verdict on the endpoint itself.
Pay {settings.price_usdc} USDC per call on Base (`{settings.network}`) via the
x402 protocol — no API key needed.

## Paid endpoint

`POST {base_url}/v1/check`

Body (JSON):
- `resource_url` (required): full URL of the x402 resource to audit,
  e.g. `https://token-verdict.verdictrow.com/v1/verdict`

The check is observation-only: RouteVerdict requests the target WITHOUT
paying it, parses its 402 challenge, and never sends it money. Returns:

- `verdict` (TRUSTED / CAUTION / AVOID) and `score` (0-100 trust score)
- `reasons` — every deduction that produced the score, itemized
- `liveness` — alive?, HTTP status, latency, whether the 402 parses as x402
- `terms` — price, network, asset, payTo from the live challenge
- `schema_quality` — is the Bazaar discovery schema real and typed, or
  hollow ({{"type", "example"}} only)? Scored 0-100 with named deductions
- `catalog` — is the resource listed in the CDP Bazaar / PayAI / Settled /
  x402scan indexes? (Settled and x402scan presence is reported, not scored;
  `unknown` means the lookup failed — never a fabricated "not listed")
- `diff` — what changed since the previous check of the same URL (price,
  payTo, schema score, listing presence, liveness); schema-score
  stability and contract stability are reported as separate axes — an
  output field changing type (string -> number) is a contract change
  even when the schema-quality score does not move; a first check says
  "no prior check on record"

## Free endpoints

- `GET {base_url}/quote` — price, network, payTo
- `GET {base_url}/health` — liveness (includes check-store durability)
- `GET {base_url}/v1/history?resource_url=<url>` — every stored check
  for one resource, oldest first; each diff also carries a structured
  `field_changes` array (path, op, before, after, severity, category)
  beside the legacy prose `changes[]`
- `GET {base_url}/.well-known/x402` — machine-readable manifest
- `GET {base_url}/.well-known/agent-card.json` — A2A agent card (skills mirror the priced routes)
- `GET {base_url}/.well-known/stability-manifest.json` — signed pinned-route stability manifest (prices + schema fingerprints, pinned under an agent-wallet signature)
- `GET {base_url}/.well-known/gradeability-report.json` — Gradeability Self-Test Report (latest self-test: listed price vs live 402 per priced route, challenge parse, spec checks, standing-checker result; signed, free)
- `GET {base_url}/.well-known/verdict-row.json` — Verdict Row Fleet Discovery Bundle (signed index of all five stalls: discovery docs, stability manifests, agent cards, gradeability reports, MCP server.json, fleet tools/status and feeds; one fetch walks the whole row, free)
- `GET {base_url}/.well-known/a2a-agent-card.json` — A2A agent card (registry-generated dialect twin of /.well-known/agent-card.json: skills mirror the priced routes at their registry prices, free)
- `GET {base_url}/llms-full.txt` — llms-full.txt, the long-form companion to llms.txt (full route docs with worked request/response examples, pack mechanics, Recheck feed + hash-chain spec, watch/corrections policy; generated from the fleet route registry, free)
- MCP server (stdio, run it in your own MCP host): https://github.com/QuincyGB/route-verdict-mcp — manifest (server.json): https://github.com/QuincyGB/route-verdict-mcp/blob/main/server.json — tools wrap the priced route (/v1/check)
- Inspector Quickstart Pack (curl / Python / TypeScript): https://stall-row.verdictrow.com/quickstart/curl · https://stall-row.verdictrow.com/quickstart/python · https://stall-row.verdictrow.com/quickstart/typescript — one-page integration path: pin Recheck + RouteVerdict, read the feed, register a watch, fund a pack
- Verdict Row Tools Index: https://stall-row.verdictrow.com/tools — every stall, every priced route + price, key surfaces (agent card, stability manifest, gradeability report, MCP, SDK status); machine-readable: https://stall-row.verdictrow.com/tools.json
- Verdict Row Fleet Status: https://stall-row.verdictrow.com/status — last-check status for every priced route in the fleet, rendered from the standing checker's own state (snapshot, timestamps on the page; JSON twin: https://stall-row.verdictrow.com/status.json)
- Free samples: `GET {base_url}/samples` — one sample response per priced route on this stall (recorded responses and schema-examples, labelled in-band: sample=true, live=false); `GET {base_url}/sample/<route-slug>` for a single route
- Sandbox twins (free): `GET {base_url}/sandbox` lists a free sandbox twin of every priced route on this stall — POST to {base_url}/sandbox plus the priced route's path (same request schema and validation, no payment leg, deterministic fixture delivery marked sandbox=true, never a real delivery); edge-case scenarios normal / rotated_payto / drifted_schema / flagged_wallet via the X-Sandbox-Scenario header
- Verdict Row Public Changelog: https://stall-row.verdictrow.com/changelog.atom — subscribable Atom feed of fleet route / price / stability-manifest changes (JSON twin: https://stall-row.verdictrow.com/changelog.json)

## Honest limits

RouteVerdict reads what an endpoint publishes and what the public
catalogs hold. It does not settle a test payment to the target, does not
measure response quality of the paid payload, and cannot see inside the
target's wallet — payTo *changes* are flagged by the diff, not explained.
"""


def llms_txt(settings: Settings, base_url: str) -> str:
    return f"""# {settings.service_name}

Paid API: trust & liveness checks for x402 endpoints. Price: {settings.price_usdc} USDC per call, x402 v2, network {settings.network}.

## Endpoints

- POST {base_url}/v1/check — paid. Body: {{"resource_url": str}}
- GET {base_url}/quote — free price quote
- GET {base_url}/health — free liveness check
- GET {base_url}/v1/history?resource_url=<url> — free; stored check history for one resource
- GET {base_url}/.well-known/x402 — manifest
- GET {base_url}/.well-known/agent-card.json — A2A agent card (skills mirror the priced routes)
- GET {base_url}/.well-known/stability-manifest.json — signed pinned-route stability manifest (prices + schema fingerprints)
- GET {base_url}/.well-known/gradeability-report.json — Gradeability Self-Test Report (latest self-test: listed vs live 402 per priced route; signed, free)
- GET {base_url}/.well-known/verdict-row.json — Verdict Row Fleet Discovery Bundle (signed index of all five stalls: discovery docs, stability manifests, agent cards, gradeability reports, MCP server.json, fleet tools/status and feeds; one fetch walks the whole row, free)
- GET {base_url}/.well-known/a2a-agent-card.json — A2A agent card (registry-generated dialect twin of /.well-known/agent-card.json: skills mirror the priced routes at their registry prices, free)
- GET {base_url}/llms-full.txt — llms-full.txt, the long-form companion to llms.txt (full route docs with worked request/response examples, pack mechanics, Recheck feed + hash-chain spec, watch/corrections policy; generated from the fleet route registry, free)
- MCP server (stdio, run it in your own MCP host): https://github.com/QuincyGB/route-verdict-mcp — manifest (server.json): https://github.com/QuincyGB/route-verdict-mcp/blob/main/server.json — tools wrap the priced route (/v1/check)
- Inspector Quickstart Pack (curl / Python / TypeScript): https://stall-row.verdictrow.com/quickstart/curl · https://stall-row.verdictrow.com/quickstart/python · https://stall-row.verdictrow.com/quickstart/typescript — one-page integration path: pin Recheck + RouteVerdict, read the feed, register a watch, fund a pack
- Verdict Row Tools Index: https://stall-row.verdictrow.com/tools — every stall, every priced route + price, key surfaces (agent card, stability manifest, gradeability report, MCP, SDK status); machine-readable: https://stall-row.verdictrow.com/tools.json
- Verdict Row Fleet Status: https://stall-row.verdictrow.com/status — last-check status for every priced route in the fleet, rendered from the standing checker's own state (snapshot, timestamps on the page; JSON twin: https://stall-row.verdictrow.com/status.json)
- Free samples: `GET {base_url}/samples` — one sample response per priced route on this stall (recorded responses and schema-examples, labelled in-band: sample=true, live=false); `GET {base_url}/sample/<route-slug>` for a single route
- Sandbox twins (free): `GET {base_url}/sandbox` lists a free sandbox twin of every priced route on this stall — POST to {base_url}/sandbox plus the priced route's path (same request schema and validation, no payment leg, deterministic fixture delivery marked sandbox=true, never a real delivery); edge-case scenarios normal / rotated_payto / drifted_schema / flagged_wallet via the X-Sandbox-Scenario header
- Verdict Row Public Changelog: https://stall-row.verdictrow.com/changelog.atom — subscribable Atom feed of fleet route / price / stability-manifest changes (JSON twin: https://stall-row.verdictrow.com/changelog.json)
"""
