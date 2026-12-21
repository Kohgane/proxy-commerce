"""Send a single verified Malltail handoff to the production Shopify bridge."""
import argparse
from collections import Counter, defaultdict
from contextlib import closing
import csv
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import sqlite3
import subprocess
import sys

HOST = "kohganeproxxxxy-singapore.onrender.com"
PATH = "/webhook/forwarder/tracking"
MAP = ("malltail_id", "marketplace", "order_id", "sku", "quantity")
OUT = ("malltail_id", "sku", "quantity", "carrier", "tracking_number", "stage")


def read_rows(file, fields, *, allow_empty=False):
    with Path(file).open(encoding="utf-8-sig", newline="") as stream:
        reader = csv.DictReader(stream)
        if reader.fieldnames != list(fields):
            raise ValueError
        rows = list(reader)
    if (not rows and not allow_empty) or any(None in row or any(not v or not v.isprintable() or v != v.strip()
                                          for v in row.values()) for row in rows):
        raise ValueError
    return rows


def match(mapping, outbound, ref):
    if not re.fullmatch(r"[A-Z][0-9]{8,20}", ref):
        raise ValueError
    order, = [r for r in mapping if r["malltail_id"] == ref]
    shipment, = [r for r in outbound if r["malltail_id"] == ref]
    oid, sku = order["order_id"], order["sku"]
    number = shipment["tracking_number"]
    if (order["marketplace"] != "shopify" or not re.fullmatch(r"[1-9][0-9]{0,19}", oid)
            or len(sku) > 100 or shipment["sku"] != sku or order["quantity"] != "1"
            or shipment["quantity"] != "1" or shipment["stage"] != "domestic_in_transit"
            or shipment["carrier"] not in ("cj", "hanjin") or not re.fullmatch(r"[0-9]{10,14}", number)
            or sum(r["order_id"] == oid for r in mapping) != 1
            or sum(r["tracking_number"] == number for r in outbound) != 1):
        raise ValueError
    return dict(marketplace="shopify", order_id=oid, sku=sku, carrier=shipment["carrier"],
                tracking_number=number, status="shipped")


def post(payload, *, single=True):
    # Read the current Windows user's DPAPI credential only for the pinned host.
    script = r"""
    $ErrorActionPreference = 'Stop'
    $file = Join-Path $env:LOCALAPPDATA 'GogaBridge\Forwarder\webhook.dpapi'
    $encrypted = Get-Content -LiteralPath $file | ConvertTo-SecureString
    [Net.NetworkCredential]::new('', $encrypted).Password
    """
    shell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    token = subprocess.check_output([str(shell), "-NoProfile", "-NonInteractive", "-Command", script],
                                    stderr=subprocess.DEVNULL, timeout=10).decode("ascii").strip()
    if not token:
        raise ValueError
    conn = http.client.HTTPSConnection(HOST, timeout=60)
    try:
        conn.request("POST", PATH + ("/single" if single else ""), json.dumps(payload).encode(), {
            "Content-Type": "application/json", "Authorization": "Bearer " + token})
        reply = conn.getresponse()
        try:
            data = json.loads(reply.read(32768))
        except ValueError:
            data = {}
        return reply.status, data if isinstance(data, dict) else {}
    finally:
        conn.close()


def claim_keys(ref, payload):
    for kind, value in (("order", payload["order_id"]), ("package", ref),
                        ("number", payload["tracking_number"])):
        yield hashlib.sha256(f"{kind}:{value}".encode()).hexdigest()


def previous_claims(directory):
    path = directory / "sent.sqlite3"
    try:
        path.stat()
    except FileNotFoundError:
        return None
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        keys = {row[0] for row in db.execute("SELECT key FROM claims")}
        if any(not isinstance(key, str) or not re.fullmatch(r"[0-9a-f]{64}", key) for key in keys):
            return None
        return keys


