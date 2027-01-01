"""src/seller_console/orders/courier_shape.py — 송장번호 **꼴**과 **택배사 코드표**로 먼저 본다(17TRACK 칸 0).

감독 12-08 오전 5: 17TRACK 남은 조회가 25/200. 이 공급사는 「판별」이 공짜가 아니다 — **등록 한 번 = 한 칸**이고
(`tracking_17track`), 앱의 판별 프로브와 블루호스트 배송 추적이 같은 계정의 칸을 같이 쓴다(12-08 양쪽 getquota 25/200 일치).
그래서 **API에 묻기 전에** 번호 꼴과 우리가 이미 아는 것으로 정할 수 있는 건 여기서 정한다.

## 여기 적은 것은 근거가 있는 것만
| 무엇 | 근거 |
|---|---|
| 한국 택배사 17TRACK 코드 | 볼트 `인프라/17track 한국 택배사 코드표`(10-05 · 정적 JSON `carrier.all.json` 한국 50곳을 받아 적은 것) |
| 큐익스프레스(`QSP`·`QXP`)는 17TRACK에 없다 | 같은 노트(3,547곳 중 0곳 · 등록하면 `does not register`) |
| 국내 숫자 송장은 자동판별이 안 된다 | 볼트 지뢰 `17track 한국 택배사 자동판별 실패`(`Carrier cannot be detected.`) |
| `1Z…` = UPS · `XX#########YY` = 국제우편(UPU S10) · `SF…` = SF Express · `4PX…CN` = 4PX | 번호 체계 자체가 회사를 말한다(다른 회사가 안 쓴다) |

**숫자뿐인 번호는 길이만으로 회사를 못 정한다**(CJ·한진·롯데가 같은 12자리) — 그래서 `후보`까지만 말하고 확정하지 않는다.
그때는 **주문에 적힌 택배사**(마켓이 준 값)로 코드를 지정해 등록한다 — 자동판별에 맡기면 실패하거나 다시 등록하느라 칸을 더 쓴다.
"""
from __future__ import annotations

import re
from typing import Dict, List

#: 우리 카탈로그 이름 → 17TRACK 캐리어 코드(정수 key). 표에 없는 이름은 넣지 않는다(빈칸 = 아직 모름).
T17_CODES: Dict[str, int] = {
    "CJ대한통운": 100116, "한진택배": 100266, "롯데택배": 100506, "우체국택배": 11054, "로젠택배": 100618,
    "대신택배": 100944, "경동택배": 100569, "일양로지스": 101179, "천일택배": 100958,
    "CU편의점택배": 100631, "GS네트웍스": 100874, "쿠팡": 101224, "EMS": 11051,
}

VERDICT_SURE, VERDICT_CAND, VERDICT_NONE, VERDICT_UNTRACKABLE = "확정", "후보", "모름", "조회 불가"

#: 숫자뿐인 번호 — 길이별 후보(확정 아님).
_DIGIT_CANDIDATES = {
    10: ["CJ대한통운", "한진택배"],
    11: ["로젠택배"],
    12: ["CJ대한통운", "한진택배", "롯데택배"],
    13: ["우체국택배"],
}
_S10_KIND = {"E": "EMS", "C": "국제소포", "R": "국제등기", "L": "국제 소형포장물", "U": "국제 소형포장물(미등기)", "V": "국제등기(보험)"}


def clean(number: str) -> str:
    return re.sub(r"[\s\-]", "", str(number or "")).upper()


def code_for(name: str):
    """우리 카탈로그 이름의 17TRACK 코드 — 모르면 None(지어내지 않는다)."""
    return T17_CODES.get(str(name or "").strip())


def guess(number: str) -> Dict:
    """번호 꼴 → `{number, verdict, carriers, t17_codes, why, skip_17track}`. **API를 부르지 않는다.**
    `skip_17track` = 물어도 얻을 게 없는 번호(꼴이 회사를 말하거나 · 17TRACK에 그 회사가 없다)."""
    n = clean(number)
    out = {"number": n, "verdict": VERDICT_NONE, "carriers": [], "t17_codes": [], "why": "", "skip_17track": False}
    if not n:
        out["why"] = "번호가 비었어요"
        return out
    if re.fullmatch(r"(QSP|QXP)\d{6,}", n):
        out.update(verdict=VERDICT_UNTRACKABLE, carriers=["큐익스프레스"], skip_17track=True,
                   why="큐익스프레스는 17TRACK에 없어요 — 등록해도 추적이 안 붙어요(마켓 주문 상태가 사실)")
        return out
    if re.fullmatch(r"1Z[0-9A-Z]{16}", n):
        out.update(verdict=VERDICT_SURE, carriers=["UPS"], skip_17track=True, why="1Z로 시작하는 18자리 = UPS 번호 체계")
        return out
    m = re.fullmatch(r"([A-Z])[A-Z]\d{9}([A-Z]{2})", n)
    if m:
        kind = _S10_KIND.get(m.group(1), "국제우편")
        out.update(verdict=VERDICT_SURE, carriers=[kind if kind == "EMS" else "국제우편"], skip_17track=True,
                   why=f"국제우편 표준(S10) 꼴 — {kind} · 발송국 {m.group(2)}",
                   t17_codes=([T17_CODES["EMS"]] if m.group(2) == "KR" else []))
        return out
    if re.fullmatch(r"SF\d{12,15}", n):
        out.update(verdict=VERDICT_SURE, carriers=["SF Express"], skip_17track=True, why="SF로 시작 = SF Express(순펑) 번호 체계")
        return out
    if re.fullmatch(r"4PX\d{10,}[A-Z]{2}", n):
        out.update(verdict=VERDICT_SURE, carriers=["4PX"], skip_17track=True, why="4PX로 시작 = 4PX 번호 체계")
        return out
    if n.isdigit():
        cands = _DIGIT_CANDIDATES.get(len(n)) or []
        if cands:
            out.update(verdict=VERDICT_CAND, carriers=list(cands), t17_codes=[T17_CODES[c] for c in cands if c in T17_CODES],
                       why=f"숫자 {len(n)}자리 — 길이만으로는 회사를 못 정해요(주문에 적힌 택배사로 코드를 지정)")
        else:
            out["why"] = f"숫자 {len(n)}자리 — 아는 꼴이 아니에요"
        return out
    out["why"] = "아는 꼴이 아니에요"
    return out


