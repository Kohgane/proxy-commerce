"""감독 12-08 오전 5 — 17TRACK 조회 수 줄이기: 번호 꼴 + 택배사 코드표로 먼저 본다(칸 0).

17TRACK은 판별이 공짜가 아니다(등록 한 번 = 한 칸 · 남은 25/200). 꼴이 회사를 말하는 번호·17TRACK에 없는 회사는 묻지 않는다.
숫자뿐인 번호는 길이만으로 확정하지 않는다(후보까지만) — 지어낸 판별 0.
"""
import pytest

from src.seller_console.orders import courier_detect as CD
from src.seller_console.orders import courier_shape as S


@pytest.mark.parametrize("number,verdict,carriers,skip", [
    ("1Z999AA10123456784", "확정", ["UPS"], True),
    ("ee123456789kr", "확정", ["EMS"], True),                    # 소문자·공백·하이픈은 정리
    ("RR 1234-56785 US", "확정", ["국제우편"], True),
    ("QSP222294655", "조회 불가", ["큐익스프레스"], True),         # 17TRACK에 없는 회사 — 물어도 못 얻는다
    ("SF1227781016300", "확정", ["SF Express"], True),
    ("4PX3003400855093CN", "확정", ["4PX"], True),
    ("508605987961", "후보", ["CJ대한통운", "한진택배", "롯데택배"], False),   # 숫자 12자리 — 확정하지 않는다
    ("07D0000003684IE", "모름", [], False),
    ("", "모름", [], False),
])
def test_guess_by_shape(number, verdict, carriers, skip):
    g = S.guess(number)
    assert (g["verdict"], g["carriers"], g["skip_17track"]) == (verdict, carriers, skip)


def test_digit_only_numbers_are_never_sure():
    for n in ("1234567890", "12345678901", "123456789012", "1234567890123", "12345678901234"):
        assert S.guess(n)["verdict"] != "확정" and S.guess(n)["skip_17track"] is False


def test_code_table_only_known_names():
    assert S.code_for("CJ대한통운") == 100116 and S.code_for("GS네트웍스") == 100874
    assert S.code_for("합동택배") is None and S.code_for("") is None
    assert S.guess("EE123456789KR")["t17_codes"] == [11051] and S.guess("EE123456789JP")["t17_codes"] == []


def test_plan_counts_what_would_spend_quota():
    p = S.plan(["1Z999AA10123456784", "QSP222294655", "508605987961", "07D0000003684IE"])
    assert (p["ask"], p["skip"]) == (2, 2)


class _FakeClient:
    active = True
    calls = []

    def quota(self):
        return {"ok": True, "remain": 25 - len(self.calls), "total": 200, "today_used": 8 + len(self.calls), "max_daily": 0}

    def detect_detail(self, number, carrier=None):
        self.calls.append(number)
        return {"codes": [100116], "accepted": True, "raw": "", "http_status": 200, "error": ""}


def test_probe_does_not_ask_17track_for_numbers_the_shape_settles(monkeypatch):
    from src.seller_console.orders import tracking_17track as T
    fake = _FakeClient()
    fake.calls = []
    monkeypatch.setattr(T, "SeventeenTrackClient", lambda: fake)
    out = CD.probe("UPS\t1Z999AA10123456784\nEMS\tEE123456789KR\nQSP222294655\nCJ대한통운\t508605987961")
    assert fake.calls == ["508605987961"]                                   # 숫자 12자리 한 줄만 물었다
    assert out["shape_skipped"] == 3 and out["spent"] == 1
    rows = {r["number"]: r for r in out["rows"]}
    assert rows["1Z999AA10123456784"]["verdict"] == "판별" and rows["1Z999AA10123456784"]["source"] == "shape"
    assert rows["EE123456789KR"]["verdict"] == "판별"
    assert rows["QSP222294655"]["verdict"] == "못함" and "17TRACK에 없어요" in rows["QSP222294655"]["note"]
    assert rows["508605987961"]["verdict"] == "판별" and rows["508605987961"]["our_code"] == "100116"   # 코드표가 생겨 맞다/틀리다를 말한다


def test_shape_never_claims_a_match_for_the_wrong_expected_name(monkeypatch):
    from src.seller_console.orders import tracking_17track as T
    fake = _FakeClient()
    fake.calls = []
    monkeypatch.setattr(T, "SeventeenTrackClient", lambda: fake)
    out = CD.probe("DHL\t1Z999AA10123456784")                               # 이름은 DHL인데 번호는 UPS 꼴
    r = out["rows"][0]
    assert r["verdict"] == "참고" and "UPS" in r["note"] and fake.calls == []
