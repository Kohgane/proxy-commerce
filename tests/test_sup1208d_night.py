"""감독 12-08 밤 — 실패 10건 처리 · 품절 줄 카테고리 · 메일 발송 기록(14a · 14b · 15 · 17).

14a. 인증 정보가 없어 네이버가 수정을 거부한 줄은 켤 목록·값 올려 켜기 후보에서 「인증 정보 필요(생활화학제품)」로 빠진다(같은 응답은 자동).
14b. 네이버가 거부한 판매자 태그만 빼고 한 번 더 보낸다(1회) · 뺀 태그는 줄마다 적는다.
15.  카테고리 고치기: 품절 줄은 실패가 아니라 재입고 대기 — 다음부터 안 싣고, 판매중이 되면 자동으로.
17.  메일 발송 결과를 한 줄씩(받는 곳 가림) · health에 마지막 발송 성공 시각.
"""
import os
from unittest import mock

CERT_RAW = ("가격 바꾸기 실패 — 네이버가 수정을 거부했어요 — originProduct.detailAttribute.productCertificationInfos — "
            "값 확인(생활화학/살생물제 인증대상 인증 종류를 선택하셔야 합니다.)")
TAG_BODY = '{"code":"BAD_REQUEST","message":"입력한 데이터가 유효하지 않습니다.","invalidInputs":[{"message":"태그로 등록할 수 없는 단어가 포함되었습니다. (태그명: extra)"}]}'


def _mem(monkeypatch, mem):
    from src.db import image_translate_queue_pg as st
    monkeypatch.setattr(st, "state_get", lambda k: dict(mem.get(k) or {}))
    monkeypatch.setattr(st, "state_set", lambda k, v: mem.__setitem__(k, dict(v)))


# ── 14a. 인증 정보 필요 ────────────────────────────────────────────────────

def _plan():
    def row(c, exclude, action="skip", **kw):
        return {"origin_no": "o" + c, "channel_no": c, "name": "상품" + c, "action": action, "tier": 1, "ship": "overseas", "exclude": list(exclude),
                "exclude_detail": [""] * len(exclude), "cost_live": True, "fit_price": 141900, "fit_pct": 3.8, "sale_price": 136700, **kw}
    return {"ok": True, "at": "A", "room": 50, "on": 1, "skip": 3, "on_now": 1, "on_after_auth": 0, "by_reason": {"margin_low": 3},
            "rows": [row("13743017576", ["margin_low"]), row("13743000001", ["margin_low"]), row("13743000002", [], action="on"),
                     row("13743000003", ["margin_low", "price_odd"])]}


def _sr(monkeypatch, mem):
    from src.services import smartstore_relist as SR
    monkeypatch.setattr(SR, "_state_get", lambda k: dict(mem.get(k) or {}))
    monkeypatch.setattr(SR, "_state_set", lambda k, v: mem.__setitem__(k, dict(v)))
    return SR


def test_cert_rejection_text_is_recognised_and_other_rejections_are_not():
    from src.services import smartstore_relist as SR
    assert SR.is_cert_reject(CERT_RAW)
    assert not SR.is_cert_reject("가격 바꾸기 실패 — 네이버가 수정을 거부했어요 — (필드 이름 없음) — 값 확인(태그로 등록할 수 없는 단어가 포함되었습니다. (태그명: extra))")
    assert not SR.is_cert_reject("") and not SR.is_cert_reject(None)


def test_rows_rejected_for_missing_certification_leave_both_lists(monkeypatch):
    """★ 12-08 셰고가 7건 — 지난 실행 기록에 남아 있는 것만으로도 목록·후보에서 빠진다(배포 전에 끝난 실행)."""
    from src.services import ss_price_relist as PR
    mem = {"smartstore_relist:plan:chezgoga": _plan(),
           "ss_price_relist:run:chezgoga": {"state": "done", "finished_at": "2026-12-08T07:28:53+00:00",
                                            "done": [{"ok": False, "channel_no": "13743017576", "origin_no": "13682371425", "name": "캔들 홀더", "raw": CERT_RAW},
                                                     {"ok": False, "channel_no": "13743000001", "name": "만년필", "raw": "가격 바꾸기 실패 — 태그로 등록할 수 없는 단어"},
                                                     {"ok": True, "channel_no": "13743000003"}]}}
    SR = _sr(monkeypatch, mem)
    _mem(monkeypatch, mem)
    p = SR.plan("chezgoga")
    by = {x["channel_no"]: x for x in p["rows"]}
    assert by["13743017576"]["exclude"] == ["cert_needed", "margin_low"] and by["13743017576"]["action"] == "skip"
    assert "생활화학/살생물제 인증대상" in by["13743017576"]["exclude_detail"][0] or "인증 종류" in by["13743017576"]["exclude_detail"][0]
    assert by["13743000001"]["exclude"] == ["margin_low"]                  # 태그로 거부된 줄은 인증 사유가 아니다
    assert p["by_reason"]["cert_needed"] == 1
    rows = PR.candidates("chezgoga", plan=p)["rows"]
    assert [x["channel_no"] for x in rows] == ["13743000001"]              # 값 올려 켜기 후보에서도 빠졌다
    assert "cert_needed" in SR.LOCKED and SR.REASON_KO["cert_needed"] == "인증 정보 필요(생활화학제품)"


