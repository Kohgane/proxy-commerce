"""src/pricing/cron.py — 자동 재가격 cron 라우트 (Phase 136).

라우트:
    POST /cron/reprice   — Render Cron Job 또는 외부 스케줄러 훅
"""
from __future__ import annotations

import logging
import os
import threading as _threading

from flask import Blueprint, jsonify, request

logger = logging.getLogger(__name__)

cron_bp = Blueprint("pricing_cron", __name__, url_prefix="/cron")


@cron_bp.post("/operator-price-holds")
def operator_price_holds():
    """Only the pinned vault GitHub workflow may replace the shared hold policy."""
    import json
    import time
    from src.services import percenty_hold_sync as sync
    from src.services.percenty_takeover import Hold
    from src.services.percenty_takeover_holds import _unique_object
    if not sync.enabled():
        return jsonify(ok=False, error="operator_holds_sync_disabled"), 503
    if request.content_length is not None and request.content_length > sync.MAX_BODY:
        return jsonify(ok=False, error="operator_holds_payload_too_large"), 413
    auth = request.headers.get("Authorization", "")
    try:
        claims = sync.verify_token(auth[7:] if auth.startswith("Bearer ") else "")
    except Hold:
        return jsonify(ok=False, error="operator_holds_sender_invalid"), 401
    if request.mimetype != "application/json":
        return jsonify(ok=False, error="operator_holds_json_required"), 415
    raw = request.stream.read(sync.MAX_BODY + 1)
    if len(raw) > sync.MAX_BODY:
        return jsonify(ok=False, error="operator_holds_payload_too_large"), 413
    try:
        data = json.loads(raw, object_pairs_hook=_unique_object)
        incoming = sync.envelope(data, claims, now=time.time())
        changed = sync.save(incoming)
        return jsonify(ok=True, updated=changed, receipt=sync.receipt(data))
    except Hold as exc:
        code = str(exc)
        status = 503 if "store_" in code else 409 if "delivery_" in code else 400
        return jsonify(ok=False, error=code), status
    except (ValueError, TypeError, KeyError):
        return jsonify(ok=False, error="operator_holds_payload_invalid"), 400


@cron_bp.post("/reprice")
def reprice():
    """자동 재가격 실행.

    헤더 ``X-Cron-Secret`` 이 ``CRON_SECRET`` 환경변수와 일치해야 실행.

    Query Params:
        dry_run=1|0  — 환경변수 PRICING_DRY_RUN 오버라이드
    """
    from hmac import compare_digest
    secret = os.getenv("CRON_SECRET", "")
    provided = request.headers.get("X-Cron-Secret", "")
    if not secret.strip() or not compare_digest(provided.encode(), secret.encode()):
        return jsonify({"ok": False, "error": "Unauthorized"}), 401

    # dry_run 파라미터
    dry_run_param = request.args.get("dry_run")
    if dry_run_param is not None:
        dry_run = dry_run_param == "1"
    else:
        dry_run = None  # 엔진에서 PRICING_DRY_RUN 환경변수 사용

    # Z8(오너 2026-10-08 워커 교착): 엔진은 요청 밖(백그라운드, 동시 1개) — 요청은 즉시 202 / 진행 중이면 409.
    def _work():
        from src.pricing.engine import PricingEngine, preview_result
        try:
            results = PricingEngine().evaluate(dry_run=dry_run)
        except Exception as exc:
            logger.error("재가격 엔진 오류: %s", exc)
            return {"ok": False, "error": f"재가격 실행 중 오류: {type(exc).__name__}: {str(exc)[:200]}"}
        _send_summary_notification(results)              # 요약 알림 발송
        return preview_result(results)

    from src.utils import bg_job
    started, state = bg_job.start("reprice", _work)
    return bg_job.accepted("reprice", started, state)


# 오너 12-03 감독 3: `/cron/sourcing-monitor`는 지웠다 — 부르는 곳이 없었다(수집 기록 재확인 흔적 1줄 · 10-22).
#   매일 실측은 오라클 일과(daily_live) → 장부 「소싱처 실측」 → 판매중 판정·하루 한 통 요약(`ss_sale_margin.daily_summary`)으로 한 길.


@cron_bp.post("/supabase-backup")
def supabase_backup_cron():
    """PG(1차 저장소) → Google Sheets **읽기전용 백업** 일 1회 스냅샷 덤프.

    헤더 ``X-Cron-Secret`` 이 ``CRON_SECRET`` 환경변수와 일치해야 실행(미설정 시 허용).
    PG 미설정/시트 미설정이면 정직 사유 반환(가짜 성공 0).
    """
    cron_secret = os.getenv("CRON_SECRET")
    if cron_secret:
        if request.headers.get("X-Cron-Secret", "") != cron_secret:
            return jsonify({"ok": False, "error": "Unauthorized"}), 401
    # Z8 같은 유형: 전체 테이블 덤프를 요청 안에서 — 백그라운드(동시 1개)로.
    def _work():
        from src.db.backup import backup_to_sheets
        try:
            return backup_to_sheets()
        except Exception as exc:
            logger.error("Supabase 백업 오류: %s", exc)
            return {"ok": False, "error": f"백업 실행 중 오류: {type(exc).__name__}: {str(exc)[:200]}"}

    from src.utils import bg_job
    started, state = bg_job.start("supabase-backup", _work)
    return bg_job.accepted("supabase-backup", started, state)


@cron_bp.get("/jobs")
def cron_jobs():
    """Z8: 크론 작업 마지막 상태(시작·끝·elapsed_ms·결과·오류) — `X-Cron-Secret` 필요(키 미설정 시 허용, 다른 크론과 같은 규칙)."""
    cron_secret = os.getenv("CRON_SECRET")
    if cron_secret and request.headers.get("X-Cron-Secret", "") != cron_secret:
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    from src.utils import bg_job
    return jsonify({"ok": True, "jobs": bg_job.all_views()})