def plan(numbers: List[str]) -> Dict:
    """여러 번호 — 17TRACK에 물을 것과 안 물을 것을 가른다. `{rows, ask, skip}`(ask = 칸을 쓸 개수)."""
    rows = [guess(x) for x in numbers]
    return {"rows": rows, "ask": sum(1 for r in rows if not r["skip_17track"]), "skip": sum(1 for r in rows if r["skip_17track"])}


_TRACK_URLS: Dict[str, str] = {
    "cj대한통운": "https://www.cjlogistics.com/ko/tool/parcel/tracking?gnbInvcNo={n}",
    "한진택배": "https://www.hanjin.com/kor/CMS/DeliveryMgr/WaybillResult.do?mCode=MN038&schLang=KR&wblnumText2={n}",
    "롯데택배": "https://www.lotteglogis.com/home/reservation/tracking/linkView?InvNo={n}",
    "우체국택배": "https://service.epost.go.kr/trace.RetrieveDomRigiTraceList.comm?sid1={n}",
    "로젠택배": "https://www.ilogen.com/web/personal/trace/{n}",
    "경동택배": "https://kdexp.com/basicNewDelivery.kd?barcode={n}",
    "대신택배": "https://www.ds3211.co.kr/freight/internalFreightSearch.ht?billno={n}",
    "ems": "https://service.epost.go.kr/trace.RetrieveEmsRigiTraceList.comm?POST_CODE={n}",
    "ups": "https://www.ups.com/track?loc=ko_KR&tracknum={n}",
    "dhl": "https://www.dhl.com/kr-ko/home/tracking/tracking-express.html?submit=1&tracking-id={n}",
    "fedex": "https://www.fedex.com/fedextrack/?trknbr={n}",
    "sfexpress": "https://www.sf-international.com/kr/ko/dynamic_function/waybill/#search/bill-number/{n}",
}

_TRACK_ALIASES: Dict[str, str] = {
    "cjgls": "cj대한통운", "cj": "cj대한통운", "대한통운": "cj대한통운",
    "hanjin": "한진택배", "한진": "한진택배",
    "hyundai": "롯데택배", "롯데": "롯데택배", "lotte": "롯데택배", "lotteglobal": "롯데택배",
    "epost": "우체국택배", "registpost": "우체국택배", "우체국": "우체국택배", "우편등기": "우체국택배",
    "kgb": "로젠택배", "로젠": "로젠택배",
    "kdexp": "경동택배", "경동": "경동택배",
    "daesin": "대신택배", "대신": "대신택배",
    "우체국ems": "ems",
    "sf": "sfexpress", "순펑": "sfexpress",
}


def tracking_url(courier: str, number: str) -> str:
    """택배사 공식 실시간 조회 링크(0쿼터). 모호하거나 미지원(업체직송·폐업 등)이면 빈 문자열."""
    from urllib.parse import quote
    from .coupang_courier_codes import INACTIVE
    n = clean(number)
    if not n or n.startswith(("QSP", "QXP")):
        return ""
    raw = str(courier or "").strip().casefold().replace(" ", "")
    retired = {c.casefold() for c in INACTIVE} | {"qxpress", "큐익스프레스", "대한통운[합병]", "순풍택배"}
    if raw in ("direct", "업체직송", "직접전달", "직배송") or raw in retired:
        return ""
    if raw:
        key = _TRACK_ALIASES.get(raw, raw)
        tpl = _TRACK_URLS.get(key)
        return tpl.format(n=quote(n, safe="")) if tpl else ""
    g = guess(n)
    if g["verdict"] == VERDICT_SURE and g["carriers"]:
        ck = g["carriers"][0].casefold().replace(" ", "")
        tpl = _TRACK_URLS.get(_TRACK_ALIASES.get(ck, ck))
        return tpl.format(n=quote(n, safe="")) if tpl else ""
    return ""
