"""src/seller_console/upload_dispatcher.py — 마켓 업로드 디스패처 (Phase 122/190).

UploadDispatcher: 선택된 마켓들로 상품 업로드 요청을 디스패치.
기존 Phase 71/109 모듈 재사용 (graceful import).
모듈 미존재 시 큐에 적재만 수행.
Phase 190: prevalidate(), external_product_id/url, error_code/hint 추가.
"""
from __future__ import annotations

import html as _html
import json
import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

logger = logging.getLogger(__name__)

# 초안이 상품 주소를 담는 **이름들**. 한 필드에 두 이름이 붙은 것이 F39의 근원이었다.
#   F40 실측(2026-09-20): 텔레그램/공유 수집은 `extra`에 **`final_url`**(폰이 편 최종 주소)을 담고
#   `url` 키는 **아예 안 만든다**(`share_collect.py`의 extra 키 실측: title·…·final_url·share_raw).
#   행의 `url` 컬럼(= 「원본 보기」가 읽는 그 값)은 정규형이지만 **extra에는 없다.**
DRAFT_URL_KEYS = ("url", "final_url", "source_url", "product_url")

# 오너 11-25 15:56: 짧은 링크를 못 편 갈래 → 사람 말(원문 사유 코드는 그대로 둔다)
SHORT_RESOLVE_WHY = {
    "timeout": "시간 안에 답이 오지 않았어요",
    "http_403": "그 사이트가 서버 요청을 막았어요(403)",
    "http_404": "링크가 만료됐어요(404)",
    "no_item_in_location": "넘어간 주소에 상품번호가 없었어요",
    "no_item_in_body": "넘어간 페이지에 상품번호가 없었어요",
    "too_many_hops": "넘어가는 단계가 너무 많았어요",
    "off_host": "다른 사이트로 넘어가서 멈췄어요",
    "error": "연결 오류가 났어요",
    "disabled": "서버 링크 펴기가 꺼져 있어요",
}

# F42d: 한글이 섞여 있으면 영문 제목이 아니다 — 글자로 재는 판정(짐작 0).
_HANGUL_RE = re.compile(r"[\uac00-\ud7a3\u1100-\u11ff\u3130-\u318f]")
# Shopify 캐너리 사전 점검(2026-09-28): 영문 제목 판정이 **한글만** 봤다 — 수행방패처럼 원문이 중국어면
#   `title_en`(번역 실패 시 원문이 들어간다)이 한글 검사를 통과해 **중국어 제목이 US 스토어로** 갔다.
#   F42d와 같은 결함이다(미국 손님은 못 읽는다). 한·중·일 글자가 하나라도 있으면 영문 제목이 아니다.
_CJK_RE = re.compile(r"[\uac00-\ud7a3\u1100-\u11ff\u3130-\u318f\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff]")


SHOPIFY_TITLE_MSG = "영문 제목이 없어 등록하지 않았습니다(한국어·중국어·일본어 제목을 그대로 올리지 않습니다)."
SHOPIFY_TITLE_HINT = "편집 화면에서 영문 상품명을 채우거나 번역을 돌린 뒤 다시 등록하세요."


def shopify_title(product_data: Dict[str, Any]) -> str:
    """Shopify(US)에 올릴 제목 — 한·중·일 글자가 없는 것만. 없으면 빈 문자열(등록하지 않는다)."""
    for key in ("title_en", "title_original", "title", "title_ko"):
        t = str(product_data.get(key) or "").strip()
        if t and not _CJK_RE.search(t):
            return t
    return ""


def draft_url(product_data: Dict[str, Any]) -> str:
    """초안에서 **상품 주소**를 꺼낸다 — 이름이 뭐든 (F39).

    ## 실측 (오너 2026-09-20)

    수행방패 쿠팡 등록이 **「SKU 추출 실패 … `''`」**로 중단됐다. 그런데
    `vendor_sku('https://detail.tmall.com/item.htm?id=617129397971')`는
    **`'617129397971'`**을 잘 낸다 — 규칙은 멀쩡했다.

    갈라 보니 **주소가 페이로드에 없었다.** `ProductDraft.to_dict()`는
    `source_url`을 내고 **`url` 키를 아예 안 만든다**(`listing/auto_publish.py:124`).
    그런데 페이로드를 만드는 자리들은 전부 `product_data.get("url")`을 읽었다 →
    빈 문자열 → `vendor_sku("")` → `''` → 정직 중단.

    > ★★★ **한 필드에 두 이름이 붙으면, 쓰는 쪽과 읽는 쪽은 반드시 갈린다.**
    > 갈린 순간을 사람이 못 보므로(둘 다 정상으로 보인다) **꺼내는 자리를 하나로 만든다.**

    F34-2의 사본 드리프트와 **같은 모양**이다 — 거기선 한 사실이 두 표에 있었고,
    여기선 한 값이 두 이름으로 있다. 둘 다 답은 「한 자리에서 꺼낸다」다.

    ## F40 — **펴진 최종 주소**를 고른다

    2차 실측(2026-09-20): F39 배포 뒤에도 빈값이었다. 「원본 보기」는 티몰 정규형을 여는데
    페이로드는 아무것도 못 찾았다 — **읽는 자리가 달랐다**(그쪽은 행의 `url` 컬럼, 이쪽은 `extra`).

    그리고 이름이 여럿일 때 **어느 것을 고르느냐**도 문제다. 공유 링크(`e.tb.cn/h.…?tk=…`)는
    주소이긴 하지만 **상품번호가 없다.** 먼저 나온 이름이 그거면 빈 SKU가 그대로 나간다.

    > ★★ **후보가 여럿이면 「있는 것」이 아니라 「쓸 수 있는 것」을 고른다.**
    > 상품번호가 나오는 주소를 먼저 찾고, 없을 때만 아무 주소나 쓴다.

    공유 링크는 그래서 **최후 폴백**이 된다 — 규칙을 따로 쓰지 않아도(호스트 목록 하드코딩
    없이) 그렇게 된다.
    """
    d = product_data if isinstance(product_data, dict) else {}
    cands = [str(d.get(k) or "").strip() for k in DRAFT_URL_KEYS]
    try:                                       # Y11-D: 광고 클릭 링크(click.simba)는 정규 주소로 — 등록·「주소 후보」가 같은 값
        from src.collectors.product_key import canonical_source_url
        cands = [canonical_source_url(c) for c in cands]
    except Exception:                          # noqa: BLE001
        pass
    cands = [c for c in cands if c]
    if not cands:
        return ""
    try:
        from src.collectors.product_key import marketplace_sku, vendor_sku
        for rule in (marketplace_sku, vendor_sku):    # 상품번호가 나오는 주소가 먼저, 일반 쇼핑몰 주소는 그다음
            for c in cands:
                if rule(c):
                    return c
    except Exception as exc:                  # 식별자 계산 실패가 주소 선택을 막지 않는다
        logger.warning("[등록] 주소 선택 중 식별자 계산 실패(첫 후보 사용): %s", exc)
    return cands[0]


#: 등록 페이로드를 만드는 경로들 — **이 목록이 계약의 모집단**이다 (F40-b).
#:   새 경로가 생기면 여기 이름을 올리고 `build_dispatch_payload`를 쓰게 한다.
DISPATCH_PATHS = ("단건(서랍)·여러 개(수집한 상품)", "재등록(멀티샵)")


def market_description(desc: str) -> str:
    """S2(오너 2026-10-02) — 마켓 전송용 상세: **한국어만**, 가게 통계·운영 줄 뺌. 원문은 DB에만 보관.

    실측: v87-W7 병기본(한국어+구분선+원문)이 쿠팡 상세로 나가 「褶衣折扣店/4.8/88VIP好评率98%/…」 같은
    **가게** 문구가 원문·번역 두 벌로 실렸다. 병기 구분선 아래(원문)는 버리고, `detail_drop_lines`(원격 JSON)로
    가게 줄을 빼고, 한글 없이 한자만 남은 줄(번역 안 된 원문 줄)도 뺀다 — 마켓에 중국어를 올리지 않는다.
    """
    import re as _re
    from src.collectors import ko_polish as _kp
    from src.seller_console.ai.translator import _BILINGUAL_DIVIDER
    s = str(desc or "").split(_BILINGUAL_DIVIDER)[0]
    # Y11-P: 페이지 탭 라벨(用户评价·参数信息…)·남의 구매평·문답 블록은 번역돼 있어도 우리 상세가 아니다
    from src.uploaders.detail_ui_junk import strip_page_ui as _strip_page_ui
    s = _strip_page_ui(s)["text"]
    # Y7-N(오너 2026-10-10): 본문 전체가 가게 UI 글자(가게 이름·평점·호평률·발송·만족도)면 **비어 있음** — 남은 한두 줄이
    #   셀러 글로 읽혀 상세 자동 초안을 막았다(BLACKHOLES 번역본 「침묵 방랑자 / 평균 2일 이내 발송」).
    from src.uploaders.detail_ui_junk import is_junk as _ui_junk
    if _ui_junk(s):
        return ""
    s, _dropped = _kp.drop_detail_lines(s)
    keep = [ln for ln in s.split("\n") if not (_kp.has_han(ln) and not _re.search("[가-힣]", ln))]
    # Y7-J(오너 2026-10-10): 상표가 든 줄은 통째로 뺀다(제목과 같은 상표 표 — 「미야케」 등). 카드 한 줄은 `outbound_mark_labels`.
    s, _labs = _kp.gate_lines("\n".join(keep))
    return _re.sub(r"\n{3,}", "\n\n", tidy_sections(s)).strip()


def tidy_sections(text: str) -> str:
    """Y7-J(오너 2026-10-10 3번) — 내용 없는 섹션 제목(「■ 원문 상세」 아래가 다 빠짐)은 빼고, 같은 글머리 줄(「· …」)은 한 번만.
    13802276439 본문: 「■ 옵션·상세」 아래 같은 두 줄이 두 번, 「■ 원문 상세」 아래는 가게 통계뿐(빠지고 제목만 남음)."""
    import re as _re
    lines = str(text or "").split("\n")
    _n = lambda t: _re.sub(r"\s+", " ", str(t or "")).strip()
    # Y7-K(오너 2026-10-10): 첫 줄(상품명)과 같은 줄은 섹션 **내용**으로 세지 않는다 — 「■ 원문 상세」 아래 제목 한 줄만 남던 것
    head = _n(next((l for l in lines if l.strip() and not l.strip().startswith("■")), ""))
    first = next((i for i, l in enumerate(lines) if l.strip()), -1)
    lines = [l for i, l in enumerate(lines) if i == first or not (head and _n(l) == head)]
    out, seen = [], set()
    for i, ln in enumerate(lines):
        st = ln.strip()
        if st.startswith("■"):
            nxt = next((l.strip() for l in lines[i + 1:] if l.strip()), "")
            if not nxt or nxt.startswith("■"):
                continue                                  # 아래에 내용이 없는 제목
        if st.startswith("·"):
            if st in seen:
                continue
            seen.add(st)
        out.append(ln)
    return "\n".join(out)


def outbound_mark_labels(pd: Dict[str, Any]) -> List[str]:
    """Y7-J — 이 상품의 **나갈 글자**(상세·자동 초안·옵션 값·브랜드)에서 지운 상표 라벨 → 카드 「상표 표현 제거: 미야케」."""
    from src.collectors import ko_polish as _kp
    pd = pd or {}
    texts = [str(pd.get(k) or "") for k in ("description", "_desc_src", "description_ko", "description_html", "brand")]
    a = pd.get("detail_auto")
    if isinstance(a, dict):
        texts.append(str(a.get("text") or ""))
    for o in pd.get("options") or []:
        if isinstance(o, dict):
            texts += [str(v) for v in (o.get("values") or []) + (o.get("values_ko") or [])]
    out: List[str] = []
    for t in texts:
        for lab in _kp.mark_hits(t):
            if lab not in out:
                out.append(lab)
    return out


def mark_note(pd: Dict[str, Any]) -> str:
    labs = outbound_mark_labels(pd)
    return f"상표 표현 제거: {', '.join(labs)}" if labs else ""


def _market_desc_source(pd: Dict[str, Any]) -> str:
    """보낼 상세의 재료 — 편집본(`description`)에 한국어가 있으면 그것, 없으면 저장된 번역본(`description_ko`)."""
    import re as _re
    d = str(pd.get("description") or "")
    if _re.search("[가-힣]", d):
        return d
    return str(pd.get("description_ko") or d)


