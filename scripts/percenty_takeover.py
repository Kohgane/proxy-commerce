#!/usr/bin/env python3
"""Operator entry point; preview by default. No credentials accepted as arguments."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services.percenty_takeover import Hold, link_sources, plan_batch
from src.services.percenty_takeover_journal import Journal, apply, reconcile, rollback


def read(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def read_listings(path):
    data = read(path)
    if isinstance(data, dict):
        if data.get("pagination_complete") is not True or data.get("details_complete") is not True or data.get("held"):
            raise Hold("inventory_snapshot_incomplete")
        data = data.get("listings")
    if not isinstance(data, list):
        raise Hold("listing_array_required")
    return data


def write_new(path, data):
    # Refuse overwrites, including operational sourcing maps and other sessions' work.
    import os
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())


def make_driver(market, account, *, price_holds=None):
    if market == "coupang":
        if account not in ("gogane", "woojoo"):
            raise Hold("explicit_coupang_account_required")
        from src.services.cp_sale_fix import _uploader
        from src.services.percenty_takeover_coupang import CoupangTakeover
        return CoupangTakeover(_uploader(account), price_holds=price_holds)
    if market != "naver" or account not in ("gocosmos", "chezgoga"):
        raise Hold("explicit_naver_account_required")
    from src.uploaders.naver_uploader import NaverSmartStoreUploader
    from src.services.percenty_takeover_naver import NaverTakeover
    return NaverTakeover(NaverSmartStoreUploader(account=account))


def make_journal(market, account, path=None):
    if path:
        import os
        if os.getenv("RENDER") or os.getenv("RENDER_SERVICE_ID"):
            raise Hold("render_requires_postgres_journal")
        return Journal(path)
    from src.services.percenty_takeover_pg import PostgresJournal
    return PostgresJournal(market, account)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    holds = sub.add_parser("price-hold-snapshot")
    holds.add_argument("--source", required=True)
    holds.add_argument("--observed-at", type=int, required=True,
                       help="UTC epoch of the verified current vault retrieval, not a file-copy time")
    holds.add_argument("--output", required=True)
    inventory = sub.add_parser("naver-inventory")
    inventory.add_argument("--account", choices=("gocosmos", "chezgoga"), required=True)
    inventory.add_argument("--output", required=True)
    detail = sub.add_parser("naver-detail")
    detail.add_argument("--account", choices=("gocosmos", "chezgoga"), required=True)
    detail.add_argument("--listings", required=True)
    detail.add_argument("--output", required=True)
    cp_inventory = sub.add_parser("coupang-inventory")
    cp_inventory.add_argument("--account", choices=("gogane", "woojoo"), required=True)
    cp_inventory.add_argument("--output", required=True)
    cp_discover = sub.add_parser("coupang-discover", help="Resume GET-only parent pages from PostgreSQL")
    cp_discover.add_argument("--account", choices=("gogane", "woojoo"), required=True)
    cp_discover.add_argument("--pages", type=int, default=10)
    cp_coupons = sub.add_parser("coupang-coupons", help="Read applied instant coupons; never proves coupon absence")
    cp_coupons.add_argument("--account", choices=("gogane", "woojoo"), required=True)
    cp_coupons.add_argument("--output", required=True)
    cp_detail = sub.add_parser("coupang-detail")
    cp_detail.add_argument("--account", choices=("gogane", "woojoo"), required=True)
    cp_detail.add_argument("--listings", required=True)
    cp_detail.add_argument("--output", required=True)
    cp_detail.add_argument("--coupon-evidence")
    link = sub.add_parser("link")
    link.add_argument("--listings", required=True)
    link.add_argument("--percenty", required=True)
    link.add_argument("--existing")
    link.add_argument("--output", required=True)
    plan = sub.add_parser("plan")
    for field in ("listings", "mapping", "quotes", "costs", "output"):
        plan.add_argument("--" + field, required=True)
    quotes = sub.add_parser("source-quotes")
    quotes.add_argument("--mapping", required=True)
    quotes.add_argument("--allow-host", action="append", required=True)
    quotes.add_argument("--output", required=True)
    for name in ("apply", "rollback", "reconcile"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--market", choices=("naver", "coupang"), default="naver")
        cmd.add_argument("--account", choices=("gocosmos", "chezgoga", "gogane", "woojoo"), required=True)
        cmd.add_argument("--journal", help="Local durable file outside Render only; default: account PostgreSQL journal")
        cmd.add_argument("--plan" if name == "apply" else "--plan-id", required=True)
        if name != "reconcile":
            cmd.add_argument("--execute", action="store_true")
            cmd.add_argument("--price-holds", help="Fresh complete operator hold snapshot; required for Coupang")
    args = parser.parse_args(argv)
    now = int(time.time())
    if args.command == "price-hold-snapshot":
        from src.services.percenty_takeover_holds import snapshot, validate
        result = snapshot(Path(args.source).read_text(encoding="utf-8"), observed_at=args.observed_at)
        validate(result, now=now)
        write_new(args.output, result)
        print(json.dumps({"source_blob_sha": result["source_blob_sha"],
                          "counts": {a: len(ids) for a, ids in result["accounts"].items()}}))
    elif args.command == "coupang-discover":
        from src.services.cp_sale_fix import _uploader
        from src.services.coupang_discovery import PostgresDiscovery, discover
        up = _uploader(args.account)
        result = discover(up, PostgresDiscovery(args.account, up.vendor_id), pages=args.pages)
        print(json.dumps(result))
    elif args.command == "coupang-coupons":
        from src.services.cp_sale_fix import _uploader
        from src.services.percenty_takeover_coupons import CoupangCouponInventory
        result = CoupangCouponInventory(_uploader(args.account)).snapshot()
        write_new(args.output, result)
        print(json.dumps({k: v for k, v in result.items() if k not in ("coupons", "items")}))
    elif args.command == "link":
        existing = read(args.existing) if args.existing else {}
        existing = existing.get("map", existing)
        result = link_sources(read_listings(args.listings), read(args.percenty), existing)
        write_new(args.output, result)
        print(json.dumps({"added": result["added"], "held": len(result["held"])}))
    elif args.command == "source-quotes":
        from src.services.percenty_takeover_sources import PublicSourceSession, observe_shopify
        mapping = read(args.mapping)
        mapping = mapping.get("map", mapping)
        session = PublicSourceSession(args.allow_host)
        result, held, cache = {}, {}, {}
        for key, entry in mapping.items():
            identity = (entry.get("family"), entry.get("url"), entry.get("source_variant_id"))
            if identity not in cache:
                try:
                    cache[identity] = (observe_shopify(entry, session), None)
                except Hold as exc:
                    cache[identity] = (None, str(exc))
            quote, reason = cache[identity]
            if reason:
                held[key] = reason
            else:
                result[key] = quote
        write_new(args.output, {"quotes": result, "held": held})
        print(json.dumps({"quoted": len(result), "held": len(held)}))
    elif args.command == "plan":
        mapping, quotes, costs = read(args.mapping), read(args.quotes), read(args.costs)
        quotes = quotes.get("quotes", quotes)
        plans = plan_batch(read_listings(args.listings), mapping, quotes, costs, now=now)
        write_new(args.output, plans)
        from collections import Counter
        print(json.dumps(dict(Counter(p["action"] for p in plans))))
    else:
        market = "coupang" if args.command in ("coupang-detail", "coupang-inventory") else getattr(args, "market", "naver")
        driver = make_driver(market, args.account, price_holds=getattr(args, "price_holds", None))
        if args.command == "coupang-inventory":
            snapshot = driver.listings(now=now)
            write_new(args.output, snapshot)
            print(json.dumps({k: v for k, v in snapshot.items() if k not in ("listings", "held")}))
        elif args.command == "coupang-detail":
            from src.services.percenty_takeover import listing_key
            audits = read(args.coupon_evidence) if args.coupon_evidence else {}
            rows = []
            for row in read_listings(args.listings):
                candidate = {**row}
                if listing_key(row) in audits:
                    candidate["coupon_evidence"] = audits[listing_key(row)]
                try:
                    candidate = driver.detail(candidate, now=int(time.time()))
                except Hold as exc:
                    candidate.update(variant_coverage="unverified", detail_hold=str(exc))
                rows.append(candidate)
            write_new(args.output, rows)
            print(json.dumps({"rows": len(rows), "held": sum(bool(r.get("detail_hold") or r.get("pricing_hold")) for r in rows)}))
        elif args.command == "naver-detail":
            rows = []
            for row in read_listings(args.listings):
                try:
                    _, state = driver.read(row)
                    rows.append({**row, **state, "observed_at": int(time.time()), "variant_coverage": "exact"})
                except Hold as exc:
                    rows.append({**row, "variant_coverage": "unverified", "detail_hold": str(exc)})
            write_new(args.output, rows)
            print(json.dumps({"rows": len(rows), "held": sum(bool(r.get("detail_hold")) for r in rows)}))
        elif args.command == "naver-inventory":
            rows = driver.listings(now=now)
            # Each matched item still needs a fresh detail read before planning/sending.
            write_new(args.output, rows)
            print(json.dumps({"rows": len(rows), "complete": True}))
        elif args.command == "apply":
            p = read(args.plan)  # One selected, reviewed plan; never implicit all rows.
            print(json.dumps(apply(p, driver, make_journal(market, args.account, args.journal), now=now, execute=args.execute)))
        elif args.command == "rollback":
            print(json.dumps(rollback(args.plan_id, driver, make_journal(market, args.account, args.journal), now=now, execute=args.execute)))
        else:
            print(json.dumps(reconcile(args.plan_id, driver, make_journal(market, args.account, args.journal), now=now)))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Hold as exc:
        print(json.dumps({"ok": False, "reason": str(exc)}))
        raise SystemExit(2)