# 크론 틱 공유 벽시계 예산 — 외부 크론(cron-job.org 30s)이 두 작업(번역 드레인 + 파일럿 마감) 스택을
# 타임아웃 시키지 않도록 한 요청 전체를 벽시계로 캡([[동기 대량 라우트 타임아웃 지뢰]] 재발 대응).
#   ※ 항목당 최악 지연(번역 W10 8s · 파일럿 수집+사이드로드 수초)이 있어, 예산 도달 후 진행중 1건이 초과할 수
#     있다. cron이 여전히 빨강이면 CRON_TICK_BUDGET_SEC를 낮춘다(30s 계약 우선). 남은 건은 다음 틱 재개.
# cron-job.org의 30초 타임아웃은 **플랫폼 하드 상한**(못 늘림). 틱은 즉시 202 반환 + 실작업(번역 드레인 +
# 파일럿 부활/마감)은 **백그라운드 스레드**로 — 30초 내 응답 보장이 유일한 계약([[동기 대량 라우트 타임아웃 지뢰]]).
#   진입 가드: 이전 틱 미완이면 스킵(중복 스레드 금지). 스레드는 벽시계 예산으로 자기종료(락 무한 점유 방지).
#   ★ 다중 워커 안전의 근본은 멱등성(번역 SKIP LOCKED 리스 · 파일럿 WC 상태) — 락은 워커 내 중복 방지용.
_CRON_TICK_BUDGET_DEFAULT = 45.0   # 스레드 자기종료 상한(응답 아님). 크론 간격(60s)·워커 타임아웃(120s) 아래.
_DRAIN_SHARE_DEFAULT = 20.0        # 번역 드레인 몫(상한). 파일럿 부활/마감이 굶지 않게 나머지 예약.
_PILOT_MIN_SEC = 5.0              # 파일럿에 예약하는 최소 예산(부활 패스가 매 틱 돌게).

_tick_lock = _threading.Lock()     # 워커 내 중복 틱 진입 가드
_last_tick: dict = {}              # 최근 틱 소요/결과(로그·진단) — 어느 작업이 오래 걸렸는지 실측


def _tick_budget_sec() -> float:
    try:
        v = float(os.getenv("CRON_TICK_BUDGET_SEC", "") or _CRON_TICK_BUDGET_DEFAULT)
        return v if v > 0 else _CRON_TICK_BUDGET_DEFAULT
    except (TypeError, ValueError):
        return _CRON_TICK_BUDGET_DEFAULT


def _drain_share_sec() -> float:
    try:
        v = float(os.getenv("TRANSLATE_DRAIN_BUDGET_SEC", "") or _DRAIN_SHARE_DEFAULT)
        return v if v > 0 else _DRAIN_SHARE_DEFAULT
    except (TypeError, ValueError):
        return _DRAIN_SHARE_DEFAULT


