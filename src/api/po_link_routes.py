"""결제창 직행 짧은 주소 — 맡기기(서버 전용)와 열기(오너 로그인). 오너 브리프 2026-12-16 21:14 · 3.

  POST /api/po-link      머리말 `X-Cron-Secret` — 서버(주문 카드)가 결제 값을 맡기고 짧은 주소를 받는다.
  GET  /go/<토큰>        오너(관리자) 로그인 필요 — 처음 누르면 가게 결제 주소로 넘긴다(직행 길이 있는 엔진).
                         직행 길이 없거나 두 번째로 누르면 칸별 값 화면(`/seller/po/<토큰>`)으로.
손님 값은 응답 본문·로그·주소 어디에도 싣지 않는다(넘기는 가게 주소 한 곳만 예외 — 그 주소는 오너 브라우저로만 간다).
"""
from __future__ import annotations

import os

from flask import Blueprint, jsonify, make_response, redirect, request, session

bp = Blueprint("po_link", __name__)


def _cron_ok() -> bool:
    secret = os.getenv("CRON_SECRET")
    return bool(secret) and request.headers.get("X-Cron-Secret", "") == secret


def _base() -> str:
    return (os.getenv("APP_BASE_URL", "") or "https://kohganepercentiii.com").strip().rstrip("/")


@bp.route("/api/po-link", methods=["POST"])
def po_link_put():
    if not _cron_ok():
        return jsonify({"ok": False, "why": "unauthorized"}), 401
    from src.services import po_link as PL
    out = PL.put(request.get_json(silent=True) or {}, by="server")
    if not out.get("ok"):
        return jsonify(out), 400
    return jsonify({"ok": True, "url": _base() + out["path"], "expires_at": out["expires_at"], "engine": out["engine"],
                    "direct": out["direct"],
                    # 텔레그램에 실을 때 미리보기를 끄라는 표시(미리보기 봇이 주소를 먼저 열면 한 번이 닳는다 — 로그인이 없어 열리지는 않지만 끈다)
                    "telegram": {"disable_web_page_preview": True}})


def _no_store(resp):
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp


@bp.route("/go/<token>", methods=["GET"])
def po_link_go(token: str):
    from src.auth.admin_resolver import is_admin_session
    if not session.get("user_id"):
        return _no_store(redirect(f"/auth/login?next=/go/{token}"))
    ok, _why = is_admin_session(session)
    if not ok:
        return _no_store(make_response("이 주소는 운영자만 열 수 있어요.", 403))
    from src.services import po_link as PL
    out = PL.open_link(token, who=str(session.get("user_id")))
    if not out.get("ok"):
        return _no_store(redirect("/seller/po/gone"))
    if out.get("first") and out.get("redirect"):
        return _no_store(redirect(out["redirect"]))
    return _no_store(redirect(f"/seller/po/{token}"))
