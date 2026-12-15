"""감독 12-10 밤 1·3 — 운영 진단 `ssflip`(읽기만): 판매중 목록을 지금 다시 읽어 우리 실행 기록과 견준다.

12-10 셰고가: 판매중 957(15:25 KST) → 977(17:20 KST). 그 사이 다시 판매중이 된 줄이 우리 앱이 보낸 것인지, 바깥에서 바뀐 것인지.
"""
import pytest


class _Up:
    """네이버 흉내 — 목록 조회(POST search)만 받는다. 다른 요청이 오면 테스트가 깨진다(읽기만임을 못박는다)."""

    def __init__(self, sale_rows, probe=None):
        self.sale_rows, self.probe, self.calls = sale_rows, probe or {}, []

    def _api_request(self, m, path, data=None):
        self.calls.append((m, path, data))
        assert (m, path) == ("POST", "/v1/products/search"), (m, path)
        if data.get("channelProductNos"):
            want = str(data["channelProductNos"][0])
            hit = [r for r in self.sale_rows + self.probe.get("others", []) if str(r["channelProductNo"]) == want]
            return {"contents": [{"originProductNo": "o" + want, "channelProducts": hit}], "totalElements": len(hit)}
        if data.get("searchKeywordType"):
            return self.probe.get("naver_sync", {"contents": [], "totalElements": 0})
        if data.get("size") == 1:
            return {"contents": [{"originProductNo": 1, "channelProducts": [dict(self.sale_rows[0])]}], "totalElements": len(self.sale_rows)}
        if data.get("page", 1) > 1:
            return {"contents": [], "totalElements": len(self.sale_rows)}
        return {"contents": [{"originProductNo": "o" + str(r["channelProductNo"]), "channelProducts": [r]} for r in self.sale_rows],
                "totalElements": len(self.sale_rows)}


def _ch(no, name, mod, price=10000):
    return {"channelProductNo": no, "name": name, "statusType": "SALE", "salePrice": price, "discountedPrice": price,
            "modifiedDate": mod, "regDate": "2026-08-01T00:00:00.000+09:00"}


@pytest.fixture()
def flip(monkeypatch):
    from src.db import image_translate_queue_pg as st
    from src.services import diag_export as D, ss_address_audit as A, ss_sale_margin as SM, ss_price_relist as PR
    st.reset_for_tests()
    st.state_set(SM.PLAN_KEY.format("chezgoga"), {"at": "2026-12-09T15:20:53+00:00", "rows": [
        {"channel_no": c, "origin_no": "o" + c, "name": "상품 " + c, "list_price": 10000, "sale_price": 10000} for c in ("101", "102", "103", "104")]})
    st.state_set(SM.LAST_KEY.format("chezgoga", "free"), {"mode": "free", "state": "done", "started_at": "2026-12-10T05:34:16+00:00",
                                                           "finished_at": "2026-12-10T05:35:08+00:00",
                                                           "done": [{"channel_no": "103", "origin_no": "o103", "ok": True},
                                                                    {"channel_no": "104", "origin_no": "o104", "ok": True}]})
    st.state_set(PR.RUN_KEY.format("chezgoga"), {"state": "done", "finished_at": "2026-12-10T06:25:35+00:00",
                                                  "done": [{"channel_no": "201", "origin_no": "o201", "ok": True}]})
    now = [_ch("101", "상품 101", "2026-12-01T10:00:00.000+09:00"), _ch("102", "상품 102", "2026-12-01T10:00:00.000+09:00"),
           _ch("201", "값 올려 켠 줄", "2026-12-10T15:25:20.000+09:00"),
           _ch("103", "자리 비웠던 줄(다시 켜짐)", "2026-12-10T16:40:11.000+09:00"),       # 우리 기록엔 「자리 비우기」만 — 다시 켠 기록은 없다
           _ch("301", "판정 때 없던 줄", "2026-12-10T16:41:02.000+09:00")]
    up = _Up(now)
    monkeypatch.setattr(A, "_up", lambda store: up)
    yield D, up, st
    st.reset_for_tests()


def test_rows_that_came_back_on_sale_are_listed_with_naver_time_and_our_records(flip):
    D, up, st = flip
    out = D.build("ssflip", "chezgoga")
    assert (out["plan_sale"], out["freed"], out["price_on"], out["expect"], out["now_sale"]) == (4, 2, 1, 3, 5)
    on = {r["channel_no"]: r for r in out["on"]}
    assert set(on) == {"103", "301"}                                         # 101·102(그대로) · 201(값 올려 켜기 — 우리 것)은 표에 없다
    assert on["103"]["prev"] == "자리 비우기로 판매중지(우리 앱)" and on["103"]["modified"].startswith("2026-12-10T16:40")
    assert [h["key"] for h in on["103"]["ours"]] == ["ss_sale_fix:last:chezgoga:free"]   # 판매중지로 보낸 기록뿐 — 켠 기록은 없다
    assert on["301"]["prev"] == "판정 때 판매중 목록에 없음" and on["301"]["ours"] == []    # 우리 기록에 없는 줄
    assert [r["channel_no"] for r in out["off"]] == []
    assert all((m, p) == ("POST", "/v1/products/search") for m, p, _ in up.calls)         # 읽기만


def test_extra_channel_numbers_are_put_in_the_same_table(flip):
    D, up, st = flip
    up.probe["others"] = [dict(_ch("901", "판매중 아닌 줄", "2026-12-10T12:00:00.000+09:00", price=50000), statusType="SUSPENSION")]
    out = D.build("ssflip", "chezgoga|101,901,999")
    ex = {r["channel_no"]: r for r in out["extra"]}
    assert ex["101"]["status"] == "SALE" and ex["101"]["plan_list_price"] == 10000 and ex["101"]["ours"] == []
    assert ex["901"]["status"] == "SUSPENSION" and ex["901"]["list_price"] == 50000 and ex["901"]["modified"].startswith("2026-12-10T12:00")
    assert ex["999"] == {"channel_no": "999", "error": "못 읽음"}


