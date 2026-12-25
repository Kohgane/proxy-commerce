"""L1(오너 2026-10-05) — 비로그인 공개 페이지: /pricing · /terms · /privacy · /contact(noindex 아님).

카카오쇼핑(톡스토어) 연동 솔루션사·ESM(지마켓·옥션) 셀링툴사 심사자가 로그인 없이 서비스를 확인한다.
루트(/) 랜딩은 기존 `landing.html`(비로그인 → 랜딩, 로그인 → 콘솔)에 L1 섹션(`public/_l1_*.html`)을 넣는다.
`site_info`는 모든 템플릿에 들어간다(공통 푸터 `public/_site_footer.html`).
"""
from __future__ import annotations

from flask import Blueprint, render_template, request

from . import site_info

bp = Blueprint("public_site", __name__, template_folder="templates", static_folder="static",
               static_url_path="/public-static")

# 연동 상태(정직): live = 지금 **상품 등록**이 셀러 본인 키로 도는 마켓(주문은 쿠팡·스마트스토어만 자기 키로 읽어 오고, 송장 전송은 아직 오너 계정만 —
#   `orders/sync_service.OrderSyncService.can_sync`), soon = 아직 안 되는 마켓.
#   NEED_API = soon 가운데 마켓의 API 승인이 있어야 자동 등록이 되는 곳(그 전에는 자동 등록 불가 — 「준비 중」과 다른 말로 적는다).
MARKETS_LIVE = ("쿠팡", "네이버 스마트스토어", "Shopify", "WooCommerce")
MARKETS_SOON = ("지마켓·옥션(ESM)", "카카오 톡스토어", "11번가", "롯데온")
MARKETS_NEED_API = ("지마켓·옥션(ESM)", "카카오 톡스토어")


def markets_hand_sheet() -> tuple:
    """NEED_API 가운데, 가입한 셀러가 콘솔에서 **등록 시트**(직접 넣을 값 점검)를 실제로 열 수 있는 곳.
    등록부에 자동 등록 불가 마켓으로 올라 있고 시트 모듈이 그 마켓을 맡을 때만 — 그 길이 없으면 빈 값(문장을 그리지 않는다)."""
    from src.markets import esm_sheet, registry
    names = {m.public_name for m in registry.hand_only() if m.id in esm_sheet.MARKETS}
    return tuple(n for n in MARKETS_NEED_API if n in names)


@bp.app_context_processor
def _inject_site_info():
    out = {"pub_t": _pub_t}                              # 랜딩(`/`)은 이 blueprint 밖에서 그려진다 — 공개 문장(`pub.*`)을 거기서도 읽게
    try:
        out["site_info"] = site_info.info()
    except Exception:                                    # noqa: BLE001 — 푸터가 페이지를 깨지 않게
        out["site_info"] = {}
    return out


def _pub_t(key: str, lng: str | None = None) -> str:
    """공개 페이지 문장(`pub.*`, 한국어·영어 한 벌) — 언어를 안 주면 이 요청의 언어."""
    from src.seller_console.i18n import request_lang, t
    return t(key, lng or request_lang(request))


@bp.context_processor
def _inject_public_lang():
    """공개 페이지 윗줄 메뉴·푸터의 언어 — 콘솔과 같은 함수(`?lang=`이 먼저, 없으면 `kgp_lang` 쿠키, 기본 한국어)."""
    from src.seller_console.i18n import request_lang, t
    lang = request_lang(request)
    return {"pub_lang": lang, "pub_t": lambda key, lng=lang: t(key, lng)}


def landing_context() -> dict:
    """랜딩(`/`)에 넣는 L1 재료 — 실측 숫자 3개 · 연동/준비 중 마켓."""
    from . import stats
    return {"l1_stats": stats.live(), "l1_live": MARKETS_LIVE, "l1_soon": MARKETS_SOON,
            "l1_need_api": MARKETS_NEED_API, "l1_hand_sheet": markets_hand_sheet()}


@bp.get("/pricing")
def pricing():
    from src.utils.app_shell import is_app_request
    plans = site_info.plans()
    if is_app_request(request):                          # 앱에서는 결제를 받지 않는다 — 쓸 수 있는 무료 한도만 적는다
        plans = {"free": plans["free"]}
    return render_template("public/pricing.html", plans=plans,
                           live=MARKETS_LIVE, page="pricing", pay_ready=site_info.pay_ready())


@bp.get("/terms")
def terms():
    return render_template("public/terms.html", page="terms", free_limits=site_info.plans()["free"]["limits"])


def page_lang() -> str:
    """감독 12-04 저녁 8(출시 174개국): /privacy · /contact 영어판 — `?lang=en|ko`가 먼저, 없으면 언어 쿠키(`kgp_lang`), 기본 한국어(정본)."""
    q = str(request.args.get("lang") or "").strip().lower()
    if q in ("en", "ko"):
        return q
    return "en" if str(request.cookies.get("kgp_lang") or "").strip().lower() == "en" else "ko"


def _bilingual(name: str, page: str, **ctx):
    lang = page_lang()
    tpl = f"public/{name}_en.html" if lang == "en" else f"public/{name}.html"
    return render_template(tpl, page=page, page_lang=lang, lang_switch=True, **ctx)


@bp.get("/privacy")
def privacy():
    return _bilingual("privacy", "privacy")


@bp.get("/contact")
def contact():
    return _bilingual("contact", "contact")


@bp.get("/account-deletion")
def account_deletion():
    """로그인 없이 보는 계정 삭제 안내(구글 플레이 데이터 보안 양식이 요구하는 공개 주소) — 삭제 요청은 콘솔 `/seller/me/delete`가 받는다."""
    from src.services import account_delete as AD
    return _bilingual("account_deletion", "account-deletion", scope_delete=AD.SCOPE_DELETE, scope_keep=AD.SCOPE_KEEP,
                      confirm_word=AD.CONFIRM_WORD)
