"""Authenticated, ordered delivery of the private vault's operator hold policy.

Only the named main-branch GitHub workflow can update this single PG row.
No marketplace calls, worker launch, credential export, or in-memory fallback.
"""
from __future__ import annotations

import json
import os
import re
import time
from functools import lru_cache

import jwt

from src.services.percenty_takeover import Hold
from src.services.percenty_takeover_holds import validate

KEY = "percenty:operator-holds:v1"
ISSUER = "https://token.actions.githubusercontent.com"
AUDIENCE = "gogabridj-price-holds"
REPO = "Kohgane/kohgane-vault"
WORKFLOW = REPO + "/.github/workflows/gogabridj-holds.yml@refs/heads/main"
MAX_BODY = 1024 * 1024
FIELDS = {"version", "source", "observed_at", "source_blob_sha", "accounts", "digest"}


def enabled():
    return os.getenv("PERCENTY_PRICE_HOLD_STORE") == "postgres"


@lru_cache(maxsize=1)
def _keys():
    return jwt.PyJWKClient(ISSUER + "/.well-known/jwks", timeout=8, lifespan=300)


def _positive(value):
    if not isinstance(value, str) or not re.fullmatch(r"[1-9][0-9]{0,17}", value):
        raise Hold("operator_holds_sender_invalid")
    return int(value)


def verify_token(token):
    try:
        if not token or len(token) > 16384:
            raise ValueError
        header = jwt.get_unverified_header(token)
        if header.get("alg") != "RS256" or not isinstance(header.get("kid"), str):
            raise ValueError
        claims = jwt.decode(token, _keys().get_signing_key_from_jwt(token).key,
                            algorithms=["RS256"], issuer=ISSUER, audience=AUDIENCE,
                            options={"require": ["exp", "iat", "nbf", "sub", "jti", "aud", "iss"]})
        expected = {"repository": REPO, "repository_id": "1337910027",
                    "repository_owner_id": "226647685", "ref": "refs/heads/main",
                    "workflow_ref": WORKFLOW, "runner_environment": "github-hosted"}
        subjects = {"repo:" + REPO + ":ref:refs/heads/main",
                    "repo:Kohgane@226647685/kohgane-vault@1337910027:ref:refs/heads/main"}
        if (any(claims.get(k) != v for k, v in expected.items())
                or claims["sub"] not in subjects
                or claims.get("event_name") not in {"push", "schedule", "workflow_dispatch"}
                or not re.fullmatch(r"[0-9a-f]{40}", str(claims.get("sha", "")))
                or claims.get("workflow_sha") != claims["sha"]
                or not 0 <= time.time() - claims["iat"] <= 300):
            raise ValueError
        for k in ("run_number", "run_attempt", "run_id"):
            _positive(claims.get(k))
        return claims
    except (jwt.PyJWTError, ValueError, TypeError, KeyError, OSError):
        raise Hold("operator_holds_sender_invalid") from None


def envelope(data, claims, *, now):
    data = validate(data, now=now)
    if (set(data) != FIELDS or not 0 <= now - data["observed_at"] <= 300
            or data["observed_at"] < claims["iat"] - 120):
        raise Hold("operator_holds_delivery_invalid")
    return {"snapshot": data, "run_number": _positive(claims["run_number"]),
            "run_attempt": _positive(claims["run_attempt"]), "run_id": claims["run_id"],
            "source_commit": claims["sha"], "received_at": now}


def _ordered(current, incoming):
    """Older jobs and reruns cannot renew old policy after a newer delivery."""
    if current is None:
        return True
    try:
        old = current["snapshot"]
        validate(old, now=old["observed_at"])
        for field in ("run_number", "run_attempt"):
            if type(current[field]) is not int or current[field] < 1:
                raise ValueError
        rank = incoming["run_number"], incoming["run_attempt"]
        previous = current["run_number"], current["run_attempt"]
        if rank == previous:
            if (incoming["snapshot"] == old and incoming["source_commit"] == current["source_commit"]
                    and incoming["run_id"] == current["run_id"]):
                return False
            raise Hold("operator_holds_delivery_conflict")
        if rank < previous or incoming["snapshot"]["observed_at"] < old["observed_at"]:
            raise Hold("operator_holds_delivery_superseded")
        return True
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, Hold):
            raise
        raise Hold("operator_holds_store_invalid") from None


def _pg():
    from src.db import pg
    if not pg.pg_enabled():
        raise Hold("operator_holds_store_unavailable")
    return pg


def save(incoming):
    try:
        with _pg().tx() as cur:
            cur.execute("SET LOCAL lock_timeout = '3000ms'")
            cur.execute("SET LOCAL statement_timeout = '8000ms'")
            cur.execute("SELECT pg_advisory_xact_lock(72131301)")
            cur.execute("SELECT value FROM app_state WHERE key=%s FOR UPDATE", (KEY,))
            row = cur.fetchone()
            current = row[0] if row else None
            changed = _ordered(current, incoming)
            if changed:
                cur.execute("INSERT INTO app_state (key,value,updated_at) VALUES (%s,%s::jsonb,now()) "
                            "ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value,updated_at=now()",
                            (KEY, json.dumps(incoming)))
        # The tx context commits before reporting a successful receipt.
        return changed
    except Hold:
        raise
    except Exception:
        raise Hold("operator_holds_store_unavailable") from None


def load(*, now):
    try:
        with _pg().tx() as cur:
            cur.execute("SELECT value FROM app_state WHERE key=%s", (KEY,))
            row = cur.fetchone()
        if not row:
            raise Hold("operator_holds_snapshot_required")
        return validate(row[0]["snapshot"], now=now)
    except Hold:
        raise
    except Exception:
        raise Hold("operator_holds_store_unavailable") from None


def receipt(data):
    return {"digest": data["digest"], "source_blob_sha": data["source_blob_sha"],
            "observed_at": data["observed_at"],
            "accounts": {a: len(ids) for a, ids in data["accounts"].items()}}