def _run_full_tick(app, limit: int, pilot_chunk: int, tick_budget: float) -> dict:
    """실작업(번역 드레인 + 파일럿 부활·마감)을 벽시계 예산 안에서 수행. **락은 호출부가 잡고, 여기서 반드시 해제.**

    per-작업 소요시간을 로그로 남긴다(어느 작업이 30s를 넘겼는지 실측). 예외는 삼키되 사유 기록(조용한 정지 금지).
    """
    import time as _t
    t0 = _t.monotonic()
    result: dict = {"limit": limit}
    from src.services import workers as _w
    _leased = False
    try:
        # W2: 서비스 간 단일 실행 — 외부 크론이 두 서비스를 불러도 한 곳만 돈다(나머지는 기록만 남기고 건너뜀).
        _leased = _w.lease("translate-pilot-tick", ttl=int(tick_budget) + 30)
        if not _leased:
            result["skipped"] = "다른 서비스가 틱을 돌리는 중"
            logger.info("틱 건너뜀: 다른 서비스가 리스 보유(translate-pilot-tick)")
            return result
        with app.app_context():
            # Y14-e(오너 10-20 「배포 뒤 틱 값 6개」): 문지기 기록은 백그라운드 일을 시작할 때만 남아 **일 없는 틱의 유휴값**이 없었다 —
            #   틱마다 맨 앞(드레인 전)에 인스턴스 합계를 한 줄(`rss:gate` job=tick-idle · 최근 200줄 그대로).
            try:
                from src.utils import bg_job as _bgi, rss as _rssi
                _okm, _cur, _lim = _rssi.start_ok()
                _bgi._gate_log("tick-idle", _okm, _cur, _lim)
                _rssi.note_idle_floor(_cur)          # 순찰 106-A2: 일 없이 높은 바닥이 이어지면 워커를 갈아끼운다(gunicorn post_request)
            except Exception:                      # noqa: BLE001 — 기록 실패가 틱을 막지 않는다
                pass
            drain_budget = max(4.0, min(_drain_share_sec(), tick_budget - _PILOT_MIN_SEC))
            try:
                from src.seller_console.translate_worker import drain_once
                d = drain_once(limit=limit, time_budget_sec=drain_budget)
            except Exception as exc:               # noqa: BLE001 — 조용한 실패 금지
                logger.error("번역 드레인 오류(백그라운드): %s", exc)
                d = {"ok": False, "error": str(exc), "processed": 0}
            # Y11-D(오너 10-14): 이미지 번역 큐는 이 틱이 깨운 적이 없었다 — 접수·「다시 번역」 때만 돌아서, 상한이 풀려도(카운터 정정)
            #   대기 114장이 그대로 섰다. 틱마다 깨운다(이미 돌고 있으면 그대로 · 상한이 찼으면 꺼냈다가 대기로 되돌린다 · 별도 스레드).
            try:
                from src.services import image_translate_auto as _ita
                if os.getenv("IMAGE_TRANSLATE_AUTO_SYNC") != "1":
                    _ita.kick()
                    result["imgko_kick"] = True
            except Exception as exc:               # noqa: BLE001 — 이미지 큐 깨우기 실패가 번역 틱을 막지 않는다
                logger.warning("이미지 번역 큐 깨우기 실패(틱은 계속): %s", exc)
            # Y11-S(오너 2026-10-16 07:46): 쿠팡 상세 갱신 큐(번역 대기·승인 후 자동 갱신)도 이 틱(10분)이 깨운다 — 크론을 따로
            #   걸지 않는다. 큐가 비었으면 아무것도 안 하고, 이미 돌고 있으면 그대로(동시 1개 · 별도 스레드 · 메모리 상한 지킴).
            try:
                from src.services import coupang_detail_refresh as _cdr
                if _cdr.queue_rows():
                    from src.api.media_cron import _drain_coupang_detail
                    from src.utils import bg_job as _bg
                    _started, _st = _bg.start("coupang-detail-refresh", _drain_coupang_detail)
                    result["coupang_detail_kick"] = bool(_started)
            except Exception as exc:               # noqa: BLE001 — 쿠팡 큐 깨우기 실패가 번역 틱을 막지 않는다
                logger.warning("쿠팡 상세 갱신 큐 깨우기 실패(틱은 계속): %s", exc)
            # Y11-V(오너 2026-10-16 19:12): 네이버 본문 자동 다시 보내기 큐도 같은 틱이 깨운다(판매중일 때만 · 같은 본문 1회).
            try:
                from src.services import naver_detail_refresh as _ndr
                if _ndr.queue_rows():
                    from src.api.media_cron import _drain_naver_detail
                    from src.utils import bg_job as _bg
                    _started, _st = _bg.start("naver-detail-refresh", _drain_naver_detail)
                    result["naver_detail_kick"] = bool(_started)
            except Exception as exc:               # noqa: BLE001 — 네이버 큐 깨우기 실패가 번역 틱을 막지 않는다
                logger.warning("네이버 본문 갱신 큐 깨우기 실패(틱은 계속): %s", exc)
            # Y13-F F1: 쿠팡 일일 옵션 한도 이월 — KST 00:10 이후에만 줄이 나온다(같은 등록 입구로 한 줄씩).
            try:
                from src.services import coupang_option_quota as _coq
                if _coq.carry_due():
                    from src.services import oneshot_ops as _one
                    from src.utils import bg_job as _bg
                    _started, _st = _bg.start("coupang-option-carry", _one.carry_drain)
                    result["option_carry_kick"] = bool(_started)
            except Exception as exc:               # noqa: BLE001 — 이월 깨우기 실패가 번역 틱을 막지 않는다
                logger.warning("쿠팡 옵션 이월 깨우기 실패(틱은 계속): %s", exc)
            # 오너 11-26 감독 1: 짧은 링크를 렌더 IP에서 펴 보는 실측 — 빌드마다 한 번(읽기만 · /health/deep `link_probe`)
            try:
                from src.services import link_selfprobe as _lsp
                from src.utils.build_info import get_build_sha as _gbs
                _b = _gbs()
                if _lsp.due(_b):
                    # 요청 한 번짜리(타임아웃 있음) — 무거운 잡 자리(bg_job)를 쓰지 않고 데몬 스레드 하나로(다른 잡 자리를 막지 않게)
                    result["link_selfprobe_kick"] = _lsp.kick(_b)
            except Exception as exc:               # noqa: BLE001 — 실측 실패가 번역 틱을 막지 않는다
                logger.warning("링크 자가 실측 깨우기 실패(틱은 계속): %s", exc)
            # 오너 11-25 감독 2: 타오바오 자동 보강 줄 — 스레드가 죽었거나 시작 못 한 초안을 틱이 마저 돌린다(최대 3건 · 켜져 있을 때만)
            try:
                from src.services import taobao_auto as _tba
                if _tba.enabled() and _tba.queue_rows():
                    from src.utils import bg_job as _bg
                    _started, _st = _bg.start("taobao-auto-drain", _tba.drain)
                    result["taobao_auto_kick"] = bool(_started)
            except Exception as exc:               # noqa: BLE001 — 보강 줄 깨우기 실패가 번역 틱을 막지 않는다
                logger.warning("타오바오 자동 보강 줄 깨우기 실패(틱은 계속): %s", exc)
            if os.getenv("ORDER_SYNC_ENABLED") == "1":
                try:
                    from src.seller_console.orders.sync_service import order_sync_tick
                    from src.utils import bg_job as _bg
                    result["order_sync_kick"] = _bg.start("order-sync", order_sync_tick)[0]
                except Exception as exc:
                    logger.warning("주문 동기화 시작 실패: %s", type(exc).__name__)
            if os.getenv("SELLER_ORDER_SYNC_ENABLED", "1") == "1":
                try:
                    from src.seller_console.orders.sync_service import own_sync_tick
                    from src.utils import bg_job as _bg
                    result["own_order_sync_kick"] = _bg.start("own-order-sync", own_sync_tick)[0]
                except Exception as exc:
                    logger.warning("셀러 주문 동기화 시작 실패: %s", type(exc).__name__)
            if os.getenv("CS_SCHEDULER_ENABLED") == "1":
                try:
                    from src.cs_bot.scheduler import market_poll_tick
                    from src.utils import bg_job as _bg
                    result["cs_market_kick"] = _bg.start("cs-market-poll", market_poll_tick)[0]
                except Exception as exc:
                    logger.warning("마켓 문의 수집 시작 실패: %s", exc)
            # 오너 11-25 15:56 ③: 쿠팡 승인 결과 지켜보기(읽기만 · 줄이 있을 때만 · 최대 10건) — 반려면 그 상품 카드로 푸시 1번
            try:
                from src.services import coupang_review_watch as _crw
                if _crw.rows():
                    from src.utils import bg_job as _bg
                    _started, _st = _bg.start("coupang-review-watch", _crw.tick)
                    result["review_watch_kick"] = bool(_started)
            except Exception as exc:               # noqa: BLE001 — 지켜보기 실패가 번역 틱을 막지 않는다
                logger.warning("쿠팡 승인 지켜보기 깨우기 실패(틱은 계속): %s", exc)
            # 오너 11-30 감독 7: 스마트스토어 재개분 2시간 지켜보기(읽기만 · 줄이 있을 때만) — 판매중지·금지로 돌아가면 그 상품만 반려 목록
            try:
                from src.services import ss_relist_watch as _srw
                if _srw.rows():
                    from src.utils import bg_job as _bg
                    _started, _st = _bg.start("ss-relist-watch", _srw.tick)
                    result["relist_watch_kick"] = bool(_started)
            except Exception as exc:               # noqa: BLE001 — 지켜보기 실패가 번역 틱을 막지 않는다
                logger.warning("스스 재개 지켜보기 깨우기 실패(틱은 계속): %s", exc)
            # 오너 12-03 감독 3: 매일 실측 끊김 감시 — 장부 「소싱처 실측」을 이틀 넘게 못 받았으면 하루 한 통(상태 읽기만)
            try:
                from src.services import ss_sale_margin as _ssm
                from src.seller_console import smartstore_routing as _ssr
                result["live_stale"] = {s_: _ssm.live_stale_check(s_) for s_ in _ssr.STORES}
            except Exception as exc:               # noqa: BLE001 — 감시 실패가 번역 틱을 막지 않는다
                logger.warning("매일 실측 끊김 감시 실패(틱은 계속): %s", exc)
            # 오너 12-03 오후 감독 4: 「오늘 누를 것」 한 번 누름 — 도는 일이 끝났으면 다음 일(멈췄으면 이어서도 멈춤)
            try:
                from src.services import today_chain as _tc
                from src.seller_console import smartstore_routing as _ssr2
                result["today_chain"] = {s_: _tc.tick(s_) for s_ in _ssr2.STORES}
            except Exception as exc:               # noqa: BLE001
                logger.warning("오늘 누를 것 이어서 틱 실패(틱은 계속): %s", exc)
            # 오너 12-04 감독 2: 쿠팡 자동 값 올리기(앱 쿠팡 값 맞추기 길) — 두 계정 따로 · 하루 한 번 · 2시간 승인완료 다시 읽기
            try:
                from src.services import cp_sale_fix as _cpf
                result["cp_auto"] = _cpf.tick()
            except Exception as exc:               # noqa: BLE001
                logger.warning("쿠팡 자동 값 올리기 틱 실패(틱은 계속): %s", exc)
            # 감독 12-09 아침 6: 앱 공유로 받아 둔 줄 가운데 아직 못 담은 것(서버가 다시 떠서 스레드가 사라진 줄)을 이어서 담는다
            try:
                from src.services import share_inbox as _si
                result["share_inbox"] = _si.sweep()
            except Exception as exc:               # noqa: BLE001 — 이어 담기 실패가 번역 틱을 막지 않는다
                logger.warning("공유 받은 줄 이어 담기 실패(틱은 계속): %s", exc)
            # Y11X(오너 2026-10-17): 한 장짜리 일회성 작업(이 장만 다시 다듬기 · 이 장만 OCR 다시 판정) — 줄이 있을 때만.
            try:
                from src.services import oneshot_ops as _one
                if _one.queue_rows():
                    from src.utils import bg_job as _bg
                    _started, _st = _bg.start("oneshot-ops", _one.drain)
                    result["oneshot_kick"] = bool(_started)
            except Exception as exc:               # noqa: BLE001 — 일회성 작업 깨우기 실패가 번역 틱을 막지 않는다
                logger.warning("일회성 작업 깨우기 실패(틱은 계속): %s", exc)
            # 오너 11-27 02:07 ②③: 관리자 긴 작업(셰고가 목록·판매 재개·타오바오 재보강) — 하트비트가 멈춘 줄을 이어서(처음부터 아님)
            try:
                from src.services import durable_job as _dj
                result["durable_jobs"] = _dj.tick()
            except Exception as exc:               # noqa: BLE001 — 긴 작업 깨우기 실패가 번역 틱을 막지 않는다
                logger.warning("긴 작업 이어하기 실패(틱은 계속): %s", exc)
            drain_sec = _t.monotonic() - t0
            pilot_budget = tick_budget - (_t.monotonic() - t0)
            if pilot_budget >= _PILOT_MIN_SEC:
                try:
                    pf = _run_pilot_finish_tick(chunk=pilot_chunk, time_budget_sec=pilot_budget)
                except Exception as exc:           # noqa: BLE001
                    logger.warning("파일럿 마감 피기백 스킵(백그라운드): %s", exc)
                    pf = {"skipped": str(exc)}
            else:
                pf = {"skipped": f"번역이 예산 사용({drain_sec:.1f}s) — 다음 틱에서 파일럿"}
            total = _t.monotonic() - t0
            pilot_sec = total - drain_sec
            # 실측 로깅 — 어느 작업이 오래 걸렸는지(30s 초과 표시). cron 판정은 즉답이라, 실작업 결과는 여기로.
            #   파일럿: 게이트 skip(완료 캐시) vs 부활상태(no_targets 정상 / list_failed 이상) 구분 로그.
            if pf.get("gated"):
                logger.info("틱 완료: 번역 %.1fs(처리 %s·잔여 %s) · 파일럿 skip(완료 캐시·WC 조회 0) · 총 %.1fs",
                            drain_sec, d.get("processed"), d.get("remaining"), total)
            elif pf.get("list_failed"):
                logger.warning("틱 완료: 번역 %.1fs · 파일럿 WC 조회 실패(이상, 부활 판정 불가) · 총 %.1fs",
                               drain_sec, total)
            else:
                logger.info(
                    "틱 완료: 번역 %.1fs(처리 %s·잔여 %s) · 파일럿 %.1fs(부활 %s[%s]·백필 %s·잔여 %s·예산소진 %s) · 총 %.1fs%s",
                    drain_sec, d.get("processed"), d.get("remaining"),
                    pilot_sec, pf.get("revived"), pf.get("revive_status"), pf.get("backfilled"),
                    pf.get("remaining_pending"), pf.get("budget_exhausted"), total,
                    "  ⚠️30s초과" if total > 30 else "")
            result.update({"drain": d, "pilot": pf, "drain_sec": round(drain_sec, 1),
                           "pilot_sec": round(pilot_sec, 1), "total_sec": round(total, 1)})
    except Exception as exc:                       # noqa: BLE001 — 최상위 방어(락 해제 보장)
        logger.error("틱 실행 오류(백그라운드): %s", exc)
        result["error"] = str(exc)
    finally:
        if _leased:
            _w.release("translate-pilot-tick")
            _w.record_run("translate-pilot-tick", int((result.get("drain") or {}).get("processed") or 0),
                          note=f"총 {result.get('total_sec', '?')}s" + (f" · 오류 {result['error'][:80]}" if result.get("error") else ""))
        _last_tick.clear()
        _last_tick.update(result)
        try:                                       # 순찰 106-F: /health 틱 나이(값만)
            from src.utils.restart_log import note_tick as _note_tick
            _note_tick()
        except Exception:                          # noqa: BLE001
            pass
        try:
            _tick_lock.release()
        except RuntimeError:                       # 이미 해제됨(방어)
            pass
    return result