def test_cert_rows_are_written_down_so_the_next_run_cannot_forget_them(monkeypatch):
    mem = {"smartstore_relist:plan:chezgoga": _plan()}
    SR = _sr(monkeypatch, mem)
    rec = {"state": "done", "finished_at": "2026-12-08T07:28:53+00:00",
           "done": [{"ok": False, "channel_no": "13743017576", "origin_no": "13682371425", "name": "캔들 홀더", "raw": CERT_RAW}]}
    assert SR.remember_cert("chezgoga", rec) == 1 and SR.remember_cert("chezgoga", rec) == 0     # 같은 줄은 한 번만
    assert SR.remember_cert("chezgoga", {"done": [{"ok": True, "channel_no": "1"}]}) == 0
    saved = mem[SR.CERT_KEY.format("chezgoga")]["rows"]["13743017576"]
    assert saved["origin_no"] == "13682371425" and "productCertificationInfos" in saved["raw"]
    mem["ss_price_relist:run:chezgoga"] = {"state": "done", "done": []}        # 다음 실행이 기록을 덮어써도
    assert {x["channel_no"]: x for x in SR.plan("chezgoga")["rows"]}["13743017576"]["exclude"][0] == "cert_needed"


def test_price_on_start_saves_the_last_runs_cert_rows_before_overwriting(monkeypatch):
    from src.services import ss_price_relist as PR, durable_job as DJ
    mem = {"smartstore_relist:plan:chezgoga": _plan(),
           PR.RUN_KEY.format("chezgoga"): {"state": "done", "finished_at": "T",
                                           "done": [{"ok": False, "channel_no": "13743017576", "name": "캔들 홀더", "raw": CERT_RAW}]}}
    SR = _sr(monkeypatch, mem)
    _mem(monkeypatch, mem)
    monkeypatch.setattr(SR, "authority", lambda store: {"locked": False})
    monkeypatch.setattr(DJ, "status", lambda key: {})
    begun = {}
    monkeypatch.setattr(DJ, "begin", lambda key, kind, rec, by_uid="": begun.update(rec) or mem.__setitem__(key, rec) or {"started": True})
    r = PR.start("chezgoga", None, "오너")
    assert r["ok"] and [t["channel_no"] for t in begun["targets"]] == ["13743000001"]
    assert "13743017576" in mem[SR.CERT_KEY.format("chezgoga")]["rows"]


# ── 14b. 거부된 태그만 빼고 한 번 더 ───────────────────────────────────────

def test_rejected_tag_names_are_read_from_the_naver_response():
    from src.uploaders import naver_tags as NT
    assert NT.rejected_tags(TAG_BODY) == ["extra"]
    assert NT.rejected_tags("태그로 등록할 수 없는 단어가 포함되었습니다. (태그명: 플랫폼샌들, extra)") == ["플랫폼샌들", "extra"]
    assert NT.rejected_tags("생활화학/살생물제 인증대상 인증 종류를 선택하셔야 합니다. (태그명: x)") == []   # 태그 거부가 아니면 손대지 않는다
    assert NT.rejected_tags("") == []


def _body(tags):
    return {"originProduct": {"name": "만년필", "salePrice": 411900, "statusType": "SUSPENSION",
                              "detailAttribute": {"seoInfo": {"pageTitle": "T", "sellerTags": tags}, "taxType": "TAX"}},
            "smartstoreChannelProduct": {"naverShoppingRegistration": True}}


def test_drop_removes_only_the_named_tags_and_leaves_the_rest_of_the_body():
    from src.uploaders import naver_tags as NT
    body = _body([{"code": 1, "text": "만년필"}, {"text": "Extra"}, {"code": 3, "text": "선물"}])
    out, gone = NT.drop(body, ["extra"])
    assert gone == [{"text": "Extra", "code": None}]
    assert out["originProduct"]["detailAttribute"]["seoInfo"]["sellerTags"] == [{"code": 1, "text": "만년필"}, {"code": 3, "text": "선물"}]
    assert out["originProduct"]["detailAttribute"]["seoInfo"]["pageTitle"] == "T" and out["originProduct"]["salePrice"] == 411900
    assert out["smartstoreChannelProduct"] == body["smartstoreChannelProduct"]
    assert len(body["originProduct"]["detailAttribute"]["seoInfo"]["sellerTags"]) == 3      # 원래 몸통은 안 바꾼다
    assert NT.drop(body, ["없는태그"]) == (body, []) and NT.drop({"originProduct": {}}, ["extra"])[1] == []


