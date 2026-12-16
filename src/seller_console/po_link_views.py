"""결제 카드 화면(`/seller/po/<토큰>`) — 결제창이 안 떴을 때 가는 길: 변형 링크 + 칸별 값(칸마다 따로 복사).

오너 브리프 2026-12-16 21:14 · 3. 관리자 로그인만. 처음 연 로그인이 `po_link.VIEW_MIN` 분 동안만 볼 수 있다.
"""
from __future__ import annotations

from flask import abort, make_response, redirect, render_template, session

from .views import bp


def _admin() -> bool:
    from src.auth.admin_resolver import is_admin_session
    return bool(session.get("user_id")) and is_admin_session(session)[0]


@bp.route("/po/<token>", methods=["GET"])
def po_card(token: str):
    if not session.get("user_id"):
        return redirect(f"/auth/login?next=/seller/po/{token}")
    if not _admin():
        abort(403)
    from src.services import po_link as PL
    out = {"ok": False} if token == "gone" else PL.open_link(token, who=str(session.get("user_id")))
    if not out.get("ok"):
        resp = make_response(render_template("po_card.html", gone=True), 410)
    else:
        p = out["payload"]
        resp = make_response(render_template(
            "po_card.html", gone=False, p=p, rows=PL.fields(p), direct=out.get("redirect"), minutes_left=out.get("minutes_left"),
            paths=out.get("paths") or (), view_min=PL.VIEW_MIN))
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Referrer-Policy"] = "no-referrer"
    return resp