def _spawn_background_tick(app, limit: int, pilot_chunk: int, tick_budget: float):
    """실작업 스레드 시작(daemon). 테스트는 이 함수를 몽키패치해 동기/기록으로 대체."""
    th = _threading.Thread(target=_run_full_tick, args=(app, limit, pilot_chunk, tick_budget),
                           name="translate-pilot-tick", daemon=True)
    th.start()
    return th


@cron_bp.post("/translate-drain")
def translate_drain_cron():
    """v88-B 번역 드레인 + v88-C 파일럿 마감 — **즉시 202 + 백그라운드 스레드**(cron-job.org 30s 하드 상한).

    [[동기 대량 라우트 타임아웃 지뢰]]: 번역 드레인 + 파일럿 부활/마감 두 무거운 외부 I/O를 한 요청에 스택하면
    30s를 넘긴다. cron-job.org 30s는 플랫폼 상한(못 늘림) → **틱은 즉시 202(작업 시작됨)만 반환**하고 실작업은
    백그라운드 스레드에서 벽시계 예산 안에 수행. cron 판정 = **202 즉답 = 성공**, 실작업 결과는 Render 로그.
    **중복 진입 가드**: 이전 틱 미완이면 스킵(중복 스레드 금지). 헤더 ``X-Cron-Secret`` 검증. Query: limit·pilot_chunk.
    """
    from flask import current_app
    cron_secret = os.getenv("CRON_SECRET")
    if cron_secret:
        if request.headers.get("X-Cron-Secret", "") != cron_secret:
            return jsonify({"ok": False, "error": "Unauthorized"}), 401
    try:
        limit = int(request.args.get("limit", 10))
    except (TypeError, ValueError):
        limit = 10
    try:
        pilot_chunk = int(request.args.get("pilot_chunk", 3))
    except (TypeError, ValueError):
        pilot_chunk = 3

    # 동기 검증 모드(?sync=1) — 수동 확인 전용(cron-job.org 아님). 번역 드레인을 **인라인 실행**해
    #   processed·remaining·budget_exhausted를 응답으로 반환(3회 연속 호출로 remaining 감소 수렴 확인).
    #   ※ 30s를 넘을 수 있으니 cron-job.org엔 쓰지 말 것(그쪽은 sync 없이 202 async 유지).
    if str(request.args.get("sync", "")).lower() in ("1", "true", "yes"):
        import time as _t
        if not _tick_lock.acquire(blocking=False):
            return jsonify({"ok": True, "status": "already_running", "skipped": True,
                            "message": "백그라운드 틱 진행 중 — sync 스킵",
                            "last_tick": {k: _last_tick.get(k) for k in ("total_sec", "drain_sec", "pilot_sec")}}), 200
        try:
            t0 = _t.monotonic()
            from src.seller_console.translate_worker import drain_once
            d = drain_once(limit=limit, time_budget_sec=_tick_budget_sec())
        except Exception as exc:
            logger.error("sync 번역 드레인 오류: %s", exc)
            return jsonify({"ok": False, "error": "번역 드레인 중 오류가 발생했습니다."}), 500
        finally:
            try:
                _tick_lock.release()
            except RuntimeError:
                pass
        d["mode"] = "sync"
        d["route_elapsed_sec"] = round(_t.monotonic() - t0, 2)
        return jsonify(d), 200

    # 중복 틱 진입 가드 — 이전 작업 미완이면 새 스레드 안 띄우고 스킵(202).
    if not _tick_lock.acquire(blocking=False):
        return jsonify({"ok": True, "status": "already_running", "skipped": True,
                        "message": "이전 틱이 아직 진행 중 — 이번 호출은 스킵합니다.",
                        "last_tick": {k: _last_tick.get(k) for k in ("total_sec", "drain_sec", "pilot_sec")}}), 202

    app = current_app._get_current_object()
    tick_budget = _tick_budget_sec()
    try:
        _spawn_background_tick(app, limit, pilot_chunk, tick_budget)
    except Exception as exc:                       # 스레드 시작 실패 → 락 해제 후 정직 실패
        try:
            _tick_lock.release()
        except RuntimeError:
            pass
        logger.error("틱 스레드 시작 실패: %s", exc)
        return jsonify({"ok": False, "error": "틱 시작 실패"}), 500
    return jsonify({"ok": True, "status": "accepted",
                    "message": "틱을 백그라운드에서 시작했습니다(작업 결과는 Render 로그에서 확인).",
                    "budget_sec": tick_budget, "limit": limit, "pilot_chunk": pilot_chunk}), 202


