#!/usr/bin/env python3
"""Operator entry point; preview by default. No credentials accepted as arguments."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src.services.percenty_takeover import Hold, link_sources, listing_key, plan_one
from src.services.percenty_takeover_journal import Journal, apply, reconcile, rollback


def read(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def write_new(path, data):
    # Refuse overwrites, including operational sourcing maps and other sessions' work.
    import os
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
        f.flush()
        os.fsync(f.fileno())


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    inventory = sub.add_parser("naver-inventory")
    inventory.add_argument("--account", choices=("gocosmos", "chezgoga"), required=True)
    inventory.add_argument("--output", required=True)
    detail = sub.add_parser("naver-detail")
    detail.add_argument("--account", choices=("gocosmos", "chezgoga"), required=True)
    detail.add_argument("--listings", required=True)
    detail.add_argument("--output", required=True)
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
        cmd.add_argument("--account", choices=("gocosmos", "chezgoga"), required=True)
        cmd.add_argument("--journal", required=True)
        cmd.add_argument("--plan" if name == "apply" else "--plan-id", required=True)
        if name != "reconcile":
            cmd.add_argument("--execute", action="store_true")
    args = parser.parse_args(argv)
    now = int(time.time())
    if args.command == "link":
        existing = read(args.existing) if args.existing else {}
        existing = existing.get("map", existing)
        result = link_sources(read(args.listings), read(args.percenty), existing)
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
        mapping = mapping.get("map", mapping)
        quotes = quotes.get("quotes", quotes)
        plans = []
        for row in read(args.listings):
            key = listing_key(row)
            if key not in mapping:
                plans.append({"key": key, "action": "hold", "reason": "mapping_missing"})
            else:
                plans.append(plan_one(row, mapping[key], quotes.get(key, {}), costs.get(key, {}), now=now))
        write_new(args.output, plans)
        from collections import Counter
        print(json.dumps(dict(Counter(p["action"] for p in plans))))
    else:
        from src.uploaders.naver_uploader import NaverSmartStoreUploader
        from src.services.percenty_takeover_naver import NaverTakeover
        driver = NaverTakeover(NaverSmartStoreUploader(account=args.account))
        if args.command == "naver-detail":
            rows = []
            for row in read(args.listings):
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
            print(json.dumps(apply(p, driver, Journal(args.journal), now=now, execute=args.execute)))
        elif args.command == "rollback":
            print(json.dumps(rollback(args.plan_id, driver, Journal(args.journal), now=now, execute=args.execute)))
        else:
            print(json.dumps(reconcile(args.plan_id, driver, Journal(args.journal), now=now)))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Hold as exc:
        print(json.dumps({"ok": False, "reason": str(exc)}))
        raise SystemExit(2)
