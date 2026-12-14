"""src/pipeline/ops_snapshot.py — Stage 6-a 대시보드가 읽는 **운영 스냅샷**.

집계를 **새로 만들지 않는다**(오너 G3 — 발명 0). 이미 있는 산출만 모아 온다:

  · 계정 상태  → `coupang_replicate._account_creds` / `NaverSmartStoreUploader` 자격 판별(둘 다 기존)
  · 등록 대장  → `market_registrations.counts()` / `watch_queue()`(P4 크론이 쓰는 그 소스)
  · 소싱 큐    → `collect_history_store.summary()`(수집 이력 요약, 기존)

**정직 규율:** 소스가 미연결이면 숫자를 만들지 않고 `connected=False` + 사유를 올린다.
화면은 그 자리에 "미연결"을 찍는다 — 0을 찍으면 "0건"과 구분이 안 된다(가짜 수치 금지).
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

# 4계정 축 — 쿠팡(고가네·우주대행)과 스마트스토어(chezgoga·gocosmos)는 **다른 축**이다.
ACCOUNT_AXES = (
    ("coupang", "쿠팡", ("gogane", "woojoo")),
    ("smartstore", "스마트스토어", ("chezgoga", "gocosmos")),
)


# ── 사업체 축 (오너 2026-09-14) ────────────────────────────────────────────────
# **등록 계정 4개 = 사업체 2 × 마켓 2.** 계정 넷이 따로 서 있는 게 아니다 —
# 「우주대행」이라고 말하면 쿠팡 A01504840과 스마트스토어 gocosmos **둘 다**를 뜻한다.
#
# F24 첫 판에서 이걸 평평한 계정 넷으로 뒀다. 그러면 `/account 우주대행`이 쿠팡 하나만 고르고,
# 스마트스토어에 등록할 때 계정이 비거나 엉뚱한 것이 선다 — **계정 축은 되돌리기 어렵다.**
# 스마트스토어 두 계정의 한글 상호도 여기서 처음 확정됐다(오너 답, 지어낸 값 아님).
BUSINESSES = (
    {"business": "gogane", "label": "고가네",
     "accounts": {"coupang": "gogane", "smartstore": "chezgoga"}},
    {"business": "woojoo", "label": "우주대행",
     "accounts": {"coupang": "woojoo", "smartstore": "gocosmos"}},
)

_BIZ_OF_ACCOUNT = {a: b["business"] for b in BUSINESSES for a in b["accounts"].values()}


def business_of(account: str) -> str:
    """계정 하나가 속한 사업체. 모르면 빈 문자열(짐작하지 않는다)."""
    return _BIZ_OF_ACCOUNT.get(str(account or "").strip(), "")


def account_choices() -> list:
    """등록 계정 4개 — `[{market, market_ko, account, label, business, business_ko}]`.

    **여기가 목록의 정본이다.** 계정 축을 봇이나 화면 안에 다시 적으면
    쿠팡(고가네·우주대행)과 스마트스토어(chezgoga·gocosmos)가 **다른 축**이라는 사실이
    한 곳에서만 참이게 된다 — 그러면 언젠가 갈린다.

    `label`은 사람이 부르는 이름이다: 한글 상호가 있으면 그걸 쓰고(쿠팡·스마트스토어 둘 다
    오너가 확정), 없으면 계정명 그대로 — **지어내지 않는다.**
    """
    biz_by_market = {}
    for b in BUSINESSES:
        for market, acct in b["accounts"].items():
            biz_by_market[(market, acct)] = b

    out = []
    for market, market_ko, accounts in ACCOUNT_AXES:
        for a in accounts:
            b = biz_by_market.get((market, a))
            label = b["label"] if b else a
            if market == "coupang":
                try:
                    from src.pipeline.coupang_replicate import COUPANG_ACCOUNTS
                    label = (COUPANG_ACCOUNTS.get(a) or {}).get("label") or label
                except Exception:
                    pass
            out.append({"market": market, "market_ko": market_ko, "account": a, "label": label,
                        "business": b["business"] if b else "",
                        "business_ko": b["label"] if b else ""})
    return out


def resolve_business(name: str) -> dict:
    """사람이 쓴 이름(「우주대행」·「woojoo」·「gocosmos」) → **사업체 하나**. 못 찾으면 빈 dict.

    사업체를 고르면 마켓별 계정은 따라온다 — 그게 오너가 말하는 단위다
    (「우주대행」 = 쿠팡 A01504840 + 스마트스토어 gocosmos).

    **짐작해서 고르지 않는다.** 계정을 잘못 고르면 남의 스토어에 올라간다 —
    모르겠으면 되묻는 편이 비교할 수 없이 싸다.
    """
    q = str(name or "").strip().lower().replace(" ", "")
    if not q:
        return {}
    for b in BUSINESSES:
        names = {b["business"].lower(), b["label"].lower().replace(" ", "")}
        names |= {a.lower() for a in b["accounts"].values()}     # 계정명으로 불러도 그 사업체다
        if q in names:
            return {"business": b["business"], "label": b["label"],
                    "accounts": dict(b["accounts"])}
    return {}


def account_for(business: str, market: str) -> str:
    """이 사업체의 이 마켓 계정. 없으면 빈 문자열 — **없는 계정을 만들어 내지 않는다.**"""
    for b in BUSINESSES:
        if b["business"] == str(business or "").strip():
            return b["accounts"].get(str(market or "").strip(), "")
    return ""


def _coupang_account(account: str) -> dict:
    """쿠팡 계정 1개 상태. 자격 판별은 기존 `_account_creds`가 정본(재구현 0)."""
    try:
        from src.pipeline.coupang_replicate import COUPANG_ACCOUNTS, _account_creds
        meta = COUPANG_ACCOUNTS.get(account) or {}
        access, secret, vendor = _account_creds(account)
        ready = bool(access and secret)
        return {"account": account, "label": meta.get("label") or account,
                "vendor_id": vendor or meta.get("vendor_id", ""),
                "connected": ready,
                "note": "" if ready else "API 자격 미설정"}
    except Exception as exc:                       # 스냅샷이 대시보드를 죽이지 않게
        logger.warning('쿠팡 계정 상태 조회 실패(%s): %s', account, exc)
        return {"account": account, "label": account, "vendor_id": "",
                "connected": False, "note": "상태 조회 실패"}


def _smartstore_account(account: str) -> dict:
    """스마트스토어 계정 1개 상태. 자격은 업로더가 읽는 그 env가 정본."""
    try:
        from src.uploaders.naver_uploader import NaverSmartStoreUploader
        up = NaverSmartStoreUploader(account=account)
        ready = bool(up.client_id and up.client_secret)
        return {"account": account, "label": account, "vendor_id": "",
                "connected": ready,
                "note": "" if ready else "API 자격 미설정"}
    except Exception as exc:
        logger.warning('스마트스토어 계정 상태 조회 실패(%s): %s', account, exc)
        return {"account": account, "label": account, "vendor_id": "",
                "connected": False, "note": "상태 조회 실패"}


def account_tiles() -> list:
    """4계정 상태 타일. 미설정은 숫자 대신 '미연결'로 나간다."""
    out = []
    for market, market_ko, accounts in ACCOUNT_AXES:
        for a in accounts:
            row = _coupang_account(a) if market == "coupang" else _smartstore_account(a)
            row["market"], row["market_ko"] = market, market_ko
            out.append(row)
    return out


def registration_counts(marketplace: str = "coupang", owners=None) -> dict:
    """등록 대장 상태별 건수(**누적**). P4 크론이 읽는 그 대장과 같은 소스.

    ※ '오늘' 축은 대장에 집계 함수가 없다 — 여기서 만들지 않는다(발명 0).
       누적임을 화면에 명시한다(라벨이 곧 정직 표기).
    """
    try:
        from src.db import market_registrations_pg as ledger
        if not ledger.enabled():
            return {"connected": False, "note": "등록 대장 미연결(DATABASE_URL 미설정)", "counts": {}}
        return {"connected": True, "note": "", "counts": ledger.counts(marketplace=marketplace, owners=owners)}
    except Exception as exc:
        logger.warning('등록 대장 집계 실패: %s', exc)
        return {"connected": False, "note": "대장 조회 실패", "counts": {}}


def _reject_words(r: dict) -> dict:
    """Y12-A(오너 2026-10-17 23:31) — 대장의 반려 줄을 **화면 낱말**로. 키(`unknown` 등)는 화면에 0건.

    - 기록 사유가 「임시저장」이면 반려 확정이 아니다(09-05 수리 전 판정 — 사유가 있다 ≠ 반려다).
      → phase `stale`, 상태 낱말 「임시저장」, 손댈 것에 안 올림. (실측: Fellow Stagg 16359486080 · 08-29 17:03 UTC)
    - 그 밖 `rejected` → 「승인반려」(Wing 표기) + 사유 이름(미분류면 붙이지 않음).
    - 마지막 조회 시각(KST)을 같이 싣는다 — 낡은 0·낡은 1을 가려 읽게.
    """
    import re as _re
    from src.seller_console.attention import kst
    comment = str(r.get("reject_comment") or "")
    when = kst(r.get("checked_at")) if r.get("checked_at") else ""
    if _re.search(r"임시\s*저장|\bSAVED\b", comment, _re.I):
        return {"phase": "stale", "state_word": "임시저장", "kind_word": "", "checked_kst": when}
    kind_word = ""
    try:
        from src.pipeline.reject_watch import REJECTION_KINDS
        k = str(r.get("reject_kind") or "")
        if k and k != "unknown":
            kind_word = str((REJECTION_KINDS.get(k) or {}).get("ko") or "")
    except Exception:                                            # noqa: BLE001 — 낱말 표가 없어도 키는 안 보인다
        kind_word = ""
    from src.seller_console.attention import check_note
    return {"phase": "rejected", "state_word": "승인반려", "kind_word": kind_word, "checked_kst": when,
            "check_note": check_note(r.get("checked_at"))}   # 24시간 넘으면 「조회 낡음」 — 숨기지 않는다(오너 e)


def recent_rejections(limit: int = 5, marketplace: str = "coupang", owners=None) -> dict:
    """02 카드 — **감시 대기 + 반려 확정**을 함께 보여준다.

    F5 부검(2026-09-04): 카드 제목은 '반려 감시'인데 소스가 `watch_queue`뿐이었다.
      `watch_queue`는 `_WATCH_STATUSES=('submitted','unknown')`만 고르므로 **rejected를 구조적으로
      제외한다** — 03 카드에 REJECTED 2건이 떠 있는데 02는 "반려 건이 없습니다"라고 말했다.
      화면이 자기 제목을 반박한 것이다. 감시 대기(아직 판정 전)와 반려 확정(판정 끝)은
      **다른 상태**이므로 지우지 않고 **둘 다** 싣고 라벨로 구분한다.
    새 집계를 만들지 않는다 — 기존 `watch_queue`·`recent_rejected` 두 산출을 합칠 뿐이다.
    """
    try:
        from src.db import market_registrations_pg as ledger
        if not ledger.enabled():
            return {"connected": False, "note": "등록 대장 미연결", "rows": []}
        cap = int(limit or 5)
        # Y12-A e: 반려도 감시 큐에서 재조회한다 — 「감시」 줄엔 반려를 겹쳐 싣지 않는다(반려 줄은 아래 반려 확정 쪽에)
        watching = [dict(r, phase="watching") for r in
                    (ledger.watch_queue(marketplace=marketplace, limit=cap, owners=owners) or [])
                    if r.get("status") != "rejected"]
        rejected, stale = [], []
        for r in (ledger.recent_rejected(marketplace=marketplace, limit=cap, owners=owners) or []):
            row = dict(r, **_reject_words(r))
            (stale if row["phase"] == "stale" else rejected).append(row)
        # 반려 확정이 먼저다 — 조치가 필요한 쪽이 위로 온다. 낡은 기록은 맨 뒤(세지 않는다).
        return {"connected": True, "note": "", "rows": (rejected + watching + stale)[:cap],
                "watching": len(watching), "rejected": len(rejected), "stale": len(stale)}
    except Exception as exc:
        logger.warning('반려 큐 조회 실패: %s', exc)
        return {"connected": False, "note": "큐 조회 실패", "rows": []}


def sourcing_queue(seller_ids=None) -> dict:
    """소싱 대기 큐 — 수집 이력 요약(기존 `summary`). 오늘/최근 30일 합계는 그 함수가 준다."""
    try:
        from src.seller_console import collect_history_store as store
        s = store.summary(seller_ids=seller_ids) if seller_ids else store.summary()
        return {"connected": True, "note": "",
                "today": int(s.get("today") or 0), "total": int(s.get("total") or 0)}
    except Exception as exc:
        logger.warning('수집 요약 조회 실패: %s', exc)
        return {"connected": False, "note": "수집 이력 조회 실패", "today": 0, "total": 0}


def linked_markets(seller_id: str = "") -> dict:
    """연동 마켓 **요약 신호줄** (S3).

    4계정 축은 쿠팡·스마트스토어뿐이라 **11번가 같은 축 밖 마켓의 오류가 첫 화면에 안 뜬다.**
    그래서 축은 그대로 두고, 지원 마켓 전부를 점 하나씩으로 요약하는 줄을 하나 붙인다.

    여기서 찍는 건 **자격 설정 여부까지**다 — API를 부르면 대시보드가 그만큼 느려진다.
    실제 응답(11번가 -997 등)은 화면이 그린 뒤 비동기로 얹는다(뷰의 진단 엔드포인트 재사용).
    판정은 `market_credentials.is_connected` 하나만 쓴다(S1 — 판정기 2개 금지).
    """
    try:
        from src.seller_console import market_credentials as mc
        rows = []
        for s in mc.all_status(seller_id or ""):
            market = s.get("market") or ""
            rows.append({
                "market": market,
                "label": s.get("label") or market,
                "configured": bool(s.get("connected")),
                "source": mc.credential_source(seller_id or "", market),
            })
        return {"connected": True, "note": "", "rows": rows}
    except Exception as exc:
        logger.warning('연동 마켓 요약 조회 실패: %s', exc)
        return {"connected": False, "note": "연동 상태 조회 실패", "rows": []}


def build(seller_ids=None, *, reject_limit: int = 5, seller_id: str = "") -> dict:
    """대시보드 한 판. 각 블록은 독립적으로 실패할 수 있고, 실패는 '미연결'로 정직 표기된다."""
    owners = None
    try:                                                         # 순찰 42: 대장은 내 줄만(공유 사용자 = 전부)
        from src.db import market_registrations_pg as ledger
        owners = ledger.owner_scope(seller_ids)
    except Exception:                                            # noqa: BLE001 — 판정이 깨지면 닫는다(빈 목록)
        owners = []
    return {
        "accounts": account_tiles(),
        "registrations": registration_counts(owners=owners),
        "rejections": recent_rejections(limit=reject_limit, owners=owners),
        "sourcing": sourcing_queue(seller_ids),
        "markets": linked_markets(seller_id),
    }