_reject_lock = _threading.Lock()   # 반려감시 중복 진입 가드(쿠팡 API 왕복 중복 금지)
_last_reject_watch: dict = {}      # 최근 감시 결과(진단·로그)


def _run_reject_watch(app, account: str, limit: int, budget: float, dry_run: bool = False) -> dict:
    """반려감시 실작업(백그라운드) — 등록 대장 → `/histories` 조회·분류·기록·알림. **실행 0**(처방은 승인 게이트 뒤)."""
    import time as _t
    t0 = _t.monotonic()
    out: dict = {"account": account}
    from src.services import workers as _w
    _leased = False
    try:
        _leased = dry_run or _w.lease("reject-watch", ttl=int(budget) + 60)   # W2: 서비스 간 단일 실행
        if not _leased:
            out = {"ok": True, "skipped": "다른 서비스가 반려감시를 돌리는 중", "account": account}
            logger.info("반려감시 상태: 건너뜀 — 다른 서비스가 리스 보유(reject-watch)")
            return out
        with app.app_context():
            from src.db import market_registrations_pg as REG
            from src.pipeline import reject_watch as RW
            from src.pipeline.coupang_replicate import _account_creds
            from src.uploaders.coupang_uploader import CoupangUploader
            from src.seller_console.market_credentials import job_market_env
            # 순찰 42(오너 2026-10-23): **줄 주인의 키로** 조회한다. 주인 빈 줄(칸 생기기 전 옛 줄 = 서버 줄)과
            #   공유 사용자(오너·가족) 줄은 지금 그대로 서버 키. 일반 셀러 줄은 그 사람 저장 키만 — 없으면 그 줄만
            #   「조회 실패(내 키 없음)」로 남기고 서버 키로 대신 보지 않는다(fail-closed). 조회(histories)만 — 쓰기 0.
            owner_of: dict = {}
            uploaders: dict = {}

            def _queue(n):
                rows = REG.watch_queue(account=account, limit=n) or []
                owner_of.update({r["sid"]: str(r.get("owner") or "") for r in rows})
                return rows

            def _history(sid, acct):
                own = owner_of.get(sid, "")
                with job_market_env(own):
                    if own not in uploaders:
                        ak, sk, vid = _account_creds(account)
                        uploaders[own] = (CoupangUploader(access_key=ak, secret_key=sk, vendor_id=vid, account=account)
                                          if ak and sk else None)
                    up = uploaders[own]
                    if up is None:
                        raise RuntimeError("주인 쿠팡 키 없음 — 마켓 연동에서 내 키를 넣어 주세요(서버 키로 대신 보지 않음)")
                    return up.get_status_histories(sid)

            ak, sk, vid = _account_creds(account)
            if not (ak and sk):
                out = {"ok": False, "error": f"{account} 쿠팡 자격 미설정 — 감시 불가(가짜 결과 0)"}
            else:
                out = RW.watch_registered(
                    queue_fn=_queue,
                    history_fn=_history,
                    record_fn=lambda sid, **kw: REG.mark_checked(sid, **kw),
                    # dry-run은 알림도 보내지 않는다 — 세어 보는 것만으로 사람을 깨우지 않는다.
                    notify_fn=(None if dry_run else _reject_notify_fn(account)),
                    limit=limit, time_budget_sec=budget, dry_run=dry_run,
                    # 오너 11-28 감독 1: 상표권 반려 → 그 상품만 반려 상품 목록에(브랜드 줄은 그대로)
                    rejected_fn=(None if dry_run else _rejected_recorder(account)))
            total = _t.monotonic() - t0
            out["total_sec"] = round(total, 1)
            # ★ 회수용 검색어 통일(오너 2026-09-07): 한 회전의 **모든 결말**을 「반려감시 상태」로 시작한다.
            #   섞여 있으면 오너가 무엇으로 검색하느냐에 따라 다른 결말을 놓치고, 특히 '아무것도 안 나옴'이
            #   배포 실패인지 큐 0건인지 구분이 안 된다 — 그 모호함이 시한 판정을 망친다.
            if not out.get("ok"):
                logger.warning("반려감시 상태(%s): 실패 — %s", account, out.get("error"))
            elif out.get("scanned"):
                # 상태 분포를 로그에 남긴다 — **큐에 남았나 떠났나**가 이 트랙의 실전 검증이다.
                #   `wrote`는 실제로 대장에 쓴 상태고, 남음/졸업은 감시 큐 기준 분류다.
                # 순찰 42: 여기 이름이 `_w`(workers 모듈)였다 — dict로 덮어 finally의 `_w.release`가 깨지고, 리스·실행 기록·
                #   감시 락이 안 풀렸다(감시 대상이 1건이라도 있으면 그 프로세스에선 다음 회전이 영영 「진행 중」).
                _wrote = out.get("wrote") or {}
                _dist = " · ".join(f"{k} {v}" for k, v in sorted(_wrote.items(), key=lambda x: -x[1]))
                logger.info("반려감시 완료(%s): %s · 기록 %s · 알림 %s · %.1fs%s",
                            account, out.get("alert"), out.get("recorded"), out.get("notified"),
                            total, "  ⚠️예산소진" if out.get("budget_exhausted") else "")
                # ★ 부검(2026-09-09): **알림 판정이 오너 검색어 밖에 있었다.** `알림 True/False`는
                #   `반려감시 완료` 줄에만 있었는데 그 줄은 「반려감시 상태」 검색에 안 걸린다
                #   — 통일했다고 보고해 놓고 정작 판정 필드를 못 보게 해 뒀다. 상태 줄로 옮긴다.
                #   `notify_error`는 **어디에도 로그되지 않았다** — 정직 분리한다고 만든 필드가
                #   관측되지 않으면 정직하지 않다. 실패 사유를 여기서 말하게 한다.
                _nerr = out.get("notify_error") or ""
                logger.info("반려감시 상태(%s): 큐 잔류 %s · 졸업 %s · 알림 %s%s%s",
                            account, out.get("stayed"), out.get("graduated"),
                            out.get("notified"),
                            f" · 알림실패 {_nerr}" if _nerr else "",
                            f" · 내역 {_dist}" if _dist else "")
            else:
                logger.info("반려감시 상태(%s): 감시 대상 없음 — 큐 0건(정상 종료) · %.1fs", account, total)
    except Exception as exc:                       # noqa: BLE001 — 조용한 정지 금지
        logger.error("반려감시 상태: 오류(백그라운드) — %s", exc)
        out = {"ok": False, "error": str(exc)}
    finally:
        if _leased and not dry_run:
            _w.release("reject-watch")
            _w.record_run("reject-watch", int(out.get("checked") or out.get("total") or 0),
                          note=f"{account}" + (f" · 오류 {str(out.get('error'))[:80]}" if out.get("error") else ""))
        if not dry_run:                        # dry-run은 락을 안 잡았다(마지막 결과도 안 덮는다)
            _last_reject_watch.clear()
            _last_reject_watch.update(out)
            try:
                _reject_lock.release()
            except RuntimeError:
                pass
    return out


