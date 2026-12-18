"""Offline ESM price workbook preparation; no upload or market mutation."""
from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import re
import tempfile

from src.services.percenty_takeover import Hold, fresh, validate_plan

TEMPLATE_SHA256 = "f1a5521e79d54e8ddc5b5269ba176178d299dc7066393adc5c4841ffeff393fe"


def price_rows(plans, audits, *, now):
    if not isinstance(plans, list) or not 1 <= len(plans) <= 500:
        raise Hold("esm_batch_requires_1_to_500_plans")
    rows, seen, scope = [], set(), None
    for plan in plans:
        checked = validate_plan(plan, now=now)
        listing = checked["listing"]
        market, account = listing.get("market"), listing.get("account")
        if market not in ("gmarket", "auction") or not account or checked["action"] != "price":
            raise Hold("esm_price_plan_required")
        if scope is not None and scope != (market, account):
            raise Hold("esm_mixed_account_or_site")
        scope = (market, account)
        sid = str(listing.get("listing_id") or "")
        pattern = r"[1-9][0-9]*" if market == "gmarket" else r"D[0-9]+"
        if not re.fullmatch(pattern, sid) or sid in seen:
            raise Hold("esm_invalid_or_duplicate_site_id")
        seen.add(sid)
        audit = audits.get(checked["key"], {})
        if (audit.get("market") != market or audit.get("account") != account
                or audit.get("site_product_id") != sid or audit.get("id_kind") != "site_product_id"
                or audit.get("seller_code") != listing.get("seller_code")
                or audit.get("seller_discount_active") is not False or not audit.get("evidence")):
            raise Hold("esm_exact_site_and_discount_audit_required")
        fresh(audit.get("observed_at"), now, 3600)
        before = audit.get("sale_price")
        target = checked["target_buyer_price"]
        if (type(before) is not int or before <= 0 or before != listing.get("buyer_price")
                or before != listing.get("list_price") or type(target) is not int
                or target <= before or target % 10 or target > 4 * before):
            raise Hold("esm_price_evidence_mismatch")
        rows.append((sid, target))
    return rows


def export_prices(template, destination, plans, audits, *, now):
    rows = price_rows(plans, audits, now=now)
    raw = Path(template).read_bytes()
    if hashlib.sha256(raw).hexdigest() != TEMPLATE_SHA256:
        raise Hold("esm_unverified_template")
    from openpyxl import load_workbook
    book = load_workbook(io.BytesIO(raw))
    if book.sheetnames != ["Sheet1"]:
        raise Hold("esm_template_sheet_mismatch")
    sheet = book["Sheet1"]
    # Official template contains numbered blank rows; retain instructions/examples.
    for row in sheet.iter_rows(min_row=6, max_row=max(sheet.max_row, 505), min_col=2, max_col=3):
        for cell in row:
            cell.value = None
    for index, (sid, price) in enumerate(rows, 6):
        sheet.cell(index, 1, index - 5)
        sheet.cell(index, 2, sid)
        sheet.cell(index, 3, price)
    destination = Path(destination)
    fd, temporary = tempfile.mkstemp(prefix=".esm-", suffix=".xlsx", dir=destination.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            book.save(stream)
            stream.flush()
            os.fsync(stream.fileno())
        # Link is atomic and refuses an existing destination (including symlinks).
        os.link(temporary, destination)
    finally:
        os.unlink(temporary)
        book.close()
    return {"rows": len(rows), "uploaded": False, "readback_verified": False,
            "sha256": hashlib.sha256(destination.read_bytes()).hexdigest()}
