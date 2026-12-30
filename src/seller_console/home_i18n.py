"""src/seller_console/home_i18n.py — 대시보드(첫 화면)의 줄을 **화면에 낼 때** 영어로 옮긴다.

대시보드의 줄(오늘 할 일 · 돌아가는 것 · 최근 동작 · 오늘 누를 것)은 아래층이 한국어로 만든다. 일부는 저장 때 만들어 DB에
남아 있고(`extra.attn.fail`), 같은 값을 수집 목록 · 폰 홈 · 텔레그램 요약이 읽는다. 그래서 만드는 자리는 한국어 그대로 두고,
대시보드가 그릴 때만 여기서 옮긴다 — 영어로 등록된 화면의 영어 모드에서만. 그 밖(한국어 모드 · 미등록 화면 · 요청 밖)은
받은 값을 **그 객체 그대로** 돌려준다(한 글자도 안 바뀐다).

줄은 「 · 」로 이은 조각들이다. 조각마다 ① 사전에 통째로 있으면 그 말 ② 틀(`FRAMES` — 숫자 · 시각 · 이름이 끼는 모양)로 풀고
③ 그래도 한글이 남으면 지어내지 않는다 — 한국어 그대로 두고 `<span lang="ko">`로 감싼다(상표 이름 · 마켓이 준 사유 원문 ·
아직 틀이 없는 문장). 틀에 끼는 값만 한국어로 남으면(「등록 보류 — <마켓이 준 사유>」) 그 값만 감싼다.
상품 제목 같은 사용자 데이터는 건드리지 않는다.
"""
from __future__ import annotations

import copy
import re
from typing import Dict, List, Optional

from .i18n import _HANGUL, _fill, _screen_catalogs, lookup, screen_is_en

SEP = " · "
#: 틀에 끼운 값이 한국어로 남았다는 표시(사설 영역 글자 — 화면에 낼 때 `<span lang="ko">`로 바뀌고, JSON에서는 지워진다).
_KO_L, _KO_R = "\ue000", "\ue001"
_KO_SPAN = re.compile(_KO_L + "(.*?)" + _KO_R, re.S)
#: 등록 상태 낱말(쿠팡 Wing 표기 · 네이버 판매자센터 표기 · 그 밖) — `listing_status.COUPANG_WORDS`·`NAVER_STATES`·`state_word`.
_STATE = "승인완료|승인대기|임시저장|승인반려|상품삭제|판매중|판매대기|품절|승인거부|판매중지|판매종료|판매금지|삭제|등록됨"
_HM = r"\d\d:\d\d"
_MDHM = r"\d\d-\d\d \d\d:\d\d"