def _rejected_recorder(account: str):
    """반려 감시 → 반려 상품 목록(`risk_gate.record_rejected`) — 상표권 반려 상품만(오너 11-28 감독 1)."""
    def _rec(row, item):
        from src.services import risk_gate as RG
        return RG.record_rejected(market=f"쿠팡({account})", product_no=str(row.get("sid") or ""),
                                  url=str((item or {}).get("source_url") or ""), title=str(row.get("title") or ""),
                                  reason=str(row.get("comment") or ""), kind=str(row.get("kind") or ""))
    return _rec


def _reject_notify_fn(account: str):
    """반려 알림 발송기 — 기존 자산 `send_telegram` 재사용(발명 0).

    **가짜 발송 0:** 채널 미설정/dry-run이면 send_telegram이 False를 준다 → 그대로 실패로 올려
    `notified=False` + 사유가 남는다(보냈다고 주장하지 않는다). 내용은 로그에도 남겨 누락 0.
    """
    _GRADUATED = ("selling", "approved")

    def _notify(alert: str, rows):
        def _tag(r):
            # 팔리던 상품이 내려간 건은 한눈에 보이게(신규 반려와 구분 — 매출이 즉시 멈춘다).
            return "⚠판매중→반려 " if r.get("was_selling") else ""
        # ★ 부검(2026-09-09): 헤더가 **상태를 배신하고 있었다.** 승인 방향 전환(A1)이 생긴 뒤에도
        #   제목이 `쿠팡 반려 감지`로 고정이라, 졸업 소식이 반려 알림으로 나갔다 — 받아도
        #   '판매중 전환 알림'으로 안 읽힌다(오너 미보고의 구조적 원인 후보).
        #   문자열을 훑지 않고 **행 데이터**로 가른다(alert 문구가 바뀌어도 안 깨지게).
        graduated = [r for r in rows if r.get("wing_state") in _GRADUATED]
        open_rows = [r for r in rows if r.get("wing_state") not in _GRADUATED]
        head_ko = "판매중 전환" if graduated else "반려 감지"
        # 유형·미분류 원문은 **아직 열린 건**만 — 졸업한 건의 옛 사유를 현재 문제처럼 붙이지 않는다.
        kinds = " · ".join(f"{_tag(r)}{r.get('kind_ko')}({r.get('sid')})"
                           for r in open_rows[:5] if r.get("comment"))
        # **미분류는 사유 원문 앞 80자를 동봉** — 오너가 Wing을 안 열고도 1차 판단할 수 있게.
        unknown_lines = []
        for r in open_rows:
            if r.get("kind") == "unknown" and r.get("comment"):
                head = " ".join(str(r["comment"]).split())[:80]
                unknown_lines.append(f"· {r.get('sid')}: {head}")
            if len(unknown_lines) >= 3:                    # 알림이 길어지지 않게 상위 3건만
                break
        body = f"[고가브릿지] 쿠팡 {head_ko} · {account}\n{alert}" + (f"\n{kinds}" if kinds else "")
        if unknown_lines:
            body += "\n미분류 사유 원문:\n" + "\n".join(unknown_lines)
        from src.notifications.telegram import send_telegram
        # 이 줄은 send_telegram **직전**에 찍힌다 — 있으면 발송을 시도한 것이고,
        #   없으면 notify_fn이 아예 안 불린 것이다. 그래서 회수 검색어에 포함시킨다.
        logger.info("반려감시 상태·알림 발송: %s", body.replace("\n", " | "))
        if not send_telegram(body, urgency="warning"):
            raise RuntimeError("알림 채널 미설정 또는 발송 실패(TELEGRAM_BOT_TOKEN/CHAT_ID)")
    return _notify


