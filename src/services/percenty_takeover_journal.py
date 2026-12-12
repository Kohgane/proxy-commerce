"""Durable write-ahead journal. Unknown outcomes block automatic retry.

One journal is required for the whole account/run. Local flock serializes its
writers; vendor readback and optimistic preconditions protect external edits.
"""
from __future__ import annotations

import fcntl
import json
import os
from contextlib import contextmanager

from src.services.percenty_takeover import Hold, listing_key, validate_plan

UNCERTAIN_STATES = {"prepared", "unknown", "rollback_prepared", "rollback_unknown", "conflict"}
FINAL_STATES = {"verified", "not_applied", "rolled_back", "rollback_not_applied"}


def latest_attempts(events):
    latest = {}
    for event in events:
        try:
            if (not isinstance(event, dict) or not event.get("plan_id")
                    or event.get("state") not in UNCERTAIN_STATES | FINAL_STATES
                    or not isinstance(event.get("before"), dict)
                    or not isinstance(event.get("after"), dict)):
                raise ValueError
            listing_key(event["listing"])
            previous = latest.get(event["plan_id"])
            if previous and listing_key(previous["listing"]) != listing_key(event["listing"]):
                raise ValueError
            latest[event["plan_id"]] = event
        except (ValueError, KeyError, TypeError, AttributeError):
            raise Hold("journal_corrupt") from None
    return latest


def require_resolved_listing(events, listing, *, exclude_plan_id=None):
    key = listing_key(listing)
    for plan_id, event in latest_attempts(events).items():
        if (plan_id != exclude_plan_id and listing_key(event["listing"]) == key
                and event["state"] in UNCERTAIN_STATES):
            raise Hold("listing_has_unresolved_attempt")


class Journal:
    def __init__(self, path):
        self.path = path

    @contextmanager
    def locked(self):
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a+", encoding="utf-8") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            parent = os.open(os.path.dirname(os.path.abspath(self.path)), os.O_RDONLY)
            try:
                os.fsync(parent)
            finally:
                os.close(parent)
            f.seek(0)
            try:
                lines = list(f)
                if lines and not lines[-1].endswith("\n"):
                    raise ValueError
                events = [json.loads(line) for line in lines if line.strip()]
            except (ValueError, TypeError):
                raise Hold("journal_corrupt") from None
            latest_attempts(events)
            def append(event):
                f.write(json.dumps(event, ensure_ascii=False, sort_keys=True) + "\n")
                f.flush()
                os.fsync(f.fileno())
                events.append(event)
            yield events, append


def apply(plan, driver, journal, *, now, execute=False):
    validate_plan(plan, now=now)
    before, after = driver.prepare(plan)
    if not execute:
        return {"state": "preview", "before": before, "after": after}
    with journal.locked() as (events, append):
        prior = [e for e in events if e.get("plan_id") == plan["plan_id"]]
        if prior:
            raise Hold("plan_already_attempted_use_reconcile_or_rollback")
        require_resolved_listing(events, plan["listing"])
        # Revalidate under the journal lock; do not reuse a pre-lock vendor read.
        before, after = driver.prepare(plan)
        entry = {"plan_id": plan["plan_id"], "at": now, "listing": plan["listing"],
                 "before": before, "after": after, "state": "prepared"}
        append(entry)  # fsync must succeed BEFORE any marketplace mutation.
        try:
            actual = driver.change(plan["listing"], before, after)
            if actual != after:
                raise Hold("readback_mismatch")
        except Exception:
            append({**entry, "state": "unknown"})
            raise Hold("outcome_unknown_reconcile_before_retry") from None
        append({**entry, "state": "verified"})
        return {"state": "verified", "before": before, "after": after}


def reconcile(plan_id, driver, journal, *, now):
    """Read only from the marketplace; resolve crash/timeout without resend."""
    with journal.locked() as (events, append):
        rows = [e for e in events if e.get("plan_id") == plan_id]
        if not rows or rows[-1]["state"] not in ("prepared", "unknown", "rollback_prepared", "rollback_unknown"):
            raise Hold("no_uncertain_attempt")
        last = rows[-1]
        _, current = driver.read(last["listing"])
        undo = last["state"].startswith("rollback_")
        state = ("rolled_back" if undo else "verified") if current == last["after"] else (("rollback_not_applied" if undo else "not_applied") if current == last["before"] else "conflict")
        append({**last, "at": now, "state": state})
        return {"state": state}


def rollback(plan_id, driver, journal, *, now, execute=False):
    with journal.locked() as (events, append):
        rows = [e for e in events if e.get("plan_id") == plan_id]
        if not rows or rows[-1]["state"] != "verified":
            raise Hold("no_verified_change_to_rollback")
        last = rows[-1]
        require_resolved_listing(events, last["listing"], exclude_plan_id=plan_id)
        _, current = driver.read(last["listing"])
        if current != last["after"]:
            raise Hold("changed_after_apply_no_rollback")
        if not execute:
            return {"state": "rollback_preview", "before": current, "after": last["before"]}
        entry = {**last, "before": last["after"], "after": last["before"], "at": now}
        append({**entry, "state": "rollback_prepared"})
        try:
            actual = driver.change(last["listing"], entry["before"], entry["after"])
            if actual != entry["after"]:
                raise Hold("rollback_readback_mismatch")
        except Exception:
            append({**entry, "state": "rollback_unknown"})
            raise Hold("rollback_outcome_unknown") from None
        append({**entry, "state": "rolled_back"})
        return {"state": "rolled_back"}