#: (모양, 사전 열쇠, 개수 자리, 자리(ctx)) — 위에서부터 맞춰 보므로 **좁은 모양이 먼저**다. 열쇠가 빈 줄 = 낱말을 차례대로 잇기만 한다.
#:   이름표 `n` = 개수(one/other) · `who`·`word`·`why` = 다시 이 표를 거치는 조각 · 그 밖(`when`·`name`·`ver`) = 받은 글자 그대로.
_FRAME_SRC = (
    (rf"쿠팡 — (?P<who>.+) 승인반려", "쿠팡 — {who} 승인반려", "", ""),
    (rf"(?P<who>.+) 상태 조회 → (?P<word>.+)", "{who} 상태 조회 → {word}", "", ""),
    (rf"(?P<who>.+) 상세 보내기 실패", "{who} 상세 보내기 실패", "", ""),
    (rf"(?P<who>.+) 본문 보내기 실패", "{who} 본문 보내기 실패", "", ""),
    (rf"(?P<who>.+) (?P<word>{_STATE})", "", "", ""),            # 이름 + 상태 낱말 — 문장이 아니라 낱말 둘이다(둘 다 사전에서, `_PAIR`로 잇는다)
    (rf"(?P<who>.+) 등록", "{who} 등록", "", ""),
    (rf"마지막 조회 (?P<when>{_MDHM})", "마지막 조회 {when}", "", ""),
    (r"(?P<n>\d+)회 시도 후 멈춤", "{n}회 시도 후 멈춤", "n", ""),
    (r"자동 재수집 (?P<n>\d+)회를 다 썼어요 — PC에서 상품을 열어 「원본에서 다시 수집」을 눌러 주세요", "자동 재수집 {n}회를 다 썼어요 — PC에서 상품을 열어 「원본에서 다시 수집」을 눌러 주세요", "n", ""),
    (r"자동 재수집 (?P<n>\d+)회를 다 썼어요 — 「원본에서 다시 수집」", "자동 재수집 {n}회를 다 썼어요 — 「원본에서 다시 수집」", "n", ""),   # 12-30 전에 적힌 줄
    (r"수집기 안 돎 — PC에서 콘솔 탭 열기", "수집기 안 돎 — PC에서 콘솔 탭 열기", "", ""),
    (r"PC에서 콘솔 탭 열기 — 재수집 대기 (?P<n>\d+)건", "PC에서 콘솔 탭 열기 — 재수집 대기 {n}건", "n", ""),
    (r"재수집 대기 (?P<n>\d+)일째", "재수집 대기 {n}일째", "n", ""),
    (r"재수집 대기 (?P<n>\d+)건", "재수집 대기 {n}건", "n", ""),
    (r"보내는 중 (?P<n>\d+)건", "보내는 중 {n}건", "n", ""),
    (r"다듬는 중 (?P<n>\d+)건", "다듬는 중 {n}건", "n", ""),
    (r"번역 대기 (?P<n>\d+)장", "번역 대기 {n}장", "n", ""),
    (r"지우기 제안 사진 (?P<n>\d+)장", "지우기 제안 사진 {n}장", "n", ""),
    (r"등록 보류 — (?P<why>.+)", "등록 보류 — {why}", "", ""),
    (r"확인 필요 — (?P<name>.+)", "확인 필요 — {name}", "", ""),
    (rf"틱 멈춤 (?P<n>\d+)분 — 마지막 틱 (?P<when>{_HM})\(KST\)", "틱 멈춤 {n}분 — 마지막 틱 {when}(KST)", "n", ""),
    (rf"마지막 틱 (?P<when>{_HM})", "마지막 틱 {when}", "", ""),
    (rf"연결 (?P<when>{_HM})", "연결 {when}", "", ""),
    (r"끊김 (?P<n>\d+)시간", "끊김 {n}시간", "n", ""),
    (r"끊김 (?P<n>\d+)분", "끊김 {n}분", "n", ""),
    (r"(?P<n>\d+)일째", "{n}일째", "n", ""),
    (r"(?P<n>\d+)장", "{n}장", "n", "photos polished"),
    (r"(?P<n>\d+)분 전", "{n}분 전", "n", ""),
    (r"(?P<n>\d+)시간 전", "{n}시간 전", "n", ""),
    (r"(?P<n>\d+)일 전", "{n}일 전", "n", ""),
)
#: 열쇠가 빈 틀(이름 + 상태 낱말)을 잇는 모양 — 영어는 빈칸만 두면 한 덩어리로 읽힌다(「Coupang Gogane Rejected」).
_PAIR = "{who}: {word}"
FRAMES = tuple((re.compile(pat, re.S), key, count, ctx) for pat, key, count, ctx in _FRAME_SRC)
_AGAIN = ("who", "word", "why")                                   # 다시 옮기는 조각
#: 낱말만으로는 뜻이 갈리는 짧은 조각의 자리 — 사전 열쇠 「원문##자리」.
_CTX = {"수집": "recent action", "방금": "how long ago"}


def frame_keys() -> List[str]:
    """틀이 찾는 사전 열쇠(자리 포함) — 사전에 다 있는지 테스트가 견준다."""
    return [f"{key}##{ctx}" if ctx else key for _re, key, _count, ctx in FRAMES if key]


def _name(text: str, names) -> str:
    """이름 조각(「쿠팡 고가네」「쿠팡·고가네」) — 통째로, 없으면 빈칸 · 가운뎃점으로 가른 낱말마다. 모르는 낱말은 그대로 둔다."""
    hit = lookup(text, names)
    if hit:
        return hit
    return "".join(w if w in (" ", "·") else (lookup(w, names) or w) for w in re.split("([ ·])", text))


def _piece(text: str, names, depth: int = 0) -> str:
    """조각 하나 → 영어. 못 옮기면 받은 그대로(한글이 남는다 — 부른 쪽이 `lang="ko"`로 감싼다)."""
    if not text or not _HANGUL.search(text):
        return text
    hit = lookup(text, names, _CTX.get(text))
    if hit:
        return hit
    if depth >= 3:
        return text
    for pat, key, count, ctx in FRAMES:
        m = pat.fullmatch(text)
        if not m:
            continue
        got = m.groupdict()
        en = lookup(key, names, ctx or None, n=got[count] if count else None) if key else _PAIR
        if not en:
            continue
        vals = {}
        for k, v in got.items():
            if k == "who":
                vals[k] = _name(v, names)
            elif k in _AGAIN:
                vals[k] = _piece(v, names, depth + 1)
            else:
                vals[k] = v
            if _HANGUL.search(vals[k]) and _KO_L not in vals[k]:
                vals[k] = _KO_L + vals[k] + _KO_R
        return _fill(en, vals)
    return text


def _bare(text: str) -> str:
    return text.replace(_KO_L, "").replace(_KO_R, "")