def test_probe_sends_the_sync_jobs_condition_and_the_minimal_one(flip):
    """★ GitHub 「KOHGANE Naver Sync」: 「총 0개 가져옴」 — 그 조건 그대로와 조건 최소를 견준다."""
    D, up, st = flip
    out = D.build("ssflip", "chezgoga||probe")
    assert out["probe"]["naver_sync"] == {"http": 200, "totalElements": 0, "contents": 0, "keys": ["contents", "totalElements"],
                                          "row_keys": [], "channel_keys": []}
    assert out["probe"]["minimal"]["totalElements"] == 5 and out["probe"]["minimal"]["contents"] == 1
    assert "channelProductNo" in out["probe"]["minimal"]["channel_keys"]
    sent = [d for _, _, d in up.calls if d.get("size") == 1]
    assert sent[0] == {"searchKeywordType": "CHANNEL_PRODUCT_NO", "productStatusTypes": ["SALE"], "page": 1, "size": 1, "orderType": "NO"}
    assert sent[1] == {"productStatusTypes": ["SALE"], "page": 1, "size": 1}


def test_unknown_store_is_refused(flip):
    D, up, st = flip
    assert "error" in D.build("ssflip", "nostore") and up.calls == []


# ── 감독 12-10 밤 ② 1·2 — `ssbody`: 다시 등록이 걸리는 칸을 줄마다 · 같은 리프의 우리 판매중 상품과 대조 ─────────────

class _BodyUp:
    def __init__(self):
        self.calls = []

    def _api_request(self, m, path, data=None):
        self.calls.append((m, path))
        assert m == "GET", (m, path)                                                     # 읽기만
        if path.startswith("/v1/categories/"):
            return {"exceptionalCategories": ["KC_CERTIFICATION"], "certificationInfos": [{"id": 1, "name": "KC 안전인증", "kindTypes": ["KC_CERTIFICATION"]}]} \
                if path.endswith("/50001") else {"exceptionalCategories": []}
        no = path.rsplit("/", 1)[-1]
        if no == "404":
            return {"error": "HTTP 404"}
        da = {"naverShoppingSearchInfo": {"modelName": "M-" + no, "brandName": "OutIn"}, "sellerCodeInfo": {"sellerManagementCode": "KG-" + no}}
        if no == "11":
            da.update(customsTaxType="NOT_APPLICABLE", certificationTargetExcludeContent={"kcCertifiedProductExclusionYn": "KC_EXEMPTION_OBJECT", "kcExemptionType": "OVERSEAS"})
        return {"originProduct": {"statusType": "SALE" if no != "12" else "SUSPENSION", "leafCategoryId": "50001", "name": "에스프레소 " + no, "salePrice": 100000,
                                  "detailAttribute": da, "deliveryInfo": {"deliveryType": "DELIVERY", "claimDeliveryInfo": {"shippingAddressId": 777}}},
                "smartstoreChannelProduct": {"channelProductDisplayStatusType": "ON"}}


def test_ssbody_reads_the_fields_reregistration_depends_on(monkeypatch):
    from src.db import image_translate_queue_pg as st
    from src.services import diag_export as D, ss_address_audit as A
    from src.uploaders import naver_categories as NC, naver_kc as KC
    st.reset_for_tests()
    KC._MEM.clear()
    up = _BodyUp()
    monkeypatch.setattr(A, "_up", lambda store: up)
    monkeypatch.setattr(A, "census_rows", lambda store: {"ok": True, "rows": [
        {"c": "11", "o": "o11", "n": "에스프레소 11", "s": "SALE", "g": "디지털/가전>주방가전>커피머신>에스프레소머신"},
        {"c": "12", "o": "o12", "n": "에스프레소 12", "s": "SUSPENSION", "g": "디지털/가전>주방가전>커피머신>에스프레소머신"}]})
    monkeypatch.setattr(NC, "name_of", lambda cid: "디지털/가전>주방가전>커피머신>에스프레소머신" if str(cid) == "50001" else "")
    out = D.sanitize(D.build("ssbody", "gocosmos|11,12,404|50001,50002"))
    rows = {r["channel_no"]: r for r in out["rows"]}
    assert rows["11"]["status"] == "SALE" and rows["11"]["관부가세칸"] == "NOT_APPLICABLE" and rows["11"]["출고지"] == 777
    assert rows["11"]["KC특례칸"] == {"kcCertifiedProductExclusionYn": "KC_EXEMPTION_OBJECT", "kcExemptionType": "OVERSEAS"}
    assert rows["12"]["status"] == "SUSPENSION" and rows["12"]["관부가세칸"] == "(칸 없음)" and rows["12"]["KC특례칸"] == "(칸 없음)"
    assert rows["12"]["모델명"] == "M-12" and rows["12"]["관리코드"] == "KG-12" and "error" in rows["404"]
    lv = {x["leaf"]: x for x in out["leaves"]}
    assert lv["50001"]["KC대상"] is True and lv["50001"]["exceptional"] == ["KC_CERTIFICATION"] and lv["50001"]["인증종류"] == ["KC 안전인증"]
    assert lv["50001"]["우리_판매중_수"] == 1 and lv["50001"]["우리_판매중"][0]["channel_no"] == "11"    # 판매중지 줄은 대조 대상이 아니다
    assert lv["50002"]["KC대상"] is False and lv["50002"]["우리_판매중"] == []
    st.reset_for_tests()
    KC._MEM.clear()
