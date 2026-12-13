"""Stdlib-only vault policy delivery. No credentials or source rows in logs."""
import argparse
import hashlib
import json
import os
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request

SOURCE = "Kohgane/kohgane-vault:radar/price_hold.json"
TARGETS = ("https://kohganepercentiii.com/cron/operator-price-holds",
           "https://proxy-commerce.onrender.com/cron/operator-price-holds")


def unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("duplicate source key")
        out[key] = value
    return out


def compact(raw, observed_at):
    rows = json.loads(raw, object_pairs_hook=unique)
    if not isinstance(rows, dict):
        raise ValueError("invalid source")
    accounts = {"gogane": [], "woojoo": []}
    for sid, row in rows.items():
        if (not isinstance(sid, str) or not sid.isascii() or not sid.isdigit()
                or sid.startswith("0") or not isinstance(row, dict) or row.get("acc") not in accounts):
            raise ValueError("invalid source entry")
        accounts[row["acc"]].append(sid)
    data = {"version": 1, "source": SOURCE, "observed_at": observed_at,
            "source_blob_sha": hashlib.sha1(b"blob " + str(len(raw)).encode() + b"\0" + raw).hexdigest(),
            "accounts": {a: sorted(ids) for a, ids in accounts.items()}}
    encoded = json.dumps(data, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()
    data["digest"] = hashlib.sha256(encoded).hexdigest()
    return data


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("redirect refused")


def main():
    argparse.ArgumentParser(description=__doc__).parse_args()
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    if commit != os.environ.get("GITHUB_SHA") or os.environ.get("GITHUB_REF") != "refs/heads/main":
        raise ValueError("workflow checkout mismatch")
    raw = subprocess.check_output(["git", "cat-file", "blob", "HEAD:radar/price_hold.json"])
    if len(raw) > 8 * 1024 * 1024:
        raise ValueError("source too large")
    data = compact(raw, time.time())
    actual_blob = subprocess.check_output(["git", "rev-parse", "HEAD:radar/price_hold.json"], text=True).strip()
    if data["source_blob_sha"] != actual_blob:
        raise ValueError("source identity mismatch")
    payload = json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode()
    if len(payload) > 1024 * 1024:
        raise ValueError("snapshot too large")
    opener = urllib.request.build_opener(NoRedirect())
    request_url = os.environ["ACTIONS_ID_TOKEN_REQUEST_URL"]
    request_url += ("&" if "?" in request_url else "?") + "audience=gogabridj-price-holds"
    req = urllib.request.Request(request_url, headers={
        "Authorization": "Bearer " + os.environ["ACTIONS_ID_TOKEN_REQUEST_TOKEN"]})
    with opener.open(req, timeout=15) as response:
        token = json.load(response)["value"]
    print("::add-mask::" + token, flush=True)
    expected = {"digest": data["digest"], "source_blob_sha": actual_blob,
                "observed_at": data["observed_at"],
                "accounts": {a: len(v) for a, v in data["accounts"].items()}}
    for target in TARGETS:
        req = urllib.request.Request(target, data=payload, method="POST", headers={
            "Authorization": "Bearer " + token, "Content-Type": "application/json"})
        with opener.open(req, timeout=30) as response:
            result = json.load(response)
        if result.get("ok") is not True or result.get("receipt") != expected:
            raise ValueError("persisted receipt mismatch")
        print(json.dumps({"destination": urllib.parse.urlsplit(target).hostname,
                          "updated": result["updated"], "receipt": expected}), flush=True)


if __name__ == "__main__":
    try:
        main()
    except urllib.error.HTTPError as exc:
        raise SystemExit("Hold delivery failed: HTTP " + str(exc.code)) from None
    except Exception as exc:
        raise SystemExit("Hold delivery failed: " + type(exc).__name__) from None