@cron_bp.post("/reject-watch")
def reject_watch_cron():
    """등록 파이프 P4 반려감시 — **즉시 202 + 백그라운드**(Bluehost rej_watch 2h 크론 이식).

    등록 대장(market_registrations)의 미확정 건을 쿠팡 `/histories`로 조회해 **3유형 분류·처방·기록·알림**까지.
    **처방 실행은 여기서 안 한다**(비가역 — 오너 승인 게이트 `/admin/reject-watch/apply` 뒤).
    [[동기 대량 라우트 타임아웃 지뢰]] 회피: 즉답 202, 실작업은 벽시계 예산 안에서 백그라운드.
    권장 주기 = 2시간(원본 크론과 동일). Query: account(gogane|woojoo)·limit.
    """
    from flask import current_app
    cron_secret = os.getenv("CRON_SECRET")
    if cron_secret and request.headers.get("X-Cron-Secret", "") != cron_secret:
        return jsonify({"ok": False, "error": "Unauthorized"}), 401
    account = (request.args.get("account") or "gogane").strip().lower()
    if account not in ("gogane", "woojoo"):
        return jsonify({"ok": False, "error": f"알 수 없는 계정: {account}"}), 400
    try:
        limit = int(request.args.get("limit", 30))
    except (TypeError, ValueError):
        limit = 30
    # W5 — dry-run: **아무것도 쓰지 않고** 무엇이 얼마나 바뀔지만 세어 **응답으로** 돌려준다.
    #   2천 건 일괄 상태 변경 앞이라 오너가 숫자를 보고 판단해야 한다(로그로만 흘리면 못 본다).
    if str(request.args.get("dry_run", "")).lower() in ("1", "true", "yes"):
        return jsonify(_run_reject_watch(current_app._get_current_object(), account, limit,
                                         _tick_budget_sec(), dry_run=True)), 200
    if not _reject_lock.acquire(blocking=False):
        return jsonify({"ok": True, "status": "already_running", "skipped": True,
                        "message": "이전 감시가 진행 중 — 이번 호출은 스킵합니다.",
                        "last": {k: _last_reject_watch.get(k) for k in ("scanned", "alert", "total_sec")}}), 202
    app = current_app._get_current_object()
    budget = _tick_budget_sec()
    try:
        _spawn_reject_watch(app, account, limit, budget)
    except Exception as exc:
        try:
            _reject_lock.release()
        except RuntimeError:
            pass
        logger.error("반려감시 상태: 스레드 시작 실패 — %s", exc)
        return jsonify({"ok": False, "error": "감시 시작 실패"}), 500
    return jsonify({"ok": True, "status": "accepted", "account": account, "limit": limit,
                    "budget_sec": budget,
                    "message": "반려감시를 백그라운드에서 시작했습니다(결과는 Render 로그·감시 화면)."}), 202


def _spawn_reject_watch(app, account: str, limit: int, budget: float):
    """감시 스레드 시작(daemon). 테스트는 이 함수를 몽키패치해 동기 실행으로 대체."""
    th = _threading.Thread(target=_run_reject_watch, args=(app, account, limit, budget),
                           name="reject-watch-tick", daemon=True)
    th.start()
    return th


# 파일럿 완료 캐시(프로세스) — 수렴 후 매 틱 무거운 WC 전체 조회 고정비를 없앤다(오너 지시).
#   done=True면 즉시 skip(0.1s·로그 1줄). 워커 재시작 시 리셋 → 1틱 재검증 후 재설정.
_pilot_done = {"done": False}


def reset_pilot_done_cache():
    """완료 캐시 리셋 — 새 작업 유입/강제 재실행 시. /pilot-drain?force=1 로 호출."""
    _pilot_done["done"] = False