class _Up:
    """네이버 흉내 — 첫 PUT은 `first`, 다시 보낸 PUT은 `second`."""
    account = "chezgoga"

    def __init__(self, tags, first, second=None):
        from src.uploaders.naver_uploader import NaverSmartStoreUploader as N
        self._modify_origin = N._modify_origin.__get__(self)
        self.tags, self.answers, self.puts = tags, [first, second], []

    def _api_request(self, m, path, data=None):
        if m == "GET":
            return _body([dict(t) for t in self.tags])
        self.puts.append(data)
        return self.answers[len(self.puts) - 1]


def test_tag_rejection_is_retried_once_without_that_tag_and_written_down(monkeypatch):
    """★ 12-08 셰고가 3건(「extra」 · 「플랫폼샌들」) — 값만 바꾸려는 요청이 옛 태그 때문에 막혔다."""
    from src.uploaders import naver_tags as NT
    mem = {}
    _mem(monkeypatch, mem)
    up = _Up([{"code": 1, "text": "만년필"}, {"text": "extra"}], {"error": "HTTP 400", "http_status": 400, "body": TAG_BODY}, {"ok": True})
    r = up._modify_origin("13469736025", lambda op: {"salePrice": 411900})
    assert r["success"] and r["tags_dropped"] == ["extra"] and len(up.puts) == 2
    sent = up.puts[1]["originProduct"]
    assert sent["detailAttribute"]["seoInfo"]["sellerTags"] == [{"code": 1, "text": "만년필"}] and sent["salePrice"] == 411900
    row = NT.log("chezgoga")["13469736025"]
    assert [d["text"] for d in row["dropped"]] == ["extra"] and row["rejected"] == ["extra"] and row["name"] == "만년필"
    assert NT.listing("chezgoga")[0]["tags"] == ["extra"]


def test_only_one_retry_and_a_second_rejection_is_a_plain_failure(monkeypatch):
    from src.uploaders import naver_tags as NT
    mem = {}
    _mem(monkeypatch, mem)
    second = {"error": "HTTP 400", "http_status": 400, "body": TAG_BODY.replace("extra", "플랫폼샌들")}
    up = _Up([{"text": "extra"}, {"text": "플랫폼샌들"}, {"text": "샌들"}], {"error": "HTTP 400", "http_status": 400, "body": TAG_BODY}, second)
    r = up._modify_origin("1", lambda op: {"salePrice": 1})
    assert r["success"] is False and len(up.puts) == 2                     # 세 번째는 없다
    assert "extra" in r["error"] and "또 거부" in r["error"]
    row = NT.log("chezgoga")["1"]
    assert row["rejected"] == ["extra", "플랫폼샌들"] and row.get("dropped") == []        # 성공한 게 없으니 「뺀 태그」는 없다
    up2 = _Up([{"text": "extra"}, {"text": "플랫폼샌들"}, {"text": "샌들"}], {"error": "HTTP 400", "http_status": 400, "body": TAG_BODY}, {"ok": True})
    r2 = up2._modify_origin("1", lambda op: {"salePrice": 1})             # 다음에 누르면 전에 거부됐던 태그까지 같이 뺀다
    assert r2["success"] and sorted(r2["tags_dropped"]) == ["extra", "플랫폼샌들"]
    assert up2.puts[1]["originProduct"]["detailAttribute"]["seoInfo"]["sellerTags"] == [{"text": "샌들"}]


def test_other_rejections_are_not_retried(monkeypatch):
    mem = {}
    _mem(monkeypatch, mem)
    cert = {"error": "HTTP 400", "http_status": 400,
            "body": '{"invalidInputs":[{"name":"originProduct.detailAttribute.productCertificationInfos","message":"생활화학/살생물제 인증대상 인증 종류를 선택하셔야 합니다."}]}'}
    up = _Up([{"text": "extra"}], cert, {"ok": True})
    r = up._modify_origin("1", lambda op: {"salePrice": 1})
    assert r["success"] is False and len(up.puts) == 1 and mem == {}


def test_tag_named_in_the_response_but_not_on_the_product_is_not_retried(monkeypatch):
    mem = {}
    _mem(monkeypatch, mem)
    up = _Up([{"text": "만년필"}], {"error": "HTTP 400", "http_status": 400, "body": TAG_BODY}, {"ok": True})
    r = up._modify_origin("1", lambda op: {"salePrice": 1})
    assert r["success"] is False and len(up.puts) == 1                     # 뺄 태그를 못 찾으면 같은 몸통을 또 보내지 않는다


def test_dropped_tags_can_be_put_back_from_the_record(monkeypatch):
    from src.uploaders import naver_tags as NT
    mem = {}
    _mem(monkeypatch, mem)
    NT.remember("chezgoga", "9", dropped=[{"text": "extra", "code": 77}], name="만년필")
    mut = NT.restore_change("chezgoga", "9")
    ch = mut({"detailAttribute": {"seoInfo": {"sellerTags": [{"code": 1, "text": "만년필"}]}}})
    assert ch["detailAttribute"]["seoInfo"]["sellerTags"] == [{"code": 1, "text": "만년필"}, {"code": 77, "text": "extra"}]
    assert mut({"detailAttribute": {"seoInfo": {"sellerTags": [{"text": "extra"}]}}}) is None    # 이미 붙어 있으면 바꿀 게 없다
    assert NT.restore_change("chezgoga", "없는줄") is None


