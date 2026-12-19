from pathlib import Path


def test_seller_timestamps_are_korean():
    from src.seller_console.views import _kst_filter
    assert _kst_filter("2026-12-03T16:01:00Z") == "2026-12-04 01:01 KST"
    assert _kst_filter("2026-12-04T01:01:00+09:00") == "2026-12-04 01:01 KST"
    templates = Path("src/seller_console/templates")
    assert not [p.name for p in templates.rglob("*.html") if " UTC" in p.read_text(encoding="utf8")]
    for page, field in [("pricing_history", "item.applied_at"), ("sourcing_monitor", "r.monitor.checked_at"),
                        ("admin_relist", "sp.census_at"), ("_row_drop", "r.at"), ("admin_coupang_sale", "a.at")]:
        assert field + "|kst" in (templates / (page + ".html")).read_text(encoding="utf8")


def test_saved_relist_reason_and_lock_evidence_convert_at_render_time():
    from src.seller_console.views import _kst_in_text
    assert _kst_in_text("2026-12-08 02:49 UTC 실행에서 켬") == "2026-12-08 11:49 KST 실행에서 켬"
    assert _kst_in_text("마지막 실행(2026-12-08 16:49 UTC)") == "마지막 실행(2026-12-09 01:49 KST)"
