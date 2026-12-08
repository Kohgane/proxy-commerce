"""Read-only market-vs-ledger pilot, one seller account and time window per run."""

import argparse
from datetime import datetime, timedelta, timezone
import json
import re

_ALLOWED_ACCOUNTS = {
    "coupang": {"gogane", "woojoo"},
    "smartstore": {"chezgoga", "gocosmos"},
}
_ID = re.compile(r"[A-Za-z0-9_-]{1,100}\Z")
_MAX_AGE = timedelta(hours=2)
_GRACE = timedelta(minutes=15)


class Unverified(ValueError):
    """No valid conclusion can be drawn; reason strings contain no input values."""


def _time(value):
    if not isinstance(value, str):
        raise Unverified("invalid_timestamp")
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        raise Unverified("invalid_timestamp") from None
    if parsed.utcoffset() is None:
        raise Unverified("timezone_required")
    return parsed.astimezone(timezone.utc)


def _snapshot(raw, role, market, account, now):
    keys = {"role", "market", "account", "complete", "start", "end", "captured_at", "count", "rows"}
    if not isinstance(raw, dict) or set(raw) != keys:
        raise Unverified("invalid_snapshot")
    if (raw["role"], raw["market"], raw["account"]) != (role, market, account):
        raise Unverified("wrong_source_or_account")
    if raw["complete"] is not True:
        raise Unverified("incomplete_source")
    start, end, captured = (_time(raw[k]) for k in ("start", "end", "captured_at"))
    if not start < end <= captured <= now:
        raise Unverified("invalid_window")
    if now - end > _MAX_AGE:
        raise Unverified("stale_window")
    rows = raw["rows"]
    if type(raw["count"]) is not int or not isinstance(rows, list) or raw["count"] != len(rows):
        raise Unverified("row_count_mismatch")
    return start, end, rows


def _index(rows, role, start, end):
    index = {}
    schema = {"unit_id", "placed_at", "requires_fulfillment"} if role == "market" else {"unit_id"}
    for row in rows:
        if not isinstance(row, dict) or set(row) != schema:
            raise Unverified("invalid_row")
        unit_id = row["unit_id"]
        if not isinstance(unit_id, str) or not _ID.fullmatch(unit_id):
            raise Unverified("invalid_unit_id")
        if unit_id in index:
            raise Unverified("duplicate_unit_id")
        if role == "market":
            placed_at = _time(row["placed_at"])
            if not start <= placed_at < end or type(row["requires_fulfillment"]) is not bool:
                raise Unverified("invalid_market_row")
            index[unit_id] = (placed_at, row["requires_fulfillment"])
        else:
            index[unit_id] = None
    return index


def assess(market_snapshot, ledger_snapshot, market, account, *, now=None):
    """Return aggregate counts; never report missing when either input is unverified."""
    if account not in _ALLOWED_ACCOUNTS.get(market, ()):
        raise Unverified("unknown_market_account")
    now = now if now is not None else datetime.now(timezone.utc)
    start, end, market_rows = _snapshot(market_snapshot, "market", market, account, now)
    ledger_start, ledger_end, ledger_rows = _snapshot(ledger_snapshot, "ledger", market, account, now)
    if (start, end) != (ledger_start, ledger_end):
        raise Unverified("window_mismatch")
    market_index = _index(market_rows, "market", start, end)
    ledger_index = _index(ledger_rows, "ledger", start, end)
    if not ledger_index.keys() <= market_index.keys():
        raise Unverified("ledger_contains_unknown_unit")
    matched = pending_grace = missing = 0
    for unit_id, (placed_at, actionable) in market_index.items():
        if not actionable:
            continue
        if unit_id in ledger_index:
            matched += 1
        elif placed_at > end - _GRACE:
            pending_grace += 1
        else:
            missing += 1
    return {
        "status": "missing" if missing else "pending_grace" if pending_grace else "clear",
        "market": market,
        "account": account,
        "market_rows": len(market_index),
        "ledger_rows": len(ledger_index),
        "matched": matched,
        "pending_grace": pending_grace,
        "missing": missing,
    }


def _unique_fields(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise Unverified("duplicate_json_field")
    return obj


def _read(path):
    try:
        with open(path, encoding="utf-8") as source:
            return json.load(source, object_pairs_hook=_unique_fields)
    except (OSError, UnicodeError, json.JSONDecodeError, RecursionError):
        raise Unverified("unreadable_snapshot") from None


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--market", required=True, choices=tuple(_ALLOWED_ACCOUNTS))
    cli.add_argument("--account", required=True)
    cli.add_argument("--market-snapshot", required=True)
    cli.add_argument("--ledger-snapshot", required=True)
    args = cli.parse_args(argv)
    try:
        result = assess(
            _read(args.market_snapshot), _read(args.ledger_snapshot), args.market, args.account
        )
    except Unverified as exc:
        print(json.dumps({"status": "unverified", "reason": str(exc)}))
        return 2
    print(json.dumps(result))
    return {"missing": 1, "pending_grace": 3, "clear": 0}[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