def test_price_on_row_keeps_the_dropped_tags(monkeypatch):
    from src.services import ss_price_relist as PR, smartstore_relist as SR

    class Up:
        def _modify_origin(self, origin_no, mutate):
            mutate({"salePrice": 333100, "statusType": "SUSPENSION"})
            return {"success": True, "before": {"salePrice": 333100}, "tags_dropped": ["extra"]}
    monkeypatch.setattr(SR, "_resume_one", lambda up, o, sw="", want=None, dry=False: {"ok": True})
    r = PR._go_one(Up(), {"origin_no": "1", "fit_price": 411900, "sale_price": 333100}, {})
    assert r["ok"] and r["tags_dropped"] == ["extra"]


# ── 15. 카테고리 고치기: 품절 줄은 재입고 대기 ─────────────────────────────

class _UpCat:
    def __init__(self, st):
        self.st, self.sent = st, []

    def _modify_origin(self, origin_no, mutate):
        op = {"statusType": self.st, "leafCategoryId": "50004828"}
        ch = mutate(dict(op))
        if ch is None:
            return {"success": True, "unchanged": True, "status_type": self.st, "before": op}
        if self.st not in ("SALE", "SUSPENSION"):
            return {"success": False, "status_type": self.st, "before": op, "error": f"판매 상태가 「{self.st}」라 수정 요청을 보내지 않았어요"}
        self.sent.append(ch)
        return {"success": True, "status_type": self.st, "before": op}


def test_sold_out_row_is_skipped_as_waiting_not_failed():
    """★ 12-08 21:56 고코스모스 13747283155 — 품절이라 「실패 1」로 찍혔다."""
    from src.services import ss_category_fix as CF
    r = CF._fix_one(_UpCat("OUTOFSTOCK"), "13686606136", "50015781", None)
    assert r["ok"] and r["skipped"] and r["held"] and "품절(OUTOFSTOCK)" in r["raw"] and "다른 손" not in r["raw"]
    ok = CF._fix_one(_UpCat("SALE"), "13686606347", "50015781", None)
    assert ok["ok"] and not ok.get("skipped")


def _cat_mem():
    from src.services import ss_category_fix as CF
    rows = [{"origin_no": "o1", "channel_no": "c1", "name": "리드줄 A", "now": "생활/건강>주방용품>주방잡화>쟁반", "when": "지금 가능"},
            {"origin_no": "o2", "channel_no": "c2", "name": "리드줄 B", "now": "생활/건강>주방용품>주방잡화>쟁반", "when": "지금 가능"}]
    return {CF.PLAN_KEY.format("gocosmos"): {"ok": True, "at": "A", "fix_n": 2, "groups": [{"key": "G", "to_id": "50015781", "n": 2, "now_n": 2, "rows": rows}]}}


def test_finish_remembers_waiting_rows_and_the_next_run_leaves_them_out(monkeypatch):
    from src.services import ss_category_fix as CF, smartstore_relist as SR, durable_job as DJ, ss_ship_switch as SW
    mem = _cat_mem()
    _mem(monkeypatch, mem)
    monkeypatch.setattr(SR, "authority", lambda store: {"locked": False})
    CF._finish({"store": "gocosmos", "group": "G", "state": "done", "revert": False,
                "targets": [{"origin_no": "o1", "from": "쟁반"}, {"origin_no": "o2", "from": "쟁반"}],
                "done": [{"origin_no": "o1", "channel_no": "c1", "name": "리드줄 A", "to": "50015781", "ok": True, "skipped": False, "raw": ""},
                         {"origin_no": "o2", "channel_no": "c2", "name": "리드줄 B", "to": "50015781", "ok": True, "skipped": True,
                          "raw": SW.status_skip_text("OUTOFSTOCK")}]})
    assert set(CF.held("gocosmos")) == {"o2"} and CF.held("gocosmos")["o2"]["to"] == "50015781"
    assert mem[CF.RUN_KEY.format("gocosmos")]["tally"].count("실패 0") == 1          # 실패로 세지 않는다
    monkeypatch.setattr(DJ, "status", lambda key: {})
    monkeypatch.setattr(DJ, "begin", lambda *a, **k: (_ for _ in ()).throw(AssertionError("보낼 줄이 없어야 한다")))
    r = CF.start("gocosmos", "G", None, "오너")                              # o1은 고쳤고 o2는 재입고 대기
    assert r["ok"] is False and "재입고 대기" in r["error"]