def audit(directory, mapping, outbound):
    """Compare local rows only. A match is never authorization to ship."""
    orders, parcels = defaultdict(list), defaultdict(list)
    for i, row in enumerate(mapping, 1):
        orders[row["malltail_id"]].append((i, row))
    for i, row in enumerate(outbound, 1):
        parcels[row["malltail_id"]].append((i, row))
    ids = Counter(row["order_id"] for row in mapping)
    numbers = Counter(row["tracking_number"] for row in outbound)
    try:
        claims = previous_claims(directory)
    except (sqlite3.Error, OSError):
        claims = None

    def classify(ref, left, right):
        if len(left) > 1 or len(right) > 1:
            return "duplicate_reference"
        if not left:
            return "missing_mapping"
        if not right:
            return "missing_outbound"
        order, parcel = left[0][1], right[0][1]
        if ids[order["order_id"]] > 1:
            return "duplicate_order"
        if numbers[parcel["tracking_number"]] > 1:
            return "duplicate_tracking"
        if order["sku"] != parcel["sku"]:
            return "sku_mismatch"
        if parcel["stage"] != "domestic_in_transit":
            return "handoff_unconfirmed"
        try:
            payload = match([order], [parcel], ref)
        except ValueError:
            return "invalid_or_unsupported"
        if claims is None:
            return "history_unavailable"
        if any(key in claims for key in claim_keys(ref, payload)):
            return "blocked_previous_attempt"
        return "matched_no_send"

    counts = Counter()
    for ref in dict.fromkeys([*orders, *parcels]):
        left, right = orders[ref], parcels[ref]
        reason = classify(ref, left, right)
        counts[reason] += 1
        # Only report record positions. Never print CSV values, including malformed ones.
        a = ",".join(str(i) for i, _ in left) or "-"
        b = ",".join(str(i) for i, _ in right) or "-"
        print(f"mapping={a} outbound={b} {reason}")
    print(f"total={sum(counts.values())} matched={counts['matched_no_send']} "
          f"review={sum(counts.values()) - counts['matched_no_send']}")
    return "matched_no_send" if len(counts) == 1 and counts["matched_no_send"] else "review_no_send"


def dispatch(directory, ref, payload):
    # Commit before network I/O. A lost response must never trigger a second POST.
    directory.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(directory / "sent.sqlite3")
    try:
        with db:
            db.execute("CREATE TABLE IF NOT EXISTS claims (key TEXT PRIMARY KEY)")
            for key in claim_keys(ref, payload):
                db.execute("INSERT INTO claims VALUES (?)", (key,))
    except sqlite3.IntegrityError:
        return "blocked_previous_attempt"
    finally:
        db.close()
    try:
        status, data = post(payload)
        if status == 409 and data.get("tracking_not_sent") is True:
            return "not_sent_review"
        if (status == 200 and data.get("ok") is True and data.get("shopify_updated") is True
                and data.get("tracking_unknown") is False and data.get("tracking_not_sent") is False):
            if data.get("duplicate") is True:
                return "already_registered"
            if data.get("local_ok") is True and data.get("status_saved") is True:
                return "approved" if data.get("notification_sent") is True else "approved_check_notification"
            return "approved_check_records"
    except Exception:
        pass
    return "unknown_do_not_resend"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("probe", "preview", "audit", "send"))
    parser.add_argument("--mapping")
    parser.add_argument("--outbound")
    parser.add_argument("--ref")
    parser.add_argument("--confirmed-domestic-handoff", action="store_true")
    args = parser.parse_args()
    if args.action == "probe":
        code, data = post({}, single=False)
        if code != 400 or data.get("error") != "invalid_tracking":
            return "probe_failed"
        code, data = post({})
        return "authenticated" if code == 400 and data.get("error") == "invalid_tracking" else "single_route_unavailable"
    mapping = read_rows(args.mapping, MAP, allow_empty=args.action == "audit")
    outbound = read_rows(args.outbound, OUT, allow_empty=args.action == "audit")
    if args.action == "audit":
        if args.ref or args.confirmed_domestic_handoff:
            parser.error("audit checks both entire files without sending")
        return audit(Path(os.environ["LOCALAPPDATA"]) / "GogaBridge" / "Forwarder", mapping, outbound)
    payload = match(mapping, outbound, args.ref)
    print("Shopify …%s / %s …%s" % (payload["order_id"][-4:], payload["carrier"], payload["tracking_number"][-4:]))
    if args.action == "preview":
        return "matched_no_send"
    if not args.confirmed_domestic_handoff:
        return "confirmation_required"
    code, data = post({})
    if code != 400 or data.get("error") != "invalid_tracking":
        return "single_route_unavailable"
    return dispatch(Path(os.environ["LOCALAPPDATA"]) / "GogaBridge" / "Forwarder", args.ref, payload)


if __name__ == "__main__":
    try:
        result = main()
    except Exception:
        result = "check_input_or_connection"
    print(result)
    sys.exit(0 if result in ("authenticated", "matched_no_send", "approved", "already_registered") else 1)