def line(text):
    """줄 하나를 화면에 낼 때 — 영어 화면이면 조각마다 옮긴 `Markup`, 아니면 받은 값 그대로.

    못 옮긴 조각은 `<span lang="ko">원문</span>`. 값은 전부 이스케이프한다(영어 문장도 사전 글자라 이스케이프해도 같다)."""
    if not text or not isinstance(text, str) or not screen_is_en():
        return text
    from markupsafe import Markup, escape
    names = _screen_catalogs()
    out = []
    for part in text.split(SEP):
        en = _piece(part.strip(), names) if part.strip() else part
        if _HANGUL.search(_KO_SPAN.sub("", en)):                 # 틀 밖에 한글이 남았다 — 조각을 통째로 한국어로 둔다
            out.append(Markup('<span lang="ko">%s</span>') % _bare(en))
        else:
            bits = _KO_SPAN.split(en)                              # 짝수 칸 = 영어, 홀수 칸 = 한국어로 남은 값
            out.append(Markup("").join(Markup('<span lang="ko">%s</span>') % b if i % 2 else escape(b)
                                       for i, b in enumerate(bits)))
    return Markup(SEP).join(out)


def plain(text):
    """JSON으로 나가는 줄(태그를 못 쓴다) — 조각마다 옮기고, 못 옮긴 조각은 한국어 그대로 둔다."""
    if not text or not isinstance(text, str) or not screen_is_en():
        return text
    names = _screen_catalogs()
    return SEP.join(_bare(_piece(p.strip(), names)) if p.strip() else p for p in text.split(SEP))


def _word(text):
    """정해진 낱말 하나(오류 한 줄 · 이름) — 사전에 있으면 그 말, 없으면 그대로."""
    if not text or not isinstance(text, str):
        return text
    return _bare(_piece(text, _screen_catalogs()))


#: 우리가 붙인 줄 제목(상품 제목이 아니다) — 옮긴다. 그 밖의 제목은 사용자 데이터라 그대로.
_OUR_TITLES = ("collector_off", "tick_stale")


def display(home: Optional[Dict]) -> Optional[Dict]:
    """`home_bundles.build`의 결과 → 화면에 낼 값. 영어 화면이 아니면 **받은 객체 그대로**(복사도 안 한다)."""
    if not isinstance(home, dict) or not screen_is_en():
        return home
    out = copy.deepcopy(home)
    for key in ("attention", "running", "today", "markets", "products", "recent"):
        b = out.get(key)
        if isinstance(b, dict) and b.get("error"):
            b["error"] = _word(b["error"])
    at = out.get("attention")
    if isinstance(at, dict):
        for t in at.get("todo") or []:
            t["text"] = line(t.get("text"))
            if t.get("kind") in _OUR_TITLES:
                t["title"] = _word(t.get("title"))
    run = out.get("running")
    if isinstance(run, dict) and run.get("lines"):
        run["lines"] = [line(x) for x in run["lines"]]
    rc = out.get("recent")
    if isinstance(rc, list):
        for e in rc:
            e["text"] = line(e.get("text"))
    mk = out.get("markets")
    if isinstance(mk, dict):
        for r in mk.get("rows") or []:
            r["name"], r["market_ko"] = _word(r.get("name")), _word(r.get("market_ko"))
    return out


def cards(rows, paint: bool = False):
    """「오늘 누를 것」 카드 줄(화면 · JSON 둘 다) — 스토어 이름 · 첫 단계 이름 · 「n분 전」 · 오류 한 줄을 옮긴다.

    `paint=True`(JSON) = 화면 스크립트가 그대로 꽂을 두 줄(`count_html` · `meta`)도 싣는다 — 템플릿과 **같은 사전 문장**으로
    만든다(영어는 어순 · 단복수가 달라 스크립트가 조각을 이어 붙일 수 없다). 영어 화면이 아니면 받은 값 그대로."""
    if not rows or not screen_is_en():
        return rows
    from .i18n import tr, txn
    out = []
    for r in rows:
        r = dict(r)
        for k in ("label", "first", "age", "error"):
            if r.get(k):
                r[k] = _word(r[k])
        if paint and not r.get("pending") and not r.get("error"):
            n, now = r.get("todo_n") or 0, r.get("now_n") or 0
            r["count_html"] = str(txn("<b>{n}</b>단계 중 {now}단계 바로 가능", n, now=now) if n else txn("<b>{n}</b>단계", n))
            r["meta"] = ((tr("첫 단계 {first}", first=r["first"]) + SEP if r.get("first") else "")
                         + tr("{age} 기준", age=r.get("age") or "") + (SEP + tr("다시 세는 중") if r.get("stale") else ""))
        out.append(r)
    return out