def test_waiting_row_is_fixed_automatically_once_it_is_on_sale_again(monkeypatch):
    from src.services import ss_category_fix as CF, smartstore_relist as SR, durable_job as DJ
    mem = _cat_mem()
    mem[CF.HELD_KEY.format("gocosmos")] = {"rows": {"o2": {"channel_no": "c2", "name": "리드줄 B", "group": "G", "to": "50015781", "from": "쟁반"}}}
    _mem(monkeypatch, mem)
    monkeypatch.setattr(SR, "authority", lambda store: {"locked": False})
    begun = {}
    monkeypatch.setattr(DJ, "status", lambda key: {})
    monkeypatch.setattr(DJ, "begin", lambda key, kind, rec, by_uid="": begun.update(rec) or {"started": True})
    assert CF.restock_fix("gocosmos", ["c9"])["ok"] is False and begun == {}                 # 아직 품절
    r = CF.restock_fix("gocosmos", ["c2", "c9"])
    assert r == {"ok": True, "n": 1, "queued": False}
    assert begun["auto_restock"] and begun["targets"] == [{"origin_no": "o2", "channel_no": "c2", "name": "리드줄 B", "to": "50015781", "from": "쟁반"}]
    monkeypatch.setattr(DJ, "status", lambda key: {"state": "running"} if "ship_switch" in key else {})
    assert "출고지 맞추기가 도는 중" in CF.restock_fix("gocosmos", ["c2"])["why"]            # 같은 상품을 두 실행이 동시에 만지지 않는다
    monkeypatch.setattr(DJ, "status", lambda key: {})
    monkeypatch.setattr(SR, "authority", lambda store: {"locked": True})
    assert CF.restock_fix("gocosmos", ["c2"])["why"] == "권한 잠금"


def test_fixed_row_leaves_the_waiting_list(monkeypatch):
    from src.services import ss_category_fix as CF
    mem = _cat_mem()
    mem[CF.HELD_KEY.format("gocosmos")] = {"rows": {"o2": {"channel_no": "c2", "to": "50015781"}}}
    _mem(monkeypatch, mem)
    CF._finish({"store": "gocosmos", "group": "재입고", "state": "done", "revert": False, "targets": [{"origin_no": "o2"}],
                "done": [{"origin_no": "o2", "channel_no": "c2", "name": "리드줄 B", "to": "50015781", "ok": True, "skipped": False, "raw": ""}]})
    assert CF.held("gocosmos") == {}


def test_today_step_does_not_count_fixed_or_waiting_rows():
    """고친 뒤에도 「카테고리 고치기 2건」이 남던 것 — 줄로 센다(고친 줄·재입고 대기 줄 제외)."""
    from src.services import owner_today as OT
    g = _cat_mem()["ss_cat_fix:plan:gocosmos"]

    def step(done=(), held=(), locked=False):
        d = {"catfix": g, "catfix_done": [{"origin_no": o} for o in done], "catfix_held": list(held), "auth": {"locked": locked}}
        return next(s for s in OT.steps(d)["steps"] if s["key"] == "cat")
    assert step()["n"] == 2
    s = step(done=["o1"], held=["o2"])
    assert s["n"] == 0 and "재입고 대기 1" in s["sub"]
    assert step(done=["o1", "o2"])["n"] == 0 and step(done=["o1", "o2"])["sub"] == ""
    assert step(held=["o2"])["n"] == 1


# ── 17. 메일 발송 기록 ─────────────────────────────────────────────────────

def test_recipient_is_masked_and_subject_is_reduced_to_a_kind():
    from src.notifications import mail_log as ML
    assert ML.mask("kim.owner@gmail.com") == "k***@g***.com"
    assert ML.mask("a@b.co") == "a***@b***.co" and ML.mask("이상한 값") == "***" and ML.mask(None) == "***"
    assert ML.kind_of("[고가브릿지] 이메일 인증") == "가입 확인" and ML.kind_of("[고가브릿지] 비밀번호 재설정") == "비밀번호 재설정"
    assert ML.kind_of("주문 12345 김아무개 님") == "알림"                    # 제목 원문은 남기지 않는다


def test_every_send_attempt_leaves_one_line_without_the_address(monkeypatch):
    from src.notifications import email_resend as R, mail_log as ML
    mem = {}
    _mem(monkeypatch, mem)
    monkeypatch.setenv("RESEND_API_KEY", "re_x"); monkeypatch.setenv("ADAPTER_DRY_RUN", "0")
    ok = mock.Mock(ok=True, status_code=200); ok.json.return_value = {"id": "m1"}
    bad = mock.Mock(ok=False, status_code=403, text="..."); bad.json.return_value = {"name": "validation_error", "message": "to kim.owner@gmail.com not allowed"}
    with mock.patch("requests.post", side_effect=[ok, bad, RuntimeError("boom")]):
        assert R.send_email("kim.owner@gmail.com", "[고가브릿지] 이메일 인증", "<p>x</p>") is True
        assert R.send_email("kim.owner@gmail.com", "[고가브릿지] 비밀번호 재설정", "<p>x</p>") is False
        assert R.send_email("kim.owner@gmail.com", "알림", "<p>x</p>") is False
    rec = mem[ML.KEY]
    assert [(r["ok"], r["kind"], r.get("status"), r.get("err")) for r in rec["rows"]] == [
        (True, "가입 확인", 200, None), (False, "비밀번호 재설정", 403, "validation_error"), (False, "알림", None, "RuntimeError")]
    assert rec["n_ok"] == 1 and rec["n_fail"] == 2 and rec["last_ok_at"] and rec["last_fail"]["err"] == "RuntimeError"
    assert "kim.owner" not in str(rec) and "gmail" not in str(rec) and all(r["to"] == "k***@g***.com" for r in rec["rows"])


