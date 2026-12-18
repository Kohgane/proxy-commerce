"""Account-scoped operator price holds for Coupang takeover writes.

The operator supplies a fresh, complete export of the authoritative vault file.
This is a bounded snapshot, not a live synchronization or a scheduler lock.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import os
import re
import zlib

from src.services.percenty_takeover import Hold, fingerprint, fresh

ACCOUNTS = {"gogane", "woojoo"}
MAX_AGE = 86400
MAX_SNAPSHOT_BYTES = 1024 * 1024
SOURCE = "Kohgane/kohgane-vault:radar/price_hold.json"


def _unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def snapshot(source_text, *, observed_at):
    """Compact a just-verified vault export; retain its exact Git blob identity."""
    try:
        data = json.loads(source_text, object_pairs_hook=_unique_object)
        if not isinstance(data, dict):
            raise ValueError
        accounts = {a: [] for a in sorted(ACCOUNTS)}
        for sid, row in data.items():
            if (not re.fullmatch(r"[1-9][0-9]*", sid) or not isinstance(row, dict)
                    or row.get("acc") not in ACCOUNTS):
                raise ValueError
            accounts[row["acc"]].append(sid)
        raw = source_text.encode("utf-8")
        result = {"version": 1, "source": SOURCE, "observed_at": observed_at,
                  "source_blob_sha": hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest(),
                  "accounts": {a: sorted(ids) for a, ids in accounts.items()}}
        result["digest"] = fingerprint(result)
        return result
    except (ValueError, TypeError, AttributeError):
        raise Hold("operator_holds_export_invalid") from None


def validate(data, *, now):
    try:
        if not isinstance(data, dict):
            raise ValueError
        payload = dict(data)
        digest = payload.pop("digest", None)
        if (digest != fingerprint(payload) or type(data.get("version")) is not int
                or data["version"] != 1 or data.get("source") != SOURCE
                or not re.fullmatch(r"[0-9a-f]{40}", str(data.get("source_blob_sha", "")))):
            raise ValueError
        accounts = data.get("accounts")
        if not isinstance(accounts, dict) or set(accounts) != ACCOUNTS:
            raise ValueError
        for ids in accounts.values():
            if (not isinstance(ids, list) or any(not isinstance(s, str) or not re.fullmatch(r"[1-9][0-9]*", s) for s in ids)
                    or len(set(ids)) != len(ids)):
                raise ValueError
        fresh(data.get("observed_at"), now, MAX_AGE)
        return data
    except Hold:
        raise Hold("operator_holds_stale_or_future") from None
    except (ValueError, TypeError, AttributeError):
        raise Hold("operator_holds_snapshot_invalid") from None


def require_allowed(listing, *, now, path=None):
    """Read again for each send; never turn missing/corrupt evidence into []."""
    account, sid = listing.get("account"), str(listing.get("seller_product_id") or "")
    if (listing.get("market") != "coupang" or account not in ACCOUNTS
            or not re.fullmatch(r"[1-9][0-9]*", sid)):
        raise Hold("operator_holds_listing_identity_missing")
    from src.services import percenty_hold_sync
    if os.getenv("PERCENTY_PRICE_HOLD_STORE", "") not in ("", "postgres"):
        raise Hold("operator_holds_store_invalid")
    if percenty_hold_sync.enabled():
        # The shared live policy is authoritative; an explicit old file cannot
        # override a hold that arrived on another process after preparation.
        data = percenty_hold_sync.load(now=now)
        if sid in data["accounts"][account]:
            raise Hold("operator_fixed_price_hold")
        return {"source_blob_sha": data["source_blob_sha"], "digest": data["digest"]}
    path = path or os.getenv("PERCENTY_PRICE_HOLD_PATH")
    encoded = os.getenv("PERCENTY_PRICE_HOLD_B64") if not path else None
    if not path and not encoded:
        raise Hold("operator_holds_snapshot_required")
    try:
        if path:
            with open(path, "rb") as f:
                raw = f.read(MAX_SNAPSHOT_BYTES + 1)
        else:
            if len(encoded) > MAX_SNAPSHOT_BYTES:
                raise ValueError
            with gzip.GzipFile(fileobj=io.BytesIO(base64.b64decode(encoded, validate=True))) as f:
                raw = f.read(MAX_SNAPSHOT_BYTES + 1)
        if len(raw) > MAX_SNAPSHOT_BYTES:
            raise ValueError
        data = json.loads(raw, object_pairs_hook=_unique_object)
    except (OSError, ValueError, TypeError, EOFError, zlib.error):
        raise Hold("operator_holds_snapshot_unreadable") from None
    data = validate(data, now=now)
    if sid in data["accounts"][account]:
        raise Hold("operator_fixed_price_hold")
    return {"source_blob_sha": data["source_blob_sha"], "digest": data["digest"]}
