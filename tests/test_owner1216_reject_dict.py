"""오너 브리프 2026-12-16 21:14 · 5 — 반려 사유 → 수정법 사전: 표에 있으면 규칙 · 없을 때만 무료 모델(손님 정보는 안 보냄) · 그래도 안 되면 사람 확인 한 통."""
import importlib
import json

import pytest

from src.services import reject_autofix as RAF
from src.services import reject_dict as RD


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    from src.db import image_translate_queue_pg as st
    mem = {}
    monkeypatch.setattr(st, "state_get", lambda k: dict(mem.get(k) or {}))
    monkeypatch.setattr(st, "state_set", lambda k, v: mem.__setitem__(k, json.loads(json.dumps(v))))
    for k in ("ANTHROPIC_API_KEY", "OPENAI_API_KEY", "FREE_LLM_BASE_URL", "FREE_LLM_API_KEY", "FREE_LLM_MODEL",
              "REJECT_AUTOFIX_RULE_FIRST", "ADAPTER_DRY_RUN"):
        monkeypatch.delenv(k, raising=False)
    return mem


# 실제로 받은 사유 원문(outbox 12-08 ~ 12-16 · 08-25 반려 1호)
REAL = [
    ("smartstore:gocosmos", "유효하지 않는 판매자 입력 태그 코드 (코드: 189598 태그명: 포터가방)", "ss_tag_code", "rule"),
    ("smartstore", "productCertificationInfos kindType KC 인증대상 인증 종류를 선택하셔야 합니다", "ss_kc_kind", "rule"),
    ("smartstore", "customsTaxType 출고지가 해외 주소인 경우 관부가세 입력이 필수", "ss_customs_tax", "rule"),
    ("smartstore", "channelProductDisplayStatusType NotValidEnum", "ss_display_enum", "rule"),
    ("smartstore:chezgoga", "상품 등록 후 대분류는 변경할 수 없습니다.", "ss_major_category", "reregister"),
    ("smartstore", "naverShoppingSearchInfo.modelName 어린이인증 대상 카테고리 상품은 모델명 입력이 필수", "ss_child_model", "human"),
    ("coupang:gogane", "대표이미지는 최대 10M, 최소 500*500, 최대 5000*5000", "cp_image_spec", "rule"),
    ("coupang", "유효하지 않은 구매 옵션 값 혹은 단위 입니다.", "cp_option_unit", "rule"),
    ("coupang:woojoo", "상품명에 표시광고 위험 문구 「최저가」 — 빼고 등록해 주세요", "ad_claim", "rule"),
]


@pytest.mark.parametrize("market,text,eid,path", REAL)
def test_real_reasons_map_to_the_table(market, text, eid, path):
    p = RD.plan(market, text)
    assert (p["id"], p["path"]) == (eid, path), p


def test_unknown_reason_goes_to_free_model_then_human_and_rows_point_at_real_code():
    p = RD.plan("smartstore", "처음 보는 사유입니다")
    assert p["path"] == "free_model" and p["id"] == ""
    assert RD.plan("coupang", "")["path"] == "free_model"
    for row in RD.table():
        assert row["path"] in ("rule", "reregister", "hold", "human") and row["how_ko"] and row["seen"]
        if row["where"]:                                           # 고치는 코드가 정말 있나(없는 길을 가리키지 않는다)
            mod, _, attr = row["where"].rpartition(".")
            try:
                importlib.import_module(row["where"])
            except ImportError:
                assert hasattr(importlib.import_module(mod), attr), row["where"]


class _R:
    def __init__(self, market, code, details):
        self.market, self.error_code, self.details, self.message = market, code, details, ""
        self.hold, self.fixes = False, []


PD = {"title_ko": "무선 충전기 판매 1위 맥세이프 거치대", "coupang_name": "무선 충전기 최저가 거치대",
      "options": [{"name": "색상", "values": ["a", "b"], "values_ko": ["블랙 50% 할인", "화이트"]}]}
AD = _R("coupang:woojoo", "ad_claim_risk", ["상품명에 표시광고 위험 문구 「최저가」 — 빼고 등록해 주세요"])


def test_rule_fixes_claim_text_without_any_model(monkeypatch):
    monkeypatch.setattr(RAF, "_call", lambda *a, **k: (_ for _ in ()).throw(AssertionError("모델을 불렀다")))
    rec = RAF.run(PD, RAF.collect(PD, [AD], {}))
    assert rec["status"] == "done" and rec["by"] == "rule" and rec["model"] == "rule", rec
    after = {c["field"]: c["after"] for c in rec["changes"]}
    assert after["title_ko"] == "무선 충전기 맥세이프 거치대" and after["coupang_name"] == "무선 충전기 거치대"
    assert "50% 할인" not in json.dumps(rec["changes"][-1]["after"], ensure_ascii=False)
    fixed = RAF.apply(PD, rec)
    assert fixed["title_ko"] == "무선 충전기 맥세이프 거치대" and fixed["options"][0]["values_ko"][1] == "화이트"