def test_no_key_means_no_attempt_and_no_line(monkeypatch):
    from src.notifications import email_resend as R, mail_log as ML
    mem = {}
    _mem(monkeypatch, mem)
    monkeypatch.delenv("RESEND_API_KEY", raising=False); monkeypatch.setenv("ADAPTER_DRY_RUN", "0")
    assert R.send_email("a@b.com", "x", "y") is False and ML.KEY not in mem


def test_health_says_when_the_last_mail_really_went_out(monkeypatch):
    from src.notifications import email_resend as R, mail_log as ML
    mem = {}
    _mem(monkeypatch, mem)
    monkeypatch.setenv("RESEND_API_KEY", "re_x"); monkeypatch.setenv("ADAPTER_DRY_RUN", "0")
    send_only = mock.Mock(status_code=401)
    send_only.json.return_value = {"name": "restricted_api_key", "message": "This API key is restricted to only send emails"}
    with mock.patch("requests.get", return_value=send_only):
        r0 = R.health_check()
    assert r0["status"] == "ok" and "발송 기록 없음" in r0["detail"] and "sent_last_ok_at" not in r0      # 없으면 없다고
    mem[ML.KEY] = {"rows": [], "n_ok": 3, "n_fail": 1, "since": "2026-12-08T14:00:00+00:00", "last_ok_at": "2026-12-08T15:03:00+00:00",
                   "last_fail_at": "2026-12-08T14:10:00+00:00", "last_fail": {"kind": "가입 확인", "status": 403}}
    with mock.patch("requests.get", return_value=send_only):
        r1 = R.health_check()
    assert "마지막 발송 성공 12-09 00:03 KST" in r1["detail"] and "성공 3 · 실패 1" in r1["detail"]
    assert r1["sent_last_ok_at"] == "2026-12-08T15:03:00+00:00" and "그 뒤 실패" not in r1["detail"]
    mem[ML.KEY]["last_fail_at"] = "2026-12-08T16:00:00+00:00"
    assert "그 뒤 실패 12-09 01:00 KST" in ML.line() and "HTTP 403" in ML.line()
    mem[ML.KEY] = {"rows": [], "n_ok": 0, "n_fail": 2, "since": "2026-12-08T14:00:00+00:00", "last_fail_at": "2026-12-08T14:10:00+00:00",
                   "last_fail": {"kind": "가입 확인", "status": 403}}
    assert ML.line().startswith("발송 성공 기록 없음")                       # 성공이 없으면 지어내지 않는다


# ── 화면 ──────────────────────────────────────────────────────────────────

def test_price_card_lists_cert_rows_and_tag_drops(monkeypatch):
    os.environ["SELLER_CONSOLE_AUTH"] = "0"
    from src.order_webhook import app
    from src.seller_console import views as V
    from src.services import durable_job as DJ, smartstore_relist as SR
    mem = {"smartstore_relist:plan:chezgoga": {"ok": True, "at": "A", "rows": [], "room": 28, "on": 0, "skip": 0, "limit": 1000, "now_count": 972, "by_reason": {}},
           SR.CERT_KEY.format("chezgoga"): {"rows": {"13743017576": {"origin_no": "13682371425", "name": "캔들 홀더", "at": "2026-12-08T07:28:53+00:00", "raw": CERT_RAW}}},
           "ss_tag_drop:chezgoga": {"rows": {"13469736025": {"name": "만년필", "rejected": ["extra"], "dropped": [{"text": "extra", "code": None, "at": "2026-12-08T14:00:00+00:00"}]}}}}
    _mem(monkeypatch, mem)
    monkeypatch.setattr(SR, "_state_get", lambda k: dict(mem.get(k) or {}))
    monkeypatch.setattr(DJ, "status", lambda key: dict(mem.get(key) or {}))
    monkeypatch.setattr(V, "_is_admin_user", lambda: True)
    with app.test_client() as c:
        h = c.get("/seller/admin/smartstore-relist?store=chezgoga", headers={"Accept": "text/html"}).get_data(as_text=True)
    card = h.split('data-role="rl-price-state"', 1)[1].split("</section>", 1)[0]
    assert 'data-role="rl-cert-needed" data-n="1"' in card and "인증 정보 필요(생활화학제품) 1건" in card and "13743017576" in card
    assert 'data-role="rl-tag-drops" data-n="1"' in card and "뺀 태그: extra" in card and "13469736025" in card