def build_dispatch_payload(product_data: Dict[str, Any],
                           item: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """S2: 아래 빌더 결과에 **마켓 상세 규칙**(한국어만·가게 줄 뺌)을 얹는다 — 단건·일괄·재등록 세 경로 공통."""
    pd = swap_stub_description(_build_dispatch_payload(product_data, item), item)
    # Y13-H — 쿠팡 빈 설명 대체(`fill_empty_description`, 쿠팡 입력 정리 `prepared_input`에서)의 재료: 저장된 자동 초안.
    #   화면 등록은 몸통에 `detail_auto`를 싣지만 갱신·고치기 경로(`build_product`만)는 안 싣는다 — 사본 칸에만 둔다.
    #   오너 10-27 ②: 표시광고 문구를 빼고 상세가 반 넘게 줄면 이 초안으로 채운다(`strip_claims`) — 그래서 글자 정리 **전에** 둔다.
    if not isinstance(pd.get("detail_auto"), dict) and item:
        try:
            _sa = (json.loads(item.get("extra_json") or "{}") or {}).get("detail_auto")
            if isinstance(_sa, dict):
                pd["_detail_auto_saved"] = _sa
        except Exception:                                        # noqa: BLE001
            pass
    pd = apply_outbound_text(pd)
    # Y1: 가게 아이콘·추적 픽셀은 마켓에 상세 이미지로 보내지 않는다(저장값은 그대로).
    try:
        from src.collectors.collect_status import real_detail_images
        if isinstance(pd.get("detail_images"), list):
            pd["detail_images"] = real_detail_images(pd["detail_images"])
    except Exception as exc:
        logger.warning("[등록] 상세 이미지 정리 실패(빌더 값 그대로): %s", exc)
    return apply_outbound_options(pd)


#: Y13-G 4 — 구조형 기본 문장(`ai.translator._structured_draft`)의 고정 안내 줄. 이 줄이 있으면 그 글은 셀러가 쓴 글이 아니라
#:   AI가 없을 때 만든 기본 문장이다(10-10 BLACKHOLES: 「AI 초안 생성」이 OpenAI 크레딧 부족으로 이 글을 설명 칸에 저장).
STUB_MARK = "· 해외 구매대행 상품으로, 주문 후 현지 배송·통관을 거쳐 발송됩니다."


def is_stub_description(text: str) -> bool:
    t = str(text or "")
    return STUB_MARK in t and "■ 배송·구매대행 안내" in t


def swap_stub_description(pd: Dict[str, Any], item: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Y13-G 4(오너 2026-10-20) — 설명 칸이 **기본 문장**이고 AI 초안(Anthropic·OpenAI)이 있으면 마켓엔 AI 초안을 싣는다.
    셀러가 손으로 쓴 글(고정 안내 줄 없음)은 그대로. 저장값은 바꾸지 않는다(나가는 값만 — 쿠팡·네이버 공통 빌더)."""
    out = dict(pd or {})
    if not any(is_stub_description(out.get(k)) for k in ("description", "description_ko")):
        return out
    a = out.get("detail_auto")
    if not isinstance(a, dict) and item:
        try:
            a = (json.loads(item.get("extra_json") or "{}") or {}).get("detail_auto")
        except Exception:                                        # noqa: BLE001
            a = None
    if not (isinstance(a, dict) and str(a.get("provider") or "") in ("anthropic", "openai") and str(a.get("text") or "").strip()):
        return out
    for k in ("description", "description_ko"):
        if is_stub_description(out.get(k)):
            out[k] = str(a["text"]).strip()
    out["description_from_ai_draft"] = str(a.get("provider") or "")
    return out


def fill_empty_description(pd: Dict[str, Any], item: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """Y13-H(10-20 피샹리 고가네 16421222858) — **쿠팡**: 마켓 규칙(가게 줄·한자 줄 뺌)을 지나고 설명이 비면 자동 초안을 싣는다.
    네이버는 자기 빌더가 초안을 따로 싣는다(`naver_detail.auto_of`) — 여기서 칸을 채우면 그 판정이 어긋나 쿠팡 입력에서만 부른다.

    설명 칸이 가게 배너(「菲尚丽家旗舰店 / 好评率98%…」)뿐이라 다 빠졌는데, 쿠팡은 자동 초안을 따로 보지 않아(네이버만
    `naver_detail.auto_of`) **상품명 한 줄**(26자)이 상세로 나갔다. 화면 등록은 편집 화면이 초안을 칸에 채워 보내 안 드러났다.
    셀러 글이 남아 있으면 그대로. 꾸민 블록·HTML 본문이 있으면 손대지 않는다. 저장값은 그대로(나가는 값만)."""
    import re as _re
    from . import notice_texts as _nt
    out = dict(pd or {})
    cur = str(out.get("description") or "")
    # 국내 마켓 필터가 먼저 붙인 고지(구매대행·플러그·전압)는 셀러 글이 아니다 — 그것만 남았으면 빈 설명으로 본다
    rest = cur
    for ln in ((_nt.PURCHASE_AGENT_NOTICE, _nt.PLUG_CN_TITLE, _nt.VOLTAGE_TITLE) + tuple(_nt.KC_AGENT_LINES)
               + tuple(_nt.PLUG_CN_LINES) + tuple(_nt.VOLTAGE_LINES)
               + ((str(out.get("detail_head_note")),) if str(out.get("detail_head_note") or "").strip() else ())):
        rest = rest.replace(ln, "")     # Y14: 오너 고정 첫 줄도 고지 — 그 한 줄 때문에 AI 초안이 안 실리면 안 된다
    if _re.search("[가-힣]", rest) or str(out.get("description_html") or "").strip() or out.get("detail_blocks"):
        return out
    a = out.get("detail_auto") if isinstance(out.get("detail_auto"), dict) else out.get("_detail_auto_saved")
    if not isinstance(a, dict) and item:
        try:
            a = (json.loads(item.get("extra_json") or "{}") or {}).get("detail_auto")
        except Exception:                                        # noqa: BLE001
            a = None
    txt = market_description(str((a or {}).get("text") or "")) if isinstance(a, dict) else ""
    if not _re.search("[가-힣]", txt):
        return out
    out["description"] = (cur.rstrip() + "\n\n" + txt) if cur.strip() else txt
    out["description_from_ai_draft"] = str(a.get("provider") or "draft")
    return out


def apply_outbound_options(pd: Dict[str, Any]) -> Dict[str, Any]:
    """**마켓에 나갈 옵션** — 등록 빌더와 사전검증이 같은 함수를 쓴다(Y13-A: 사전검증은 이 정리를 안 거쳐 등록과 다른 옵션을 쟀다 — #917).
    U4: 옵션이 아닌 값(보증·서비스·안내 문구)과 그 SKU는 보내지 않는다. Y13-A: 옵션 값의 브랜드 조각(「【BLACKHOLES】」)은
    빼고 상품명 쪽으로 — 중복 판정은 그 뒤 마켓 빌더가 한다. 저장값은 그대로(사본)."""
    try:
        pd = drop_non_option_values(pd)
    except Exception as exc:
        logger.warning("[등록] 옵션 아닌 값 정리 실패(빌더 값 그대로): %s", exc)
    try:
        pd = drop_brand_option_slots(pd)
    except Exception as exc:
        logger.warning("[등록] 옵션 브랜드 조각 정리 실패(빌더 값 그대로): %s", exc)
    return pd


def drop_brand_option_slots(pd: Dict[str, Any]) -> Dict[str, Any]:
    """Y13-A(오너 2026-10-18 15:43 BLACKHOLES) — SKU 스펙·옵션 값에서 브랜드 조각을 뺀 사본.

    실측: 옵션은 축 하나(颜色分类: Yellow light · White light)인데 SKU 스펙은 두 칸(「【BLACKHOLES】」, 「Yellow light」) —
    가게가 브랜드를 축(大小)으로 달았다. 쿠팡 빌더는 축과 스펙을 **자리로** 짝지어 두 SKU 모두 색상 「【BLACKHOLES】」가 되어
    「옵션 값이 같아집니다」로 막혔다. 브랜드 조각을 빼고, 빼서 모든 SKU에서 빈 칸이 된 자리는 스펙에서 지운다(그 축도).
    브랜드가 상품명에 없으면 `brand` 칸으로 옮긴다(비어 있을 때만). 저장값은 그대로 — 나가는 값만."""
    from src.collectors import ko_polish as _kp
    out = dict(pd or {})
    toks = _kp.brand_tokens(out)
    skus = [k for k in (out.get("skus") or []) if isinstance(k, dict)]
    if not toks or not skus:
        return out
    specs = [[_kp.strip_brand_value(v, toks) for v in (k.get("spec") or [])] for k in skus]
    width = max((len(s) for s in specs), default=0)
    empty = {i for i in range(width) if all(i >= len(s) or not s[i] for s in specs)}
    raw = [list(k.get("spec") or []) for k in skus]
    if not empty and specs == raw:
        return out
    new_skus = []
    for k, s in zip(skus, specs):
        new_skus.append(dict(k, spec=[v for i, v in enumerate(s) if i not in empty], spec_src=list(k.get("spec") or [])))
    out["skus"] = new_skus
    opts = []
    for o in out.get("options") or []:
        if not isinstance(o, dict):
            opts.append(o)
            continue
        vals = [v.get("name") if isinstance(v, dict) else v for v in (o.get("values") or [])]
        cleaned = [_kp.strip_brand_value(str(v or ""), toks) for v in vals]
        if vals and not any(cleaned):
            continue                                              # 브랜드뿐인 축 — 스펙에서도 빠졌다
        if cleaned != [str(v or "") for v in vals]:
            o = dict(o, values=[c for c in cleaned if c])
            if o.get("values_ko"):
                o["values_ko"] = [vk for vk, c in zip(o["values_ko"], cleaned) if c]
        opts.append(o)
    out["options"] = opts
    title = str(out.get("title_ko") or out.get("title") or "")
    moved = [t for t in toks if t.lower() not in title.lower()]
    if moved and not str(out.get("brand") or "").strip():
        out["brand"] = moved[0]
    out["option_brand_removed"] = toks
    return out


def fix_option_summary_lines(text: str, tokens) -> str:
    """Y13-B(BLACKHOLES 2호 런북 대조) — 상세 초안의 옵션 요약 줄을 옵션 값과 **같은 규칙**(`outbound_option_value`)으로.

    실측: 10-10 초안 「· 사이즈는 【BLACKHOLES】 한 가지예요. · 색상은 Yellow light, White light 2가지 중에서 고를 수 있어요.」 —
    옵션 값에서는 브랜드를 빼고 라틴을 옮기는데(Y13-A 1) 상세 글은 옛 값 그대로 나갔다. 값이 다 빠진 줄은 뺀다. 저장 글은 그대로."""
    import re as _re
    from src.collectors.ko_polish import outbound_option_value as _ov
    one = _re.compile(r"^(\s*·\s*)(.+?)[은는]\s+(.+?)\s+한 가지예요\.\s*$")
    many = _re.compile(r"^(\s*·\s*)(.+?)[은는]\s+(.+?)(\s+외)?\s+\d+가지 중에서 고를 수 있어요\.\s*$")
    out = []
    for ln in str(text or "").split("\n"):
        m = one.match(ln) or many.match(ln)
        if not m:
            out.append(ln)
            continue
        from src.seller_console.ai.translator import _josa
        name, more = m.group(2), (m.group(4) if m.re is many else None)
        vals = []
        for v in (m.group(3).split(", ") if m.re is many else [m.group(3)]):
            nv = _ov(v.strip(), tokens)
            if nv and nv not in vals:
                vals.append(nv)
        if not vals:
            continue                                            # 브랜드 조각뿐인 줄(「사이즈는 【BLACKHOLES】 한 가지예요」)
        if len(vals) == 1 and not more:
            out.append(f"{m.group(1)}{name}{_josa(name, '은', '는')} {vals[0]} 한 가지예요.")
        else:
            out.append(f"{m.group(1)}{name}{_josa(name, '은', '는')} {', '.join(vals)}{more or ''} "
                       f"{len(vals)}가지 중에서 고를 수 있어요.")
    return "\n".join(out)


def apply_outbound_text(pd: Dict[str, Any]) -> Dict[str, Any]:
    """**마켓에 나갈 글자**(상세·검색어) — 등록 빌더와 사전검증이 같은 함수를 쓴다(X2: 사전검증만 원문을 봤다).

    상세: 한국어만·가게 줄 뺌(`market_description`). 검색어: 지금 상품명에 있는 낱말만(`clean_tags`). 저장값은 그대로.
    """
    pd = dict(pd or {})
    # Y11-P: 카드 사유 줄(상표 표현 제거·가게 UI 글자)은 **정리 전** 글자를 본다 — 정리 뒤엔 그 줄이 이미 빠져 있다
    pd.setdefault("_desc_src", str(pd.get("description") or ""))
    try:
        _src = _market_desc_source(pd)
        # Y13-B: 번역 **전에** — 가게 UI 줄(발송·평점)과 그 옆 가게 이름 한 줄 · 옵션 요약 줄의 브랜드 조각·라틴 값
        try:
            from src.collectors.ko_polish import brand_tokens as _bt
            from src.uploaders.detail_ui_junk import drop_shop_ui_lines as _dsu
            _su = _dsu(str(_src or ""))
            if _su["removed"]:
                pd["detail_shop_ui_removed"] = _su["removed"]
            _src = fix_option_summary_lines(_su["text"], _bt(pd))
            # 자동 초안(네이버가 셀러 글 대신 싣는 것 · 「초안이 그대로 돌아온 글」 판정의 짝)도 같은 정리 — 사본에만
            _a = pd.get("detail_auto")
            if isinstance(_a, dict) and str(_a.get("text") or "").strip():
                pd["detail_auto"] = {**_a, "text": fix_option_summary_lines(_dsu(str(_a["text"]))["text"], _bt(pd))}
        except Exception as exc:                                     # noqa: BLE001
            logger.warning("[등록] 상세 가게 줄·옵션 요약 정리 실패(그대로): %s", exc)
        # Y11-P(오너 2026-10-15): 타오바오 페이지 탭 라벨·남의 구매평·문답 블록을 빼고, 그래도 남은 한자 줄은 **등록 직전에**
        #   텐센트 텍스트 번역으로 옮긴다(예전엔 한자 줄을 통째로 버렸다 — 규격표까지). 병기본의 원문(구분선 아래)은 옮기지 않는다.
        try:
            from src.seller_console.ai.translator import _BILINGUAL_DIVIDER
            from src.uploaders import detail_translate as _dt
            _o = _dt.outbound(str(_src or "").split(_BILINGUAL_DIVIDER)[0])
            _src = _o["text"]
            if _o["translated"] or _o["failed"]:
                pd["detail_auto_translated"] = _o["translated"]
                pd["detail_translate_failed"] = _o["failed"]
                pd["detail_translate_why"] = _o["why"]
                # Y11P-2: 60초 뒤 재시도 대기 줄 수 · 못 옮긴 규격 줄(있으면 쿠팡 보류 + 「다시 번역」)
                pd["detail_translate_retry_pending"] = _o.get("retry_pending") or 0
                pd["detail_translate_spec_failed"] = list(_o.get("spec_failed") or [])
                pd["detail_translate_providers"] = dict(_o.get("providers") or {})     # Y11-R 보강: 줄 수 by 제공자
            if _o["page_ui_removed"]:
                pd["detail_page_ui_removed"] = _o["page_ui_removed"]
        except Exception as exc:                                     # noqa: BLE001 — 번역 실패는 한자 줄 빼기(예전 동작)
            logger.warning("[등록] 상세 남은 원문 번역 실패(한자 줄은 뺌): %s", exc)
        pd["description"] = market_description(_src)
    except Exception as exc:
        logger.warning("[등록] 상세 정리 실패(빌더 값 그대로): %s", exc)
    try:                                                             # 오너 10-27 ②: 표시광고 과장·금칙 조각은 빼고 보낸다
        pd = strip_claims(pd)
    except Exception as exc:                                         # noqa: BLE001
        logger.warning("[등록] 상세 표시광고 문구 빼기 실패(그대로): %s", exc)
    # Y11-S(오너 2026-10-16 07:46): 공통 상품명 — 중괄호 묶음(「VRSUK{비즈니스 시리즈}」)을 전 마켓 같은 규칙으로(쿠팡명 Y11-D와 같은 판단).
    #   저장된 번역 제목은 그대로 — 나가는 값만.
    try:
        from src.collectors.ko_polish import unbrace_title as _ub
        for _k in ("title_ko", "title"):
            if isinstance(pd.get(_k), str) and ("{" in pd[_k] or "}" in pd[_k] or "｛" in pd[_k]):
                pd[_k] = _ub(pd[_k])
    except Exception as exc:
        logger.warning("[등록] 상품명 중괄호 정리 실패(빌더 값 그대로): %s", exc)
    # U1(오너 2026-10-02): 검색어 — 옛 번역 제목을 낱말로 자른 값이 남아 16401838524에 「미야케·아키라의」가 실렸다.
    try:
        from src.collectors import ko_polish as _kp
        _title_now = str(pd.get("title_ko") or pd.get("title") or "")
        for _k in ("keywords", "tags"):
            if isinstance(pd.get(_k), list):
                pd[_k] = _kp.clean_tags(pd[_k], _title_now)
    except Exception as exc:
        logger.warning("[등록] 검색어 정리 실패(빌더 값 그대로): %s", exc)
    return pd


#: 남은 글이 원래의 이 비율보다 짧으면 AI 상세 초안으로 채운다(오너 10-27 ②).
CLAIM_REFILL_RATIO = 0.5


def _strip_claim_text(text: str) -> str:
    """표시광고 위험 조각(`ko_polish` ban_ko·ban_cn)을 지우고, 조각만 남은 줄(기호·공백)은 줄째 뺀다."""
    import re as _re
    from src.collectors.ko_polish import rules as _rules
    r = _rules()
    s = str(text or "")
    for p in list(r.get("ban_ko") or []) + list(r.get("ban_cn") or []):
        s = _re.sub(p, "", s)
    lines = []
    for ln in s.split("\n"):
        t = _re.sub(r"[ \t]{2,}", " ", ln).strip()
        if t and not _re.fullmatch(r"[\s\W_]+", t):
            lines.append(t)
        elif not t and lines and lines[-1] != "":
            lines.append("")
    return "\n".join(lines).strip()


def _desc_len(text: str) -> int:
    import re as _re
    return len(_re.sub(r"\s", "", str(text or "")))


def strip_claims(pd: Dict[str, Any]) -> Dict[str, Any]:
    """오너 지시 10-27 ②(「claim은 등록 전에 자동으로 고쳐 싣는다」) — 나가는 상세에서 표시광고 과장·금칙 조각을 뺀다.

    상품명·옵션 값은 사전검증 `ad_claim_risk` 보류 → 반려 자동 수정(`reject_autofix`)이 고친다(그 길 그대로). 여기는 **상세 본문**:
    조각을 지우고(`claim_removed`), 남은 글이 원래의 절반 아래면 저장된 AI 상세 초안(Anthropic·OpenAI, 같은 조각도 뺀 것)으로
    채운다(`desc_refilled` = 제공자) — 보류가 아니다, 등록은 간다. 초안이 아직 없으면 `desc_refill_needed`(사전검증이 초안을 만든다).
    저장값은 그대로(나가는 값만)."""
    from src.collectors.ko_polish import ban_hits
    out = dict(pd or {})
    desc = str(out.get("description") or "")
    frags = ban_hits(desc)
    if not frags:
        return out
    cleaned = _strip_claim_text(desc)
    out["description"] = cleaned
    out["claim_removed"] = frags
    if _desc_len(cleaned) >= CLAIM_REFILL_RATIO * _desc_len(desc):
        return out
    a = out.get("detail_auto") if isinstance(out.get("detail_auto"), dict) else out.get("_detail_auto_saved")
    txt = _strip_claim_text(str((a or {}).get("text") or "")) if isinstance(a, dict) else ""
    if isinstance(a, dict) and str(a.get("provider") or "") in ("anthropic", "openai") and txt and _desc_len(txt) > _desc_len(cleaned):
        out["description"] = market_description(txt)
        out["desc_refilled"] = str(a.get("provider"))
    else:
        out["desc_refill_needed"] = True
    return out


def drop_non_option_values(pd: Dict[str, Any]) -> Dict[str, Any]:
    """U4 — `options[].values`(+같은 자리 `values_ko`)와 `skus`에서 옵션 아닌 문구를 뺀 사본."""
    from src.collectors import ko_polish as _kp
    out = dict(pd or {})
    opts = []
    changed = False
    for o in out.get("options") or []:
        if not isinstance(o, dict):
            opts.append(o)
            continue
        vals = list(o.get("values") or [])
        vko = list(o.get("values_ko") or [])
        keep = [i for i, v in enumerate(vals) if not _kp.non_option(str((v or {}).get("name") if isinstance(v, dict) else v))]
        if len(keep) != len(vals):
            changed = True
            o = dict(o, values=[vals[i] for i in keep])
            if vko:
                o["values_ko"] = [vko[i] for i in keep if i < len(vko)]
        opts.append(o)
    if changed:
        out["options"] = opts
    skus = out.get("skus")
    if isinstance(skus, list):
        from src.uploaders.coupang_options import non_option_sku
        kept = [k for k in skus if not non_option_sku(k)]
        if len(kept) != len(skus):
            out["skus_non_option"] = [k for k in skus if non_option_sku(k)]
            out["skus"] = kept
    return out


def _build_dispatch_payload(product_data: Dict[str, Any],
                            item: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """등록에 나갈 페이로드 — **세 경로가 이 한 자리를 쓴다** (F40-b).

    ## 왜 한 자리여야 하나 (실측 2026-09-20 · 09-21)

    같은 결함이 **두 번** 났다. F39에서 「`url` 키가 없다」를 고쳤고, F40에서
    「행의 `url` 컬럼을 안 싣는다」를 고쳤는데 — **일괄 경로만** 고쳐졌다.
    카나리 4차에서 **단건(서랍) 경로**가 같은 문장을 다시 냈다:

        상품 주소가 페이로드에 없습니다(빈 값) … 뽑힌 값: ''

    > ★★★ **두 번 같은 자리에서 빠졌으면, 세 번째는 경로가 늘어서 온다.**
    > 그래서 고치는 방식이 「그 경로도 고친다」가 아니라 **「경로가 한 함수를 지난다」**다.

    단건 경로의 채우기는 게다가 **이미지·도달성 `try` 블록 안**에 있었다.
    그 블록의 `except`는 모든 예외를 삼키고 넘어간다 — 앞쪽에서 무엇 하나 터지면
    **주소 채우기가 조용히 건너뛰어진다.** 그래서 이 함수는 그 블록 **밖에서** 불린다.

    `item`은 수집 이력의 **행**이다(있으면). 행의 `url` 컬럼이 「원본 보기」가 여는
    그 주소이고, **그게 정본**이다 — 폼이 안 실어 보냈으면 여기서 채운다.
    행이 없으면(직접 호출·AI 경로) 페이로드를 **그대로** 돌려준다. 지어내지 않는다.

    ## ★ 「있는 주소」가 아니라 「쓸 수 있는 주소」 (F40의 규율을 여기까지 끌고 온다)

    공유 링크(`e.tb.cn/h.…?tk=…`)는 **주소이긴 한데 상품번호가 없다.** 페이로드에 그게
    들어 있으면 `draft_url`은 「있다」고 답하고, 행에 멀쩡한 정규형 주소가 있어도 안 쓴다 →
    SKU가 빈 채로 나간다. **행 주소가 SKU를 내는데 페이로드 것이 못 내면 행이 이긴다.**
    """
    out = _build_dispatch_payload_core(product_data, item)
    from src.collectors.product_key import is_general_sku, marketplace_sku
    _cur_sku = str(out.get("sku") or "").strip()
    if (_cur_sku and not is_general_sku(_cur_sku)) or not item:
        return out
    # 오너 11-23 23:58 ⑤: 폰 공유(공유 확장·단축어)로 담긴 초안은 행 주소가 `e.tb.cn/h.…` 단축 링크다 — 그 주소엔 상품번호가 없어
    #   SKU가 빈 채로 쿠팡 전송 직전에 실패했다(스스는 이미 올라가 반쪽 등록). 공유 글·링크 펴기에서 **실제로 읽은** 타오바오 상품번호
    #   (`item_id_taobao`)가 있으면 그 정규형 주소로 채운다. 번호가 없으면 지어내지 않는다(사전검증이 「원본 주소 넣기」로 잡는다).
    alt = share_item_url(item)
    if alt:
        from src.collectors.product_key import vendor_sku
        if marketplace_sku(alt) or (not _cur_sku and vendor_sku(alt)):
            prev = draft_url(out)
            out = dict(out)
            for k in DRAFT_URL_KEYS:                 # 앞 이름의 단축 링크가 먼저 걸리지 않게 — 쓸 수 없는 값만 걷는다
                v = str(out.get(k) or "").strip()
                if v and not marketplace_sku(v):
                    out.pop(k, None)
            if _cur_sku:
                out.pop("sku", None)                 # 일반 코드보다 마켓 상품번호가 이긴다 — 예전에 올린 것과 같은 값으로
            out["url"] = alt
            logger.info("[등록] 공유 초안 — 타오바오 상품번호로 주소를 채웠다 item=%s url=%s 이전=%s",
                        item.get("id") or item.get("item_id") or "?", alt, prev or "(없음)")
            return _fill_sku(out)
    return out


def share_item_url(item: Optional[Dict[str, Any]]) -> str:
    """행 주소로 SKU를 못 낼 때 쓸 **실제로 받은** 주소 — ① 오너가 「원본 주소 넣기」로 넣은 `source_url_manual`
    ② 공유 글·링크 펴기에서 읽은 `item_id_taobao`(숫자) → 타오바오 정규형. 없으면 ''(지어내지 않는다)."""
    if not item:
        return ""
    try:
        ex = json.loads(item.get("extra_json") or "{}") or {}
    except Exception:                                            # noqa: BLE001
        return ""
    manual = str((ex or {}).get("source_url_manual") or "").strip()
    if manual.startswith(("http://", "https://")):
        return manual
    # 오너 11-25 15:56: 서버가 짧은 링크를 펴 둔 정본 주소(`a.co` → `amazon.com/dp/…`)
    resolved = str((ex or {}).get("source_url_resolved") or "").strip()
    if resolved.startswith(("http://", "https://")):
        return resolved
    tid = str((ex or {}).get("item_id_taobao") or "").strip()
    return f"https://item.taobao.com/item.htm?id={tid}" if re.fullmatch(r"\d{6,20}", tid) else ""


def _build_dispatch_payload_core(product_data: Dict[str, Any],
                                 item: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    from src.collectors.product_key import marketplace_sku, vendor_sku

    pd = dict(product_data or {})
    row_url = str((item or {}).get("url") or "").strip() if item else ""
    if not row_url:
        return _fill_sku(pd)

    cur = draft_url(pd)
    if cur and marketplace_sku(cur):
        return _fill_sku(pd)                   # 이미 쓸 수 있다 — 주소는 건드리지 않는다
    if cur and not vendor_sku(row_url):
        return _fill_sku(pd)                   # 행 것도 못 쓴다 — 바꿀 이유가 없다

    pd["url"] = row_url
    logger.info("[등록] 주소를 행에서 채웠다 item=%s url=%s 이전=%s",
                item.get("id") or item.get("item_id") or "?", row_url, cur or "(없음)")
    return _fill_sku(pd)


def _fill_sku(pd: Dict[str, Any]) -> Dict[str, Any]:
    """주소에서 **상품번호(SKU)**를 뽑아 채운다 — 없을 때만 (F40-c 실측).

    ## 왜 주소만으론 부족했나 (2026-09-21, 라이브 697c9ef)

    F40-b로 **주소는 채워졌는데** 수행방패가 여전히 `뽑힌 값: ''`이었다. 갈라 보니
    쿠팡 업로더는 `product['sku']`를 읽는데 — **그 키를 아무도 안 만들었다.**
    서랍의 `buildProductData()`엔 `sku`가 없고, 단건·일괄 경로도 채우지 않았다.
    `vendor_sku(draft_url(...))`를 하는 자리는 **파일럿(멀티샵) 한 곳뿐**이었다.

    > ★★★ **주소를 고친 것과 상품번호가 나가는 것은 다른 사실이다.**
    > F39는 주소의 *이름*을, F40은 주소의 *출처*를, F40-b는 주소의 *경로*를 고쳤다 —
    > 셋 다 맞았는데 **주소에서 번호를 뽑는 자리**가 비어 있었다.

    셀러가 적어 둔 `sku`가 있으면 **그게 이긴다**(우리가 덮지 않는다).
    """
    if str(pd.get("sku") or "").strip():
        return pd
    from src.collectors.product_key import vendor_sku

    url = draft_url(pd)
    got = vendor_sku(url) if url else ""
    if got:
        pd["sku"] = got
        logger.info("[등록] 주소에서 상품번호를 뽑았다 sku=%s url=%s", got, url)
    return pd


def payload_diagnosis(product_data: Dict[str, Any],
                      item: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """**전송 없이** 등록 페이로드가 어떻게 정해지는지 보여 준다 (F40-c).

    ## 왜 화면이 필요한가 (오너 2026-09-21)

    같은 증상(`뽑힌 값: ''`)을 **네 번** 고쳤다. 매번 「어디서 끊겼나」를 로그로 되짚었는데,
    그 사이 카나리가 멈춰 있었다. **좌표를 화면이 주면** 한 번에 끝난다.

    > ★ **이 함수는 등록이 쓰는 바로 그 함수들을 부른다** — `build_dispatch_payload`,
    > `draft_url`, `vendor_sku`. 미리보기와 실제가 갈리면 미리보기는 거짓말이 된다.

    반환: 후보 주소 전부(어디서 왔는지 · 상품번호가 나오는지) · 고른 값 · SKU · 사유.
    **마켓 호출 0.**
    """
    from src.collectors.product_key import sku_failure_message, vendor_sku

    built = build_dispatch_payload(product_data, item)

    cands = []
    from src.collectors.product_key import canonical_source_url
    for key in DRAFT_URL_KEYS:
        val = canonical_source_url(str((product_data or {}).get(key) or "").strip())
        if val:
            cands.append({"source": f"등록 내용 · {key}", "url": val,
                          "sku": vendor_sku(val), "used": False})
    row_url = str((item or {}).get("url") or "").strip() if item else ""
    if row_url:
        cands.append({"source": "수집 이력 행 · url 컬럼(「원본 보기」가 여는 값)",
                      "url": row_url, "sku": vendor_sku(row_url), "used": False})
    # Y11-D: 광고 클릭 링크에서 바꾼 행이면 원래 링크도 보여 준다(쓰지 않음 — 과금 클릭)
    _raw = str((product_data or {}).get("raw_url") or (item or {}).get("raw_url") or "").strip()
    if not _raw and item:
        try:
            import json as _json
            _raw = str((_json.loads((item or {}).get("extra_json") or "{}") or {}).get("raw_url") or "").strip()
        except Exception:                      # noqa: BLE001
            _raw = ""
    if _raw:
        cands.append({"source": "수집 이력 행 · raw_url(원래 광고 클릭 링크 — 쓰지 않음)", "url": _raw[:200],
                      "sku": "", "used": False})
    # extra_json의 나머지 이름들도 **보여 준다** — 「왜 이건 안 쓰나」가 화면에서 풀린다.
    for key in ("share_raw", "share_tk", "site_item_id", "short_name"):
        val = str((product_data or {}).get(key) or "").strip()
        if val:
            cands.append({"source": f"등록 내용 · {key}(주소 후보 아님)", "url": val,
                          "sku": "", "used": False})

    # ★ 같은 주소가 두 자리에 있을 수 있다(폼의 `final_url`과 행의 `url` 컬럼이 같은 값).
    #   그때 **둘 다 「썼다」고 표시하면** 어느 쪽이 값을 줬는지 화면이 거짓으로 말한다.
    #   실제 우선순위(페이로드 이름 순 → 행) 그대로 **먼저 걸리는 하나만** 표시한다.
    chosen = draft_url(built)
    for c in cands:
        if c["url"] == chosen:
            c["used"] = True
            break

    sku = str(built.get("sku") or "").strip()
    return {
        "candidates": cands,
        "chosen_url": chosen,
        "sku": sku,
        "sku_ok": bool(sku),
        # 실패할 때 **등록이 낼 바로 그 문장**을 미리 보여 준다.
        "reason": "" if sku else (sku_failure_message(chosen) + f" 뽑힌 값: {sku!r}"),
        "url_keys": list(DRAFT_URL_KEYS),
        "sent": False,          # ★ 전송 0회 — 이 화면은 아무것도 보내지 않는다
    }


def render_detail_blocks_html(detail_blocks: Any, market: str) -> str:
    """v86-N: 드로어 '상세페이지 꾸미기'(v40-C) 블록 → 마켓 상세설명 HTML.

    detail_blocks = {common:[{type,content}...], <market>:[...]} (마켓 오버라이드는 선택).
    현재 마켓 오버라이드가 있으면 그것을, 없으면 공통(common)을 렌더한다 — 드로어 미리보기
    (dpPreview)와 **동일 시맨틱**(text=<p>, highlight=<div>, image=<img>, divider=<hr>)이라
    '미리보기=실제 등록물'이 성립한다. 내용은 전부 이스케이프(마크업 주입 방지).
    블록이 없거나 렌더 결과가 비면 '' 반환(호출측이 기존 description 폴백 유지 → 회귀 0).
    """
    if not isinstance(detail_blocks, dict):
        return ""
    blocks = detail_blocks.get(market)
    if not isinstance(blocks, list):
        blocks = detail_blocks.get("common")
    if not isinstance(blocks, list):
        return ""
    out = _render_block_list(blocks)
    if not out and blocks is not detail_blocks.get("common") and isinstance(detail_blocks.get("common"), list):
        out = _render_block_list(detail_blocks.get("common"))   # Y11-D: 마켓 칸이 빈 블록뿐이면 공통으로(빈 <img> 0)
    return out


def _render_block_list(blocks: list) -> str:
    parts: List[str] = []
    for b in blocks:
        if not isinstance(b, dict):
            continue
        btype = b.get("type")
        content = str(b.get("content") or "")
        if btype == "text":
            if content.strip():
                parts.append(
                    '<p style="font-size:.95rem;white-space:pre-wrap;margin:0 0 .8rem">'
                    + _html.escape(content) + "</p>")
        elif btype == "highlight":
            if content.strip():
                parts.append(
                    '<div style="background:#fff8e6;border:1px solid #f0d68a;border-radius:8px;'
                    'padding:10px 12px;margin:0 0 .8rem;white-space:pre-wrap">'
                    + _html.escape(content) + "</div>")
        elif btype == "image":
            if content.strip():
                parts.append(
                    '<img src="' + _html.escape(content, quote=True)
                    + '" style="max-width:100%;border-radius:6px;margin:0 0 .8rem" alt="">')
        elif btype == "divider":
            parts.append('<hr style="margin:.8rem 0">')
    return "".join(parts).strip()

# 채널 브리지 예외 (자격증명 미설정 식별용). 브리지 미존재 시 폴백 정의.
try:
    from src.channel_sync._channel_bridge import ChannelCredentialsMissing, ChannelUploadError
except Exception:  # pragma: no cover - 브리지 모듈 부재 시 안전 폴백
    class ChannelCredentialsMissing(RuntimeError):
        """채널 API 자격증명 미설정 (폴백 정의)."""

    class ChannelUploadError(RuntimeError):
        """채널 업로드 실패 (폴백 정의)."""

# 지원 마켓 코드
SUPPORTED_MARKETS = ["coupang", "smartstore", "elevenst", "woocommerce", "shopify"]


def smartstore_approved(store: str = "") -> bool:
    """스마트스토어 그 스토어가 열렸나 — V(2026-10-03): 수동 플래그 폐기, **토큰을 실제로 발급해 본 결과**(10분 캐시)."""
    from .smartstore_routing import approved
    if not store:
        try:
            from .market_cred_view import current_naver_account
            store = current_naver_account()
        except Exception:
            store = ""
    return approved(store)

class _MarketLabels(dict):
    """오너 12-04 저녁: 「woocommerce」 이름은 보는 사람마다 — 오너 자사몰 이름(코가네멀티샵)은 공유 사용자에게만,
    공개 가입자에겐 「WooCommerce」(자기 WC 가게). 읽는 곳이 많아(`.get` 10여 곳) 표 한 곳에서 가른다."""

    def __getitem__(self, k):
        if k == "woocommerce":
            from .listing_status import show_account_names
            return "코가네멀티샵(WC)" if show_account_names() else "WooCommerce"
        return dict.__getitem__(self, k)

    def get(self, k, default=None):
        return self[k] if k in self else default


# 마켓 표시명
MARKET_LABELS = _MarketLabels({
    "coupang": "쿠팡",
    "smartstore": "스마트스토어",
    "elevenst": "11번가",
    "woocommerce": "코가네멀티샵(WC)",
    "shopify": "쇼피파이",
    # U0(오너 2026-10-02): 쿠팡 두 계정 — 마켓 코드 `coupang:<계정>`(그 마켓 한 건 동안 그 계정 키·출고지·반품지)
    "coupang:gogane": "쿠팡 — 고가네",
    "coupang:woojoo": "쿠팡 — 우주대행",
    # U0b(오너 2026-10-02 정정): 스마트스토어 두 스토어 — 셰고가(고가네 축) · 고코스모스(우주대행 축)
    "smartstore:chezgoga": "스마트스토어 — 셰고가",
    "smartstore:gocosmos": "스마트스토어 — 고코스모스",
})
COUPANG_ACCOUNT_CODES = ("coupang:gogane", "coupang:woojoo")
SMARTSTORE_STORE_CODES = ("smartstore:chezgoga", "smartstore:gocosmos")
ACCOUNT_MARKET_CODES = COUPANG_ACCOUNT_CODES + SMARTSTORE_STORE_CODES


def _market_code_ok(code: str) -> bool:
    return code in SUPPORTED_MARKETS or code in ACCOUNT_MARKET_CODES or hand_market(code) is not None


#: 자동 등록이 안 되는 마켓(등록부 `review`·`manual`)의 결과 코드 — 성공도 실패도 아니다.
PREPARED_CODE = "prepared_not_registered"
PREPARED_WORD = "준비됨 · 아직 등록 안 됨"


def hand_market(code: str):
    """등록부에서 자동 등록 불가로 적힌 마켓이면 그 줄, 아니면 None(등록 분기가 있는 마켓은 늘 None)."""
    from src.markets import registry
    m = registry.hand_market(code)
    return m if (m is not None and m.id not in SUPPORTED_MARKETS) else None


def hand_label(code: str) -> str:
    """자동 등록 불가 마켓이면 등록부 이름, 아니면 코드 그대로(다른 마켓의 표시는 바꾸지 않는다)."""
    entry = hand_market(code)
    return entry.label if entry is not None else code


def hand_page_url(market: str) -> str:
    return f"/seller/markets/connect/{market}"


#: 준비 보류 코드 — 옵션에 제 원가가 있는 상품에서만 난다.
OPTION_COST_MISSING = "option_cost_missing"
OPTION_PRICE_UNKNOWN = "option_price_unknown"
OPTIONS_CHANGED = "options_changed"


def _hand_option_label(sku: Dict[str, Any], index: int) -> str:
    spec = sku.get("spec")
    if isinstance(spec, list) and any(str(x).strip() for x in spec):
        return " / ".join(str(x).strip() for x in spec if str(x).strip())[:120]
    for key in ("option", "name", "title", "sku_id", "sku"):
        if str(sku.get(key) or "").strip():
            return str(sku[key]).strip()[:120]
    return f"옵션 {index}"


def hand_option_costs(product_data: Dict[str, Any]):
    """옵션마다 **제 원가**가 실린 상품의 옵션 줄 → `(줄들, 보류 코드)`.

    - 옵션이 없거나 어느 옵션에도 제 원가가 없으면 `([], "")` — 상품 원가 하나로 판매가 하나를 낸다.
    - 일부 옵션에만 원가가 있으면 `([], OPTION_COST_MISSING)` — 모르는 옵션을 싼 옵션 값으로 채우지 않는다.
    줄 = `{label, sku}`. 옵션이 아닌 문구(보증·안내)는 등록과 같은 판정으로 뺀다.
    """
    from src.uploaders.coupang_options import non_option_sku
    skus = [k for k in (product_data or {}).get("skus") or [] if isinstance(k, dict) and not non_option_sku(k)]

    def _has_cost(k):
        try:
            return float(k.get("price")) > 0
        except (TypeError, ValueError):
            return False
    own = [k for k in skus if _has_cost(k)]
    if not own:
        return [], ""
    if len(own) != len(skus):
        return [], OPTION_COST_MISSING
    return [{"label": _hand_option_label(k, i), "sku": k} for i, k in enumerate(skus, 1)], ""


def _for_market(code: str):
    """마켓 코드 → (기본 마켓, 계정 컨텍스트). `coupang:woojoo`면 그 계정으로 한 건을 처리한다."""
    from contextlib import nullcontext
    from src.seller_console.market_cred_view import coupang_account, naver_account, split_market
    base, acct = split_market(code)
    if base == "coupang" and acct:
        return base, coupang_account(acct)
    if base == "smartstore" and acct:
        return base, naver_account(acct)
    return code, nullcontext()

# 마켓별 필수 환경변수 (사전검증용)
# 마켓별 필수 환경변수. 별칭(둘 중 하나) 검증은 _prevalidate_market에서 특수 처리한다.
#   shopify   : SHOPIFY_SHOP + (SHOPIFY_AUTO_TOKEN | SHOPIFY_ACCESS_TOKEN)
#   smartstore: (NAVER_CLIENT_ID | NAVER_COMMERCE_CLIENT_ID) + (..._SECRET)
#   woocommerce: (WC_URL | WOO_BASE_URL) + (WC_KEY | WOO_CK) + (WC_SECRET | WOO_CS)
_MARKET_REQUIRED_ENVS: Dict[str, List[str]] = {
    "coupang": ["COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY", "COUPANG_VENDOR_ID"],
    "smartstore": [],
    "elevenst": ["ELEVENST_API_KEY"],
    "woocommerce": [],
    "shopify": ["SHOPIFY_SHOP"],
}

# 마켓별 업로드 힌트 (토큰/권한 미설정 시 안내)
# M1-1: 예전엔 「/admin/diagnostics 에서 COUPANG_ACCESS_KEY … 를 설정하세요」였다 — 셀러는 관리자 화면에
#   못 들어가고 env 이름도 모른다. 셀러가 실제로 고치는 곳(마켓 연결)을 말한다.
_MARKET_TOKEN_HINTS: Dict[str, str] = {
    m: f"마켓 연결 › {lbl}에서 키를 입력하고 ‘연결 확인’을 눌러 주세요."
    for m, lbl in (("coupang", "쿠팡"), ("smartstore", "스마트스토어"), ("elevenst", "11번가"),
                   ("woocommerce", "WooCommerce"), ("shopify", "쇼피파이"))
}
def _connect_url(market: str) -> str:
    from src.seller_console.user_messages import connect_url
    return connect_url(market)


def _viewer_admin() -> bool:
    """마켓이 준 원문(응답 번호·본문·예외 이름)을 화면에 실어도 되는 사람인가 — 판단을 못 하면 싣지 않는다."""
    try:
        from .smartstore_routing import _viewer_is_admin
        return bool(_viewer_is_admin())
    except Exception:                                    # noqa: BLE001
        return False


def _ss_shared_why(why: str, state: str = "") -> str:
    """공용 스토어 키를 쓰는 계정의 스마트스토어 보류 사유 — 관리자는 원문, 그 밖엔 고칠 수 없는 원문 대신 한 문장."""
    from .smartstore_routing import SELLER_NO_KEY, seller_why
    if _viewer_admin():
        return seller_why(why, state)
    if state == "no_creds" or str(why or "").startswith("키 없음"):
        return SELLER_NO_KEY
    return "스마트스토어 연결이 아직 확인되지 않았어요."


def _admin_detail(exc: BaseException) -> List[str]:
    """예상 못 한 등록 오류의 원문 한 줄(예외 이름 + 첫 줄) — 관리자에게만 싣는다. 판매자 문장에는 넣지 않고, 기록에는 늘 남는다."""
    if not _viewer_admin():
        return []
    first = (str(exc).splitlines() or [""])[0].strip()[:300]
    return [f"{type(exc).__name__}: {first}" if first else type(exc).__name__]


_RETRY_HINT = "잠시 뒤 다시 시도해 보세요. 계속되면 마켓 연결 화면에서 ‘연결 확인’을 눌러 보세요."
#: 쇼피파이가 상품 내용을 받아 주지 않았을 때 — 연결은 멀쩡하니 키를 다시 넣으라고 하지 않는다.
_SHOPIFY_PRODUCT_HINT = "상품명, 가격, 이미지가 모두 채워졌는지 확인하세요."


@dataclass
class UploadResult:
    """업로드 결과 항목 (Phase 190: external_product_id/url, error_code, hint 추가)."""

    market: str
    success: bool
    message: str
    queued: bool = False                        # 모듈 없어 큐에만 적재된 경우
    external_product_id: Optional[str] = None  # 마켓 등록 상품 ID
    external_url: Optional[str] = None         # 마켓 상품 URL
    error_code: Optional[str] = None           # 오류 코드 (token_missing, scope_insufficient 등)
    hint: Optional[str] = None                 # 즉시 행동 가이드
    # F48-c — 마켓 거부 문장 **한 줄씩**(쿠팡 `|` 분리 · errorItems[].itemAttributes[].message)
    details: List[str] = field(default_factory=list)
    action_url: str = ""                       # M1-1 — 고치러 갈 화면(마켓 연결 등)
    action_label: str = ""                     # Y7-F — 그 버튼의 글자(「상세페이지 꾸미기 →」 등). 비면 화면이 주소로 고른다
    channel_product_no: Optional[str] = None   # Y7-J — 네이버 채널 상품번호(구매자 주소·상태 조회). 원상품번호는 external_product_id
    price: Dict[str, Any] = field(default_factory=dict)   # M8-8 — 이 등록의 판매가 재료(`price_snapshot`)
    # Y11-P — 네이버 가격대별 분할 등록이면 만든 상품 전부 `[{product_id, channel_product_no, url, suffix}]`(첫 줄 = 위 번호)
    split_products: List[Dict[str, Any]] = field(default_factory=list)
    split_failures: List[str] = field(default_factory=list)
    sent: Dict[str, Any] = field(default_factory=dict)     # Y11-Q — 실제로 나간 몸통 요약(상세 줄·이미지·옵션·카테고리)
    # 자동 등록이 안 되는 마켓 — 마켓에 보낸 것이 없다. `success`는 늘 False이고, 등록·판매중 어디에도 세지 않는다.
    prepared: bool = False


#: Y7-F — 다시 눌러 볼 만한 실패(통신·일시 오류)만. 400 입력값 거부·전송 전 보류는 다시 해도 같은 답 — 「재시도」를 보이지 않는다.
RETRYABLE_CODES = frozenset({"api_error", "market_unreachable"})


@dataclass
class DispatchResult:
    """전체 디스패치 결과."""

    product_url: str
    results: List[UploadResult] = field(default_factory=list)
    total: int = 0
    succeeded: int = 0
    queued: int = 0
    failed: int = 0
    prepared: int = 0          # 「준비됨 · 아직 등록 안 됨」 — succeeded·failed 어느 쪽에도 넣지 않는다

    def to_dict(self) -> Dict[str, Any]:
        """JSON 직렬화용 딕셔너리 반환."""
        return {
            "product_url": self.product_url,
            "total": self.total,
            "succeeded": self.succeeded,
            "queued": self.queued,
            "failed": self.failed,
            # 준비만 된 마켓이 있을 때만 싣는다(등록 분기가 있는 마켓의 응답 모양은 예전 그대로).
            **({"prepared": self.prepared} if self.prepared else {}),
            "results": [
                {
                    "market": r.market,
                    "market_label": MARKET_LABELS.get(r.market) or hand_label(r.market),
                    "success": r.success,
                    "message": r.message,
                    "queued": r.queued,
                    "external_product_id": r.external_product_id,
                    "external_url": r.external_url,
                    "channel_product_no": r.channel_product_no,
                    "split_products": list(r.split_products or []),
                    "split_failures": list(r.split_failures or []),
                    "sent": dict(r.sent or {}),
                    # Y11-S: M8-8에서 채운 판매가 재료가 응답에서 빠져 등록 기록엔 늘 {}였다(팝업이 지금 마진으로 다시 계산한 원인)
                    "price": dict(r.price or {}),
                    "error_code": r.error_code,
                    "hint": r.hint,
                    "details": list(r.details or []),
                    "action_url": r.action_url or "",
                    "action_label": r.action_label or "",
                    "retryable": (not r.success and not r.queued and (r.error_code or "") in RETRYABLE_CODES),
                    **({"prepared": True} if r.prepared else {}),
                }
                for r in self.results
            ],
        }


@dataclass
class PrevalidationResult:
    """사전검증 결과."""

    market: str
    ok: bool
    error_code: Optional[str] = None
    message: str = ""
    hint: str = ""
    # F35-2: **「닿나」를 쟀는가.** None = 안 쟀다(측정 안 한 것을 통과로 읽지 않는다).
    reach_ok: Optional[bool] = None
    reach_ms: Optional[int] = None
    reach_detail: str = ""
    # F48-d — 전송 전에 잡은 사유 **한 줄씩**(쿠팡 배송·구매옵션·필수서류)
    details: List[str] = field(default_factory=list)
    # M1-1 — 셀러가 고치러 갈 화면 주소. 빈 칸 이름(env)은 화면 대신 여기(로그·관리자)에만.
    action_url: str = ""
    missing_envs: List[str] = field(default_factory=list)
    # R2 — 「막힘」이 아니라 **보류**(재료가 덜 왔다 — 보강·번역하면 풀린다). 화면이 「보류」로 말한다.
    hold: bool = False
    # X2 — 보류를 푸는 방법(pc·translate·price…) — 화면이 「번역하고 다시 검증」 같은 버튼을 고른다.
    fixes: List[str] = field(default_factory=list)
    # Y7-C — 스마트스토어 카테고리 한 줄 재료 `{id, name, source, label, candidates, why, change_url}`(naver_categories.describe).
    category: Dict[str, Any] = field(default_factory=dict)
    # Y7-F — 고칠 곳 버튼 글자(「상세페이지 꾸미기 →」 등). 비면 화면이 주소로 고른다.
    action_label: str = ""
    # Z9 — 쿠팡 대표 사진 글자 판정(OCR)이 아직 안 끝났다. 사전검증은 기다리지 않고 통과/판정하고,
    #   결과가 오면 잡이 이 마켓 줄을 다시 그린다(카드는 폴링으로 받는다). 보류 아님.
    rep_pending: bool = False
    # Y7-M — 「주의」 칩(보류 아님 · 등록 막지 않음). 예: 옵션이 조각별 개별 판매인데 상품명이 「세트」.
    cautions: List[str] = field(default_factory=list)
    # Y8 f — 쿠팡 메타에 없는 옵션 축 이름 `[{orig, label, candidate, choices}]`(「메타 속성 고르기」 재료). AI 자동수정이 하나를 고른다.
    name_picks: List[Dict[str, Any]] = field(default_factory=list)
    # Y11-P — 네이버 옵션 가격 폭이 커서 한 상품에 못 담을 때 가격대별 분할 제안 `[{skus, names, base, min, max, suffix}]`.
    #   화면은 「나눠서 등록할까요?」 한 줄 + 오너 확인 버튼(누르기 전엔 나누지 않는다).
    naver_split: List[Dict[str, Any]] = field(default_factory=list)
    # 오너 11-26 저녁 ③ — 쿠팡 보류를 카드 안에서 채울 입력칸 `[{kind: attr|attr_one|value|origin, name|names|orig, line}]`
    cp_fields: List[Dict[str, Any]] = field(default_factory=list)


#: 국내(원화·한국어) 마켓 — 옵션 값이 한국어로 옮겨져야 등록되는 곳.
_KO_OPTION_MARKETS = ("coupang", "smartstore", "elevenst")
PC_ENRICH_LINE = ("PC 고가수집기에서 보강 필요 — PC 크롬에 고가수집기를 설치한 계정만 자동으로 채워져요. "
                  "폰만 쓰면 담은 화면의 「사진 추가」·「옵션 직접 입력」으로 넣어 주세요.")


def outbound_foreign_fields(pd: Dict[str, Any]) -> List[tuple]:
    """U1 — 한국 마켓에 나갈 칸 중 한자·가나가 남은 것 `[(칸 이름, 값)]`. 상품명·상세(한국어만 규칙 적용 뒤)·검색어."""
    from src.collectors.ko_polish import has_foreign
    out: List[tuple] = []
    title = str(pd.get("coupang_name") or pd.get("title_ko") or pd.get("title") or "")
    if has_foreign(title):
        out.append(("상품명", title))
    for line in str(pd.get("description") or "").split("\n"):
        if has_foreign(line):
            out.append(("상세", line.strip()))
            break
    for t in (pd.get("keywords") or pd.get("tags") or []):
        if has_foreign(t):
            out.append(("검색어", str(t)))
            break
    return out


def unresolved_option_values(product: Dict[str, Any]) -> List[str]:
    """SKU 스펙 값 중 한국어로 못 옮긴 것(M5 카드·쿠팡 계획과 같은 해석 체인). 판정 실패면 빈 목록 — 막지 않는다."""
    try:
        from src.uploaders.coupang_options import resolve_option_value, value_ko_map
        vko = value_ko_map(product)
        ov = product.get("option_value_overrides") if isinstance(product.get("option_value_overrides"), dict) else {}
        out: List[str] = []
        for k in product.get("skus") or []:
            spec = k.get("spec") if isinstance(k, dict) else None
            for v in (spec if isinstance(spec, list) else []):
                sv = str(v)
                if sv in out:
                    continue
                _r = resolve_option_value(sv, values_ko=vko.get(sv, ""), override=ov.get(sv, ""))
                if not _r["value"] and _r.get("how") != "non_option":     # U4: 옵션 아님은 빼고 보내는 값 — 미해석 아님
                    out.append(sv)
        return out
    except Exception as exc:
        logger.warning("[사전검증] 옵션 값 해석 판정 실패(막지 않음): %s", exc)
        return []


def unresolved_why_line(pd: Dict[str, Any], values: List[str]) -> str:
    """Z 후속2(오너 2026-10-04 20:39): 「옵션 값 n개 미해석」만으론 범인을 못 찾는다 —
    **어떤 값이 왜**(번역기 응답 원문·시도 이력, 마지막 시도 시각)와 **Papago 오늘 남은 몫**을 그대로 싣는다."""
    diag = pd.get("option_translate_diag") if isinstance(pd.get("option_translate_diag"), dict) else {}
    whys = diag.get("values") if isinstance(diag.get("values"), dict) else {}
    parts = []
    # Y8(오너 2026-10-04 20:44): 번역은 됐는데 **30자 초과**로 남는 값이 있다 — 그땐 해석 체인의 사유가 진짜 이유다.
    #   번역본이 없을 때만 번역기 기록(응답 원문·시도 이력)을 붙인다.
    try:
        from src.uploaders.coupang_options import resolve_option_value, value_ko_map
        vko = value_ko_map(pd)
        ov = pd.get("option_value_overrides") if isinstance(pd.get("option_value_overrides"), dict) else {}
    except Exception:
        resolve_option_value, vko, ov = None, {}, {}
    for v in values[:3]:
        why = ""
        if resolve_option_value is not None:
            try:
                why = resolve_option_value(v, values_ko=vko.get(v, ""), override=ov.get(v, "")).get("why") or ""
            except Exception:
                why = ""
        has_ko = bool(vko.get(v)) and vko.get(v) != v           # 번역본이 실제로 있나(실패면 원문이 그대로 적혀 있다)
        tr = whys.get(v) or ("" if has_ko else "번역기 기록 없음(아직 번역기에 안 보냄)")
        if why and tr and not has_ko:
            why = f"{why} · 번역기: {tr}"
        parts.append(f"「{v[:30]}」 — {why or tr or '사유 미상'}")
    more = f" 외 {len(values) - 3}개" if len(values) > 3 else ""
    at = ""
    if diag.get("at"):
        try:
            from datetime import datetime as _dt, timedelta as _td, timezone as _tz
            at = " · 마지막 시도 " + _dt.fromisoformat(str(diag["at"])).astimezone(_tz(_td(hours=9))).strftime("%m-%d %H:%M KST")
        except Exception:
            at = ""
    try:
        from .ai.translator import papago_chars_today, papago_daily_limit
        lim = papago_daily_limit()
        used = papago_chars_today()
        pap = (f"Papago 오늘 남은 몫 {max(lim - used, 0):,}/{lim:,}자(PAPAGO_DAILY_CHAR_LIMIT)" if lim
               else f"Papago 일한도 없음(오늘 {used:,}자 씀)")
    except Exception:
        pap = "Papago 남은 몫 확인 실패"
    return " · ".join(parts) + more + at + " · " + pap


def _is_korea_market(market: str) -> bool:
    m = str(market or "").lower()
    return m in _KO_OPTION_MARKETS or m.startswith("coupang") or m.startswith("smartstore")


def plug_notice_html() -> str:
    from .notice_texts import PLUG_CN_LINES, PLUG_CN_TITLE
    import html as _h
    return ('<div class="kgp-plug-notice"><p><strong>' + _h.escape(PLUG_CN_TITLE) + "</strong></p>"
            + "".join("<p>" + _h.escape(x) + "</p>" for x in PLUG_CN_LINES) + "</div>")


def plug_notice_text() -> str:
    from .notice_texts import PLUG_CN_LINES, PLUG_CN_TITLE
    return "\n".join((PLUG_CN_TITLE,) + tuple(PLUG_CN_LINES))


def korea_voltage_filter(payload: Dict[str, Any], market: str) -> Dict[str, Any]:
    """Y8 전압·플러그(오너 2026-10-05) — **국내 마켓**(쿠팡 고가네·우주대행·스스·11번가)만: 판매 제외 SKU(110V·플러그 G/A/I)를
    빼고, 남은 등록 SKU에 220V+중국 플러그가 있으면 상세 **맨 위**(첫 이미지·이미지 번역 결과물보다 위)에 플러그 안내 +
    표준 구매대행 고지(이미 있으면 다시 넣지 않음). 상품명·옵션명엔 아무것도 붙이지 않는다. 저장값은 그대로."""
    if not _is_korea_market(market):
        return payload
    try:
        from src.collectors import voltage_plug as _vp
        from .notice_texts import PURCHASE_AGENT_NOTICE
        out = _vp.drop_excluded(payload)
        if _vp.plug_notice_needed(out.get("skus")):
            import html as _h
            for key in ("description_html", "description"):
                cur = str(out.get(key) or "")
                if key == "description_html" and not cur.strip():
                    continue
                if key == "description_html":
                    head = plug_notice_html()
                    if PURCHASE_AGENT_NOTICE not in cur:
                        head += '<p class="kgp-agent-notice">' + _h.escape(PURCHASE_AGENT_NOTICE) + "</p>"
                    out[key] = head + cur
                else:
                    head = plug_notice_text()
                    if PURCHASE_AGENT_NOTICE not in cur:
                        head += "\n" + PURCHASE_AGENT_NOTICE
                    out[key] = head + ("\n\n" + cur if cur.strip() else "")
            out["plug_notice"] = True
        return out
    except Exception as exc:                                    # noqa: BLE001 — 필터 실패가 등록을 막지 않는다(보류 판정은 따로)
        logger.warning("[등록] 전압·플러그 필터 실패(그대로): %s", exc)
        return payload


def korea_kc_notice(payload: Dict[str, Any], market: str) -> Dict[str, Any]:
    """Y10-B(오너 2026-10-13) — 리스크 게이트 「주의: KC 고지문 넣음」(전기용품·전파·어린이제품) 상품은 **국내 마켓** 본문 맨 위에
    구매대행 KC 고지(`PURCHASE_AGENT_NOTICE`, 기존 문장) + 전기용품이면 전압 안내. 이미 있으면 다시 넣지 않는다
    (220V+중국 플러그 SKU면 `korea_voltage_filter`가 플러그 안내 + KC 고지를 먼저 붙였다 — 전압 안내는 그때 생략).
    무엇을 넣을지는 사전검증·등록이 몸통에 실은 `kc_notice_kinds`(사진 속 글자까지 본 검사) — 없으면 몸통 글자로 다시 잰다."""
    if not _is_korea_market(market):
        return payload
    try:
        kinds = payload.get("kc_notice_kinds")
        if kinds is None:
            from src.services import risk_gate as _rg
            kinds = _rg.notice_kinds(_rg.scan(payload))
        if not kinds:
            return payload
        import html as _h
        from .notice_texts import PURCHASE_AGENT_NOTICE, VOLTAGE_LINES, VOLTAGE_TITLE
        out = dict(payload)
        volt = bool(kinds.get("voltage")) and not out.get("plug_notice")
        for key in ("description_html", "description"):
            cur = str(out.get(key) or "")
            if key == "description_html" and not cur.strip():
                continue
            if key == "description_html":
                head = "" if PURCHASE_AGENT_NOTICE in cur else '<p class="kgp-agent-notice">' + _h.escape(PURCHASE_AGENT_NOTICE) + "</p>"
                if volt and VOLTAGE_TITLE not in cur:
                    head += ('<div class="kgp-voltage-notice"><p><strong>' + _h.escape(VOLTAGE_TITLE) + "</strong></p>"
                             + "".join("<p>" + _h.escape(x) + "</p>" for x in VOLTAGE_LINES) + "</div>")
                out[key] = head + cur
            else:
                parts = [] if PURCHASE_AGENT_NOTICE in cur else [PURCHASE_AGENT_NOTICE]
                if volt and VOLTAGE_TITLE not in cur:
                    parts.append("\n".join((VOLTAGE_TITLE,) + tuple(VOLTAGE_LINES)))
                if parts:
                    out[key] = "\n".join(parts) + ("\n\n" + cur if cur.strip() else "")
        out["kc_notice"] = {"kc": list(kinds.get("kc") or []), "voltage": volt}
        return out
    except Exception as exc:                                    # noqa: BLE001 — 고지 실패가 등록을 막지 않는다(사유는 로그)
        logger.warning("[등록] KC 고지 넣기 실패(그대로): %s", exc)
        return payload


def head_note(payload: Dict[str, Any], market: str) -> Dict[str, Any]:
    """Y14(오너 2026-10-21 SPORTLINK 「상세 첫 줄 고정 ※ 충전기·케이블 미포함 — 스탠드만 포함」) — 오너가 정한 상품별 첫 줄
    (`detail_head_note`)을 **국내 마켓 설명 맨 위**에. 네이버는 설명 칸이 아니라 본문 조립(`naver_detail.build`)이 맨 위에 싣는다 —
    설명 칸에 넣으면 그 한 줄이 셀러 글로 읽혀 AI 초안을 막는다. 이미 있으면 다시 넣지 않는다."""
    note = str((payload or {}).get("detail_head_note") or "").strip()
    if not note or not _is_korea_market(market) or str(market).startswith("smartstore"):
        return payload
    import html as _h
    out = dict(payload)
    for key in ("description_html", "description"):
        cur = str(out.get(key) or "")
        if note in cur or (key == "description_html" and not cur.strip()):
            continue
        out[key] = ('<p class="kgp-head-note"><strong>' + _h.escape(note) + "</strong></p>" + cur) if key == "description_html" \
            else note + ("\n\n" + cur if cur.strip() else "")
    return out


#: 네이버 문서 상한(판매가·옵션가 모두 ≤ 999,999,990). 옵션가의 「판매가 대비 %」 범위는 문서에서 확인하지 못해 재지 않는다.
NAVER_PRICE_MAX = 999_999_990


def price_parts_for(pd: Dict[str, Any], market: str) -> Dict[str, Any]:
    """M8-8 — 이 마켓 판매가의 구성(`price.sell_price_parts`) — 등록과 **같은 입력**: 가장 싼 SKU 원가(조합형이면
    판매가 = 가장 싼 조합) · `sell_fx_rates`(실시간 우선) · 배송비 엔진 · 마켓 수수료 · `target_margin_pct`."""
    from src.price import sell_price_parts, sell_fx_rates, target_margin_pct
    costs = []
    for k in pd.get("skus") or []:
        try:
            if isinstance(k, dict) and float(k.get("price") or 0) > 0:
                costs.append((float(k["price"]), str(k.get("currency") or pd.get("currency") or "").upper()))
        except (TypeError, ValueError):
            continue
    if not costs:
        try:
            costs = [(float(pd.get("price_original") or pd.get("price")), str(pd.get("currency") or "").upper())]
        except (TypeError, ValueError):
            return {"line": "원가를 읽지 못해 판매가 구성을 낼 수 없어요"}
    cost, cur = min(costs)
    rates, info = sell_fx_rates()
    parts = sell_price_parts(cost, cur, str(market).split(":")[0], target_margin_pct(pd), fx_rates=rates, registration=True,
                             shipping_fee=UploadDispatcher._engine_shipping_fee({**pd, "price_original": cost, "currency": cur}))
    fx = info.get(cur) or {}
    parts["fx_label"] = str(fx.get("label") or "")
    parts["fx_updated_at"] = str(fx.get("updated_at") or "")
    parts["line"] = ("가장 싼 옵션 기준 — " if len(costs) > 1 else "") + parts["line"]
    return parts


def price_snapshot(pd: Dict[str, Any], market: str) -> Dict[str, Any]:
    """M8-8 — 등록 기록에 남길 판매가 재료 한 벌(작게)."""
    p = price_parts_for(pd, market)
    from datetime import datetime as _dt, timezone as _tz
    return {k: p.get(k) for k in ("sell_krw", "margin_pct", "commission_pct", "card_pct", "ad_budget_pct",
                                  "total_fee_pct", "fx", "fx_label", "fx_updated_at",
                                  "cost_krw", "landed_krw", "domestic_krw", "shipping_krw", "line")} | {
        "at": _dt.now(_tz.utc).isoformat()}


def detail_auto_note(pd: Dict[str, Any]) -> Dict[str, str]:
    """상세 자동 초안으로 나가는가 → `{line, url, label}`, 아니면 {}(셀러 텍스트·꾸미기 블록이 있으면 초안을 쓰지 않는다)."""
    from src.uploaders import naver_detail as _nd
    a = _nd.auto_of(pd)
    if not a or _nd._text_of(pd) or render_detail_blocks_html(pd.get("detail_blocks"), "smartstore"):
        return {}
    iid = str(pd.get("item_id") or "")
    if a.get("provider") in ("openai", "anthropic"):
        line = "상세 자동 생성(AI) — 확인(바꾸기)"
    elif a.get("draft_status") == "anthropic_error":
        # Y8: Anthropic만 있고 실패 — 그 사유(저장된 한 줄)
        line = f"AI 초안 대신 기본 문장을 썼어요 — {a.get('draft_error') or 'Anthropic 호출 실패'} — 확인(바꾸기)"
    elif a.get("draft_status") == "openai_error":
        # Y7-K(오너 2026-10-10): 왜 AI 글이 아닌지 사람 말로 — 영문 원문은 관리자 로그에만
        from src.seller_console.ai.translator import DRAFT_FALLBACK_REASON
        code = str(a.get("draft_code") or "")
        if not code:                                      # Y7-J 때 저장한 초안(코드 없음) — 남긴 응답 원문에서 읽는다
            raw = (str(a.get("draft_error") or "") + " " + str((a.get("ai_call") or {}).get("response_head") or "")).lower()
            code = "quota" if ("insufficient_quota" in raw or "credit_balance_exhausted" in raw or "no credits" in raw) else ""
        why = DRAFT_FALLBACK_REASON.get(code, "AI 호출 실패")
        if a.get("draft_code_anthropic"):                 # Y8: Anthropic이 먼저 실패한 뒤 OpenAI도 실패 — 둘 다
            from src.seller_console.ai.translator import draft_user_line
            why = draft_user_line(a["draft_code_anthropic"], provider="anthropic") + " · " + why
        line = f"AI 초안 대신 기본 문장을 썼어요 — {why} — 확인(바꾸기)"
    else:
        line = "상세 자동 생성(확인된 정보로 정리) — 확인(바꾸기)"
    return {"line": line,
            "url": f"/seller/collect/preview/{iid}?tab=detail" if iid else "", "label": "확인(바꾸기)"}


def naver_detail_verdict(pd: Dict[str, Any], market: str = "smartstore") -> Dict[str, Any]:
    """Y7-G — 네이버 상세 본문 판정. **등록과 같은 본문·같은 업로더·같은 함수**(`naver_detail.judge`).

    본문은 등록 페이로드 조립(`_payload_for_market` — 셀러 블록·셀러 카드 정제·네이버 본문·플러그 고지) 그대로.
    상세 이미지는 실제로 네이버 CDN에 올려 본다(결과는 캐시 — 등록이 다시 올리지 않는다).
    업로더를 못 만들면(자격 없음 — 앞 단계가 이미 막는다) 올리지 않고 그대로 잰다.
    반환 `{html, ok, dropped, kept, cached}`.
    """
    from src.uploaders import naver_detail as _nd
    payload, _ = UploadDispatcher._payload_for_market(dict(pd or {}), market)
    up = None
    try:
        from src.channel_sync.smartstore_uploader import make_uploader
        up = make_uploader()
    except Exception as exc:                                     # noqa: BLE001
        logger.info("[사전검증] 네이버 업로더 못 만듦(상세 이미지는 올리지 않고 잼): %s", exc)
    return _nd.judge(payload.get("description_html") or "", up,
                     str(payload.get("sku") or payload.get("vendor_sku") or pd.get("item_id") or ""))


#: Y7-H — 다른 보류가 이미 맡는 칸(같은 말을 두 번 하지 않는다): 상세 본문·대표 이미지·판매가·카테고리·상품명.
_NAVER_COVERED = ("originProduct.detailContent", "originProduct.images.representativeImage.url", "originProduct.salePrice",
                  "originProduct.leafCategoryId", "originProduct.name")


def naver_payload_holds(pd: Dict[str, Any], iid: str = "", market: str = "smartstore") -> List[Dict[str, str]]:
    """Y7-H(오너 2026-10-09) — 등록 페이로드를 **등록과 같은 조립**으로 만들어 필수 칸 전수 표(`naver_required`)로 잰다.

    빈 칸은 이미 기본값으로 채워진 뒤다 — 여기 걸리는 건 **채울 수 없는 칸**(A/S 연락처 미설정, 50자 이내 이름 없음 등)뿐.
    사유코드 `naver_required_<칸>`. 업로더를 못 만들면(자격 없음 — 앞 단계가 막는다) 건너뛴다.
    """
    try:
        from src.channel_sync.smartstore_uploader import make_uploader
        from src.channel_sync._channel_bridge import to_collected
        from src.uploaders import naver_required as _nr
        payload, _ = UploadDispatcher._payload_for_market(dict(pd or {}), market)
        up = make_uploader()
        prepared = up.prepare_product(to_collected(payload))
        body = up._build_product_payload({**prepared, "_option_plan": {}})
        miss = _nr.missing(body, skip=_NAVER_COVERED)
        from src.uploaders import naver_kc as _kc
        _kch = _kc.hold(body, getattr(up, "last_kc_required", None))   # Y13-G 1: KC 대상인데 특례 칸이 비면 보류
    except Exception as exc:                                     # noqa: BLE001 — 판정 못 하면 막지 않는다(등록이 같은 조립)
        logger.info("[사전검증] 네이버 필수 칸 표 건너뜀: %s", exc)
        return []
    out = []
    if _kch:
        out.append({"short": "네이버 KC 인증", "fix": "naver_kc", "code": _kch["code"], "line": _kch["line"]})
    _fields = {m["field"] for m in miss}
    for m in miss:
        f = m["field"]
        if f == "afterServiceDirector" and "afterServiceTelephoneNumber" in _fields:
            continue                                             # 같은 A/S 연락처 — 한 줄만
        if f in ("returnAddressId",) and "shippingAddressId" in _fields:
            continue                                             # 같은 주소록 — 한 줄만
        if f in ("itemName", "modelName"):
            url, label = (f"/seller/collect/preview/{iid}" if iid else ""), "쿠팡 상품명 50자 이내로 →"
            why = "품명·모델명은 50자 이내여야 해요 — 쿠팡용 짧은 상품명이 50자를 넘거나 비어 있어요(자르지 않아요)"
        elif f in ("shippingAddressId", "returnAddressId"):
            url, label = "/seller/markets/connect/smartstore", "주소 불러오기 →"
            why = "출고지·반품지 주소 ID가 비어 있어요 — 스마트스토어 연동 화면에서 주소록을 불러와 주세요"
            from .market_credentials import isolation_active as _iso_on
            if _iso_on():                                        # 남의 셀러: 그 화면엔 「불러오기」가 없고 번호 칸이 있다 — 있는 것만 말한다
                label = "주소록 번호 넣기 →"
                why = "출고지·반품지 주소록 번호가 비어 있어요 — 스마트스토어 연동 화면의 계정 설정에서 넣어 주세요"
        elif f in ("afterServiceDirector", "afterServiceTelephoneNumber"):
            # Y7-L: 연동 화면의 「A/S 전화번호」 칸으로 바로(예전엔 그 화면에 칸이 없었다)
            url, label = "/seller/markets/connect/smartstore#naver-as", "A/S 연락처 넣기 →"
            why = "A/S 전화번호가 비어 있어요 — 스마트스토어 연동 화면 「A/S 전화번호」 칸에 넣어 주세요"
        else:
            url, label = "/seller/settings/naver-notice", "고시 기본값 →"
            why = "기본값이 비어 있어요 — 네이버 상품정보제공고시 설정에서 채워 주세요"
        out.append({"short": f"네이버 필수 칸: {m['label']}", "fix": "naver_required", "code": f"naver_required_{f}",
                    "line": f"네이버 필수 칸 「{m['label']}」 — {why}", "action_url": url, "action_label": label})
    return out


def naver_required_holds(pd: Dict[str, Any]) -> List[Dict[str, str]]:
    """Y7-F — 네이버 필수 칸을 **보내기 전에** 잰다. `[{short, line, fix, code, action_url, action_label}]`.

    상세 본문: 셀러가 꾸민 블록도, 상세 이미지도, 상세 설명 텍스트도 없으면 `naver_required_detailContent`(fix `detail_blank`).
    옵션가: 조합형으로 보낼 때 판매가·조합 추가금이 문서 상한(999,999,990)을 넘으면 `naver_required_optionPrice`.
    (대표 이미지·판매가 0은 위 공통 보류에 같은 사유코드로 붙는다.)
    """
    out: List[Dict[str, str]] = []
    from src.uploaders import naver_invalid as _ni
    from src.utils import rss as _rss
    iid = str(pd.get("item_id") or "")
    _rss.guard("detail_judge")
    with _rss.span("detail_judge") as _sp:                                   # Z10: 사진 받기·CDN 올리기 포함
        v = naver_detail_verdict(pd)
        _sp.update(kept=v.get("kept"), cached=v.get("cached"), dropped=len(v.get("dropped") or []))
    if not v["ok"]:
        r = _ni.row("originProduct.detailContent", "", iid)
        why = "상세 이미지도 상세 설명도 없어요(네이버는 빈 본문을 받지 않아요)"
        if v["dropped"]:
            # Y7-G: 이미지는 있었는데 네이버 CDN에 못 올린 것 — 사유를 그대로(등록도 같은 이유로 뺀다)
            why = (f"상세 이미지 {len(v['dropped'])}장을 네이버에 못 올렸고 상세 설명이 없어요 — "
                   + str(v["dropped"][0].get("reason") or "")[:120])
        out.append({"short": "상세 본문 비어 있음", "fix": "detail_blank", "code": "naver_required_detailContent",
                    "line": r["line"] + " — " + why,
                    "action_url": r["action_url"], "action_label": r["action_label"]})
    with _rss.span("notice"):                                                # 고시·필수 칸(등록과 같은 조립)
        out += naver_payload_holds(pd, iid)
    op = naver_option_plan(pd)
    from src.uploaders import naver_options as _no
    try:
        _sp = [int(float(k.get("sell_price_krw") or 0)) for k in (pd.get("_naver_priced_skus") or [])]
    except (ValueError, TypeError, OverflowError):
        _sp = []  # 잘못된 값은 등록과 같은 옵션별 검사에서 사유를 표시한다.
    if _sp and max(_sp) > NAVER_PRICE_MAX:
        # 문서 상한(판매가·옵션가 ≤ 999,999,990) — 기준가를 옮기거나 나눠도 그 옵션은 못 보낸다
        out.append({"short": "옵션가 범위", "fix": "price", "code": "naver_required_optionPrice",
                    "line": f"네이버 판매가·옵션가는 {NAVER_PRICE_MAX:,}원까지예요 — 넘는 옵션 "
                            f"{sum(1 for x in _sp if x > NAVER_PRICE_MAX)}개(가격 탭에서 확인)"})
    elif op.get("mode") == "hold" and op.get("reason_code") == _no.REASON_NAME_LEN:
        # Y11-P: 실측 400 「optionName1 25자 초과」 — 등록 전에 막는다(AI 자동수정이 축약 → 다시 검증)
        out.append({"short": f"옵션값 {_no.OPTION_NAME_MAX}자 초과", "fix": "option_short", "code": _no.REASON_NAME_LEN,
                    "line": op["why"], "long_names": list(op.get("long_names") or [])})
    elif op.get("mode") == "hold" and op.get("reason_code") == _no.REASON_SPLIT and not _no.split_approved(pd, op):
        # Y11-P: 판매가를 어디에 둬도 옵션가가 ±50% 밖 — 가격대별로 나눠 등록할지 **오너가 한 줄로 고른다**
        out.append({"short": "옵션 가격 폭", "fix": "naver_split", "code": _no.REASON_SPLIT,
                    "line": op["why"], "split": list(op.get("split") or [])})
    elif op.get("mode") == "combo":
        lo, hi = op.get("price_range") or _no.price_range(int(op.get("sale_price") or 0))
        bad = [c for c in (op.get("option_info") or {}).get("optionCombinations") or []
               if not (lo <= int(c.get("price") or 0) <= hi)]
        if bad or int(op.get("sale_price") or 0) > NAVER_PRICE_MAX:
            out.append({"short": "옵션가 범위", "fix": "price", "code": "naver_required_optionPrice",
                        "line": f"네이버 옵션가는 판매가 {int(op.get('sale_price') or 0):,}원 기준 {lo:,} ~ {hi:,}원이에요 — "
                                f"범위를 넘는 조합 {len(bad)}개(가격 탭에서 확인)"})
    return out


def naver_option_plan(pd: Dict[str, Any]) -> Dict[str, Any]:
    """Y11-P — 사전검증이 **등록과 같은 재료**로 잰 네이버 조합형 계획. 예전엔 SKU별 판매가(`sell_price_krw`) 없이 재서
    계획이 「판매가 못 냄」 보류로 빠지고 옵션가·옵션값 검사를 건너뛰었다(VRSUK: 사전검증 통과 → 등록 400).
    결과는 `pd["_naver_option_plan"]`에 둔다(같은 사전검증 안 카드 줄이 다시 계산하지 않게)."""
    if isinstance(pd.get("_naver_option_plan"), dict):
        return pd["_naver_option_plan"]
    from src.utils import rss as _rss
    try:
        from src.uploaders.naver_options import plan as _plan
        from src.channel_sync.coupang_uploader import with_sku_prices as _wsp
        with _rss.span("option_build", skus=len(pd.get("skus") or [])):
            priced = _wsp(pd, market="smartstore")
            pd["_naver_priced_skus"] = list(priced.get("skus") or [])
            op = _plan(priced)
    except Exception as exc:                                     # noqa: BLE001 — 계획 실패는 등록이 같은 함수로 다시 잰다
        logger.warning("[사전검증] 네이버 옵션 계획 실패: %s", exc)
        op = {}
    pd["_naver_option_plan"] = op
    return op


def readiness_message(holds: List[Dict[str, str]]) -> str:
    """「사전검증 — 보류: 이미지 0장·판매가 없음 → PC 확장에서 보강 후」 — 무엇이 모자라고 어디서 채우는지 한 줄."""
    if any(h["fix"] in ("block", "risk_block") for h in holds):
        return "사전검증 — 보류: " + next(h["short"] for h in holds if h["fix"] in ("block", "risk_block"))
    what = "·".join(h["short"] for h in holds)
    fixes = []
    if any(h["fix"] == "pc" for h in holds):
        fixes.append("PC 고가수집기에서 보강")
    if any(h["fix"] == "translate" for h in holds):
        fixes.append("편집 화면에서 옵션 값 번역")
    if any(h["fix"] == "trademark" for h in holds):
        fixes.append("상표를 뺀 상품으로 다시 확인")
    if any(h["fix"] == "price" for h in holds):
        fixes.append("편집 화면에서 판매가 직접 입력")
    if any(h["fix"] == "ship_ratio" for h in holds):
        fixes.append("원가·크기를 확인하거나 「그래도 등록」")
    if any(h["fix"] == "ship_dims" for h in holds):
        fixes.append("「무게·크기 직접 넣기」에 가로·세로·높이를 넣은")                 # Y13-C 3
    if any(h["fix"] == "naver_category" for h in holds):
        fixes.append("후보 카테고리를 누르거나 「카테고리 지정 →」에서 고르기"
                     if any(h.get("candidates") for h in holds) else "「카테고리 지정 →」에서 네이버 카테고리 고르기")
    if any(h["fix"] == "rep_image" for h in holds):
        fixes.append("「쿠팡 노출」 탭에서 대표 사진을 바꾸거나 「그래도 등록」")
    if any(h["fix"] == "voltage" for h in holds):
        fixes.append("전압·플러그를 확인하거나 「그래도 등록」")
    if any(h["fix"] == "lead_time" for h in holds):
        fixes.append("선주문을 확인하고 「선주문 그래도 등록」")
    if any(h["fix"] == "option_short" for h in holds):
        # Y13-C 2: 축약은 사전검증이 그 자리에서 AI에 묻는다(기다릴 것 없음) — 그래도 남은 값은 검사에서 버린 것 → 손으로
        fixes.append("AI 축약이 검사에서 떨어진 값을 옵션 탭에서 25자 안으로 줄인")     # Y11-P
    if any(h["fix"] == "naver_split" for h in holds):
        fixes.append("「가격대별로 나눠 등록」을 누른")                                 # Y11-P
    if any(h["fix"] == "detail_blank" for h in holds):
        fixes.append("「상세페이지 꾸미기」에서 상세 설명이나 상세 이미지를 채운")     # Y7-F
    if any(h["fix"] in ("risk", "risk_block") for h in holds):
        fixes.append("위험 블록에서 「빼고 등록」·「그래도 등록」·「등록 안 함」 중 고른")   # Y10
    if any(h["fix"] == "risk_wait" for h in holds):
        fixes.append("사진 속 글자 읽기가 끝난")
    if not fixes:                                         # 모르는 보류 종류 — 「→ 후」처럼 빈 조치를 쓰지 않는다
        return f"사전검증 — 보류: {what}"
    return f"사전검증 — 보류: {what} → {' · '.join(fixes)} 후"


def readiness_hint(holds: List[Dict[str, str]]) -> str:
    out = []
    if any(h["fix"] == "pc" for h in holds):
        out.append(PC_ENRICH_LINE)
    if any(h["short"] == "판매가 없음" for h in holds):
        out.append("외화 원가는 편집 화면 ‘원화로 환산’ 버튼으로 원화 판매가를 채울 수도 있어요.")
    if any(h["fix"] == "translate" for h in holds):
        out.append("편집 화면의 「한국어 번역」을 누르거나 값을 직접 넣어 주세요.")
    if any(h["fix"] == "naver_category" for h in holds):
        out.append("네이버 카테고리는 등록 뒤 바꿀 수 없어요 — 리프(맨 아래 분류)로 골라 주세요.")
    return " ".join(out)


def lines_message(prefix: str, lines: List[str]) -> str:
    """사유 한 줄 요약. 한 줄이면 그 문장을, 여러 줄이면 **건수만** 적는다.

    여러 줄일 때 첫 줄을 요약에 넣으면 바로 아래 목록(`details`)과 같은 문장이 두 번 보인다
    (F48 캡처 자기비평). 문장 자체는 `details`에 그대로 있고, 화면은 두 줄 이상일 때만 목록을 편다.
    """
    lines = [str(x) for x in (lines or []) if str(x or "").strip()]
    if len(lines) == 1:
        return f"{prefix} — {lines[0]}"
    return f"{prefix} — 사유 {len(lines)}건(아래)"


# F35-2: 사전검증에서 **도달성만** 재는 자리들. 자격은 보내지 않는다 — 「닿나」만 묻는다.
#   쿠팡·스마트스토어는 IP 화이트리스트라 릴레이를 타고, 무자격 GET이 의미가 없어 제외한다
#   (그 둘의 도달성은 릴레이 상태가 답이다).
_REACH_TIMEOUT_SEC = 5


def market_reach(market: str) -> Dict[str, Any]:
    """가벼운 GET 1회로 「닿나」만 잰다 — `{ok, ms, detail}`. 못 재면 `ok=None` (F35-2).

    ## 왜 이게 필요했나 (오너 실측 2026-09-19)

    멀티샵(WooCommerce) 사전검증이 **「통과」**였는데, 같은 시각 그 사이트는
    **45초 동안 0바이트**였다(Bluehost PHP 전면 정지). 사전검증이 잰 것은
    **자격이 입력돼 있나**였지 **사이트가 살아 있나**가 아니었다.

    > ★ **「키가 있다」는 「닿는다」가 아니다.** 등록 직전에 한 번은 실제로 두드려 봐야
    > 「통과」가 거짓말이 아니게 된다.

    어떤 HTTP 응답이든 **도달**로 본다(401·403·404도 서버가 살아 있다는 뜻이다).
    연결 실패·타임아웃만 **도달 불가**다. 재시도는 하지 않는다 — 사전검증은 사람이
    기다리는 화면이고, 여기서 백오프를 돌면 5초 예산이 30초가 된다.
    """
    import time as _time

    url = ""
    if market == "woocommerce":
        base = (os.getenv("WC_URL") or os.getenv("WOO_BASE_URL") or "").strip().rstrip("/")
        if base and not base.startswith("http"):
            base = "https://" + base
        url = f"{base}/wp-json/" if base else ""
    elif market == "elevenst":
        url = "https://api.11st.co.kr/rest"
    elif market == "shopify":
        shop = (os.getenv("SHOPIFY_SHOP") or "").strip().rstrip("/")
        if shop and not shop.startswith("http"):
            shop = "https://" + shop
        url = shop
    if not url:
        return {"ok": None, "ms": None, "detail": "주소가 없어 도달을 재지 못했습니다"}

    try:
        from src.market_throttle import pace
        pace(market)                              # 페이싱은 지키되 재시도는 하지 않는다
    except Exception:                             # noqa: BLE001 — 페이싱 실패가 검증을 막지 않는다
        pass
    started = _time.monotonic()
    try:
        import requests
        resp = requests.get(url, timeout=_REACH_TIMEOUT_SEC,
                            headers={"User-Agent": "gogabridj-reachcheck/1.0",
                                     "Accept": "*/*"})
        ms = int((_time.monotonic() - started) * 1000)
        return {"ok": True, "ms": ms, "detail": f"HTTP {resp.status_code}"}
    except Exception as exc:                      # noqa: BLE001 — 사유 종류를 그대로 싣는다
        ms = int((_time.monotonic() - started) * 1000)
        from src.utils.network_failure import failure_kind
        # Only fixed labels: exception strings can contain proxy passwords/URLs.
        logger.warning("[market-reach] market=%s reason=%s elapsed_ms=%d",
                       market, failure_kind(exc), ms)
        return {"ok": False, "ms": ms, "detail": f"{type(exc).__name__}"}


# ---------------------------------------------------------------------------
# 인메모리 큐 (모듈 미존재 시 폴백)
# ---------------------------------------------------------------------------
_pending_queue: List[Dict[str, Any]] = []


class UploadDispatcher:
    """마켓 업로드 디스패처.

    선택된 마켓 목록으로 ProductDraft를 업로드.
    각 마켓 업로더 모듈은 graceful import로 로드.
    모듈이 없으면 큐에 적재만 수행.
    Phase 190: prevalidate() 추가 — 토큰/필수필드/이미지 사전검증.
    """

    def prevalidate(
        self,
        product_data: Dict[str, Any],
        markets: List[str],
    ) -> List[PrevalidationResult]:
        """마켓별 업로드 사전검증 (토큰/권한/필수필드/이미지 접근성).

        Returns:
            PrevalidationResult 목록 (마켓당 1개)
        """
        results = []
        # Y11-P: 마켓에 나갈 글자는 등록 빌더와 같은 함수로(이미 지난 재료면 그대로 — 같은 값이 나온다)
        try:
            product_data = apply_outbound_text(product_data)
        except Exception as exc:                                     # noqa: BLE001
            logger.warning("[사전검증] 나갈 글자 정리 실패(원래 값): %s", exc)
        product_data = apply_outbound_options(product_data)           # Y13-A: 나갈 옵션도 등록과 같은 함수로
        for market in markets:
            _hand = hand_market(market)
            if _hand is not None:
                # 자동 등록이 안 되는 마켓 — 「통과」라고 하지 않는다(등록될 것처럼 읽힌다). 준비까지만 된다고 말한다.
                results.append(PrevalidationResult(
                    market=market, ok=False, hold=True, error_code="manual_only",
                    message=f"{_hand.label}은(는) 아직 자동 등록이 안 돼요 — 준비까지만 하고, 마켓에는 직접 올려요.",
                    hint=_hand.why, action_url=hand_page_url(_hand.id), action_label="직접 올리는 방법 보기"))
                continue
            base, ctx = _for_market(market)
            if base != market and market not in ACCOUNT_MARKET_CODES:
                base, ctx = market, _for_market("")[1]          # 모르는 계정 → 아래에서 「지원하지 않는 마켓」
            # Z7(오너 2026-10-08 OOM): 단계마다 RSS 한 줄 — 다음에 512MB를 넘기면 어느 단계인지 로그가 말한다.
            from src.utils import rss as _rss
            _rss.log("prevalidate_start", market=market)
            with ctx:
                r = self._prevalidate_market(product_data, base)
                if r.ok:
                    r = self._price_precheck(product_data, base) or r
                if r.error_code == "token_missing" and base in ("coupang", "smartstore"):
                    # 순찰 95: 「키를 넣어 주세요」 벽 — 가족·관리자가 목록에 없는 로그인으로 들어온 경우 무엇을 오너에게 줄지
                    #   한 줄. 오너와 함께 쓰는 마켓(쿠팡·스마트스토어) 줄에만 — 마켓 다섯 줄에 같은 말을 되풀이하지 않는다.
                    try:
                        from .market_pick import owner_contact_hint
                        from .smartstore_routing import _viewer_is_admin
                        # 일반 셀러에겐 할 일이 아닌 말이다 — 관리자 로그인인데 공유 목록에 없는 때만 보인다
                        _och = owner_contact_hint() if _viewer_is_admin() else ""
                        if _och:
                            r.hint = (str(r.hint or "").rstrip(" .") + " · " + _och) if r.hint else _och
                    except Exception as exc:                     # noqa: BLE001
                        logger.debug("[사전검증] 계정 번호 안내 실패: %s", exc)
                if base == "smartstore" and r.error_code not in ("smartstore_token_failed", "unsupported_market"):
                    # Y7-C: 통과든 보류든 「카테고리 자동: … (바꾸기)」/후보 칩을 카드가 그릴 재료(등록과 같은 판정 pick).
                    try:
                        from src.uploaders.naver_categories import describe as _cat_describe
                        r.category = _cat_describe(product_data)
                    except Exception as exc:                     # noqa: BLE001 — 한 줄 재료라 검증을 막지 않는다
                        logger.warning("[사전검증] 네이버 카테고리 한 줄 실패: %s", exc)
                    # Y7-G: 셀러 상세 설명이 없어 사전검증이 만든 자동 초안으로 나간다 — 카드에 「확인(바꾸기)」 한 줄.
                    if r.ok:
                        _note = detail_auto_note(product_data)
                        if _note and not r.action_url:
                            # 한 줄 = 그 줄이 곧 「확인(바꾸기)」 링크(편집 화면 상세 탭)
                            r.action_url, r.action_label = _note["url"], _note["line"]
                        elif _note:
                            r.details = list(r.details or []) + [_note["line"]]
            # Y7-N(오너 2026-10-10): 상세설명이 가게 UI 글자라 버렸으면 카드에 사유 한 줄(보류 아님 — 자동 초안이 채운다)
            try:
                from src.uploaders.detail_ui_junk import note as _ui_note
                _un = _ui_note(product_data)
                if _un and _un not in (r.details or []):
                    r.details = list(r.details or []) + [_un]
            except Exception as exc:                             # noqa: BLE001 — 안내 한 줄이라 검증을 막지 않는다
                logger.warning("[사전검증] 상세 UI 글자 안내 줄 실패: %s", exc)
            # Y11-P: 네이버 판매가 기준을 옵션가 범위(±50%)에 맞춰 옮겼으면 한 줄 · 상품명 100자 넘으면 「주의」(뒤를 잘라 보낸다)
            if base == "smartstore":
                try:
                    from src.uploaders import naver_options as _nopt
                    _op = product_data.get("_naver_option_plan") or {}
                    _bn = _nopt.base_note(_op)
                    if _nopt.split_approved(product_data, _op):
                        _bn = (f"가격대별 {len(_op.get('split') or [])}개 상품으로 나눠 등록해요(오너 확인) — "
                               + " · ".join(f"{_nopt.suffix_label(g.get('suffix') or '')} 옵션 {len(g.get('names') or [])}개"
                                            for g in _op.get("split") or []))
                    if _bn and _bn not in (r.details or []):
                        r.details = list(r.details or []) + [_bn]
                    if r.ok and _op.get("mode") == "combo":
                        r.details = list(r.details or []) + _nopt.combo_price_lines(_op)
                    _tt = str(product_data.get("title_ko") or product_data.get("title") or "").strip()
                    if len(_tt) > _nopt.TITLE_MAX:
                        _tc = (f"상품명 {len(_tt)}자 — 네이버는 {_nopt.TITLE_MAX}자까지라 뒤를 잘라 보내요"
                               f"(「…{_tt[_nopt.TITLE_MAX - 8:_nopt.TITLE_MAX]}」까지)")
                        if _tc not in (r.cautions or []):
                            r.cautions = list(r.cautions or []) + [_tc]
                except Exception as exc:                         # noqa: BLE001
                    logger.warning("[사전검증] 네이버 판매가 기준 줄 실패: %s", exc)
            # Y11P-2(오너 결정 2026-10-15): 못 옮긴 줄에 규격 키가 있으면 쿠팡은 빼지 않고 보류 + 「다시 번역」
            try:
                if base == "coupang":
                    from src.uploaders.detail_translate import spec_hold_line as _shl, SPEC_HOLD_CODE as _SHC
                    _sh = _shl(product_data)
                    if _sh:
                        if r.ok:
                            r = PrevalidationResult(market=market, ok=False, hold=True, error_code=_SHC,
                                                    message="사전검증 — 보류: 상세 규격 번역 실패 → 「다시 번역」 후",
                                                    details=[_sh], fixes=["retranslate"], cautions=list(r.cautions or []),
                                                    category=dict(r.category or {}))
                        else:
                            r.details = list(r.details or []) + [_sh]
                            r.fixes = list(dict.fromkeys(list(r.fixes or []) + ["retranslate"]))
                            r.hold = True
            except Exception as exc:                             # noqa: BLE001
                logger.warning("[사전검증] 규격 번역 보류 판정 실패: %s", exc)
            # Y11-P: 상세에 남은 원문 줄을 등록 직전 번역으로 옮겼으면 「원문 n칸 자동 번역」(보류 아님) — 한국어 마켓만
            try:
                if base in _KO_OPTION_MARKETS:
                    from src.uploaders.detail_translate import note as _tr_note, spec_hold_line as _shl2
                    # 쿠팡이 규격 줄로 보류됐으면 「빼고 보내요」 줄은 틀린 말 — 보류 문구 하나만
                    _tn = "" if (base == "coupang" and _shl2(product_data)) else _tr_note(product_data)
                    if _tn and _tn not in (r.details or []):
                        r.details = list(r.details or []) + [_tn]
            except Exception as exc:                             # noqa: BLE001
                logger.warning("[사전검증] 상세 자동 번역 줄 실패: %s", exc)
            # Y7-J(오너 2026-10-10): 나갈 글자(상세·초안·옵션 값·브랜드)에서 상표를 지웠으면 카드에 한 줄(보류 아님)
            try:
                _mk = mark_note(product_data)
                if _mk and _mk not in (r.details or []):
                    r.details = list(r.details or []) + [_mk]
            except Exception as exc:                             # noqa: BLE001 — 안내 한 줄이라 검증을 막지 않는다
                logger.warning("[사전검증] 상표 안내 줄 실패: %s", exc)
            # Y7-O: 선주문(발송 소요 꼬리) → 「주의」 칩 「선주문 — 발송 2~3주」(보류 줄과 별개로 늘 보이게)
            try:
                from src.collectors.option_leadtime import caution as _lt_caution
                _ltc = _lt_caution(product_data)
                if _ltc and _ltc not in (r.cautions or []):
                    r.cautions = list(r.cautions or []) + [_ltc]
            except Exception as exc:                             # noqa: BLE001
                logger.warning("[사전검증] 선주문 주의 칩 실패: %s", exc)
            _ppc = str(product_data.get("promo_photo_caution") or "")      # Y13-A 7: 번역본 판촉 글자 — 나가기 전 경고
            if _ppc and _ppc not in (r.cautions or []):
                r.cautions = list(r.cautions or []) + [_ppc]
            _rac = str(product_data.get("rep_auto_caution") or "")        # Y13-D 1: 원래 대표 자동 제외 — 오너가 정할 것
            if _rac and _rac not in (r.cautions or []):
                r.cautions = list(r.cautions or []) + [_rac]
            # Y7-M(오너 2026-10-10): 옵션이 조각별 개별 판매 + 상품명 「세트」 → 「주의」 칩(보류 아님 — 상품명은 셀러 판단)
            try:
                if base in _KO_OPTION_MARKETS:
                    from src.uploaders.piece_split import caution as _piece_caution
                    _pc = _piece_caution(product_data)
                    if _pc and _pc not in (r.cautions or []):
                        r.cautions = list(r.cautions or []) + [_pc]
            except Exception as exc:                             # noqa: BLE001
                logger.warning("[사전검증] 조각 판매 주의 칩 실패: %s", exc)
            # 순찰 82: 네이버 옵션값 금지 문자(실측 표 `naver_options.FORBIDDEN_CHARS`) — 보낼 땐 빈칸으로 바꿔 보낸다(보류 아님).
            #   예전엔 이 검사 자체가 없어 사전검증 통과 → 등록 400(df0f8a8c 「옵션값 항목에 콤마(,)는 사용하실 수 없습니다」).
            try:
                if base == "smartstore":
                    from src.uploaders import naver_options as _nof
                    _fb = _nof.forbidden_found(product_data)
                    if _fb:
                        _ln = (f"네이버 옵션값 금지 문자({' '.join(sorted({c for f in _fb for c in f['chars']}))}) "
                               f"{len(_fb)}개 — 빈칸으로 바꿔 보냄: 「{_fb[0]['before']}」 → 「{_fb[0]['after']}」")
                        if _ln not in (r.details or []):
                            r.details = list(r.details or []) + [_ln]
            except Exception as exc:                             # noqa: BLE001
                logger.warning("[사전검증] 네이버 금지 문자 줄 실패: %s", exc)
            # Z9: 쿠팡 대표 사진 글자 판정이 아직이면 「대기 중」 한 줄(보류 아님) — 잡이 결과가 오면 다시 잰다.
            try:
                from src.services.coupang_image_check import rep_pending as _rep_pending
                if _rep_pending(product_data, market):
                    r.rep_pending = True
                    r.details = list(r.details or []) + ["쿠팡 대표 사진 글자 판정 대기 중 — 결과가 오면 이 줄이 바뀌어요(등록은 막지 않아요)"]
            except Exception:
                pass
            _rss.log("prevalidate_end", market=market, code=r.error_code or "ok")
            r.market = market
            results.append(r)
        return results

    @staticmethod
    def _ad_claim_hits(product_data: Dict[str, Any], market: str) -> List[str]:
        """T1-c(오너 2026-09-30-H): 표시광고 위험 문구 — 할인율·기간·쿠폰 금액·「1위」「최저가」.

        그 마켓에 **실제로 나갈 이름**(쿠팡이면 F53 쿠팡 상품명, 없으면 번역 제목)과 옵션 값을 본다.
        정리 규칙이 지우는 판촉어(재고 있음·국경절 …)와 달리 이건 **사람이 고쳐야** 한다 — 그래서 막는다.
        """
        try:
            from src.collectors.ko_polish import ban_hits
        except Exception:
            return []
        name = (str(product_data.get("coupang_name") or "").strip() if market == "coupang" else "") \
            or str(product_data.get("title_ko") or product_data.get("title") or "")
        texts = [("상품명", name)]
        for o in product_data.get("options") or []:
            if isinstance(o, dict):
                for v in (o.get("values_ko") or []):
                    texts.append(("옵션 값", str(v or "")))
        out: List[str] = []
        for label, t in texts:
            for frag in ban_hits(t):
                line = f"{label}에 표시광고 위험 문구 「{frag}」 — 빼고 등록해 주세요"
                if line not in out:
                    out.append(line)
        return out

    @staticmethod
    def readiness_holds(product_data: Dict[str, Any], market: str) -> List[Dict[str, str]]:
        """R2 — 등록 재료가 다 왔나. `[{short, line, fix}]`(빈 목록 = 준비됨). fix: pc(보강) · translate(번역).

        판정 재료는 등록과 같은 것: 이미지는 등록이 보낼 목록(`images_effective` → `images`),
        옵션 값은 M5 카드·쿠팡 계획과 같은 해석 체인(`resolve_option_value`).
        """
        pd = product_data or {}
        holds: List[Dict[str, str]] = []
        imgs = [u for u in (pd.get("images_effective") or pd.get("images") or [])
                if isinstance(u, str) and u.strip()]
        if not imgs:
            holds.append({"short": "이미지 0장", "fix": "pc",
                          "line": "대표 이미지가 0장이에요 — 마켓은 사진 없는 상품을 받지 않아요."})
            if market == "smartstore":
                holds[-1]["code"] = "naver_required_representativeImage"     # Y7-F: 네이버 필수 칸 사유코드
        # 오너 11-25 ②: 사진이 전부 작다 — 전 마켓 보류(사전검증 준비가 크기를 재 둔다 `_imgs_all_small`)
        _small = pd.get("_imgs_all_small")
        if isinstance(_small, dict):
            holds.append({"short": "사진이 작아요", "fix": "small_images", "code": "images_all_small",
                          "line": f"사진이 작아요 — 나갈 사진 {_small.get('n')}장이 모두 긴 변 {_small.get('max')}px(500px 미만)이라 흐리게 보여요. "
                                  "다시 가져오기나 사진 올리기로 큰 사진을 넣어 주세요."})
        # 오너 11-25 ③④: 판매수수료율을 모르는 마켓(멀티샵 WC 등)은 등록 단계에서야 「commission_unknown」으로 떨어졌다 —
        #   사전검증에서 보류한다(판정은 등록 `_commission_guard`와 같은 함수 · 셀러가 판매가를 적었으면 통과). 유저 글에 env 이름 없음.
        #   판정값은 사전검증 준비(`_pv_prepare`)가 등록 `_price_gate`와 같은 함수(`commission_pct`)로 재 둔 `_commission_probe`.
        _cp = pd.get("_commission_probe")
        if isinstance(_cp, dict) and market in _cp:
            holds.append({"short": "이 마켓은 아직 준비 중", "fix": "not_ready", "code": "commission_unknown",
                          "line": "이 마켓은 아직 준비 중이에요(판매수수료율 미정) — 이번 등록에서 빼 주세요.",
                          "admin_why": _cp.get(market) or ""})
        # 오너 11-23 23:58 ⑤: 쿠팡 판매자 상품코드(SKU)는 원본 상품 주소에서 뽑는다 — 못 뽑으면 **사전검증에서** 보류한다.
        #   예전엔 사전검증은 통과시키고 전송 직전 「SKU 추출 실패」로 떨어져 스스·쿠팡이 반쪽 등록됐다.
        #   `_sku_probe`는 사전검증 준비(`_pv_prepare`)가 등록과 같은 빌더(`build_dispatch_payload`)로 재 둔 값이다.
        _probe = pd.get("_sku_probe")
        if str(market or "").startswith("coupang") and isinstance(_probe, dict) and not _probe.get("ok"):
            # 오너 11-25 15:56: 사실대로 — 짧은 링크면 「주소 없음」이 아니다. 서버가 이미 펴 보았고, 못 편 사유를 그대로 싣는다.
            if _probe.get("short"):
                _why = SHORT_RESOLVE_WHY.get(str(_probe.get("resolve_reason") or "").split(":")[0], _probe.get("resolve_reason") or "")
                holds.append({"short": "짧은 링크 — 상품번호 못 읽음", "fix": "source_url", "code": "coupang_sku_short_link",
                              "market_src": _probe.get("market", ""),
                              "line": "짧은 링크라 상품번호를 못 읽었어요 — 서버가 펴 보았지만 " + (_why or "상품 주소가 나오지 않았어요")
                                      + ". 아래에 상품 페이지 주소를 넣으면 바로 다시 확인해요."})
            else:
                _chosen = str(_probe.get("chosen") or "")
                holds.append({"short": "상품 주소 확인 필요" if _chosen else "원본 상품 주소 없음",
                              "fix": "source_url", "code": "coupang_sku_missing",
                              "line": (f"지금 주소로는 어떤 상품인지 알 수 없어 쿠팡 상품코드를 못 만들어요(지금 주소: {_chosen[:60]}) — "
                                       "아래에 상품 상세 페이지 주소를 넣으면 바로 다시 확인해요." if _chosen else
                                       "원본 상품 주소가 없어 쿠팡 상품코드를 만들 수 없어요 — 아래에 원본 주소를 넣으면 바로 다시 확인해요.")})
        price_raw = pd.get("price") or pd.get("price_original")
        try:
            price = float(price_raw) if price_raw not in (None, "") else None
        except (TypeError, ValueError):
            price = None
        # Y7-B: 네이버 리프 카테고리 — 못 정했거나 리프가 아니면 보류(번역 등 다른 보류와 **같이** 보인다 —
        #   먼저 막아 버리면 「번역하고 다시 검증」 자동 번역이 돌지 않는다). 등록 업로더도 같은 판정을 한 번 더 한다.
        if market == "smartstore":
            try:
                from src.uploaders import naver_categories as _ncat
                from .market_cred_view import current_naver_account as _cna_r
                from src.utils import rss as _rss
                with _rss.span("category_resolve", market=market):           # Z10: 단계별 RSS·ms
                    _nch = _ncat.hold(pd, account=_cna_r() or "")
            except Exception:
                _nch = None
            if _nch:
                holds.append({"short": "네이버 카테고리", "fix": "naver_category", "code": _nch["code"], "line": _nch["line"],
                              "candidates": _nch.get("candidates") or []})
        if price is None or price <= 0:
            holds.append({"short": "판매가 없음", "fix": "pc",
                          "line": "판매가가 0이거나 비어 있어요 — 원가를 읽어야 판매가를 낼 수 있어요"
                                  "(외화면 편집 화면 ‘원화로 환산’ 버튼으로도 채울 수 있어요)."})
            if market == "smartstore":
                holds[-1]["code"] = "naver_required_salePrice"
        # Y7-F(오너 2026-10-09): 네이버 필수 칸 사전 점검 — 13:32 KST 사전검증은 「통과」였는데 등록이 400(상세 본문 비어 있음)이었다.
        #   네이버 응답을 기다리지 말고 우리가 먼저 잡는다. 사유코드 `naver_required_<칸>`, 문구·고칠 곳은 400 매퍼와 같은 표.
        if market == "smartstore":
            holds += naver_required_holds(pd)
        # T3(오너 2026-10-02): 위험 플래그 — 번역이 아니라 **차단**. 원문 제목·옵션 값까지 본다.
        from src.collectors import ko_polish as _kp
        _risk_text = " ".join([str(pd.get("title_src") or ""), str(pd.get("title") or ""),
                               str(pd.get("coupang_name") or "")]
                              + [str(v) for o in ((pd.get("options") or []) + (pd.get("options_src") or []))
                                 if isinstance(o, dict) for v in (o.get("values") or [])])
        _exp = _kp.expiry_hits(_risk_text)
        if _exp:
            holds.append({"short": "유통기한 임박·떨이 소싱 — 등록 차단", "fix": "block",
                          "line": f"「{_exp[0]}」 — 유통기한 임박·떨이 상품은 등록하지 않습니다(번역도 하지 않음)."})
        # Y15(오너 2026-10-22 바퀴 의자 「아기 전용 의자」): 오너가 어린이제품으로 표시한 상품 — 모든 마켓 등록 차단, 「오너 확인」.
        #   어떤 인증이 필요한지는 여기서 단정하지 않는다(확인 전) — 표시를 오너가 풀 때까지 등록 버튼이 열리지 않는다.
        _child = str(pd.get("child_product") or "").strip()
        if _child:
            holds.append({"short": "어린이제품 — 오너 확인", "fix": "block", "code": "child_product",
                          "line": f"「{_child[:40]}」 — 어린이제품일 수 있어 오너 확인 전까지 등록하지 않아요"
                                  "(필요한 인증은 확인 전 — 단정하지 않음)."})
        # Y8(오너 2026-10-04): 五孔·国标插座 = 중국 표준 콘센트 — 국내 콘센트에 안 맞고 전기용품 KC 대상 → 소싱 제외(등록 차단)
        # Z3-B: 규격표(공급자 props) 값도 본다 — 五孔·国标插座는 규격표에 적히는 일이 많다(이 판정에만)
        _plug = _kp.cn_plug_hits(_risk_text + " " + " ".join(str(x) for sp in (pd.get("detail_specs") or [])
                                                              if isinstance(sp, (list, tuple)) for x in sp))
        if _plug:
            holds.append({"short": f"중국 표준 콘센트({', '.join(_plug)}) — 소싱 제외", "fix": "block",
                          "line": f"「{_plug[0]}」 — 중국 표준(国标) 콘센트·멀티탭은 국내 콘센트 규격과 달라 쓸 수 없고 "
                                  "전기용품 KC 인증 대상이라 소싱하지 않습니다."})
        # Y9(오너 2026-10-13): 상표·IP는 상품명·옵션만이 아니라 **본문·사진 속 글자(OCR)**에 있어도 같은 보류 — 어디서 찾았는지 함께.
        _body = str(pd.get("description_ko") or pd.get("description") or "")
        _ocr = str(pd.get("image_ocr_text") or "")
        # Y10: 리스크 게이트가 붙은 사전검증(`_risk`)이면 상표·IP·인증은 게이트가 본다(전 위치 · 결정 버튼) — 옛 상표 보류는 겹치지 않게 끈다.
        _rg_scan = pd.get("_risk") if isinstance(pd.get("_risk"), dict) else None
        if _rg_scan is not None:
            from src.services import risk_gate as _rg
            holds.extend(_rg.holds(_rg_scan))
        _rep = _kp.replica_hits(_risk_text) if _rg_scan is None else []
        _rep_where = []
        for _lab, _txt in ((("본문", _body), ("사진 속 글자", _ocr)) if _rg_scan is None else ()):
            _h = [x for x in _kp.replica_hits(_txt) if x not in _rep]
            if _h:
                _rep += _h
                _rep_where.append(f"{_lab}({', '.join(_h)})")
        if _rep:
            holds.append({"short": f"상표 위험({', '.join(_rep)})", "fix": "trademark",
                          "line": f"가구 레플리카 상표({', '.join(_rep)})가 들어 있어 등록을 보류합니다 — 쿠팡 지재권 신고 대상."
                                  + (f" 찾은 곳: {' · '.join(_rep_where)}" if _rep_where else "")})
        # Y6(오너 2026-10-04): 영화·게임·애니 IP명(星际穿越·漫威·迪士尼·宝可梦…) — 제목에선 이미 지웠고(ko_polish),
        #   등록은 라이선스 확인 전까지 보류. 원문 제목까지 본다(번역 제목엔 IP명이 없어도 원문에 있다).
        _ip = (_kp.ip_hits(_risk_text) or [x for x in _kp.ip_hits(_body + " " + _ocr)]) if _rg_scan is None else []
        if _ip:
            holds.append({"short": f"상표 확인 보류({', '.join(_ip)})", "fix": "trademark",
                          "line": f"영화·게임·애니 IP({', '.join(_ip)})가 원문 제목에 있어요 — 상품명에선 지웠고, "
                                  "정품·공식 라이선스인지 확인되기 전까지 등록을 보류합니다."})
        # Z5(오너 2026-10-04): 추정 배송비(부피무게 × 배대지 요율)가 원가의 N%를 넘으면 보류 — 「그래도 등록」으로 푼다.
        #   치수·무게를 못 읽은 상품은 막지 않는다(부피 미확인 — 재지 못한 것을 막지 않음).
        if market in _KO_OPTION_MARKETS:
            try:
                from .shipping_ratio import hold as _ship_hold
                _sh = _ship_hold(pd, str(pd.get("seller_id") or ""), market)   # Y13-C c: 분모 = 이 마켓 판매가
            except Exception:
                _sh = None
            if _sh:
                holds.append(_sh)
        # Y8 전압·플러그(오너 2026-10-05): 모든 SKU가 국내 판매 제외(110V·플러그 G/A/I)면 보류 — 「그래도 등록」으로 푼다.
        if _is_korea_market(market):
            try:
                from src.collectors.voltage_plug import hold as _volt_hold
                _vh = _volt_hold(pd)
            except Exception:
                _vh = None
            if _vh:
                holds.append(_vh)
        # Y7-O(오너 2026-10-12): 선주문(옵션 값 「2-3周发货」) — 자동 등록 체인에선 보류(팔린 브랜드만 선주문), 「그래도 등록」으로 푼다.
        if _is_korea_market(market):
            try:
                from src.collectors.option_leadtime import hold as _lt_hold
                _lth = _lt_hold(pd, market)
            except Exception:
                _lth = None
            if _lth:
                holds.append(_lth)
        # Y7(오너 2026-10-04): 쿠팡 대표 사진(등록이 보낼 첫 장) — 긴 변 500px 미만·글자/워터마크면 보류(「그래도 등록」으로 푼다).
        #   못 재면(다운로드·엔진 없음) 막지 않는다.
        #   Z9(오너 2026-10-09): 사전검증 안에서 OCR을 **기다리지 않는다** — 재 둔 결과(캐시)만 읽고, 없으면 백그라운드로
        #   재기 시작만 한다(「글자 판정 대기 중」, 보류 아님). 결과가 오면 사전검증 잡이 이 마켓을 다시 잰다.
        if str(market or "").startswith("coupang") and imgs:
            from src.utils import rss as _rss
            _rss.log("rep_image_check_before", market=market)
            try:
                from src.services.coupang_image_check import hold as _rep_hold, kick as _rep_kick
                _rep_kick(pd, market)
                _rh = _rep_hold(pd, market, cached_only=True)
            except Exception:
                _rh = None
            _rss.log("rep_image_check_after", market=market)
            if pd.get("rep_need_change"):
                # Y14(오너 2026-10-21 SPORTLINK): 대표 자동 고르기가 글자 0상자 장을 못 찾았다 — 판정 캐시가 비어도 막는다.
                #   지금 대표의 「텍스트 있음」 판정이 있어도 오너가 정한 이름(「대표 사진 바꾸기 필요」)으로 하나만 낸다.
                _tail = f" · {_rh['line']}" if _rh and _rh.get("line") else ""
                holds.append({"short": "대표 사진 바꾸기 필요", "fix": "rep_image",
                              "line": f"대표 사진 바꾸기 필요 — {pd['rep_need_change']} 「쿠팡 노출」 탭에서 다른 장을 대표로 고르거나 「그래도 등록」{_tail}"})
            elif _rh:
                holds.append(_rh)
        if market in _KO_OPTION_MARKETS:
            _un = unresolved_option_values(pd)
            n = len(_un)
            if n:
                holds.append({"short": f"옵션 값 {n}개 미해석(「{_un[0][:20]}」{' 등' if n > 1 else ''})", "fix": "translate",
                              "line": f"옵션 값 {n}개를 아직 한국어로 옮기지 못했어요 — 그 옵션은 등록할 수 없어요. "
                                      + unresolved_why_line(pd, _un)})
        # U4 역질문(답 없음 → 보류): 옵션 아닌 SKU를 빼면 가격이 남지 않는 상품 — 기본 SKU 가격으로 채우지 않는다.
        try:
            from src.uploaders.coupang_options import non_option_hold
            _nh = non_option_hold(pd)
        except Exception:
            _nh = ""
        if _nh:
            holds.append({"short": "옵션이 아닌 항목만 가격 있음", "fix": "price", "line": _nh})
        # U1(오너 2026-10-02): 한국 마켓에 나가는 칸에 한자·가나가 남으면 **보류**(원문 폴백 금지).
        #   쿠팡은 업로더 사전검증이 **보낼 몸통 그대로** 재고(옵션·고시정보까지), 여기선 나머지 한국 마켓의 상품명·상세·검색어.
        if market in _KO_OPTION_MARKETS and market != "coupang":
            # X2(오너 2026-10-04 캐너리): 예전엔 화면이 보낸 **원문 상세**(타오바오 가게 줄 「菲尚丽家旗舰店 …」)를 봤다 —
            #   등록은 그 줄을 빼고 보내는데 사전검증만 「원문 남음 — 상세」로 보류했다. 이제 **나갈 글자**로 본다.
            _fx = outbound_foreign_fields(apply_outbound_text(pd))
            if _fx:
                holds.append({"short": "원문(외국어) 남음 — " + "·".join(dict.fromkeys(f for f, _v in _fx)),
                              "fix": "translate",
                              "line": "마켓에 나갈 칸에 한자·가나가 남았어요: "
                                      + " · ".join(f"{f} 「{v[:24]}」" for f, v in _fx[:3])})
        return holds

    def _prevalidate_market(
        self,
        product_data: Dict[str, Any],
        market: str,
    ) -> PrevalidationResult:
        """단일 마켓 사전검증."""
        _ad = self._ad_claim_hits(product_data, market) if market in SUPPORTED_MARKETS else []
        if _ad:
            return PrevalidationResult(
                market=market, ok=False, error_code="ad_claim_risk",
                message="할인율·기간·순위 같은 표시광고 위험 문구가 있어요 — 고친 뒤 등록해 주세요.",
                hint="이름은 편집 화면(쿠팡은 「쿠팡 상품명」)에서 고칠 수 있어요.", details=_ad)
        if market not in SUPPORTED_MARKETS:
            return PrevalidationResult(
                market=market,
                ok=False,
                error_code="unsupported_market",
                message=f"지원하지 않는 마켓: {market}",
                hint="지원 마켓: " + ", ".join(SUPPORTED_MARKETS),
            )

        # V(오너 2026-10-03): 스마트스토어 게이트 = **토큰 실측**. 그 스토어 키로 토큰이 안 나오면 보류(전송 0) —
        #   사유는 네이버 응답 **원문** 그대로(「미승인」이라고 짐작해 쓰지 않는다).
        if market == "smartstore" and not smartstore_approved():
            from .market_cred_view import current_naver_account
            from .smartstore_routing import probe as _ss_probe, seller_why, store_label, status_text
            _st = current_naver_account()
            # Y15 P0-2: 자기 키 없는 일반 셀러에겐 서버 이름(env)이 아니라 할 일 한 줄 — 「마켓 연결에서 내 키를 넣어 주세요」
            from .market_credentials import isolation_active as _iso
            if _iso() and _ss_probe(_st).get("state") == "no_creds":
                # 검수 12-30: 「아직 없어요」는 두 칸이 다 비었을 때만 — 하나만 저장됐으면 빈 칸을 연결 화면의 이름으로 말한다.
                from src.seller_console import user_messages as _um
                _ss_empty = [lab for env, lab in (("NAVER_COMMERCE_CLIENT_ID", "NAVER_CLIENT_ID"),
                                                  ("NAVER_COMMERCE_CLIENT_SECRET", "NAVER_CLIENT_SECRET"))
                             if not os.getenv(env)]
                if len(_ss_empty) == 1:
                    return PrevalidationResult(
                        market=market, ok=False, error_code="token_missing",
                        message=_um.credentials_missing("스마트스토어", []),
                        hint="비어 있는 값: " + _um.label_for(_ss_empty[0]),
                        action_url=_connect_url(market))
                return PrevalidationResult(
                    market=market, ok=False, error_code="token_missing",
                    message=_um.connect_info_missing("스마트스토어"),
                    hint="입력한 뒤 이 사전검증을 다시 눌러 주세요.",
                    action_url=_connect_url(market))
            if _iso():                         # 자기 키를 쓰는 셀러 — 네이버 원문 대신 무엇을 고칠지(원문은 `probe` 기록에 남는다)
                # 12-31 걸어보기 1: 잠깐 안 닿은 것(키는 멀쩡)에 「고친 뒤 마켓 연결에서…」를 붙이면 두 말이 된다 —
                #   기다리면 되는 사유는 「다시 검증」만 말하고 연결 화면으로 보내지 않는다.
                from .smartstore_routing import own_key_kind as _ss_kind
                _ss_state = _ss_probe(_st).get("state", "")
                if _ss_kind(status_text(_st), _ss_state) == "wait":
                    return PrevalidationResult(
                        market=market, ok=False, hold=True, error_code="smartstore_token_failed",
                        message=seller_why(status_text(_st), _ss_state),
                        hint="몇 분 뒤 「다시 검증」을 눌러 주세요.")
                return PrevalidationResult(
                    market=market, ok=False, hold=True, error_code="smartstore_token_failed",
                    message=seller_why(status_text(_st), _ss_state),
                    hint="고친 뒤 마켓 연결에서 「연결 확인」을 누르고 사전검증을 다시 눌러 주세요.",
                    action_url=_connect_url(market))
            return PrevalidationResult(
                market=market,
                ok=False,
                hold=True,
                error_code="smartstore_token_failed",
                message=(f"{store_label(_st)} — " if _st else "") + _ss_shared_why(status_text(_st), _ss_probe(_st).get("state", "")),
                hint="스마트스토어 연결은 10분마다 다시 확인해요 — 연결되면 그때 보냅니다(그 전엔 보내지 않아요).",
            )
        if market == "smartstore":
            from .market_cred_view import current_naver_account
            from . import smartstore_routing as _sr
            _st = current_naver_account()
            _ph = _sr.price_hold(product_data)
            if _ph:
                return PrevalidationResult(market=market, ok=False, hold=True, error_code="smartstore_price_floor",
                                           message=_ph, hint="기준은 관리자 규칙표(smartstore_routing)에서 바꿀 수 있어요.")
            if _st:
                _lim = _sr.limit_state(_st)
                if _lim["full"]:
                    return PrevalidationResult(
                        market=market, ok=False, hold=True, error_code="smartstore_limit_full",
                        message=f"보류: 스토어 한도 — {_lim['limit']:,} 도달 ({_lim['text']}) · 다른 마켓은 그대로 진행돼요",
                        hint="스토어당 판매중·판매대기·품절 합계 1,000이 상한이에요 — 자리가 생기면 다시 사전검증해 주세요.")
            # Y7: 조합형 옵션 — 축 2개·조합 상한을 넘으면 보내지 않는다(등록과 같은 판정 `naver_options.limit_hold`).
            #   Y7-I: 그룹 이름 중복·빈 이름도 여기서(`naver_option_dup`) — 등록 `plan`과 같은 함수.
            from src.uploaders.naver_options import (limit_hold as _ol, group_hold as _gh, REASON_LIMIT as _OL,
                                                     REASON_GROUP_DUP as _OD)
            _olh = _ol(product_data)
            if _olh:
                _code = _OD if _olh == _gh(product_data) else _OL
                return PrevalidationResult(market=market, ok=False, hold=True, error_code=_code, message=_olh,
                                           hint="다른 마켓은 그대로 진행돼요.",
                                           action_url=(f"/seller/collect/preview/{product_data.get('item_id')}?tab=options"
                                                       if _code == _OD and product_data.get("item_id") else ""),
                                           action_label=("옵션 탭 →" if _code == _OD and product_data.get("item_id") else ""))

        # 토큰/환경변수 검증
        required_envs = _MARKET_REQUIRED_ENVS.get(market, [])
        # F29: 쿠팡은 **계정 접두**(`COUPANG_GOGANE_ACCESS_KEY`)로도 들어온다. 여기서
        #   무접두만 보면 대시보드는 「자격 설정됨」인데 여기만 「미입력」이 된다(오너 실측).
        #   판정은 아래 `coupang_api_state`가 대시보드와 **같은 함수**로 한다.
        missing = ([] if market == "coupang"
                   else [k for k in required_envs if not os.getenv(k)])
        _cred_source = ""          # F29-5: 어느 저장소를 보고 판정했는지(문장에 싣는다)
        _empty_label = "비어 있는 값: "   # F34-1: 읽지 못했으면 이 말이 바뀐다
        _cp_api: List[str] = []
        _slots = 0 if market == "coupang" else len(required_envs)   # 이 마켓에서 확인한 칸 수 — 전부 비었을 때만 「아직 없어요」
        _unread = False                                             # 저장한 값을 읽지 못했다(없다고 말하지 않는다)
        _plain_names: Dict[str, List[str]] = {}                     # 판매자에게 보일 칸 이름(연결 화면의 라벨)

        # Shopify: SHOPIFY_AUTO_TOKEN 또는 SHOPIFY_ACCESS_TOKEN 중 하나만 있어도 됨
        # (required_envs에는 SHOPIFY_SHOP만 있어서 토큰 별도 체크 필요)
        if market == "shopify":
            _sh_cid = os.getenv("SHOPIFY_CLIENT_ID") or os.getenv("SHOPIFY_API_KEY")
            _sh_csec = os.getenv("SHOPIFY_CLIENT_SECRET") or os.getenv("SHOPIFY_API_SECRET_KEY")
            has_client_creds = bool(_sh_cid and _sh_csec)
            has_token = bool(os.getenv("SHOPIFY_AUTO_TOKEN") or os.getenv("SHOPIFY_ACCESS_TOKEN") or has_client_creds)
            _slots += 1
            if not has_token:
                missing.append("SHOPIFY_CLIENT_ID/SECRET (또는 SHOPIFY_AUTO_TOKEN)")
                _plain_names[missing[-1]] = [n for n, v in (("SHOPIFY_CLIENT_ID", _sh_cid), ("SHOPIFY_CLIENT_SECRET", _sh_csec)) if not v]
                if _sh_cid or _sh_csec:
                    _slots += 1                                  # 둘 중 하나는 저장돼 있다 — 「아직 없어요」가 아니다

        # 스마트스토어(접미 없음): NAVER_COMMERCE_CLIENT_* 만 — Y15 P0-3(NAVER_CLIENT_* = 서버 로그인 OAuth 이름).
        #   V1'': 스토어 계정(셰고가·고코스모스)은 자기 이름(`NAVER_<STORE>_*`)만 읽고, 위 토큰 실측이
        #   이미 그 키로 발급에 성공했다 — 공용 이름을 다시 찾으면 있는 키를 「없다」고 말하게 된다.
        from .market_cred_view import current_naver_account as _cna
        if market == "smartstore" and not _cna():
            _slots += 2
            _plain_names.update({"NAVER_COMMERCE_CLIENT_ID": ["NAVER_CLIENT_ID"], "NAVER_COMMERCE_CLIENT_SECRET": ["NAVER_CLIENT_SECRET"]})
            if not os.getenv("NAVER_COMMERCE_CLIENT_ID"):                  # Y15 P0-3: 커머스 이름만(로그인 OAuth 이름 아님)
                missing.append("NAVER_COMMERCE_CLIENT_ID")
            if not os.getenv("NAVER_COMMERCE_CLIENT_SECRET"):
                missing.append("NAVER_COMMERCE_CLIENT_SECRET")

        # 쿠팡: API 키 외에 출고지/반품지(Wing 배송정보)도 필수 — 없으면 등록 거부됨
        if market == "coupang":
            # F29 실측(2026-09-16): 여기만 **무접두 이름**(`COUPANG_RETURN_CENTER_CODE`)을 봤다.
            #   오너는 계정 접두(`COUPANG_GOGANE_*`)로 넣어 뒀고, 실제 업로더는 접두를 읽는다.
            #   그래서 **업로더는 값을 찾는데 사전검증은 「미입력」**이라고 했다 — 같은 자격을
            #   두 자리가 다른 규약으로 읽으면, 한쪽은 반드시 거짓말을 한다.
            #   판정기를 새로 쓰지 않고 **업로더의 읽기(`_ship_env`)를 그대로 부른다**(재구현 0).
            from src.seller_console.market_cred_view import (
                coupang_api_state, coupang_shipping_state)
            _api = coupang_api_state()
            _state = coupang_shipping_state(_api.get("account") or "")
            for env, _label in list(_api["missing"]) + list(_state["missing"]):
                missing.append(env)
            _cp_api = [e for e, _ in _api["missing"]]
            _slots = len(required_envs) + len(_state["missing"]) + len(_state.get("present") or [])
            _unread = bool(_api.get("unknown") or _state.get("unknown") or _state.get("read_failed"))
            _cred_source = _state["source"]
            # **못 물어본 것을 「없다」고 하지 않는다** — 조회 자체가 실패했으면 그렇게 말한다.
            if _api.get("unknown") or _state.get("unknown"):
                _cred_source = "자격 저장소를 확인하지 못했습니다"
            # F34-1: 저장소를 **읽지 못한** 것과 값이 **비어 있는** 것은 다른 사건이다.
            #   섞어 말하면 셀러는 이미 넣어 둔 값을 또 넣는다(오너가 실제로 그랬다).
            if _state.get("read_failed"):
                _empty_label = "읽지 못해 확인하지 못한 값: "

        # WooCommerce: 실제 업로드 경로는 WOO_* 사용, 진단은 WC_* 사용 → 둘 다 허용
        if market == "woocommerce":
            _slots += 3
            if not (os.getenv("WC_URL") or os.getenv("WOO_BASE_URL")):
                missing.append("WC_URL (또는 WOO_BASE_URL)")
            if not (os.getenv("WC_KEY") or os.getenv("WOO_CK")):
                missing.append("WC_KEY (또는 WOO_CK)")
            if not (os.getenv("WC_SECRET") or os.getenv("WOO_CS")):
                missing.append("WC_SECRET (또는 WOO_CS)")

        if missing:
            # F29-5: 「미입력」만 말하면 셀러는 **이미 넣어 둔 값을 또 넣는다**(오너가 그랬다).
            #   어느 저장소를 봤는지와 빈 칸을 그대로 싣는다.
            # M1-1(2026-09-26 모바일 실캡처): 빈 칸은 **칸 이름**으로 말한다. env 이름·
            #   「MARKET_CRED_ENC_KEY」 설명은 셀러가 고칠 수 없는 우리 서버 이름이라 화면에서 뺐다
            #   (env는 로그와 `missing_envs`에만). 문장은 user_messages 한 곳에서 만든다.
            from src.seller_console import user_messages as um
            _where = ("확인한 곳: " + _cred_source + ". ") if _cred_source else ""
            # 칸 이름은 **연동 화면의 라벨 하나**로(업로더 문장과 같은 사전 — 두 벌 금지).
            _names = um._uniq(um.label_for(e) for e in missing)
            if market == "coupang" and not _cp_api:
                _msg = um.coupang_shipping_missing([])
            else:
                _msg = um.credentials_missing(MARKET_LABELS.get(market, market), [])
            _hint = _where + _empty_label + ", ".join(_names)
            # 12-30 감독(사용성 32): 「확인한 곳: … 서버 설정」과 칸 이름 열몇 개는 판매자가 읽을 말이 아니다.
            #   관리자에게만 그대로 보이고, 판매자에겐 한 문장. 출고지·반품지만 빈 쿠팡은 무엇을 채울지 알아야 하므로 칸 이름만 남긴다.
            try:
                from .smartstore_routing import _viewer_is_admin
                _plain = not _viewer_is_admin()
            except Exception:                                    # noqa: BLE001
                _plain = False
            _action_url = um.connect_url(market)
            if _plain:
                # 검수 12-30: 「아직 없어요」는 **읽기에 성공했고 한 칸도 저장되지 않았을 때만** 맞는 말이다.
                #   일부만 저장됐으면 빈 칸 이름을(연결 화면의 라벨 · 서버 말 없이), 읽지 못했으면 읽지 못했다고 말한다 — 다시 넣으라고 하지 않는다.
                _seller_names = um._uniq(um.label_for(n) for e in missing for n in _plain_names.get(e, [e]))
                if _unread:
                    _msg, _hint, _action_url = um.saved_values_unreadable(), um.saved_values_unreadable_next(), ""
                elif market == "coupang" and not _cp_api:
                    _hint = "비어 있는 값: " + ", ".join(_seller_names)
                elif len(missing) >= _slots:
                    _msg = um.connect_info_missing(MARKET_LABELS.get(market, market))
                    _hint = ""
                else:
                    _hint = "비어 있는 값: " + ", ".join(_seller_names)
            logger.info("[사전검증] %s 빈 설정: %s", market, ", ".join(missing))
            return PrevalidationResult(
                market=market,
                ok=False,
                error_code="token_missing",
                message=_msg,
                hint=_hint,
                action_url=_action_url,
                missing_envs=list(missing),
            )

        # 쿠팡 고시정보 「수입자」 — 오너·공유가 아닌 셀러가 자기 상호를 안 넣었으면 보류(오너 상호로 내지 않는다). 등록과 같은 판정.
        if market == "coupang":
            from src.uploaders.coupang_uploader import CoupangUploader as _CpU
            if _CpU.importer_missing():
                from src.seller_console import user_messages as um
                return PrevalidationResult(
                    market=market, ok=False, hold=True, error_code="coupang_importer_missing",
                    message=um.coupang_importer_missing(), action_url=um.connect_url("coupang"),
                    missing_envs=["COUPANG_IMPORTER_NAME"])

        # 스마트스토어 출고지·반품지 — 오너·공유가 아닌 셀러가 자기 주소록 번호를 안 넣었으면 보류(오너 스토어 주소로 내지 않는다). 등록과 같은 판정.
        if market == "smartstore":
            from src.uploaders.naver_uploader import NaverSmartStoreUploader as _NvU
            _am = _NvU.address_missing()
            if _am:
                from src.seller_console import user_messages as um
                return PrevalidationResult(
                    market=market, ok=False, hold=True, error_code="smartstore_address_missing",
                    message=um.smartstore_address_missing(), action_url=um.connect_url("smartstore"),
                    missing_envs=list(_am))

        # 필수 필드 검증
        title = str(product_data.get("title") or product_data.get("title_ko") or "").strip()
        if not title:
            return PrevalidationResult(
                market=market,
                ok=False,
                error_code="missing_field",
                message="상품명(title)이 없습니다.",
                hint="수집 후 상품명을 직접 입력하거나 AI 카피 생성을 활용하세요.",
            )

        # R2(오너 2026-10-01 캡처 23:05) — 폰 공유 초안(원가만 있고 이미지 0장·SKU 0개)이 여기서 「통과」했다:
        #   가격은 원가>0이라 지났고, 이미지는 **있을 때만** 접근을 봤다(0장이면 건너뜀). 그리고 등록 단계
        #   `screen_images`에서야 「이미지 0장 — 등록 불가」로 멈췄다 — 두 화면이 다른 말을 한다.
        #   이제 **재료 준비**를 한 번에 본다: 판매가>0 · 이미지 ≥1 · (국내 마켓) 옵션 값 한국어 해석 완료.
        #   못 채웠으면 「막힘」이 아니라 **보류**(보강·번역하면 풀린다)로 말하고 등록 버튼은 열리지 않는다.
        if market == "smartstore":
            # 이전 계정이나 편집 전의 계산 결과로 가격 검사를 통과시키지 않는다.
            product_data.pop("_naver_option_plan", None)
            product_data.pop("_naver_priced_skus", None)
        holds = self.readiness_holds(product_data, market)
        if holds:
            # Y7-B: 카테고리 보류만 있으면 그 사유코드(category_unset·category_not_leaf) · 「카테고리 지정 →」 링크
            #   Y7-F: 보류가 하나면 그 사유코드(naver_required_<칸> 포함), 고칠 곳은 그 보류가 준 주소 → 없으면 카테고리 지정.
            _cat = [h for h in holds if h.get("fix") == "naver_category"]
            _url = next((h.get("action_url") for h in holds if h.get("action_url")), "") or ""
            if _cat and not _url:
                from src.uploaders.naver_categories import picker_url as _pick_url
                _url = _pick_url(str(product_data.get("item_id") or ""))
            return PrevalidationResult(
                market=market, ok=False, hold=True,
                error_code=(holds[0]["code"] if len(holds) == 1 and holds[0].get("code") else "missing_field"),
                message=readiness_message(holds),
                hint=readiness_hint(holds),
                details=[h["line"] for h in holds],
                fixes=list(dict.fromkeys(h.get("fix", "") for h in holds if h.get("fix"))),
                action_url=_url,
                action_label=next((h.get("action_label") for h in holds if h.get("action_url") == _url and h.get("action_label")), ""),
                naver_split=next((list(h.get("split") or []) for h in holds if h.get("split")), []),
            )

        if market in ("coupang", "smartstore") and product_data.get("skus"):
            from src.channel_sync import coupang_uploader as bridge
            from src.channel_sync._channel_bridge import ChannelUploadError
            try:
                if market == "coupang":
                    priced = bridge.prepared_input(product_data)
                elif "_naver_priced_skus" in product_data:
                    priced = {**product_data, "skus": product_data["_naver_priced_skus"]}
                else:
                    priced = bridge.with_sku_prices(product_data, market=market)
                bridge.checked_sku_prices(priced, market)
            except ChannelUploadError as exc:
                return PrevalidationResult(
                    market=market, ok=False, hold=True, error_code="sku_price_hold",
                    message=str(exc), details=[str(exc)], fixes=["price"],
                    hint="옵션별 매입가·통화와 판매가를 확인해 주세요.")
            except Exception as exc:
                logger.warning("[사전검증] %s 옵션 확인 실패: %s", market, type(exc).__name__)
                return PrevalidationResult(
                    market=market, ok=False, hold=True, error_code="sku_check_unavailable",
                    message="옵션 정보를 확인하지 못했습니다. 잠시 뒤 다시 검사해 주세요.")

        # 이미지 URL 접근성 (첫 번째 이미지만 HEAD 체크, 타임아웃 3초)
        images = product_data.get("images")
        if images and isinstance(images, list):
            first_img = str(images[0]).strip()
            if first_img.startswith("http"):
                try:
                    import urllib.error
                    import urllib.request
                    from src.utils.safe_fetch import guarded
                    _hd = {"User-Agent": "Mozilla/5.0", "Accept": "image/*,*/*;q=0.8"}
                    try:
                        with guarded(urllib.request.urlopen, urllib.request.Request(first_img, method="HEAD", headers=_hd), timeout=3):
                            pass
                    except urllib.error.HTTPError as _he:
                        # HEAD를 안 받는 쇼핑몰 서버가 있다(403·405·501) — 사진이 없는 것과 다르다. 첫 바이트만 다시 물어본다.
                        if _he.code not in (400, 403, 405, 501):
                            raise
                        with guarded(urllib.request.urlopen, urllib.request.Request(
                                first_img, headers={**_hd, "Range": "bytes=0-0"}), timeout=5):
                            pass
                except Exception as img_exc:
                    logger.debug("이미지 HEAD 체크 실패(%s): %s", first_img, img_exc)
                    return PrevalidationResult(
                        market=market,
                        ok=False,
                        error_code="image_inaccessible",
                        message=f"상품 이미지 URL에 접근할 수 없습니다: {first_img[:60]}",
                        hint="마켓에서 접근 가능한 공개 이미지 URL을 사용하세요.",
                    )

        # ★ F48-d — 쿠팡은 **등록 버튼을 눌러야 아는 것**을 여기서 판다: 배송(해외 출고지)·
        #   구매옵션(필수·택1·3개 제한·색상 매핑)·필수서류(인보이스). 등록과 **같은 함수**(precheck).
        if market == "coupang":
            from src.utils import rss as _rss
            _rss.log("coupang_precheck_before", market=market)
            try:
                from src.channel_sync import coupang_uploader as _cu
                chk = _cu.precheck(product_data)
            except Exception as exc:
                logger.warning("[사전검증] 쿠팡 판정 실패: %s", exc)
                chk = {"ok": None, "holds": [], "notes": [f"쿠팡 판정을 돌리지 못했습니다: {type(exc).__name__}"]}
            _rss.log("coupang_precheck_after", market=market)
            if chk.get("meta_unavailable"):
                # Z9(오너 2026-10-09): 쿠팡 카테고리 메타·예측을 **못 받은** 것 — 「없음」(보류)도 「통과」도 아니다.
                #   화면은 「검증 못 함 — 다시 확인」(사유코드 meta_unavailable).
                return PrevalidationResult(
                    market=market, ok=False, error_code="meta_unavailable",
                    message=chk.get("unavailable_line") or "쿠팡 카테고리 메타 확인 못 함 — 다시 확인",
                    hint="쿠팡 응답을 받지 못했어요 — 통과도 보류도 아니에요. 잠시 뒤 다시 사전검증해 주세요.")
            if chk.get("ok") is False:
                # 오너 11-26 저녁 ③: 보류 줄마다 고치는 길·입력칸(폰 카드가 그 자리에서 채운다 · 모르는 줄은 그대로)
                from src.uploaders.coupang_hold_fix import parse as _cp_parse
                _cpx, _cpf = _cp_parse(chk["holds"])
                return PrevalidationResult(
                    market=market, ok=False, error_code="coupang_hold",
                    message=lines_message("등록하면 쿠팡이 거부할 것이라 여기서 멈췄습니다", chk["holds"]),
                    hint=" · ".join(chk.get("notes") or []),
                    details=list(chk["holds"]), name_picks=list(chk.get("name_picks") or []),
                    fixes=_cpx, cp_fields=_cpf)
            if chk.get("notes"):
                # 참고 사항은 힌트 한 자리에만 — 목록에도 적으면 같은 말이 두 번 나온다.
                return PrevalidationResult(market=market, ok=True, message="사전검증 통과",
                                           hint=" · ".join(chk["notes"]))

        # Shopify 캐너리 사전 점검: 등록에서 멈출 이유(영문 제목·판매가)는 **사전검증이 먼저** 말한다.
        #   예전엔 사전검증 「통과」 뒤 등록에서 title_not_english로 멈췄다 — 두 화면이 다른 말을 한다.
        if market == "shopify":
            if not shopify_title(product_data):
                return PrevalidationResult(market=market, ok=False, error_code="title_not_english",
                                           message=SHOPIFY_TITLE_MSG.replace("등록하지 않았습니다", "올리지 않습니다"),
                                           hint=SHOPIFY_TITLE_HINT)
            _cur = (os.getenv("SHOPIFY_STORE_CURRENCY", "").strip().upper() or "USD")
            try:
                _p, _why = self.sell_price_in(product_data, _cur, market="shopify")
            except Exception as exc:        # 판정 실패는 통과로 치지 않는다 — 등록이 같은 함수로 다시 잰다
                _p, _why = None, f"판매가 계산 오류 {type(exc).__name__}"
            if _p is None:
                return PrevalidationResult(market=market, ok=False, error_code="price_unresolved",
                                           message=f"판매가를 정하지 못해 등록하지 않습니다 — {_why}",
                                           hint="원가·통화·환율을 확인하세요.")

        # Y13-F F3: 11번가 판매방식 코드 — 「도달 398ms」만 보고 통과시킨 뒤 등록에서 500이 났다. 거부 확인된 값이면 보류.
        if market == "elevenst":
            from src.uploaders.elevenst_uploader import sell_method_hold as _smh
            _h = _smh()
            if _h:
                return PrevalidationResult(market=market, ok=False, error_code="elevenst_sell_method", message=_h,
                                           hint="판매방식 코드를 11번가가 받는 값으로 바꾼 뒤 다시 검증하세요.")
        # F35-2: **등록 직전에 한 번** 두드려 본다 — 「키가 있다」를 「닿는다」로 읽지 않는다.
        if market in ("woocommerce", "elevenst", "shopify"):
            reach = market_reach(market)
            if reach["ok"] is False:
                return PrevalidationResult(
                    market=market, ok=False, error_code="market_unreachable",
                    message=f"이 마켓에 닿지 못했습니다 ({reach['detail']}).",
                    hint=(f"{reach['ms']}ms 동안 기다렸지만 응답이 없었습니다. "
                          "사이트(또는 마켓 API)가 멈춰 있으면 등록도 실패합니다 — "
                          "사이트가 열리는지 먼저 확인하세요."),
                    reach_ok=False, reach_ms=reach["ms"], reach_detail=reach["detail"])
            return PrevalidationResult(market=market, ok=True, message="사전검증 통과",
                                       reach_ok=reach["ok"], reach_ms=reach["ms"],
                                       reach_detail=reach["detail"])
        return PrevalidationResult(market=market, ok=True, message="사전검증 통과")

    def dispatch(
        self,
        product_data: Dict[str, Any],
        markets: List[str],
    ) -> DispatchResult:
        """상품 데이터를 선택된 마켓들로 업로드.

        Args:
            product_data: ProductDraft.to_dict() 결과
            markets: 업로드 대상 마켓 코드 목록

        Returns:
            DispatchResult 인스턴스
        """
        # F39: `url` 하나만 읽으면 `ProductDraft.to_dict()`(→ `source_url`) 초안에서 빈값이 된다.
        url = draft_url(product_data)
        # F40: **고른 주소를 로그에 남긴다.** 오너 지시 — 이건 URL이라 마스킹 대상이 아니다.
        #   2차 실측 때 이 한 줄이 있었으면 한 판 아꼈다(화면은 열리는데 등록은 빈값이었다).
        logger.info("[등록] 주소 선택 url=%s 후보키=%s",
                    url or "(없음)",
                    [k for k in DRAFT_URL_KEYS if str(product_data.get(k) or "").strip()])
        result = DispatchResult(product_url=url)

        for code in markets:
            if not _market_code_ok(code):
                result.results.append(
                    UploadResult(
                        market=code,
                        success=False,
                        message=f"지원하지 않는 마켓: {code}",
                    )
                )
                result.failed += 1
                continue
            _hand = hand_market(code)
            if _hand is not None:
                code = _hand.id                                  # 대문자 등으로 들어와도 등록부 코드로 적는다(그 마켓 화면이 읽는 이름)
                r = self._prepare_one(product_data, code)
            else:
                market, _acct_ctx = _for_market(code)
                with _acct_ctx:
                    r = self._dispatch_one(product_data, market)
            r.market = code
            result.results.append(r)
            if r.success:
                result.succeeded += 1
            elif r.prepared:
                result.prepared += 1
            elif r.queued:
                result.queued += 1
            else:
                result.failed += 1

        result.total = len(markets)
        return result

    def _prepare_one(self, product_data: Dict[str, Any], market: str) -> "UploadResult":
        """자동 등록이 안 되는 마켓 — 마켓에 아무것도 보내지 않는다. 등록과 **같은 검사**(어린이제품 · 표시광고 · 판매가 관문)를
        지난 상품만 「준비됨 · 아직 등록 안 됨」으로 끝난다. 판매수수료율을 모르면 준비도 하지 않는다(손해 가격으로 직접 올리게 두지 않는다)."""
        entry = hand_market(market)
        label = entry.label if entry is not None else market
        _child = str((product_data or {}).get("child_product") or "").strip()
        if _child:
            return UploadResult(market=market, success=False, error_code="child_product",
                                message="어린이제품으로 표시된 상품이라 준비하지 않았어요.",
                                details=[_child[:40]], hint="어린이제품 표시가 풀리기 전에는 준비하지 않아요")
        _ad = self._ad_claim_hits(product_data, market)
        if _ad:
            return UploadResult(market=market, success=False, error_code="ad_claim_risk",
                                message="표시광고 위험 문구가 있어 준비하지 않았어요.", details=_ad)
        enriched = self._ensure_sell_price_krw(product_data, market)
        hold = self._price_gate(enriched, market)
        if hold is not None:
            return hold
        # 옵션마다 원가가 다르면 옵션마다 제 판매가를 내고 **하나씩** 손해 검사를 한다(자동 등록 마켓의 `with_sku_prices`와 같은 식).
        #   판매가 한 값만 내면 셀러가 그 값을 모든 옵션에 넣고, 비싼 옵션은 손해로 팔린다.
        options, held = self._hand_option_prices(enriched, market)
        if held is not None:
            return held
        res = UploadResult(
            market=market, success=False, prepared=True, error_code=PREPARED_CODE,
            message=f"{PREPARED_WORD} — {label}에는 아무것도 보내지 않았어요.",
            hint="마켓 화면에 직접 올린 뒤 「직접 올렸어요」에서 마켓 상품번호를 적어 주세요.",
            action_url=hand_page_url(market), action_label="직접 올리는 방법 보기")
        try:
            res.price = price_snapshot(enriched, market)
        except Exception as exc:                                 # noqa: BLE001 — 기록 한 줄이라 결과를 바꾸지 않는다
            logger.warning("[준비] 판매가 기록 실패: %s", exc)
            res.price = {}
        # 기록하는 판매가는 **손해 검사를 지난 바로 그 값**이다(구성 줄의 계산값과 다를 수 있다 — 셀러가 직접 적은 판매가 등).
        from src.channel_sync._channel_bridge import to_collected
        if options:
            res.price["sell_krw"] = min(o["sell_krw"] for o in options)
            res.price["options"] = options
        else:
            res.price["sell_krw"] = int(to_collected(enriched)["sell_price_krw"])
        return res

    def _hand_option_prices(self, enriched: Dict[str, Any], market: str):
        """옵션별 판매가 `([{label, sell_krw}], None)` 또는 `([], 보류 결과)`. 옵션에 제 원가가 없으면 `([], None)`."""
        rows, why = hand_option_costs(enriched)
        if why:
            return [], UploadResult(market=market, success=False, error_code=why,
                                    message="옵션 가운데 원가가 없는 것이 있어 준비하지 않았어요.",
                                    hint="옵션마다 원가를 확인한 뒤 다시 준비해 주세요.")
        if not rows:
            return [], None
        from src.channel_sync.coupang_uploader import with_sku_prices
        priced = with_sku_prices({**enriched, "skus": [r["sku"] for r in rows]}, market=market).get("skus") or []
        out = []
        for row, sku in zip(rows, priced):
            try:
                value = int(float(sku.get("sell_price_krw") or 0))
            except (TypeError, ValueError):
                value = 0
            if sku.get("price_why") or value <= 0:
                return [], UploadResult(market=market, success=False, error_code=OPTION_PRICE_UNKNOWN,
                                        message=f"옵션 「{row['label']}」의 판매가를 내지 못해 준비하지 않았어요.",
                                        details=[row["label"]], hint=str(sku.get("price_why") or ""))
            value = -(-value // 10) * 10                         # 10원 단위 올림(올림은 판매가를 낮추지 않는다)
            hold = self._option_gate(enriched, sku, value, market)
            if hold is not None:
                hold.details = [row["label"]]
                return [], hold
            out.append({"label": row["label"], "sell_krw": value})
        return out, None

    @staticmethod
    def _option_gate(product_data: Dict[str, Any], sku: Dict[str, Any], sell_krw: int, market: str):
        """옵션 하나 — 그 옵션의 원가로 그 판매가를 검사한다(`checked_sku_prices`와 같은 몸통)."""
        payload = {**product_data, "price_original": sku.get("price"), "price": sku.get("price"),
                   "currency": sku.get("currency") or product_data.get("currency"), "sell_price_krw": int(sell_krw)}
        return UploadDispatcher._price_gate(payload, market)

    @staticmethod
    def recheck_prepared(product_data: Dict[str, Any], market: str, price, options=None):
        """준비해 둔 판매가가 **지금** 수수료율 · 환율 · 원가로도 손해 검사를 지나는가. 지나면 None, 아니면 보류 결과.

        준비는 한 번의 검사다. 그 뒤 요율이나 환율이 움직이면 같은 값이 손해가 될 수 있다 — 시트를 열 때와
        「직접 올렸어요」를 적을 때 이 함수로 다시 잰다. 마켓에도 밖에도 아무것도 보내지 않는다."""
        rows, why = hand_option_costs(product_data)
        stored = [o for o in (options or []) if isinstance(o, dict)]
        if why:
            return UploadResult(market=market, success=False, error_code=why,
                                message="옵션 가운데 원가가 없는 것이 있어요.")
        if [r["label"] for r in rows] != [str(o.get("label") or "") for o in stored]:
            return UploadResult(market=market, success=False, error_code=OPTIONS_CHANGED,
                                message="준비한 뒤 상품의 옵션이 바뀌었어요.")
        if rows:
            for row, o in zip(rows, stored):
                hold = UploadDispatcher._option_gate(product_data, row["sku"], o.get("sell_krw") or 0, market)
                if hold is not None:
                    hold.details = [row["label"]]
                    return hold
            return None
        try:
            value = int(float(price or 0))
        except (TypeError, ValueError):
            value = 0
        if value <= 0:
            return UploadResult(market=market, success=False, error_code="bad_price", message="준비한 판매가가 없어요.")
        payload = {k: v for k, v in (product_data or {}).items()
                   if k not in ("recommended_price_krw", "recommended_price", "price_krw")}
        payload["sell_price_krw"] = value
        return UploadDispatcher._price_gate(payload, market)

    def _dispatch_one(self, product_data: Dict[str, Any], market: str) -> "UploadResult":
        """한 마켓 — 표시광고 게이트 → 마켓별 판매가 → 업로드. (U0: 계정 컨텍스트 안에서 불린다)"""
        # Y15: 오너가 어린이제품으로 표시한 상품은 전송도 막는다(사전검증 보류와 같은 판정 · 직접 호출 우회 0)
        _child = str((product_data or {}).get("child_product") or "").strip()
        if _child:
            return UploadResult(market=market, success=False, error_code="child_product",
                                message=f"전송 전에 보류했습니다 — 어린이제품 — 오너 확인(「{_child[:40]}」)",
                                hint="오너가 확인하고 표시를 풀 때까지 등록하지 않아요")
        # U0b: 스마트스토어 미승인·한도 꽉 참·고단가 기준 미달은 사전검증과 **같은 판정**으로 전송 전 보류(직접 호출 우회 0).
        if market == "smartstore":
            _pv = self._prevalidate_market(product_data, market)
            if not _pv.ok and (_pv.error_code in ("smartstore_token_failed", "smartstore_limit_full",
                                                  "smartstore_price_floor", "option_limit",
                                                  "category_not_leaf", "category_unset", "category_mismatch")
                               or "naver_category" in (_pv.fixes or [])):
                return UploadResult(market=market, success=False, error_code=_pv.error_code,
                                    message=f"전송 전에 보류했습니다 — {_pv.message}", hint=_pv.hint,
                                    action_url=_pv.action_url)
        # T1-c: 표시광고 위험 문구 — 사전검증과 **같은 판정**으로 전송도 막는다(직접 호출 우회 0).
        _ad = self._ad_claim_hits(product_data, market)
        if _ad:
            return UploadResult(market=market, success=False, error_code="ad_claim_risk",
                                message="표시광고 위험 문구가 있어 보내지 않았어요.", details=_ad)

        # 판매가는 **마켓마다** 낸다(수수료율이 다르다). 루프 밖에서 한 번 내면
        #   수수료 낮은 마켓엔 비싸게, 높은 마켓엔 손해로 나간다.
        enriched = self._ensure_sell_price_krw(product_data, market)
        res = self._upload_to_market(enriched, market)
        # 분할 전 상품의 계산값은 개별 묶음의 원가나 판매가를 나타내지 않는다.
        if res.success and not res.split_products:
            # M8-8: 이 등록에 쓴 판매가 재료(마진·환율·수수료·판매가 줄)를 기록 — 같은 상품·스토어 숫자가 다르면 무엇이 달랐는지 남는다
            try:
                res.price = price_snapshot(enriched, market)
            except Exception as exc:                             # noqa: BLE001 — 기록 한 줄이라 등록 결과를 바꾸지 않는다
                logger.warning("[등록] 판매가 기록 실패: %s", exc)
        return res

    @staticmethod
    def _engine_shipping_fee(product_data: Dict[str, Any]):
        """Z6 후속(오너 2026-10-08): 등록 판매가의 **국제배송비 = 배송비 엔진 한 숫자**(카드·마진 계산기·가격 계산기와 같은 값).
        무게·크기를 몰라 엔진이 못 내면 None → `price.landed_cost_krw`가 `SHIPPING_FEE_DEFAULT`로 폴백(사유 로그)."""
        try:
            from src.seller_console.shipping_ratio import ship_cost_for
            sc = ship_cost_for(product_data)
        except Exception as exc:
            logger.warning("[등록] 배송비 엔진 실패 — SHIPPING_FEE_DEFAULT 폴백: %s", exc)
            return None
        if sc.get("krw") is None:
            logger.info("[등록] 배송비 모름(%s) — SHIPPING_FEE_DEFAULT 폴백", sc.get("why") or sc.get("source"))
            return None
        return sc["krw"]

    @staticmethod
    def _landed_krw(product_data: Dict[str, Any], market: str = "") -> tuple:
        """원가 → **원화 판매가** `(값, 사유)`. 못 내면 `(0.0, 사유)` (F42a).

        `calc_sell_price` 하나만 쓴다 — 식이 두 벌이 되면 마켓마다 값이 갈린다.
        **마켓마다 수수료가 다르므로 값도 마켓마다 다르다** — 그래서 market을 받는다.
        """
        raw = product_data.get("price_original")
        if raw is None:
            raw = product_data.get("price")
        try:
            cost = float(raw)
        except (TypeError, ValueError):
            return 0.0, "원가를 숫자로 읽지 못했습니다"
        if cost <= 0:
            return 0.0, "원가가 없습니다"
        cur = str(product_data.get("currency") or "").strip().upper()
        if not cur:
            return 0.0, "원가 통화를 알 수 없습니다"
        from src.price import target_margin_pct
        margin = target_margin_pct(product_data)              # M8-8: 마진 출처 한 곳(상품 값 → 서버 기본)
        try:
            from src.price import calc_sell_price, reference_market, sell_fx_rates
            # F51-b 6: 드로어 미리보기와 **같은 환율**(실시간 우선) — 무엇을 썼는지는 `sell_fx_rates` info.
            val = calc_sell_price(buy_price=cost, buy_currency=cur,
                                  market=market or reference_market(),
                                  margin_pct=margin, fx_rates=sell_fx_rates()[0], registration=True,
                                  shipping_fee=UploadDispatcher._engine_shipping_fee(product_data))
            return float(val), ""
        except Exception as exc:
            logger.warning("[등록] 판매가 산정 실패(%s %s %s): %s", cost, cur, market, exc)
            return 0.0, str(exc)

    @staticmethod
    def sell_price_in(product_data: Dict[str, Any], currency: str,
                      market: str = "") -> tuple:
        """목표 통화 **판매가** — `(값, 사유)`. 못 내면 `(None, 사유)` (F42a).

        ## 마진 정의 — **실수령 마진**(오너 결정 2026-09-20, 볼트 정책)

        `src/price.calc_sell_price`가 정본이다:

            판매가KRW = (랜딩코스트 + 국내배송비) ÷ (1 − 마켓수수료율 − 목표마진율)
            랜딩코스트 = (원가KRW + 배대지수수료KRW + 국제배송비) × (1 + 관부가세율)

        - 포함: 배대지 수수료(`FORWARDER_FEE_JPY`) · 국제배송비(배송비 엔진 `ship_cost` — 모르면 `SHIPPING_FEE_DEFAULT`) ·
          관부가세(면세 기준 `CUSTOMS_THRESHOLD_KRW` 초과 시) ·
          **마켓 판매수수료** · **국내배송비**(`DOMESTIC_SHIPPING_FEE_KRW`)
        - `target_margin_pct`는 **남는 비율**이다 — 판매가에서 수수료·배송을 빼면
          정확히 그 비율이 남는다. (예전엔 markup이라 실수령이 한참 낮았다.)

        > ★ 마켓수수료율을 **모르면 등록하지 않는다.** 짐작한 수수료로 매긴 값은
        > 빈칸보다 나쁘다 — 틀린 값으로 실제로 팔리기 때문이다.

        ## 왜 이 함수가 생겼나

        오너 실측(2026-09-20 카나리 1호): Shopify에 **$4.10**이 떴다 — **원가 그대로**다.
        마진도 배송비도 안 붙었다. 원인은 `_ensure_sell_price_krw`의 docstring이 그대로 적어
        둔 그것이다: 「**Shopify는 원문가/통화를 직접 사용하므로 영향받지 않는다**」.
        원화 마켓만 산정하고 **외화 마켓은 원가를 그대로 냈다.**

        > ★★★ **판매가 산정식이 마켓마다 따로면, 안 고친 마켓이 원가로 나간다.**
        > 식은 하나여야 한다 — 여기서 KRW로 한 번 내고, 통화만 환산한다.

        환율을 못 구하면 **원가로 폴백하지 않는다.** `(None, 사유)`를 내고 호출부가 등록을
        보류한다 — 원가로 파는 것은 손해고, 조용한 손해는 가짜 성공보다 나쁘다.
        """
        cur = str(currency or "").strip().upper()
        if not cur:
            return None, "대상 통화를 알 수 없습니다"
        try:
            krw = float(product_data.get("sell_price_krw") or 0)
        except (TypeError, ValueError):
            krw = 0.0
        why = ""
        if krw <= 0:
            # `_ensure_sell_price_krw`는 **원가 통화가 KRW면 일찍 돌아간다**(원화 마켓은
            #   다운스트림 `price_if_krw`가 처리하므로). 그 경우에도 외화 마켓은 판매가가
            #   있어야 한다 — **같은 식으로** 한 번 더 낸다(식을 두 벌로 만들지 않는다).
            krw, why = UploadDispatcher._landed_krw(product_data, market)
        if krw <= 0:
            return None, (why or "판매가를 산정하지 못했습니다 — 원가·통화·환율을 확인하세요"
                                 "(원가 그대로 등록하지 않습니다).")
        if cur == "KRW":
            return round(krw), ""
        try:
            from src.price import sell_fx_rates                 # M8-8: 판매가 식과 같은 환율(실시간 우선)
            rate = float(sell_fx_rates()[0].get(f"{cur}KRW") or 0)
        except Exception as exc:
            return None, f"{cur} 환율을 구하지 못했습니다: {type(exc).__name__}"
        if rate <= 0:
            return None, f"{cur} 환율이 없습니다(원가 그대로 등록하지 않습니다)"
        return round(krw / rate, 2), ""

    @staticmethod
    def _ensure_sell_price_krw(product_data: Dict[str, Any],
                               market: str = "") -> Dict[str, Any]:
        """원화 마켓용 sell_price_krw 주입 — **마켓마다 따로 낸다.**

        쿠팡/스마트스토어/11번가/WooCommerce는 원화 판매가가 필요하다.
        이미 양수 KRW 판매가(sell_price_krw / recommended_price(_krw) / price_krw)가
        있으면 그대로 둔다(셀러가 직접 적은 값이 이긴다). 없고 원문가(외화 포함) +
        통화가 있으면 목표 마진율(target_margin_pct, 없으면 IMPORT_MARGIN_PCT)로 산정한다.

        > ★ **마켓마다 판매수수료가 다르므로 판매가도 다르다.** 예전엔 등록 루프 **밖에서**
        > 한 번만 산정해 모든 마켓에 같은 값을 보냈다 — 수수료가 식에 들어온 지금은
        > 그러면 수수료가 낮은 마켓에서 비싸게, 높은 마켓에서 손해로 팔린다.
        """
        pd = dict(product_data or {})

        # 이미 양수 KRW 판매가가 있으면 그대로 사용
        for key in ("sell_price_krw", "recommended_price_krw", "recommended_price", "price_krw"):
            try:
                if float(pd.get(key)) > 0:
                    return pd
            except (TypeError, ValueError):
                continue

        currency = str(pd.get("currency") or "").upper()
        if currency == "KRW":
            # KRW 원문가는 to_collected의 price_if_krw 경로가 처리
            return pd

        raw_price = pd.get("price_original")
        if raw_price is None:
            raw_price = pd.get("price")
        try:
            price_orig = float(raw_price)
        except (TypeError, ValueError):
            price_orig = None
        if not price_orig or price_orig <= 0:
            return pd

        from src.price import target_margin_pct
        margin_pct = target_margin_pct(pd)                    # M8-8: 마진 출처 한 곳

        try:
            from src.price import calc_sell_price, reference_market, sell_fx_rates

            # M8-8(오너 2026-10-10): 옵션 조합 판매가(`with_sku_prices` → `_landed_krw`)·판매가 구성 줄과 **같은 환율**.
            #   예전엔 여기만 `_build_fx_rates()`(실시간은 FX_USE_LIVE=1일 때만 — 아니면 설정값·고정 185)라
            #   단일 판매가와 조합 판매가·팝업 줄이 서로 다른 환율로 나왔다.
            fx_rates = sell_fx_rates()[0]
            sell_krw = float(
                calc_sell_price(
                    buy_price=price_orig,
                    buy_currency=currency,
                    market=market or reference_market(),
                    margin_pct=margin_pct,
                    registration=True,
                    fx_rates=fx_rates,
                    shipping_fee=UploadDispatcher._engine_shipping_fee(pd),
                )
            )
            if sell_krw > 0:
                pd["sell_price_krw"] = int(round(sell_krw))
                rate = fx_rates.get(f"{currency}KRW")
                if rate:
                    pd["price_krw"] = int(round(price_orig * float(rate)))
        except Exception as exc:
            # 통화 미지원/환율 실패 등 → 산정 불가. 다운스트림에서 honest 오류 처리.
            logger.warning("원화 판매가 산정 실패(%s, %s): %s", price_orig, currency, exc)

        return pd

    def _upload_to_market(
        self,
        product_data: Dict[str, Any],
        market: str,
    ) -> UploadResult:
        """단일 마켓으로 업로드 시도.

        Args:
            product_data: 상품 데이터 딕셔너리
            market: 마켓 코드

        Returns:
            UploadResult
        """
        market_payload, _localized = self._payload_for_market(product_data, market)

        # ★ 판매가 단일 관문 (오너 결정 2026-09-20 — 실수령 마진 기준).
        #   판매수수료율을 모르는 마켓은 **여기서 멈춘다.** 마켓별 업로더마다 따로 막으면
        #   한 곳을 빠뜨리고, 빠뜨린 그 마켓이 원가로 나간다(F42a가 정확히 그거였다).
        hold = self._price_gate(market_payload, market)
        if hold is not None:
            return hold

        if market == "coupang":
            result = self._upload_coupang(market_payload)
        elif market == "smartstore":
            result = self._upload_smartstore(market_payload)
        elif market == "elevenst":
            result = self._upload_elevenst(market_payload)
        elif market == "woocommerce":
            result = self._upload_woocommerce(market_payload)
        elif market == "shopify":
            result = self._upload_shopify(market_payload)
        else:
            return UploadResult(
                market=market,
                success=False,
                message="알 수 없는 마켓",
            )
        # U1(오너 2026-10-02): 예전 꼬리 「(미현지화: 원문 사용)」은 **옛 AI 현지화 묶음(`localized`)이 없다**는 뜻이었다 —
        #   보낸 칸의 언어와는 무관했다(16401838524 몸통 재구성: 한자 칸 0). 언어는 사전검증이 보낼 몸통으로 재고 막는다.
        return result

    def _price_precheck(self, product_data: Dict[str, Any], market: str) -> Optional[PrevalidationResult]:
        """등록이 쓰는 판매가 관문(`_price_gate`)을 **사전검증에서 먼저** 지난다. 막히면 보류, 지나면 None.

        예전엔 원가 통화·환율·최소 마진에서 걸릴 상품도 사전검증은 「통과」라 하고 등록을 누른 뒤에야 떨어졌다."""
        try:
            payload, _ = self._payload_for_market(self._ensure_sell_price_krw(product_data, market), market)
            hold = self._price_gate(payload, market)
        except Exception as exc:
            logger.warning("[사전검증] 판매가 확인 실패: %s", type(exc).__name__)
            return PrevalidationResult(
                market=market, ok=False, hold=True, error_code="price_check_unavailable",
                message="판매가를 확인하지 못했어요. 잠시 후 사전검증을 다시 실행해 주세요.",
            )
        if hold is None:
            return None
        return PrevalidationResult(market=market, ok=False, hold=True, error_code=hold.error_code,
                                   message=f"사전검증 — 보류: {hold.message}", hint=hold.hint)

    @staticmethod
    def _price_gate(payload: Dict[str, Any], market: str):
        """전송할 원화 판매가를 업로더와 같은 우선순위로 읽고 실수령액을 검사한다."""
        from src.channel_sync._channel_bridge import to_collected
        from src.price import commission_pct, send_guard

        currency = str(payload.get("currency") or "").strip().upper()
        cost = payload.get("price_original")
        if cost is None:
            cost = payload.get("price")
        rate, _ = commission_pct(market)
        if rate is None:
            return UploadResult(market=market, success=False, error_code="commission_unknown",
                                message="판매수수료율을 몰라 등록하지 않았습니다.",
                                hint="마켓의 판매수수료율을 확인한 뒤 다시 등록해 주세요.")
        # 원화 원문가는 판매가로도 쓰이므로 매입가로 간주할 수 없다.
        if currency == "KRW" or not currency:
            return UploadResult(market=market, success=False, error_code="cost_unknown",
                                message="매입 원가와 판매가를 구분할 수 없어 등록을 보류했습니다.",
                                hint="원가 통화와 실제 매입가를 확인해 주세요.")
        from src.pricing.policy import registration_policy, registration_terms
        try:
            rate, least = registration_terms(registration_policy(), market, rate)
        except ValueError as exc:
            return UploadResult(market=market, success=False, error_code="policy_unknown",
                                message=str(exc), hint="가격 정책을 확인한 뒤 다시 등록해 주세요.")
        guard = send_guard(to_collected(payload)["sell_price_krw"], market, min_margin_pct=least,
                           buy_price=cost, buy_currency=currency, commission=rate,
                           shipping_fee=UploadDispatcher._engine_shipping_fee(payload))
        if guard["ok"]:
            return None
        if guard["code"] == "bad_price":
            # 판매가가 0인 까닭은 대개 원가·환율이다 — 「0보다 커야 해요」만 보이면 무엇을 고칠지 모른다
            _why = UploadDispatcher._landed_krw(payload, market)[1]
            if re.search(r"[가-힣]", _why):
                guard = dict(guard, reason=f"판매가를 계산하지 못했어요 — {_why}")
        return UploadResult(market=market, success=False,
                            error_code="loss_price" if guard["code"] == "loss" else guard["code"],
                            message=guard["reason"],
                            hint="매입가·배송비와 가격 정책의 결제 수수료·광고비·최소 마진을 확인해 주세요.")

    @staticmethod
    def _payload_for_market(product_data: Dict[str, Any], market: str) -> tuple[Dict[str, Any], bool]:
        payload, localized = UploadDispatcher._payload_for_market_core(product_data, market)
        # Y7-M(오너 2026-10-10): 옵션이 조각별 개별 판매(상의/스커트…)면 본문 「옵션·상세」 맨 앞에 안내 한 줄 — 한국어 마켓 전부.
        #   네이버 「본문 다시 보내기」도 이 조립을 지나므로 기존 등록 상품에 그대로 반영된다.
        try:
            from src.markets.adapters.base import get_marketplace_meta
            if str(get_marketplace_meta(market).get("locale") or "ko-KR").lower().startswith("ko"):
                from src.uploaders import piece_split as _ps
                payload = _ps.apply(payload)
        except Exception as exc:                                     # noqa: BLE001 — 안내 한 줄이라 등록을 막지 않는다
            logger.warning("[등록] 조각 판매 안내 줄 실패(그대로): %s", exc)
        # Y7-O: 선주문 발송 소요(마켓 상한까지) — 쿠팡 출고소요일·네이버 발송예정일. 보류가 먼저 막고, 「그래도 등록」 뒤에만 여기까지 온다.
        try:
            from src.collectors.option_leadtime import days_for as _lt_days
            _ld = _lt_days(payload, market)
            if _ld:
                payload["lead_time_days"] = _ld
        except Exception as exc:                                     # noqa: BLE001
            logger.warning("[등록] 선주문 발송 소요 계산 실패(정본 7일): %s", exc)
        return head_note(korea_kc_notice(korea_voltage_filter(payload, market), market), market), localized

    @staticmethod
    def _payload_for_market_core(product_data: Dict[str, Any], market: str) -> tuple[Dict[str, Any], bool]:
        payload = dict(product_data or {})
        # 순찰 148 H-rep: 쿠팡만 — 대표 자리에 글자 지운 정리본(네이버·상세·다른 마켓은 원본/번역본 그대로)
        if str(market or "").startswith("coupang"):
            try:
                from src.services import rep_auto_clean as _rac
                payload = _rac.apply_to_coupang(payload)
            except Exception as exc:                                 # noqa: BLE001 — 정리본 실패면 원래 대표 그대로
                logger.warning("[등록] 쿠팡 대표 정리본 반영 실패(원래 대표): %s", exc)
        # v86-N: 드로어 '상세페이지 꾸미기' 블록(detail_blocks)을 이 마켓의 description_html로 렌더.
        #   블록이 있으면(셀러의 명시적 상세 구성) 그것을 상세설명 HTML로 채운다 → 채널 브리지
        #   (description_html or description)가 이를 사용해 실제 등록에 반영(coupang/smartstore/11st).
        #   블록 없으면 미설정 → 기존 plain description 폴백 유지(회귀 0). AI 경로는 detail_blocks가
        #   없으므로 무영향(선-설정된 description_html 있으면 그대로 존중).
        _blocks_html = render_detail_blocks_html(payload.get("detail_blocks"), market)
        if _blocks_html:
            payload["description_html"] = _blocks_html
        # F42b 실측(오너 2026-09-20 카나리 1호): 상세설명에 **티몰 셀러 카드**가 들어갔다
        #   (旗舰店·88VIP·发货·回复). 남의 가게 광고를 우리 상세로 내보낸 셈이다.
        #   **여기가 모든 마켓이 지나는 한 자리**다 — 마켓마다 걸면 언젠가 한 마켓이 빠진다
        #   (F42a에서 Shopify가 그렇게 빠져 있었다).
        #   셀러가 직접 꾸민 블록(`detail_blocks`)은 **사람이 만든 것**이라 건드리지 않는다.
        if not _blocks_html:
            try:
                from src.collectors.universal_scraper import strip_seller_card
                for _k in ("description_html", "description"):
                    _v = payload.get(_k)
                    if isinstance(_v, str) and _v.strip():
                        payload[_k] = strip_seller_card(_v)
            except Exception as exc:        # 정제 실패가 등록을 막지 않는다
                logger.warning("[등록] 셀러 카드 정제 실패(원문 유지): %s", exc)
        # Y7-F(오너 2026-10-09): 네이버 `detailContent` = 상세페이지 HTML(상세 설명 + 상세 이미지 + KC 구매대행 고지).
        #   13:32 KST 400 `detailContent NotBlank` — 예전엔 상세 설명 텍스트만 썼고 이미지는 안 실었다. 플러그 고지는 아래
        #   국내 마켓 필터가 맨 위에 얹는다. 셀러가 꾸민 블록이 있으면 그것이 정본(위에서 이미 description_html).
        if not _blocks_html and str(market or "").split(":")[0] == "smartstore":
            try:
                from src.uploaders import naver_detail as _nd
                payload["description_html"] = _nd.build(payload)
            except Exception as exc:        # 조립 실패는 빈 본문 → 업로더가 보류(400 대신)
                logger.warning("[등록] 네이버 상세 본문 조립 실패: %s", exc)
        localized_map = payload.get("localized") if isinstance(payload.get("localized"), dict) else {}
        try:
            from src.markets.adapters.base import get_marketplace_meta

            locale = str(get_marketplace_meta(market).get("locale") or "ko-KR")
        except Exception:
            locale = "ko-KR"
        language = locale.split("-")[0].lower()

        localized = localized_map.get(locale)
        if not isinstance(localized, dict):
            localized = None
            for key, row in localized_map.items():
                if str(key).split("-")[0].lower() == language and isinstance(row, dict):
                    localized = row
                    break
        if isinstance(localized, dict):
            if localized.get("title"):
                payload["title"] = localized.get("title")
                if language == "ko":
                    payload["title_ko"] = localized.get("title")
            if localized.get("description"):
                payload["description"] = localized.get("description")
            if isinstance(localized.get("keywords"), list):
                payload["keywords"] = localized.get("keywords")
            if isinstance(localized.get("options"), list):
                payload["options"] = localized.get("options")
            return payload, True
        return payload, False

    def _upload_coupang(self, product_data: Dict[str, Any]) -> UploadResult:
        """쿠팡 업로드 (Phase 71/109 모듈 재사용)."""
        # Y11P-2: 못 옮긴 규격 줄은 빼고 보내지 않는다(사전검증과 같은 판정) — 「다시 번역」 뒤 다시 등록
        try:
            from src.uploaders.detail_translate import spec_hold_line as _shl, SPEC_HOLD_CODE as _SHC
            _sh = _shl(product_data)
        except Exception:                                            # noqa: BLE001
            _sh, _SHC = "", ""
        if _sh:
            return UploadResult(market="coupang", success=False, message=_sh, error_code=_SHC, details=[_sh],
                                hint="편집 화면이나 사전검증 카드의 「다시 번역」을 눌러 주세요.")
        try:
            # graceful import: 모듈 존재 시 실제 업로드
            from src.channel_sync import coupang_uploader  # type: ignore
            upload_resp = coupang_uploader.upload(product_data)
            ext_id = None
            ext_url = None
            if isinstance(upload_resp, dict):
                ext_id = str(upload_resp.get("product_id") or upload_resp.get("id") or "").strip() or None
                ext_url = str(upload_resp.get("url") or "").strip() or None
            return UploadResult(
                market="coupang",
                success=True,
                message="쿠팡 업로드 성공",
                external_product_id=ext_id,
                external_url=ext_url,
                sent=dict((upload_resp or {}).get("sent") or {}) if isinstance(upload_resp, dict) else {},
            )
        except ImportError:
            # 모듈 없음 → 큐에 적재
            _pending_queue.append({"market": "coupang", "data": product_data})
            logger.info("쿠팡 업로더 모듈 없음 — 큐에 적재 완료 (큐 크기: %d)", len(_pending_queue))
            return UploadResult(
                market="coupang",
                success=False,
                queued=True,
                message="지금은 쿠팡에 올릴 수 없어요. 문의해 주세요.",
                error_code="module_missing",
                hint=_MARKET_TOKEN_HINTS.get("coupang"),
            )
        except ChannelCredentialsMissing as exc:
            logger.info("쿠팡 자격증명 미설정: %s", exc)
            return UploadResult(
                market="coupang",
                success=False,
                message=str(exc),
                error_code="token_missing",
                hint=_MARKET_TOKEN_HINTS.get("coupang"),
                action_url=_connect_url("coupang"),
            )
        except ChannelUploadError as exc:
            from src.uploaders import create_result
            if getattr(exc, "reason_code", "") == create_result.UNKNOWN:
                return UploadResult(market="coupang", success=False, error_code=create_result.UNKNOWN,
                                    message=create_result.MESSAGE)
            # F48-c — 거부 문장을 **한 줄씩** 화면에. 보류(전송 전)와 거부(전송 후)를 가른다.
            lines = list(getattr(exc, "lines", []) or [])
            held = bool(getattr(exc, "held", False))
            # Y13-F F1 — 「오늘 등록할 수 있는 구매옵션 개수(5000) 초과」 = 판매자 계정 공용 일일 한도.
            #   같은 날 다시 눌러도 같은 답 → 재시도 안 보임(RETRYABLE_CODES 밖) · KST 00:10 이후 이월 큐가 다시 보낸다.
            from src.services import coupang_option_quota as _coq
            if str(getattr(exc, "reason_code", "") or "") == _coq.CODE:
                return UploadResult(
                    market="coupang", success=False, error_code=_coq.CODE, details=lines,
                    message="쿠팡 일일 옵션 한도 — 내일 자동 재시도(KST 00:10 이후)",
                    hint="쿠팡은 판매자 계정 하나에 하루 구매옵션 5,000개까지 받아요. 오늘은 다시 눌러도 같은 답이에요.")
            return UploadResult(
                market="coupang",
                success=False,
                message=lines_message("전송 전에 보류했습니다" if held else "쿠팡이 거부했습니다",
                                      lines or [str(exc)]),
                # 코드 이름은 옛것을 지킨다(`api_error`) — 다른 자리가 그 이름으로 가른다.
                #   새로 생긴 것은 **전송 전 보류**(`held`) 하나다.
                error_code="held" if held else "api_error",
                details=lines,
                action_url=str(getattr(exc, "action_url", "") or ""),
            )
        except Exception as exc:
            logger.warning("쿠팡 업로드 오류: %s", exc)
            return UploadResult(
                market="coupang",
                success=False,
                message="쿠팡에 올리지 못했어요. 잠시 뒤 다시 등록해 주세요.",
                error_code="api_error",
                hint=_RETRY_HINT,
                details=_admin_detail(exc),
            )

    def _upload_smartstore(self, product_data: Dict[str, Any]) -> UploadResult:
        """스마트스토어 업로드 (Phase 71/109 모듈 재사용)."""
        try:
            from src.channel_sync import smartstore_uploader  # type: ignore
            upload_resp = smartstore_uploader.upload(product_data)
            ext_id = None
            ext_url = None
            ch_no = None
            if isinstance(upload_resp, dict):
                ext_id = str(upload_resp.get("product_id") or upload_resp.get("id") or "").strip() or None
                ext_url = str(upload_resp.get("url") or "").strip() or None
                ch_no = str(upload_resp.get("channel_product_no") or "").strip() or None
            split = [dict(x) for x in ((upload_resp or {}).get("split_products") or [])] if isinstance(upload_resp, dict) else []
            for part in split:
                if not part.get("product_id") and not part.get("channel_product_no"):
                    # 같은 성공 응답의 재저장만 합친다. 별도 등록은 이름·가격이 같아도 다른 건이다.
                    from uuid import uuid4
                    part["receipt_id"] = uuid4().hex
            split_failed = list((upload_resp or {}).get("split_failed") or []) if isinstance(upload_resp, dict) else []
            msg = "스마트스토어 업로드 성공"
            details: List[str] = []
            _bp = (upload_resp or {}).get("base_probe") if isinstance(upload_resp, dict) else None
            if isinstance(_bp, dict):
                from src.uploaders.naver_options import probe_line as _pl
                details.append(_pl(_bp))
            failures = []
            if split:
                # Y11-P: 오너 화면엔 채널 번호만(원상품번호는 기록용)
                msg = f"스마트스토어 업로드 성공 — 가격대별 {len(split)}개 상품"
                from src.uploaders.naver_options import suffix_label as _sl
                details = [f"{_sl(x.get('suffix') or '')} 채널 {x.get('channel_product_no') or '번호 확인 중'}" for x in split]
                if split_failed:
                    unknown = sum(x.get("reason_code") == "registration_unknown" for x in split_failed)
                    failed = len(split_failed) - unknown
                    msg = f"스마트스토어 일부 등록 — {len(split)}개 등록"
                    if failed:
                        msg += f", {failed}개 실패"
                    if unknown:
                        msg += f", {unknown}개 확인 필요"
                    failures = [
                        f"{_sl(x.get('suffix') or '')} 등록 " +
                        ("확인 필요" if x.get("reason_code") == "registration_unknown" else "실패")
                        for x in split_failed
                    ]
                    details += [f"{label} — {str(x.get('error') or '')[:160]}"
                                for label, x in zip(failures, split_failed)]
            return UploadResult(
                market="smartstore",
                success=True,
                message=msg,
                external_product_id=ext_id,
                external_url=ext_url,
                channel_product_no=ch_no,
                details=details,
                error_code="registration_unknown" if any(
                    x.get("reason_code") == "registration_unknown" for x in split_failed) else "",
                split_failures=failures,
                split_products=[{k: x.get(k) for k in ("product_id", "channel_product_no", "url", "suffix", "sent", "receipt_id")
                                 if k in x} for x in split],
                sent=dict((upload_resp or {}).get("sent") or {}) if isinstance(upload_resp, dict) else {},   # Y11-S: 실제 판매가·상품명
            )
        except ImportError:
            _pending_queue.append({"market": "smartstore", "data": product_data})
            logger.info("스마트스토어 업로더 모듈 없음 — 큐에 적재 완료 (큐 크기: %d)", len(_pending_queue))
            return UploadResult(
                market="smartstore",
                success=False,
                queued=True,
                message="지금은 스마트스토어에 올릴 수 없어요. 문의해 주세요.",
                error_code="module_missing",
                hint=_MARKET_TOKEN_HINTS.get("smartstore"),
            )
        except ChannelCredentialsMissing as exc:
            logger.info("스마트스토어 자격증명 미설정: %s", exc)
            return UploadResult(
                market="smartstore",
                success=False,
                message=str(exc),
                error_code="token_missing",
                hint=_MARKET_TOKEN_HINTS.get("smartstore"),
                action_url=_connect_url("smartstore"),
            )
        except Exception as exc:
            # Y7: 업로더가 **전송 전에** 사유코드를 달아 보류했으면(option_limit·option_untranslated…) 그 코드 그대로.
            _rc = str(getattr(exc, "reason_code", "") or "")
            from src.uploaders import create_result
            if _rc == create_result.UNKNOWN:
                return UploadResult(market="smartstore", success=False, error_code=_rc, message=create_result.MESSAGE)
            if _rc and getattr(exc, "held", False):
                _lines = list(getattr(exc, "lines", []) or []) or [str(exc)]
                return UploadResult(market="smartstore", success=False, error_code=_rc, details=_lines,
                                    message=lines_message("전송 전에 보류했습니다", _lines),
                                    action_url=str(getattr(exc, "action_url", "") or ""),
                                    action_label=str(getattr(exc, "action_label", "") or ""))
            # Y7-B: 400 invalidInputs — 다시 해도 같은 답이다. 재시도 안내 없이 필드별 조치만(Y7-F: 매퍼 `naver_invalid` 한 곳).
            if _rc == "naver_invalid_input":
                _lines = list(getattr(exc, "lines", []) or []) or [str(exc)]
                logger.warning("스마트스토어 입력값 거부: %s", exc)
                return UploadResult(market="smartstore", success=False, error_code=_rc, details=_lines,
                                    message=lines_message("네이버가 입력값을 거부했어요", _lines),
                                    action_url=str(getattr(exc, "action_url", "") or ""),
                                    action_label=str(getattr(exc, "action_label", "") or ""))
            logger.warning("스마트스토어 업로드 오류: %s", exc)
            return UploadResult(
                market="smartstore",
                success=False,
                message="스마트스토어에 올리지 못했어요. 잠시 뒤 다시 등록해 주세요.",
                error_code="api_error",
                hint=_RETRY_HINT,
                details=_admin_detail(exc),
            )

    def _upload_elevenst(self, product_data: Dict[str, Any]) -> UploadResult:
        """11번가 업로드 (Phase 71/109 모듈 재사용)."""
        try:
            from src.channel_sync import elevenst_uploader  # type: ignore
            upload_resp = elevenst_uploader.upload(product_data)
            ext_id = None
            ext_url = None
            if isinstance(upload_resp, dict):
                ext_id = str(upload_resp.get("product_id") or upload_resp.get("id") or "").strip() or None
                ext_url = str(upload_resp.get("url") or "").strip() or None
            return UploadResult(
                market="elevenst",
                success=True,
                message="11번가 업로드 성공",
                external_product_id=ext_id,
                external_url=ext_url,
            )
        except ImportError:
            _pending_queue.append({"market": "elevenst", "data": product_data})
            logger.info("11번가 업로더 모듈 없음 — 큐에 적재 완료 (큐 크기: %d)", len(_pending_queue))
            return UploadResult(
                market="elevenst",
                success=False,
                queued=True,
                message="지금은 11번가에 올릴 수 없어요. 문의해 주세요.",
                error_code="module_missing",
                hint=_MARKET_TOKEN_HINTS.get("elevenst"),
            )
        except ChannelCredentialsMissing as exc:
            logger.info("11번가 자격증명 미설정: %s", exc)
            return UploadResult(
                market="elevenst",
                success=False,
                message=str(exc),
                error_code="token_missing",
                hint=_MARKET_TOKEN_HINTS.get("elevenst"),
                action_url=_connect_url("elevenst"),
            )
        except Exception as exc:
            logger.warning("11번가 업로드 오류: %s", exc)
            return UploadResult(
                market="elevenst",
                success=False,
                message="11번가에 올리지 못했어요. 잠시 뒤 다시 등록해 주세요.",
                error_code="api_error",
                hint=_RETRY_HINT,
                details=_admin_detail(exc),
            )

    def _upload_woocommerce(self, product_data: Dict[str, Any]) -> UploadResult:
        """WooCommerce(코가네멀티샵) 업로드."""
        try:
            from src.vendors import woocommerce_client  # type: ignore
            from src.channel_sync._channel_bridge import to_collected

            # 공통 정규화(원화 판매가 포함) → WooCommerce catalog_row 매핑
            collected = to_collected(product_data)
            sell_price_krw = collected.get("sell_price_krw") or 0
            if sell_price_krw <= 0:
                return UploadResult(
                    market="woocommerce",
                    success=False,
                    message="판매가가 0원이라 올리지 않았어요.",
                    error_code="api_error",
                    hint="마진 계산기에서 권장 판매가를 계산 후 적용하거나 목표 마진율을 설정하세요.",
                )

            catalog_row = {
                "title_ko": collected.get("title_ko"),
                "title_en": collected.get("title_original"),
                "sku": collected.get("sku"),
                "category": collected.get("category_code"),
                # v86-O: 셀러가 꾸민 상세(블록→description_html) → WC 상품 설명 본문에 반영.
                #   비면 woocommerce_client가 기존 벤더 템플릿(배송·관부가세·교환반품)으로 폴백.
                "description": collected.get("description_html") or "",
                "tags": ",".join(str(t) for t in (collected.get("tags") or [])),
                "images": ",".join(str(i) for i in (collected.get("images") or [])),
                "brand": collected.get("brand"),
                "stock": product_data.get("stock") or product_data.get("qty") or 0,
                "source_country": product_data.get("source_country")
                or product_data.get("country")
                or "",
                "buy_price": product_data.get("price_original")
                or product_data.get("price")
                or "",
                "buy_currency": product_data.get("currency") or "",
                "vendor": product_data.get("vendor") or "",
                # v88-C 파일럿 카나리: draft 상태 + 파일럿 메타(비노출) + 재고(무재고 모델) 통과. 수동 업로드는 미지정→기존 동작.
                "status": product_data.get("status") or "",
                "extra_meta": product_data.get("pilot_meta") or [],
                # F42c 실측(오너 2026-09-20 카나리 1호): WC 상품이 **Out of stock**으로 떴다.
                #   `stock`이 없으면 0으로 나가고, `woocommerce_client`가 `0 → outofstock`으로
                #   바꾼다. 그런데 우리 모델은 **무재고 구매대행**이다 — 우리 창고 재고가 0인 게
                #   정상이고, 그걸 「품절」로 번역하면 **등록하자마자 못 판다.**
                #   파일럿 경로는 이미 `manage_stock=False · instock`으로 보내고 있었다(views:8108).
                #   수동 업로드 경로만 안 보내고 있었다 — 같은 모델이면 같은 값이어야 한다.
                #   호출부가 명시하면 그게 이긴다(재고 관리형 셀러를 막지 않는다).
                "manage_stock": (product_data.get("manage_stock")
                                 if product_data.get("manage_stock") is not None else False),
                "stock_status": (str(product_data.get("stock_status") or "").strip()
                                 or "instock"),
                # v88-C: 상품 타입(자사 결제형 simple) — 미지정이면 기존 동작 불변.
                "product_type": product_data.get("product_type") or "",
            }

            prod = woocommerce_client.prepare_product_data(catalog_row, sell_price_krw)
            upload_resp = woocommerce_client.upsert_product(prod)
            ext_id = None
            ext_url = None
            if isinstance(upload_resp, dict):
                ext_id = str(upload_resp.get("id") or "").strip() or None
                ext_url = str(upload_resp.get("permalink") or upload_resp.get("url") or "").strip() or None
            return UploadResult(
                market="woocommerce",
                success=True,
                message="WooCommerce 업로드 성공",
                external_product_id=ext_id,
                external_url=ext_url,
            )
        except ImportError:
            _pending_queue.append({"market": "woocommerce", "data": product_data})
            logger.info("WooCommerce 클라이언트 없음 — 큐에 적재 완료 (큐 크기: %d)", len(_pending_queue))
            return UploadResult(
                market="woocommerce",
                success=False,
                queued=True,
                message="지금은 WooCommerce에 올릴 수 없어요. 문의해 주세요.",
                error_code="module_missing",
                hint=_MARKET_TOKEN_HINTS.get("woocommerce"),
            )
        except Exception as exc:
            logger.warning("WooCommerce 업로드 오류: %s", exc)
            return UploadResult(
                market="woocommerce",
                success=False,
                message="WooCommerce에 올리지 못했어요. 잠시 뒤 다시 등록해 주세요.",
                error_code="api_error",
                hint=_RETRY_HINT,
                details=_admin_detail(exc),
            )

    def _upload_shopify(self, product_data: Dict[str, Any]) -> UploadResult:
        """Shopify 업로드 (Phase 183/190: src.markets.adapters.shopify 실연동 사용)."""
        try:
            from src.markets.adapters.base import ListingPayload
            from src.markets.adapters.shopify import ShopifyAdapter

            # F42a: 예전엔 `price or price_original` — **원가 그대로**였다(실측 $4.10).
            #   판매가 산정식은 하나뿐이고(`sell_price_in`), 못 내면 **등록하지 않는다.**
            store_cur = (os.getenv("SHOPIFY_STORE_CURRENCY", "").strip().upper()
                         or "USD")     # US 스토어 기준. 다른 통화면 env로 지정한다.
            price, _why = self.sell_price_in(product_data, store_cur, market="shopify")
            if price is None:
                return UploadResult(
                    market="shopify", success=False, error_code="price_unresolved",
                    message=f"판매가를 정하지 못해 등록하지 않았습니다 — {_why}",
                    hint=("원가·통화·환율을 확인하세요. 원가 그대로 올리면 마진·배송비가 빠져 "
                          "팔수록 손해입니다."))

            # F42d 실측(오너 2026-09-20): Shopify(US 스토어)에 **한국어 제목**이 올라갔다.
            #   미국 손님은 그 제목을 못 읽는다 — 「원문 사용」은 답이 아니다(오너).
            #   영문 제목이 없으면 **등록하지 않는다.** 한글이 섞여 있으면 영문 제목이 아니다
            #   (호스트별 짐작이 아니라 **글자로 재는** 판정이다).
            #   2026-09-28: 한·중·일 글자 전체로 넓혔다(`shopify_title` — 사전검증과 같은 함수).
            _title = shopify_title(product_data)
            if not _title:
                return UploadResult(
                    market="shopify", success=False, error_code="title_not_english",
                    message=SHOPIFY_TITLE_MSG, hint=SHOPIFY_TITLE_HINT)

            payload = ListingPayload(
                title=_title,
                # v86-O: 셀러가 꾸민 상세(블록→description_html, _payload_for_market서 주입)를
                #   Shopify body_html로 반영. 블록 없으면 기존 plain description 폴백(회귀 0).
                description=str(product_data.get("description_html") or product_data.get("description") or "").strip(),
                price=price,
                # F42a: 통화도 **스토어 통화**다. 공급사 통화를 그대로 내면 숫자는 그대로인데
                #   스토어가 제 통화로 읽어 값이 통째로 달라진다.
                currency=store_cur,
                sku=str(product_data.get("sku") or product_data.get("asin") or "").strip(),
                qty=int(product_data.get("qty") or 0),
                options={
                    "images": product_data.get("images") if isinstance(product_data.get("images"), list) else [],
                    "localized": product_data.get("localized") if isinstance(product_data.get("localized"), dict) else {},
                    "product_type": str(product_data.get("category") or "").strip(),
                    "vendor": str(product_data.get("brand") or "").strip(),
                    "tags": product_data.get("keywords") if isinstance(product_data.get("keywords"), list) else [],
                    "idempotency_key": product_data.get("idempotency_key")
                    or product_data.get("sku")
                    or product_data.get("asin")
                    or draft_url(product_data),          # F39: 이름이 뭐든 꺼낸다
                },
            )

            adapter = ShopifyAdapter()
            validation = adapter.validate_listing(payload)
            if not validation.ok:
                return UploadResult(
                    market="shopify",
                    success=False,
                    message=validation.message,
                    error_code="validation_failed",
                    hint=_SHOPIFY_PRODUCT_HINT,
                )

            result = adapter.upload_product(payload)
            if not result.ok:
                # 캐너리는 **응답 원문**이 근거다 — 요약 한 줄로 뭉개지 않고 마켓이 준 사유를 그대로 남긴다.
                #   다만 그 원문(응답 번호·본문·내부 상태 이름)은 판매자가 읽을 말이 아니다 — 기록에 남기고 관리자에게만 싣는다.
                _raw = result.raw if isinstance(result.raw, dict) else {}
                _det = [x for x in (
                    f"HTTP {_raw['http_status']}" if _raw.get("http_status") else "",
                    str(_raw.get("reason") or "").strip()[:500],
                    f"상태 {_raw['status']}" if _raw.get("status") and not _raw.get("http_status") else "",
                    str(_raw.get("error") or "").strip()[:300],
                ) if x]
                logger.warning("Shopify 업로드 실패: %s", " · ".join(_det) or "(사유 없음)")
                _http = int(_raw.get("http_status") or 0)
                _later = _http == 429 or _http >= 500 or _raw.get("status") in ("network_error", "internal_error")
                # 연결 정보·권한·상점 주소(401·403·404)가 아닌 거절은 상품 내용 문제다 — 문장이 「상품 정보를 확인」인데 힌트가 키를 다시 넣으라면 두 말이 된다.
                _product = 400 <= _http < 500 and _http not in (401, 403, 404, 429)
                return UploadResult(
                    market="shopify",
                    success=False,
                    message=result.message,
                    error_code="api_error",
                    hint=(_RETRY_HINT if _later else _SHOPIFY_PRODUCT_HINT if _product
                          else _MARKET_TOKEN_HINTS["shopify"]),
                    details=_det if _viewer_admin() else [],
                )

            admin_url = str(result.raw.get("admin_url") or "").strip()
            storefront_url = str(result.raw.get("storefront_url") or "").strip() or None
            suffix = f" · 관리자: {admin_url}" if admin_url else ""
            return UploadResult(
                market="shopify",
                success=True,
                message=f"쇼피파이 업로드 성공 (ID: {result.external_id}){suffix}",
                external_product_id=str(result.external_id) if result.external_id else None,
                external_url=storefront_url or (admin_url if admin_url else None),
            )
        except Exception as exc:
            logger.warning("Shopify 업로드 오류: %s", exc)
            return UploadResult(
                market="shopify",
                success=False,
                message="쇼피파이에 올리지 못했어요. 잠시 뒤 다시 등록해 주세요.",
                error_code="api_error",
                hint=_RETRY_HINT,
                details=_admin_detail(exc),
            )

    @staticmethod
    def get_pending_queue() -> List[Dict[str, Any]]:
        """현재 대기 큐 반환."""
        return list(_pending_queue)

    @staticmethod
    def clear_pending_queue() -> int:
        """대기 큐 초기화. 초기화된 항목 수 반환."""
        count = len(_pending_queue)
        _pending_queue.clear()
        return count