def _run_pilot_finish_tick(chunk: int = 5, *, time_budget_sec: float = None) -> dict:
    """v88-C 파일럿 자동 마감 1틱 — 검수표 행 + WC 자격으로 백필→publish 청크 처리.

    **고정비 제거(오너 지시):** ①완료 캐시면 즉시 skip(WC 조회 0). ②WC draft 목록을 틱당 **1회만** 조회해
    부활·백필이 공유(예전 2회 → 1회). 부활이 실제로 갱신했을 때만 백필이 신선 재조회. ③'부활 0'을
    **대상 없음(정상) vs 조회 실패(이상)** 로 구분. 상태 저장소 = WC 자신(멱등·재개).
    """
    from src.pipeline import coupang_replicate as CR
    from src.vendors import woocommerce_client as _wc

    # ① 저비용 게이트 — 완료 상태면 WC 조회 없이 즉시 skip.
    if _pilot_done["done"]:
        return {"skipped": "파일럿 완료(캐시) — WC 조회 생략", "done": True, "gated": True}

    rows = CR.default_pilot_rows()
    if not rows:
        return {"skipped": "검수표 0행(모집단/블랙리스트 미배포)"}
    _list = lambda s="draft": _wc.list_products_by_status(s)
    # ② WC draft 목록 1회 조회(고정비 제거). 조회 실패 = 이상('없음 확인'≠'수집 실패') → 정직 skip.
    try:
        drafts = list(_wc.list_products_by_status("draft") or [])
    except Exception as exc:
        return {"skipped": f"WC draft 조회 실패(이상): {exc}", "list_failed": True}
    # 미실증 종결 방어: permanent_fail 1회 부활(공유 목록 사용).
    revive = CR.pilot_revive_permfail(rows, draft_products=drafts, update_fn=_wc.update_product)
    from src.seller_console.views import _collect_real_draft
    enrich = CR.make_coupang_first_enrich_fn(_collect_real_draft, image_cap=CR.IMAGE_CAP)
    _ref_idx = {"n": 0}
    def _image_ref(u):
        _ref_idx["n"] += 1
        return _wc.sideload_image_to_media(u, index=_ref_idx["n"])
    # 부활이 WC를 갱신했으면 백필은 신선 재조회(스테일 방지). 아니면 공유 목록 재사용(조회 0).
    shared = None if revive.get("revived", 0) > 0 else drafts
    out = CR.pilot_finish_tick(
        rows,
        list_products_fn=_list,
        update_fn=_wc.update_product,
        enrich_fn=enrich,
        chunk=chunk,
        image_cap=CR.IMAGE_CAP,
        stock_patch={"manage_stock": False, "stock_status": "instock"},
        image_ref_fn=_image_ref,
        time_budget_sec=time_budget_sec,       # 청크 항목마다 예산 확인(스택 타임아웃 방지)
        draft_products=shared,
    )
    out["revived"] = revive.get("revived", 0)
    out["revive_status"] = revive.get("status")   # no_targets(정상) / revived / revive_failed
    # ③ 수렴 판정 → 완료 캐시(다음 틱부터 즉시 skip). 부활 대상 없음 + 전행 완료 + 예산 미소진.
    if (out.get("done") and not out.get("budget_exhausted")
            and revive.get("status") == "no_targets" and out.get("remaining_pending") == 0):
        _pilot_done["done"] = True
    return out


@cron_bp.post("/pilot-drain")
def pilot_drain_cron():
    """v88-C: 파일럿 마감 전용 크론 — 백필→publish 청크(회당 기본 5건). 오너 클릭 0.

    헤더 ``X-Cron-Secret`` 이 ``CRON_SECRET`` 과 일치해야 실행(미설정 시 허용).
    진행상태 = WC 실측(멱등·재개). 전행 처리 완료(remaining_pending=0) 시 이미지 있는 draft 자동 publish,
    이미지 0장은 no_image 플래그 + draft 잔류(안 팔릴 상품 공개 방지). Query: chunk(기본 5).
    """
    cron_secret = os.getenv("CRON_SECRET")
    if cron_secret:
        if request.headers.get("X-Cron-Secret", "") != cron_secret:
            return jsonify({"ok": False, "error": "Unauthorized"}), 401
    try:
        chunk = int(request.args.get("chunk", 5))
    except (TypeError, ValueError):
        chunk = 5
    # ?force=1 → 완료 캐시 리셋(새 작업 유입/강제 재실행). 그 외엔 캐시가 고정비를 없앤다.
    if str(request.args.get("force", "")).lower() in ("1", "true", "yes"):
        reset_pilot_done_cache()
    try:
        # 전용 크론도 벽시계 예산 캡(cron-job.org 30s 계약) — 남은 건은 다음 틱 재개.
        result = _run_pilot_finish_tick(chunk=chunk, time_budget_sec=_tick_budget_sec())
    except Exception as exc:
        logger.error("파일럿 마감 드레인 오류: %s", exc)
        return jsonify({"ok": False, "error": f"파일럿 마감 중 오류(자격/네트워크): {exc}"}), 502
    return jsonify({"ok": True, **result})


def _send_summary_notification(results: dict):
    """재가격 결과 요약을 텔레그램 + 이메일로 발송."""
    evaluated = results.get("evaluated", 0)
    changed = results.get("changed", 0)
    details = results.get("details", [])
    errors = results.get("errors", [])
    dry_run = results.get("dry_run", True)

    if changed == 0 and not errors:
        return  # 변경 없으면 알림 스킵

    # 평균 변동율
    avg_delta = 0.0
    if details:
        avg_delta = sum(d.get("delta_pct", 0) for d in details) / len(details)

    # ±10% 이상 큰 변동
    big_changes = [d for d in details if abs(d.get("delta_pct", 0)) >= 10]

    # 적용된 룰 집계
    rule_counter: dict = {}
    for d in details:
        for rule_name in d.get("rules", []):
            rule_counter[rule_name] = rule_counter.get(rule_name, 0) + 1
    rule_summary = ", ".join(f"{k}({v})" for k, v in sorted(rule_counter.items(), key=lambda x: -x[1]))

    action = "가격 미리보기" if dry_run else "자동 재가격"
    title = f"{action} 오류 {len(errors)}건" if errors else f"{action} 완료"
    outcome = (f"제안 {results.get('proposed', 0)}건 · 보류 {results.get('skipped', 0)}건 · 마켓 반영 없음"
               if dry_run else f"변경 {changed}건")
    msg = (
        f"{title}\n"
        f"- 평가: {evaluated} SKU\n"
        f"- {outcome} ({avg_delta:+.1f}% 평균)\n"
        f"- 큰 변동 (±10% 이상): {len(big_changes)}건\n"
    )
    if rule_summary:
        msg += f"- 평가 규칙: {rule_summary}\n"
    if errors:
        msg += f"- 오류: {len(errors)}건\n"
    msg += "- 규칙 확인: /seller/pricing/rules" if dry_run else "- 상세: /seller/pricing/history"

    try:
        from src.notifications.telegram import send_telegram
        send_telegram(msg, urgency="info")
    except Exception as exc:
        logger.warning("재가격 알림 전송 실패: %s", exc)

    # Resend 이메일 요약
    from html import escape
    try:
        from src.notifications.email_resend import send_email
        send_email(
            to=os.getenv("ADMIN_EMAIL", ""),
            subject=f"[proxy-commerce] {title} — {outcome}",
            html=f"<pre>{escape(msg)}</pre>",
        )
    except Exception as exc:
        logger.debug("재가격 이메일 발송 실패 (무시): %s", exc)
