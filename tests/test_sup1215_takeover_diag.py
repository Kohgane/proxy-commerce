"""감독 12-15 편지(퍼센티 넘겨받기 A1·A3) — 운영 진단 `ptinv` · `ptdetail`(읽기만).

Codex 가 만든 넘겨받기 도구(`scripts/percenty_takeover.py`)는 운영 자료로 돌린 적이 없었다(문서 「운영 줄 결과: 없음」).
이 세션은 Render 셸에 못 들어가므로, 도구의 `naver-inventory` · `naver-detail` 과 **같은 코드**를 앱 안에서 운영 키·릴레이로 돌려
`diag:snap:*` 에 적는다. 네이버에는 목록 조회(POST search)와 원상품 조회(GET)만 보낸다.
"""
import pytest

PID_A = "65f0a1b2c3d4e5f601012345"            # 24자 16진
PID_B = "0a01012345678bcdef012345"            # 숫자 11자리(010…)가 글자 사이에 낀 모양 — 통째로 두면 가려진다


class _Up:
    """네이버 흉내 — 목록 조회와 원상품 GET 만 받는다. 그 밖의 요청(PUT 등)이 오면 테스트가 깨진다."""
    def __init__(self, account="gocosmos", pages=None, origins=None):
        self.account, self.pages, self.origins, self.calls = account, pages or [], origins or {}, []

    def _api_request(self, method, path, data=None, *, max_attempts=3):
        self.calls.append((method, path, max_attempts))
        if (method, path) == ("POST", "/v1/products/search"):
            return self.pages[data["page"] - 1]
        assert method == "GET" and path.startswith("/v2/products/origin-products/"), (method, path)
        return self.origins.get(path.rsplit("/", 1)[-1], {"error": "HTTP 404"})


def _item(origin, code, price=50000, disc=None, status="SALE"):
    return {"originProductNo": origin, "channelProducts": [{"sellerManagementCode": code, "salePrice": price,
                                                           "discountedPrice": disc, "statusType": status}]}


def _origin(code, price=50000, options=None):
    return {"originProduct": {"salePrice": price, "statusType": "SALE",
                              "detailAttribute": {"sellerCodeInfo": {"sellerManagementCode": code}, "optionInfo": options or {}}}}


@pytest.fixture()
def D(monkeypatch):
    from src.services import diag_export as D_, ss_address_audit as A
    box = {}
    monkeypatch.setattr(A, "_up", lambda store: box["up"])
    D_.box = box
    return D_


def test_inventory_runs_the_takeover_tool_and_the_ids_survive_the_privacy_mask(D):
    D.box["up"] = _Up(pages=[{"contents": [_item(11, PID_A, 50000, 45000), _item(12, PID_B), _item(13, "my-own-code")], "totalElements": 3}])
    out = D.sanitize(D.build("ptinv", "gocosmos"))
    assert out["ok"] is True and out["complete"] is True and out["n"] == 3
    rows = {r["listing_id"]: r for r in out["rows"]}
    assert "".join(rows["11"]["seller_code_6"]) == PID_A and "".join(rows["12"]["seller_code_6"]) == PID_B
    assert "".join(rows["13"]["seller_code_6"]) == "my-own-code"
    assert rows["11"]["list_price"] == 50000 and rows["11"]["paid_price"] == 45000 and rows["12"]["paid_price"] == 50000
    assert all(r["market"] == "naver" and r["account"] == "gocosmos" and r["status"] == "SALE" for r in out["rows"])
    assert "seller_code" not in rows["11"] and "buyer_price" not in rows["11"]      # 가림이 지울 칸 이름은 쓰지 않는다
    # 읽기만 · 재시도 없음(도구의 계약 그대로)
    assert D.box["up"].calls == [("POST", "/v1/products/search", 1)]