def test_rule_gives_up_when_stripping_would_wreck_the_name(monkeypatch):
    pd = {"title_ko": "无线充电器支架 거치대", "options": []}
    reasons = [{"market": "coupang", "kind": "foreign_name", "line": "상품명에 한자·가나가 남았어요"}]
    assert RAF.rule_fix(RAF.current_fields(pd), reasons) is None       # 빼면 「거치대」만 남는다 — 규칙으로 안 고친다
    rec = RAF.run(pd, reasons)
    assert rec["status"] == "skipped" and rec["human"] is True and rec["changes"] == []
    past = [{"market": "coupang", "kind": "past_rejection", "line": "지난 반려 사유: 상세 설명이 부족합니다"}]
    assert RAF.rule_fix(RAF.current_fields(PD), past) is None           # 자유 문장 사유는 규칙 몫이 아니다


def test_free_model_is_asked_first_and_never_gets_customer_values(monkeypatch):
    from src.ai import llm
    monkeypatch.setenv("FREE_LLM_BASE_URL", "https://free.example/v1")
    monkeypatch.setenv("FREE_LLM_API_KEY", "k")
    monkeypatch.setenv("FREE_LLM_MODEL", "free-model")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-x")
    seen = []

    def fake(model, system, prompt, max_tokens, timeout, json_mode, images=None, *, base_url="", api_key=None):
        seen.append((base_url, model, api_key, prompt))
        return {"text": json.dumps({"fixable": True, "title": "무선 충전기 거치대 세트", "coupang_name": "", "options": [], "why": "고침"}),
                "tokens_in": 10, "tokens_out": 5}
    monkeypatch.setattr(llm, "_call_openai", fake)
    monkeypatch.setattr(RAF, "_call_anthropic", lambda *a, **k: (_ for _ in ()).throw(AssertionError("Claude 를 불렀다")))
    pd = {"title_ko": "무선 충전기 거치대 세트 구성", "options": []}
    past = [{"market": "coupang", "kind": "past_rejection", "line": "지난 반려 사유: 상품명이 실제 구성과 다릅니다"}]
    rec = RAF.run(pd, past)
    assert rec["status"] == "done" and rec["by"] == "free" and seen[0][:3] == ("https://free.example/v1", "free-model", "k")
    # 손님 정보로 보이는 값이 섞이면 무료 모델에 보내지 않는다
    seen.clear()
    r = llm.complete("주문자 010-1234-5678 에게 보낼 문구", providers=["free"])
    assert r["text"] == "" and "손님 정보" in r["error"] and seen == []
    assert llm.pii_hits("원목 서랍장 3칸 120x40cm") == []


def test_free_model_goes_first_everywhere_once_it_is_on(monkeypatch):
    """무료 모델이 켜지면 공용 호출이 전부 먼저 그쪽에 묻는다(사진 실린 요청·끈 경우 제외). 안 켜져 있으면 예전 그대로."""
    from src.ai import llm
    calls = []

    def fake(model, system, prompt, max_tokens, timeout, json_mode, images=None, *, base_url="", api_key=None):
        calls.append(base_url or "openai")
        return {"text": "ok", "tokens_in": 1, "tokens_out": 1}
    monkeypatch.setattr(llm, "_call_openai", fake)
    monkeypatch.setattr(llm, "_call_anthropic", lambda *a, **k: calls.append("anthropic") or {"text": "ok", "tokens_in": 1, "tokens_out": 1})
    monkeypatch.setattr(llm, "_guard", lambda: type("G", (), {"can_spend": lambda s, **k: True, "record": lambda s, **k: None, "summary": lambda s: ""})())
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-x")
    assert not llm.free_first() and llm.claude_or_free_ready()
    assert llm.complete("제목 번역", providers=["anthropic"])["provider"] == "anthropic"
    for k, v in (("FREE_LLM_BASE_URL", "https://free.example/v1"), ("FREE_LLM_API_KEY", "k"), ("FREE_LLM_MODEL", "m")):
        monkeypatch.setenv(k, v)
    r = llm.complete("제목 번역", providers=["anthropic"])
    assert r["provider"] == "free" and r["usd"] == 0.0 and calls[-1] == "https://free.example/v1"
    assert llm.complete("사진 글자", providers=["anthropic"], images=["https://x/a.jpg"])["provider"] == "anthropic"
    assert llm.complete("제목 번역", providers=["anthropic"], free=False)["provider"] == "anthropic"
    monkeypatch.setenv("FREE_LLM_FIRST", "0")
    assert llm.complete("제목 번역", providers=["anthropic"])["provider"] == "anthropic"
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert llm.claude_or_free_ready() and llm.any_ready()               # Claude 키가 없어도 문은 열린다


def test_human_card_goes_out_once_without_customer_fields(_env):
    sent = []
    rec = {"human": True, "sig": "abc123", "status": "failed", "error": "무료 모델: 실패",
           "reasons": [{"market": "smartstore", "kind": "past_rejection", "line": "상품 등록 후 대분류는 변경할 수 없습니다."}]}
    out = RAF.human_card(rec, item_id="item-1", title="무선 충전기", send=lambda m, u: sent.append((m, u)) or True)
    assert out["sent"] and len(sent) == 1 and "대분류 변경 불가" in sent[0][0] and "다시 등록" in sent[0][0]
    assert not RAF.human_card(rec, item_id="item-1", send=lambda m, u: sent.append(m) or True)["sent"] and len(sent) == 1
    assert not RAF.human_card({"status": "done", "sig": "x"}, send=lambda m, u: True)["sent"]
    again = RAF.human_card({**rec, "sig": "other"}, send=lambda m, u: False)
    assert not again["sent"] and "보내지 못했" in again["why"]
