"""감독 12-05 오전 3 — 멈춤·실패 카드에 실행 시각 · 지금 배포(이 커밋을 처음 본 시각) 전 기록이면 흐리게 「지금 배포 전 기록」.
같은 카드를 쓰는 8곳(판매 재개 · 출고지 · 카테고리 · 다시 등록 · 값 올려 켜기 · 값 맞추기 · 대표 사진 · 쿠팡 값)."""
import re

import pytest


@pytest.fixture
def mem(monkeypatch):
    from src.db import image_translate_queue_pg as st
    from src.services import run_age as RA
    m = {}
    monkeypatch.setattr(st, "state_get", lambda k: dict(m.get(k) or {}))
    monkeypatch.setattr(st, "state_set", lambda k, v: m.__setitem__(k, dict(v)))
    monkeypatch.setattr("src.utils.build_info.get_build_sha", lambda: "abc1234")
    RA._CACHE.clear()
    yield m
    RA._CACHE.clear()


def test_since_is_first_sight_of_commit_and_restart_keeps_it(mem):
    from src.services import run_age as RA
    mem[RA.KEY] = {"sha": "abc1234", "since": "2026-12-04T22:14:00+00:00"}
    assert RA.build_since()["since"] == "2026-12-04T22:14:00+00:00"          # 재시작(같은 커밋) — 그대로
    RA._CACHE.clear()
    mem[RA.KEY] = {"sha": "old0000", "since": "2026-12-01T00:00:00+00:00"}
    b = RA.build_since()
    assert b["sha"] == "abc1234" and b["since"] > "2026-12-04" and b["prev"] == "old0000"   # 커밋이 바뀌면 새로 적음


def test_run_age_stale_before_deploy(mem):
    from src.services import run_age as RA
    mem[RA.KEY] = {"sha": "abc1234", "since": "2026-12-04T22:14:00+00:00"}
    old = RA.run_age({"started_at": "2026-12-04T13:41:48+00:00", "finished_at": "2026-12-04T13:41:56+00:00"})
    assert old == {"at": "12-04 22:41 KST", "stale": True, "since": "12-05 07:14 KST"}
    new = RA.run_age({"finished_at": "2026-12-05T01:00:00+00:00"})
    assert new["at"] == "12-05 10:00 KST" and new["stale"] is False
    assert RA.run_age({})["at"] == ""


def test_unknown_commit_never_marks_stale(monkeypatch):
    from src.services import run_age as RA
    RA._CACHE.clear()
    monkeypatch.setattr("src.utils.build_info.get_build_sha", lambda: "unknown")
    assert RA.run_age({"finished_at": "2020-01-01T00:00:00+00:00"})["stale"] is False


def test_all_eight_halt_cards_carry_age_line():
    src = open("src/seller_console/templates/admin_relist.html", encoding="utf-8").read()
    for role, var in (("rl-halt", "r"), ("rl-ship-halt", "sr"), ("rl-cat-halt", "cr2"), ("rl-rereg-halt", "rgr"), ("rl-price-halt", "prr"),
                      ("rl-sale-halt", "smr"), ("rl-rep-halt", "rpr")):
        assert re.search(r'class="rl-halt\{\{ ra\.cls\(' + var + r'\) \}\}" role="alert" data-role="' + role + r'">\{\{ ra\.line\(' + var + r'\) \}\}', src), role
    cp = open("src/seller_console/templates/admin_coupang_sale.html", encoding="utf-8").read()
    assert '{{ ra.cls(r) }}" role="alert" data-role="cp-halt">{{ ra.line(r) }}' in cp


def test_macro_renders_stale_line(mem):
    from src.order_webhook import app
    from src.services import run_age as RA
    mem[RA.KEY] = {"sha": "abc1234", "since": "2026-12-04T22:14:00+00:00"}
    with app.test_request_context("/"):
        from flask import render_template_string
        html = render_template_string('{% import "_run_age.html" as ra with context %}<div class="x{{ ra.cls(r) }}">{{ ra.line(r) }}</div>',
                                      r={"halt": "first_fail", "finished_at": "2026-12-04T13:41:56+00:00"})
    assert "x run-stale" in html and "실행 12-04 22:41 KST" in html and "지금 배포(12-05 07:14 KST) 전 기록" in html