def test_an_unmasked_whole_id_would_have_been_eaten_by_the_privacy_mask(D):
    """6자씩 나누는 이유를 못박는다 — 통째로 두면 가림이 관리 코드를 지운다."""
    assert D.sanitize(PID_B) != PID_B
    assert D.sanitize(D._pt_code6(PID_B)) == D._pt_code6(PID_B) and "".join(D._pt_code6(PID_B)) == PID_B


def test_a_count_mismatch_is_reported_as_the_tools_hold_not_as_a_partial_list(D):
    D.box["up"] = _Up(pages=[{"contents": [_item(11, PID_A)], "totalElements": 5}])
    out = D.build("ptinv", "gocosmos")
    assert out["ok"] is False and out["hold"] == "naver_listing_count_mismatch" and "rows" not in out


def test_a_failed_request_is_a_hold_without_the_vendor_response(D):
    D.box["up"] = _Up(account="chezgoga", pages=[{"error": "HTTP 500", "body": "secret-ish vendor text"}])
    out = D.build("ptinv", "chezgoga")
    assert out == {"store": "chezgoga", "ok": False, "hold": "naver_request_failed", "observed_at": out["observed_at"]}


def test_inventory_refuses_an_unknown_store_without_calling_the_market(D):
    D.box["up"] = _Up()
    assert "error" in D.build("ptinv", "nostore") and D.box["up"].calls == []


def test_detail_reads_each_listing_and_holds_optioned_or_unreadable_ones(D):
    D.box["up"] = _Up(origins={"11": _origin(PID_A, 61000), "12": _origin(PID_B, options={"optionCombinations": [{"id": 1}]})})
    out = D.sanitize(D.build("ptdetail", "gocosmos|11,12,404,xx"))
    rows = {r["listing_id"]: r for r in out["rows"]}
    assert out["n"] == 3 and out["held"] == 2 and set(rows) == {"11", "12", "404"}
    assert rows["11"]["variant_coverage"] == "exact" and rows["11"]["list_price"] == 61000 and rows["11"]["paid_price"] == 61000
    assert "".join(rows["11"]["seller_code_6"]) == PID_A and rows["11"]["status"] == "SALE" and len("".join(rows["11"]["discount_hash_6"])) == 64
    assert rows["12"]["detail_hold"] == "naver_options_require_exact_mapping" and rows["12"]["variant_coverage"] == "unverified"
    assert rows["404"]["detail_hold"] == "naver_request_failed"
    assert all(c[0] == "GET" and c[2] == 1 for c in D.box["up"].calls) and len(D.box["up"].calls) == 3


def test_detail_caps_one_request_at_120_listings(D):
    D.box["up"] = _Up(account="chezgoga", origins={str(i): _origin(PID_A) for i in range(1, 200)})
    out = D.build("ptdetail", "chezgoga|" + ",".join(str(i) for i in range(1, 200)))
    assert out["n"] == 120 and out["held"] == 0 and len(D.box["up"].calls) == 120


def test_both_diags_are_registered_on_both_sides():
    import importlib.util, pathlib
    from src.services import diag_export as D_
    spec = importlib.util.spec_from_file_location("diagro_t", pathlib.Path(D_.__file__).resolve().parents[2] / "ops" / "oracle_a1" / "diagro.py")
    R = importlib.util.module_from_spec(spec); spec.loader.exec_module(R)
    assert {"ptinv", "ptdetail"} <= set(D_.NAMES) and tuple(R.NAMES) == tuple(D_.NAMES)


def test_a_store_that_does_not_match_the_keys_in_use_is_held_per_listing(D):
    """도구의 계정 확인 그대로 — 다른 스토어 키로는 한 줄도 읽지 않는다."""
    D.box["up"] = _Up(account="gocosmos", origins={"11": _origin(PID_A)})
    out = D.build("ptdetail", "chezgoga|11")
    assert out["rows"][0]["detail_hold"] == "naver_account_mismatch" and D.box["up"].calls == []