def test_old_record_that_called_a_sold_out_row_a_failure_is_read_as_waiting(monkeypatch):
    """★ 운영에 남아 있는 12-08 21:56 기록 — 배포 뒤 다시 누르지 않아도 재입고 대기로 읽히고, 판매중이 되면 자동으로 고친다."""
    from src.services import ss_category_fix as CF, run_age as RA
    old = "판매 상태가 「OUTOFSTOCK」라 수정 요청을 보내지 않았어요(수정은 판매중·판매중지일 때만 — 문서)"
    mem = _cat_mem()
    rec = {"store": "gocosmos", "group": "G", "state": "done", "revert": False, "finished_at": "2026-12-08T12:56:00+00:00",
           "tally": "2건 보냄 · 성공 1 · 실패 1 · 안 보냄 0",
           "targets": [{"origin_no": "o1", "to": "50015781", "from": "쟁반"}, {"origin_no": "o2", "to": "50015781", "from": "쟁반"}],
           "done": [{"origin_no": "o1", "channel_no": "c1", "name": "리드줄 A", "to": "50015781", "ok": True, "skipped": False, "raw": ""},
                    {"origin_no": "o2", "channel_no": "c2", "name": "리드줄 B", "to": "50015781", "ok": False, "skipped": False, "raw": old}]}
    mem[CF.RUN_KEY.format("gocosmos")] = rec
    _mem(monkeypatch, mem)
    h = CF.held("gocosmos")
    assert set(h) == {"o2"} and h["o2"]["to"] == "50015781" and h["o2"]["from"] == "쟁반"
    assert mem[CF.HELD_KEY.format("gocosmos")]["seeded"] is True
    mem[CF.RUN_KEY.format("gocosmos")] = {}                                 # 한 번 읽어 둔 뒤에는 기록이 바뀌어도 남는다
    assert set(CF.held("gocosmos")) == {"o2"}
    assert RA.run_fails(rec)["n"] == 0                                      # 실패 표에는 안 나온다
    sk = RA.run_skips(rec)
    assert sk["n"] == 1 and sk["rows"][0]["raw"].startswith("품절(OUTOFSTOCK)이라") and "기록 당시엔 「실패」로" in sk["rows"][0]["raw"]
    assert RA.run_fails({"done": [{"ok": False, "raw": "네이버가 수정을 거부했어요 — 판매 상태 값 확인"}]})["n"] == 1   # 진짜 거부는 그대로 실패


def test_smtp_paths_leave_a_line_too(monkeypatch):
    """Resend 가 아닌 길(SMTP)로 나간 메일도 같은 기록에 — 길 이름만 붙는다."""
    from src.notifications import mail_log as ML
    from src.notifications.email_sender import EmailSender
    mem = {}
    _mem(monkeypatch, mem)
    monkeypatch.setenv("SMTP_USER", "u"); monkeypatch.setenv("SMTP_PASSWORD", "p")
    s = EmailSender()
    s._user, s._password = "u", "p"
    monkeypatch.setattr(s, "_smtp_send", lambda msg, to: None)
    assert s.send("kim.owner@gmail.com", "[고가브릿지] 이메일 인증", "<p>x</p>") is True
    monkeypatch.setattr(s, "_smtp_send", lambda msg, to: (_ for _ in ()).throw(TimeoutError("t")))
    monkeypatch.setattr("time.sleep", lambda *_: None)
    assert s.send("kim.owner@gmail.com", "알림", "<p>x</p>", max_retries=2) is False
    rows = mem[ML.KEY]["rows"]
    assert [(r["ok"], r["via"], r.get("err")) for r in rows] == [(True, "smtp", None), (False, "smtp", "TimeoutError")]   # 재시도 2번이어도 줄은 하나
    assert "kim.owner" not in str(mem)


# ── 빈자리: 목록을 만든 뒤 다시 읽은 수가 있으면 그 수 ─────────────────────

def _room_plan():
    p = _plan()
    p.update(at="2026-12-08T05:54:29+00:00", room=388, on=0, limit=1000)
    for x in p["rows"]:
        x["exclude"], x["action"] = ["margin_low"], "skip"
    return p


def test_price_on_room_uses_counts_read_after_the_list_was_built(monkeypatch):
    """★ 12-08 셰고가 — 593건을 켠 뒤에도 「값 올려 켜기 · 빈자리 388」(목록 만든 때 수)로 보였다. 23:40 실측은 28."""
    from src.services import ss_price_relist as PR
    mem = {"smartstore_relist:plan:chezgoga": _room_plan()}
    SR = _sr(monkeypatch, mem)
    _mem(monkeypatch, mem)
    assert PR.candidates("chezgoga")["room_left"] == 388                    # 다시 읽은 수가 없으면 목록의 수
    mem[SR.COUNTS_KEY.format("chezgoga")] = {"at": "2026-12-08T07:29:00+00:00", "why": "값 올려 켜기 끝",
                                             "counts": {"SALE": 963, "WAIT": 0, "OUTOFSTOCK": 35, "SUSPENSION": 1203}}
    c = PR.candidates("chezgoga")
    assert c["room_left"] == 2 and c["room_at"] == "2026-12-08T07:29:00+00:00"
    assert c["n"] == 2 and c["over_room"] == 2 and c["total"] == 4          # 빈자리 밖 줄은 싣지 않는다
    mem[SR.COUNTS_KEY.format("chezgoga")]["at"] = "2026-12-08T05:00:00+00:00"    # 목록보다 먼저 읽은 수는 안 쓴다
    assert PR.candidates("chezgoga")["room_left"] == 388
    mem[SR.COUNTS_KEY.format("chezgoga")] = {"at": "2026-12-08T07:29:00+00:00", "counts": {"SALE": 963, "WAIT": None, "OUTOFSTOCK": 9}}
    assert PR.candidates("chezgoga")["room_left"] == 388                    # 셋 중 못 센 게 있으면 지어내지 않는다


def test_today_step_adds_only_slots_freed_after_the_room_was_measured():
    from src.services import owner_today as OT
    done = [{"mode": "free", "at": "2026-12-08T06:00:00+00:00"}, {"mode": "free", "at": "2026-12-08T08:00:00+00:00"}]

    def sub(room_at):
        d = {"plan": {"at": "2026-12-08T05:54:29+00:00"}, "auth": {"locked": False},
             "price": {"ok": True, "total": 3, "room_left": 28, **({"room_at": room_at} if room_at else {})}}
        return next(s for s in OT.steps(d, sale_done=done)["steps"] if s["label"] == "값 올려 켜기")["sub"]
    assert sub("2026-12-08T07:29:00+00:00").startswith("빈자리 29 · 후보 3")     # 잰 뒤에 비운 1자리만
    assert sub(None).startswith("빈자리 30 · 후보 3")                           # 실측이 없으면 목록 만든 뒤 전부(전과 같다)


def test_rows_turned_on_by_price_on_use_up_the_room(monkeypatch):
    """★ 운영 원문(12-09 00:25 KST): 셰고가 목록 room 621 · on 233(→ 388) · 다시 읽은 수 없음 · 값 올려 켜기 켠 기록 360(전부 목록 뒤) → 실제 빈자리 28."""
    from src.services import ss_price_relist as PR
    p = _room_plan()
    mem = {"smartstore_relist:plan:chezgoga": p,
           PR.DONE_KEY.format("chezgoga"): {"rows": [{"origin_no": f"x{i}", "ok": True, "at": "2026-12-08T07:28:53+00:00"} for i in range(360)]
                                            + [{"origin_no": "old", "ok": True, "at": "2026-12-05T00:00:00+00:00"},          # 목록 전에 켠 줄은 목록 수에 이미 들어 있다
                                               {"origin_no": "rv", "ok": True, "at": "2026-12-08T07:28:53+00:00", "reverted": True}]}}   # 되돌린 줄은 자리를 안 쓴다
    SR = _sr(monkeypatch, mem)
    _mem(monkeypatch, mem)
    c = PR.candidates("chezgoga")
    assert c["room_left"] == 28 and c["room_used"] == 360 and c["n"] == 4
    mem[SR.COUNTS_KEY.format("chezgoga")] = {"at": "2026-12-08T07:29:10+00:00", "counts": {"SALE": 963, "WAIT": 0, "OUTOFSTOCK": 9}}
    c2 = PR.candidates("chezgoga")                                         # 켠 뒤에 다시 읽은 수가 있으면 그 수 — 두 번 빼지 않는다
    assert c2["room_left"] == 28 and c2["room_used"] == 0
    mem[PR.DONE_KEY.format("chezgoga")]["rows"].append({"origin_no": "new", "ok": True, "at": "2026-12-08T09:00:00+00:00"})
    assert PR.candidates("chezgoga")["room_left"] == 27                    # 다시 읽은 뒤에 또 켠 줄은 뺀다


def test_verdict_line_and_overflow_use_the_same_room(monkeypatch):
    os.environ["SELLER_CONSOLE_AUTH"] = "0"
    from src.order_webhook import app
    from src.seller_console import views as V
    from src.services import durable_job as DJ, owner_today as OT, ss_price_relist as PR
    p = _room_plan()
    p.update(room=388, now_count=379, by_reason={"resumed": 233, "margin_low": 4}, skip=4, read=4, total=4, complete=True)
    mem = {"smartstore_relist:plan:chezgoga": p,
           PR.DONE_KEY.format("chezgoga"): {"rows": [{"origin_no": f"x{i}", "ok": True, "at": "2026-12-08T07:28:53+00:00"} for i in range(386)]}}
    SR = _sr(monkeypatch, mem)
    _mem(monkeypatch, mem)
    ov = OT.overflow("chezgoga", p)
    assert ov["room"] == 2 and ov["cut_n"] == 2 and ov["total"] == 4       # 빈자리 2 · 후보 4 → 2건은 자리가 없다
    monkeypatch.setattr(DJ, "status", lambda key: dict(mem.get(key) or {}))
    monkeypatch.setattr(V, "_is_admin_user", lambda: True)
    with app.test_client() as c:
        h = c.get("/seller/admin/smartstore-relist?store=chezgoga", headers={"Accept": "text/html"}).get_data(as_text=True)
    v = h.split('data-role="rl-verdict"', 1)[1].split("</div>", 1)[0]
    assert "빈자리 2칸" in v and "값 올려 켜기로 켠 386" in v and "이 목록으로 켠 233" in v
