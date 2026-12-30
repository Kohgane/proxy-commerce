"""src/seller_console/orders/sync_service.py — 주문 동기화 서비스 (Phase 129)."""
from __future__ import annotations

import logging
import re
from datetime import datetime, timedelta
from typing import Optional

logger = logging.getLogger(__name__)

# 택배사 **코드** 모양 — 영문/숫자로 시작하고 영문·숫자·`_`·`-`만. 한글·공백은 코드가 아니다.
_COURIER_CODE_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]*\Z")

_CODE_GATED_MARKETS = {"coupang", "smartstore"}


def courier_code_hold(marketplace: str, courier: str, tracking_no: str = "") -> str:
    """전송을 **보류할 사유**(없으면 빈 문자열) — F45 → **F44-a로 강화**.

    실측(2026-09-21): 일괄 송장 화면의 **자유 입력 문자열이 쿠팡에 그대로** 갔다.
    셀러가 「CJ대한통운」이라고 치면 그 한글이 `courierCode`로 나갔다.

    ## F44-a 이후 — 이제 **표를 본다**

    쿠팡 공식 코드표(문서 2609170000)가 정본으로 들어왔다. 그래서 막는 것이 셋이 됐다:

    | 무엇 | 사유 |
    |---|---|
    | 코드 모양이 아니다 | 한국어 이름이 그대로 나가는 것 |
    | 표에 없다 · 합병/폐업 | 쿠팡이 안 받는 코드 |
    | 자리수·패턴 불일치 | 문서 첫 줄 「규격에 맞지 않는 운송장은 에러」 |

    > ★ **여전히 매핑하지 않는다.** 「CJ대한통운 → CJGLS」를 여기서 자동으로 바꾸지 않는다 —
    > 고르는 것은 사람이고, 화면의 검색이 그 자리다. 여기는 **막는 자리**다.
    > 폐업 코드의 **후계도 짐작하지 않는다**(KOREX → CJGLS 금지).

    값은 **바꾸지 않는다** — 대소문자 보정조차 하지 않는다(조용한 변형 금지).
    자리수가 **미지정**인 택배사는 검증을 건너뛴다(모르면서 막지 않는다).
    """
    mkt = str(marketplace or "").strip().lower()
    val = str(courier or "").strip()
    if mkt not in _CODE_GATED_MARKETS:
        return ""
    if not val:
        return "택배사를 입력하세요"
    if mkt == "smartstore":
        from .courier_catalog import _NAVER_CODES
        if val not in _NAVER_CODES.values():
            return "스마트스토어 발송 코드가 확인되지 않은 택배사입니다. 목록에서 지원하는 택배사를 선택하세요."
        return ""
    if not _COURIER_CODE_RE.match(val):
        return (f"쿠팡 코드표의 코드가 필요합니다 — 「{val}」은(는) 택배사 **이름**으로 보입니다. "
                "쿠팡 Wing의 택배사 코드(영문/숫자)를 넣어 주세요.")

    from .coupang_courier_rules import status, validate
    st = status(val)
    if not st["found"]:
        return f"쿠팡 코드표에 없는 코드입니다 — 「{val}」"
    if not st["active"]:
        return f"{st['name']}({st['code']})는 {st['reason']}입니다 — 다른 택배사를 골라 주세요"
    if tracking_no:
        ok, why = validate(val, tracking_no)
        if not ok:
            return why
    return ""


def _market_tracking_result(raw) -> tuple:
    """어댑터 반환을 `(성공, 상세)`로 정규화 — F45.

    어댑터마다 반환이 다르다: 쿠팡은 **응답 원문까지** 담은 dict을 주고(F41 규율),
    나머지는 아직 bool이다. **관용 수용**하되, 화면에 나가는 모양은 하나다.
    """
    if isinstance(raw, dict):
        return raw.get("ok") is True and not raw.get("simulated"), raw
    return raw is True, {}


_FROM_REQUEST = object()
_NOT_YOURS = "주문을 찾을 수 없습니다."
SYNC_NOT_SHARED = "마켓 연결에서 쿠팡이나 스마트스토어 키를 넣으면 내 주문을 가져올 수 있어요."
SYNC_TOO_SOON = "이전 주문 동기화가 아직 끝나지 않았어요. 잠시 후 목록을 새로고침해 주세요."
SYNC_NOT_READY = "지금은 동기화를 시작하지 못했어요. 잠시 뒤 다시 눌러 주세요."
OWN_SYNC_GAP_SEC = 60
OWN_SYNC_LEASE_SEC = 900  # 진행 중인 작업만 보호한다. 워커가 중단되면 다음 요청이 회수한다.
_OWN_KEYS_BROKEN = "저장된 키를 읽지 못했어요. 마켓 연결에서 키를 다시 저장해 주세요."
_OWN_TAKEN = "이 가게의 주문은 이미 다른 고가브릿지 계정에서 가져오고 있어요. 그 계정에서 확인해 주세요."
TRACK_NOT_OPEN = "송장 전송은 준비 중이에요. 마켓 판매자센터에서 등록해 주세요."
TRACK_NO_KEYS = "송장을 보내지 않았어요. 마켓 연결에서 이 마켓의 내 키를 확인해 주세요. 급하면 마켓 판매자센터에서 등록해 주세요."
_OWN_READ_FAILED = "주문을 읽지 못했어요. 마켓 연결에서 연결 정보와 허용 주소를 확인해 주세요."


def own_tracking_open() -> bool:
    """셀러가 자기 키로 송장을 보내는 기능 — 기본은 닫힘. 여는 값은 `SELLER_TRACKING_SEND_ENABLED=1`."""
    import os
    return os.getenv("SELLER_TRACKING_SEND_ENABLED") == "1"


class OrderSyncService:
    """모든 마켓 주문 동기화 + Sheets CRUD 통합 서비스.

    Z7: `viewer`(누가 보는가, `orders.scope`)로 읽기·쓰기 범위를 건다. 기본은 **지금 요청의 세션**에서 정한다 —
    호출부가 잊어도 남에게 오너 주문이 새지 않게. 요청 밖(크론)·로그인 신원 없음 = None(서버 자신, 전부).
    """

    def __init__(self, viewer=_FROM_REQUEST):
        from .scope import current_viewer
        from .sheets_adapter import OrderSheetsAdapter
        from src.seller_console.market_adapters.coupang_adapter import CoupangAdapter
        from src.seller_console.market_adapters.smartstore_adapter import SmartStoreAdapter
        from src.seller_console.market_adapters.eleven_adapter import ElevenAdapter
        from src.seller_console.market_adapters.woocommerce_adapter import WooCommerceAdapter
        from src.seller_console.market_adapters.shopify_adapter import ShopifyAdapter

        self.sheets = OrderSheetsAdapter()
        self.adapters = {
            "coupang": CoupangAdapter(),
            "smartstore": SmartStoreAdapter(),
            "11st": ElevenAdapter(),
            # Phase 132: kohganemultishop → woocommerce (kohganemultishop.org 실연동)
            "woocommerce": WooCommerceAdapter(),
            # Phase 206: Shopify 주문수집·배송추적 (GraphQL + client_credentials)
            "shopify": ShopifyAdapter(),
        }
        self.viewer = current_viewer() if viewer is _FROM_REQUEST else viewer

    @property
    def can_sync(self) -> bool:
        """마켓 주문 동기화 = 오너 서버 마켓 자격으로 끌어온다 → 공유 사용자(또는 서버 자신)만."""
        viewer = getattr(self, "viewer", None)
        return viewer is None or viewer.shared

    @property
    def own_seller(self) -> str:
        """자기 키로 자기 주문만 읽는 셀러의 신원. 공유 사용자·서버 자신은 빈 값(위 `can_sync` 길)."""
        viewer = getattr(self, "viewer", None)
        return "" if self.can_sync else str(getattr(viewer, "owner", "") or "")

    @property
    def can_sync_own(self) -> bool:
        """이 셀러가 쿠팡·스마트스토어 키를 저장해 두어 자기 주문을 읽어 올 수 있는가(읽기만 — 송장 전송은 아니다)."""
        if not self.own_seller:
            return False
        from .accounts import own_markets
        try:
            return bool(own_markets(self.own_seller))
        except Exception as exc:
            # 못 읽은 것을 「연동 안 함」이라고 하지 않는다 — 동기화를 누르면 사유가 나온다.
            logger.warning("셀러 마켓 연결 확인 실패: %s", type(exc).__name__)
            return True

    @property
    def own_track_markets(self) -> tuple:
        """셀러가 **자기 키로** 송장을 보낼 수 있는 마켓(닫혀 있거나 키가 없으면 빈 값)."""
        if not own_tracking_open() or not self.own_seller:
            return ()
        from .accounts import own_ready_markets
        try:
            return tuple(own_ready_markets(self.own_seller))
        except Exception as exc:
            logger.warning("셀러 송장 연결 확인 실패: %s", type(exc).__name__)
            return ()                       # 확인하지 못하면 보내지 않는다

    def owns(self, order_id: str, marketplace: str) -> bool:
        """이 사람이 이 주문을 만져도 되는가(범위 밖 = 없는 주문과 같다). 서버 자신은 종전 그대로 통과.

        우리 기록에 **아직 없는** 주문(동기화 전 송장 일괄 등록 등)은 공유 사용자에게 종전처럼 열어 둔다 —
        그 주문은 오너 마켓 계정의 것이고, 마켓이 판정한다. 남의 행은 어느 경우에도 막는다.
        """
        viewer = getattr(self, "viewer", None)
        if viewer is None:
            return True
        row = self.sheets.find_row(order_id, marketplace)
        if row is None:
            return viewer.shared
        return viewer.can_see(row.get("user_id"))

    def sync_all(self, since: datetime = None, *, auto: bool = False, retry_token: str | None = None) -> dict:
        """모든 마켓 주문 동기화. `auto`는 셀러 자동 동기화 — 지난번에 못 읽은 마켓은 쉬는 시간이 지날 때까지 건너뛴다."""
        own = self.own_seller
        if not self.can_sync and not self.can_sync_own:
            return {"_scope": {"status": "fail", "error": SYNC_NOT_SHARED}}
        if retry_token is not None and (not own or auto):
            return {"_scope": {"status": "fail", "error": SYNC_NOT_SHARED}}
        names = list(self.adapters)
        claimed = None
        if own:
            from .accounts import own_markets
            try:
                names = own_markets(own)
                if retry_token is not None:
                    targets, stamp = own_sync_receipt(own)
                    if not targets or stamp != retry_token or not set(targets).issubset(names):
                        return {"_scope": {"status": "fail", "error": _RETRY_CHANGED, "code": 409}}
                    names = targets
                claimed = _claim_own_sync(own, auto=auto, retry_token=retry_token)
            except Exception as exc:
                logger.warning("셀러 동기화 준비 실패: %s", type(exc).__name__)
                return {"_scope": {"status": "fail", "error": SYNC_NOT_READY, "code": 503}}
            if claimed is None:
                return {"_scope": {"status": "fail", "error": _SYNC_STOPPED, "code": 409}}
            if not claimed:
                return {"_scope": {"status": "fail", "error": SYNC_TOO_SOON, "code": 429}}
        try:
            return self._sync_markets(names, since, own, claimed, auto=auto, retry=retry_token is not None)
        except Exception:
            if own:
                _release_sync_claim(own, claimed)
            raise

    def _sync_markets(self, names, since, own, claimed, *, auto, retry):
        if own:
            resting = _resting(own) if auto else {}
            names = [name for name in names if name not in resting]
        if since is None:
            since = datetime.utcnow() - timedelta(days=7)

        results = {}
        for name in names:
            result = self.sync_one(name, since=since, claim=claimed) if own else self.sync_one(name, since=since)
            if result.get("accounts"):
                results.update({f"{name} · {label}": info for label, info in result["accounts"].items()})
            else:
                results[name] = result
        if own:
            # 한 마켓의 틀린 키가 멀쩡한 마켓 뒤에 숨어 30분마다 두드리지 않게, 못 읽은 마켓만 따로 적는다.
            now = datetime.utcnow().isoformat() + "+00:00"
            bad = {**resting, **{name: now for name in names
                                 if not any(key.split(" · ")[0] == name and r.get("status") in ("ok", "partial")
                                            for key, r in results.items())}}
            record_sync(results, own, bad=bad, auto=auto, claim=claimed, retry=retry)
        else:
            record_sync(results)
        return results

    def sync_one(self, marketplace: str, since: datetime = None, *, claim=None) -> dict:
        """한 마켓의 주문을 계정별로 읽고, 서로 다른 계정의 같은 주문번호는 덮어쓰지 않는다."""
        own = self.own_seller
        from .accounts import OWN_MARKETS, own_linked, own_taken
        if not self.can_sync and (not own or marketplace not in OWN_MARKETS):
            return {"status": "fail", "error": SYNC_NOT_SHARED}
        if since is None:
            since = datetime.utcnow() - timedelta(days=7)
        adapter = self.adapters.get(marketplace)
        if adapter is None:
            return {"status": "fail", "error": f"알 수 없는 마켓: {marketplace}"}
        from .models import SYNC_HOLDS, OrderStatus
        from .accounts import LABELS, linked, saved_account
        try:
            accounts = list(own_linked(own, marketplace) if own else linked(marketplace))
            if own and not accounts:
                return {"status": "fail", "error": _OWN_KEYS_BROKEN}
            if not accounts:
                # 기존 공용 자격은 읽기 전용이다. 계정이 확인되지 않으면 배송을 보내지 않는다.
                orders = adapter.fetch_orders_unified(since=since)
                if marketplace in ("smartstore", "coupang"):
                    return {"status": "fail", "error": "주문 계정이 확인되지 않아 저장하지 않았습니다."}
                if marketplace in ("shopify", "woocommerce"):
                    from .models import UnifiedOrder
                    from decimal import InvalidOperation
                    valid = []
                    for order in orders:
                        try:
                            valid.append(UnifiedOrder.from_store(marketplace, order))
                        except (ValueError, KeyError, TypeError, AttributeError, InvalidOperation):
                            continue
                    saved = self.sheets.bulk_upsert(valid) if valid else 0
                    if saved != len(orders):
                        return {"fetched": len(orders), "upserted": saved, "status": "fail",
                                "error": f"주문 {len(orders) - saved}건의 번호·원화 금액·저장 상태를 확인하세요."}
                    return {"fetched": len(orders), "upserted": saved, "status": "ok"}
                return {"fetched": len(orders), "upserted": self.sheets.bulk_upsert(orders), "status": "ok"}
            if len({key for _, key, _ in accounts}) != len(accounts):
                return {"status": "fail", "error": "두 스토어의 연결 계정이 같습니다. 계정 설정을 확인하세요."}

            existing = {} if own else {r["order_id"]: r for r in self.sheets._visible_rows() if r.get("marketplace") == marketplace}
            details = {label: {"status": "fail", "error": "연결 계정을 확인할 수 없습니다."}
                       for label in (() if own else LABELS.get(marketplace, ())) if label not in {a[0] for a in accounts}}
            batches, seen, conflicts = {}, set(), set()
            for label, key, source in accounts:
                try:
                    if own and claim and not _claim_current(own, claim):
                        return {"status": "fail", "error": _SYNC_STOPPED}
                    orders = source.fetch_orders_unified(since=since)
                    ids = {order.order_id for order in orders}
                    split = set(getattr(source, "split_ids", ()))
                    conflicts.update((ids | split) & seen)
                    seen.update(ids | split)
                    batches[label] = key, orders, split
                except Exception:
                    logger.warning("주문 조회 실패 [%s]", label)
                    details[label] = {"status": "fail", "error": _OWN_READ_FAILED if own else "주문 조회 실패. 연결과 권한을 확인하세요."}
            if own and claim and not _claim_current(own, claim):
                return {"status": "fail", "error": _SYNC_STOPPED}
            if own:
                existing = {r["order_id"]: r for key, orders, split in batches.values()
                            for r in self.sheets.sync_rows(marketplace, {o.order_id for o in orders} | split, key)}
            if own and any(own_taken(marketplace, own, key, orders, existing) for key, orders, _ in batches.values()):
                return {"status": "fail", "error": _OWN_TAKEN}
            # 지난 동기화에서 단일 주문이었더라도 이번에 모호해지면 기존 행부터 잠근다.
            all_read = not details
            holds = {oid: OrderStatus.SPLIT_HOLD.value for _, _, split in batches.values() for oid in split}
            for key, orders, _ in batches.values():
                for order in orders:
                    # 셀러가 네이버 앱을 새로 만들면 표시만 바뀐다 — 같은 주문번호를 읽었으니 같은 가게다.
                    if own and marketplace == "smartstore":
                        continue
                    if saved_account(existing.get(order.order_id, {})) not in (None, key):
                        conflicts.add(order.order_id)
            holds.update(dict.fromkeys(conflicts, OrderStatus.ACCOUNT_HOLD.value))
            if own and claim and holds and not _claim_current(own, claim):
                return {"status": "fail", "error": _SYNC_STOPPED}
            hold_failed = False
            for oid, status in holds.items():
                row = existing.get(oid)
                if not row or (row.get("user_id") or "") != own:      # 남의 행은 잠그지도 덮지도 않는다
                    continue
                try:
                    if not self.sheets.mark_sync_hold(row, status):
                        hold_failed = True
                except Exception:
                    hold_failed = True
            if hold_failed:
                return {"status": "fail", "error": "주문 보류 저장 실패. 다시 동기화하세요."}

            for label, (key, orders, split) in batches.items():
                valid = []
                for order in orders:
                    previous = existing.get(order.order_id)
                    if order.order_id in holds or (previous and (
                            (previous.get("user_id") or "") != own or (not all_read and previous.get("status") in SYNC_HOLDS))):
                        continue
                    order.raw.pop("_release_hold", None)
                    if previous and previous.get("status") in SYNC_HOLDS:
                        order.raw["_release_hold"] = previous["status"]
                    order.raw["order_account"] = key
                    if own:
                        order.raw["_owner"] = own
                    valid.append(order)
                try:
                    if own and claim and valid and not _claim_current(own, claim):
                        return {"status": "fail", "error": _SYNC_STOPPED}
                    protected = []
                    saved = self.sheets.bulk_upsert(valid, protected=protected) if valid else 0
                except Exception:
                    details[label] = {"status": "fail", "error": "주문 저장을 확인하지 못했습니다."}
                    continue
                skipped = len(orders) - saved - len(protected) + len(split)
                details[label] = {"status": "ok", "fetched": len(orders), "upserted": saved}
                if protected:
                    details[label]["protected"] = len(protected)
                if skipped:
                    kept = f"기존 발송 유지 {len(protected)}건, " if protected else ""
                    details[label].update(status="partial", error=f"{saved}건 저장, {kept}분리배송·번호 충돌 등 {skipped}건 보류. 마켓에서 확인하세요.")
            ok = all(item["status"] == "ok" for item in details.values())
            return {"accounts": details, "status": "ok" if ok else "fail",
                    "error": "" if ok else "일부 주문을 저장하지 못했습니다.",
                    "fetched": sum(item.get("fetched", 0) for item in details.values()),
                    "upserted": sum(item.get("upserted", 0) for item in details.values()),
                    "protected": sum(item.get("protected", 0) for item in details.values())}
        except Exception as exc:
            logger.warning("주문 동기화 실패 [%s]: %s", marketplace, type(exc).__name__)
            return {"error": "주문 동기화에 실패했습니다. 연결 상태를 확인하세요.", "status": "fail"}

    def update_tracking(
        self,
        order_id: str,
        marketplace: str,
        courier: str,
        tracking_no: str,
        *, expected_sku=None, single_unit=False, preview_order=None,
    ) -> dict:
        """운송장 업데이트 — **마켓 반영 여부가 정본**이다 (F45).

        ## 무엇이 잘못돼 있었나 (실측 2026-09-21)

        예전 반환은 **`sheets_ok or api_ok`**였다. 쿠팡이 `courierCode`를 거부해도
        **우리 DB 저장만 성공하면 화면은 「성공」**이라고 말했다.
        → **구매자에게 송장이 안 붙었는데 우리는 붙었다고 봤다.**

        > ★★★ **한 필드에 두 뜻을 담지 않는다.** 「우리 쪽에 적혔다」와
        > 「마켓에 반영됐다」는 다른 사실이고, 둘 다 화면에 따로 나가야 한다.

        ## 반환 (dict)

        | 키 | 뜻 |
        |---|---|
        | `ok` | **마켓에 반영됐나** — 이게 정본이다 |
        | `local_ok` | 우리 기록(대장)에 적혔나 |
        | `market_supported` | 이 마켓에 운송장 API 연동이 있나 |
        | `error` | 사람이 읽을 사유(없으면 빈 문자열) |
        | `error_body` | **마켓 응답 원문**(마스킹·300자, F41 규율) |
        | `http_status` | 마켓 응답 코드(있으면) |
        """
        import os

        result = {
            "ok": False, "local_ok": False, "market_supported": True,
            "error": "", "error_body": "", "http_status": None,
        }

        # Z7: 범위 밖 주문은 **마켓 호출 전에** 끊는다 — 오너 마켓 계정으로 남의 운송장이 나가지 않게.
        if not self.owns(order_id, marketplace):
            return {**result, "market_supported": False, "not_found": True, "error": _NOT_YOURS}

        dry_run = os.getenv("ADAPTER_DRY_RUN", "0") == "1"
        if dry_run:
            logger.info("ADAPTER_DRY_RUN=1 — update_tracking 차단됨 (%s, %s)", marketplace, order_id)
            return {**result, "error": "시험 모드라 전송하지 않았습니다"}
        if not self.can_sync and marketplace not in self.own_track_markets:
            return {**result, "error": TRACK_NO_KEYS if own_tracking_open() else TRACK_NOT_OPEN}
        if marketplace in ("woocommerce", "kohganemultishop"):
            return {**result, "market_supported": False, "error": "자체몰은 주문 메모만 지원합니다. 자체몰에서 운송장을 등록하세요."}

        # ★ 택배사 코드 관문 — **모든 경로가 여기를 지난다**(단일/일괄 둘 다).
        #   마켓별 업로더마다 따로 막으면 한 곳을 빠뜨리고, 그 마켓으로 한국어가 나간다.
        hold = courier_code_hold(marketplace, courier, tracking_no)
        if hold:
            logger.warning("[운송장] %s 전송 보류 — %s", marketplace, hold)
            return {**result, "error": hold}

        from .tracking_claim import claim_tracking
        identity = {}
        with claim_tracking(marketplace, order_id, result=result, identity=identity) as blocked:
            if blocked:
                return {**result, "error": blocked}
            return self._send_tracking(order_id, marketplace, courier, tracking_no, result, identity,
                                       expected_sku, single_unit, preview_order)

    def _send_tracking(self, order_id, marketplace, courier, tracking_no, result, identity,
                       expected_sku=None, single_unit=False, preview_order=None):
        """주문별 선점 안에서 원장 재조회부터 마켓 승인 후 저장까지 처리한다."""
        from src.market_relay import RelayHostDenied, RelayRequired
        from .tracking_claim import TrackingUnconfirmed, mark_sending
        from src.markets.adapters.shopify import DispatchBlocked

        def preview_changed(row, shop=None):
            if preview_order is None:
                return False
            fields, expected_shop = preview_order
            return not row or expected_shop != shop or any(row.get(k) != v for k, v in fields.items())

        changed = "미리보기 이후 주문이나 가게가 변경되어 이 송장을 보내지 않았습니다. 다시 확인하세요."
        adapter = self.adapters.get(marketplace)
        row = None
        if marketplace in ("coupang", "smartstore"):
            from .accounts import linked, own_linked, saved_account
            own = self.own_seller           # 빈 값 = 오너 가게(공유 사용자·서버) · 있으면 그 셀러의 키로만 보낸다
            row = self.sheets.find_row(order_id, marketplace, viewer=getattr(self, "viewer", None))
            if preview_changed(row):
                return {**result, "tracking_not_sent": True, "error": changed}
            from .models import SYNC_HOLDS
            if row and row.get("status") in SYNC_HOLDS:
                return {**result, "error": SYNC_HOLDS[row["status"]] + ". 마켓에서 확인하세요."}
            key = saved_account(row) if row and (row.get("user_id") or "") == own else None
            try:
                sources = own_linked(own, marketplace) if own else linked(marketplace)
                matches = [a for _, tag, a in sources if tag == key] if key else []
            except Exception:
                matches = []
            if len(matches) != 1 or not isinstance(key, str) or not key:
                return {**result, "error": "주문 계정을 확인할 수 없습니다. 주문을 다시 동기화하세요."}
            identity["account"] = key
            adapter = matches[0]
            if marketplace == "smartstore" and (row.get("status") not in ("paid", "preparing") or row.get("tracking_no")):
                return {**result, "error": "결제 완료 또는 상품 준비 중인 미발송 주문만 가능합니다."}
        if marketplace == "shopify":
            from .accounts import shopify_account, tag
            row = self.sheets.find_row(order_id, marketplace, viewer=getattr(self, "viewer", None))
            account = shopify_account()
            if preview_changed(row, account):
                return {**result, "tracking_not_sent": True, "error": changed}
            if not account or not row or row.get("user_id") or not tracking_no:
                return {**result, "error": "Shopify 연결과 주문, 송장번호를 확인하세요."}
            row = dict(row)
            if expected_sku is not None:
                import json
                try:
                    items = json.loads(row.get("items_json") or "[]")
                    if not expected_sku or not items or any(i.get("sku") != expected_sku for i in items):
                        return {**result, "error": "상품 구성이 다릅니다. 분리 배송을 확인하세요."}
                    if single_unit and (len(items) != 1 or type(items[0].get("qty")) is not int
                                        or items[0]["qty"] != 1):
                        return {**result, "tracking_not_sent": True,
                                "error": "주문 원장에서 단일 상품 1개가 확인되지 않아 송장을 보내지 않았습니다."}
                except (TypeError, ValueError, AttributeError):
                    return {**result, "error": "주문 상품을 확인할 수 없습니다."}
                if row.get("status") in ("shipped", "delivered") and row.get("tracking_no") == tracking_no:
                    return {**result, "ok": True, "local_ok": True, "duplicate": True}
            identity.update(account=account, number_tag=tag(account, tracking_no))
            if (row.get("status") not in ("paid", "preparing") or row.get("tracking_no")):
                return {**result, "error": "결제 완료 또는 상품 준비 중인 미발송 주문만 가능합니다."}
        if isinstance(getattr(adapter, "tracking_hold", None), str):
            return {**result, "market_supported": False, "error": adapter.tracking_hold}
        if adapter is None or not hasattr(adapter, "update_tracking"):
            # 연동 자체가 없다 — 「거부당함」과 **다른 사실**이므로 다른 문장으로 말한다.
            result["market_supported"] = False
            result["error"] = f"{marketplace}는 운송장 연동이 없습니다. 판매자센터에서 등록하세요."
        else:
            try:
                shipment = {}
                if getattr(adapter, "requires_shipment_box", False) is True:
                    from .coupang_reader import tracking_shipment
                    if not row or row.get("status") != "preparing" or row.get("tracking_no"):
                        return {**result, "error": "쿠팡에서 상품 준비 중인 미발송 주문만 가능합니다. 다시 동기화하세요."}
                    try:
                        shipment = tracking_shipment(row)
                    except ValueError as exc:
                        return {**result, "error": str(exc)}
                def unchanged():
                    latest = self.sheets.find_row(order_id, marketplace, viewer=getattr(self, "viewer", None))
                    return bool(latest) and all(latest.get(k) == row.get(k) for k in (
                        "status", "user_id", "items_json", "tracking_no"))

                if row and marketplace != "shopify" and not unchanged():
                    return {**result, "error": "주문이 변경되어 전송을 중단했습니다. 다시 확인하세요."}
                if shipment:
                    identity["box"] = str(shipment["shipment_box_id"])
                if marketplace == "shopify":
                    # 출고 대상 조회와 토큰 발급을 마친 뒤, 생성 요청 바로 앞에서만 선점을 확정한다.
                    def before_send():
                        if not unchanged():
                            raise DispatchBlocked("order")
                        if shopify_account() != account:
                            raise DispatchBlocked("account")
                        return mark_sending(marketplace, order_id, identity)

                    shipment["before_send"] = before_send
                    if expected_sku is not None:
                        shipment["expected_sku"] = expected_sku
                        if single_unit:
                            shipment["single_unit"] = True
                elif marketplace in ("coupang", "smartstore"):
                    try:
                        ready = mark_sending(marketplace, order_id, identity)
                    except Exception:
                        ready = False
                    if not ready:
                        return {**result, "error": "전송 기록을 확인할 수 없어 송장을 보내지 않았습니다."}
                raw = adapter.update_tracking(order_id, courier=courier, tracking_no=tracking_no, **shipment)
                ok, detail = _market_tracking_result(raw)
                result["ok"] = ok
                result["error_body"] = detail.get("body", "")
                result["http_status"] = detail.get("http_status")
                if not ok and detail.get("tracking_unknown"):
                    raise TrackingUnconfirmed()
                if not ok:
                    result["error"] = detail.get("error") or "마켓에서 운송장 등록을 확인하지 못했습니다."
            except DispatchBlocked as exc:
                reason = {
                    "order": "주문 상태나 송장 정보가 바뀌었습니다. 주문 목록을 새로고침하세요.",
                    "account": "연결된 판매점이 바뀌었습니다. Shopify 계정을 확인하세요.",
                    "auth": "Shopify 인증에 실패했습니다. 마켓 연결을 확인하세요.",
                    "lookup": "Shopify 출고 대상을 조회하지 못했습니다. 잠시 후 다시 시도하세요.",
                    "payment": "Shopify에서 취소 여부와 원화 결제 잔액을 확인하세요.",
                    "items": "Shopify에서 출고 묶음의 상태와 상품·수량을 확인하세요.",
                    "split": "출고 묶음이 여러 개입니다. Shopify에서 묶음별로 처리하세요.",
                    "no_open": "출고할 상품이 없습니다. Shopify에서 발송 내역을 확인하세요.",
                    "lease": "전송 시간이 지났거나 다른 요청이 처리 중입니다. 주문 목록을 새로고침하세요.",
                    "storage": "주문 또는 전송 기록을 읽거나 저장할 수 없습니다. 잠시 후 새로고침하세요.",
                }.get(exc.reason, "주문 정보를 확인할 수 없습니다. 주문 목록을 새로고침하세요.")
                result["tracking_not_sent"] = True
                result["error"] = "송장을 보내지 않았습니다. " + reason
            except (RelayRequired, RelayHostDenied):
                result["error"] = "릴레이 설정 오류로 송장을 보내지 않았습니다. 연결 주소와 허용 호스트 설정을 확인하세요."
            except TrackingUnconfirmed:
                result["tracking_unknown"] = True
                result["error"] = "송장 등록 결과 확인 필요 · 재전송하지 말고 판매자센터에서 송장번호를 확인한 뒤 주문을 동기화하세요."
            except Exception as exc:
                logger.warning("마켓 API 운송장 등록 실패 [%s]: %s", marketplace, exc)
                result["error"] = f"마켓 호출 중 오류: {type(exc).__name__}"
                result["error_body"] = str(exc)[:300]

        # update_tracking은 상태도 배송중으로 바꾼다. 승인 전에는 주문 원장을 바꾸지 않는다.
        if result["ok"]:
            try:
                result["local_ok"] = bool(self.sheets.update_tracking(
                    order_id, marketplace, courier, tracking_no, **({"expected": row} if row else {})))
            except Exception:
                logger.exception("마켓 송장 승인 후 주문 저장 실패")
            if not result["local_ok"]:
                result["error"] = "마켓에는 등록됐지만 주문 기록을 저장하지 못했습니다. 다시 전송하지 말고 동기화하세요."

        if marketplace == "shopify" and (result.get("tracking_unknown") or (result["ok"] and not result["local_ok"])):
            label = "Shopify 등록 완료 · 주문 기록 저장 실패" if result["ok"] else "Shopify 송장 등록 결과 확인 필요"
            result["error"] = label + " · 재전송하지 말고 10분 후 송장 전송 보류 목록에서 마켓 재조회를 누르세요."

        if not result["ok"]:
            logger.warning("운송장 마켓 미반영: %s/%s — %s (우리 기록=%s)",
                           marketplace, order_id, result["error"], result["local_ok"])
        return result

    def update_status(
        self,
        order_id: str,
        marketplace: str,
        next_status: str,
        *,
        reason: str = "",
    ) -> dict:
        """주문 상태 변경 (외부 연동 실패 시 로컬 상태 우선 반영 + 정직 표기)."""
        next_status = str(next_status or "").strip().lower()
        if not next_status:
            return {"ok": False, "error": "next_status가 필요합니다."}
        if not self.owns(order_id, marketplace):
            return {"ok": False, "not_found": True, "error": _NOT_YOURS}

        from .models import SYNC_HOLDS
        row = self.sheets.find_row(order_id, marketplace)
        if row and row.get("status") in SYNC_HOLDS:
            return {"ok": False, "error": SYNC_HOLDS[row["status"]]}
        # 셀러 행은 우리 기록만 바꾼다 — `self.adapters`는 서버(오너) 자격이라 남의 주문에 쓰지 않는다.
        adapter = None if (row or {}).get("user_id") else self.adapters.get(marketplace)
        adapter_result = {"applied": False, "simulated": True}

        if adapter and hasattr(adapter, "update_status"):
            try:
                result = adapter.update_status(order_id, next_status, reason=reason)  # type: ignore[attr-defined]
                if isinstance(result, dict):
                    adapter_result["applied"] = bool(result.get("ok") or result.get("applied"))
                    adapter_result["simulated"] = bool(result.get("simulated", not adapter_result["applied"]))
                else:
                    adapter_result["applied"] = bool(result)
                    adapter_result["simulated"] = not bool(result)
            except Exception as exc:
                logger.warning("마켓 API 상태 변경 실패 [%s/%s]: %s", marketplace, order_id, exc)

        note = f"status:{next_status}"
        if reason:
            note = f"{note} ({reason})"
        if adapter_result["simulated"]:
            note = f"{note} [simulation]"

        sheets_ok = self.sheets.update_status(order_id, marketplace, next_status, note=note)
        if not sheets_ok:
            return {"ok": False, "error": "주문 상태 저장에 실패했습니다."}

        return {
            "ok": True,
            "status": next_status,
            "adapter": adapter_result,
            "note": note,
        }

    def list_orders(self, filters: dict = None, limit: int = 50, offset: int = 0):
        """Sheets에서 통합 주문 조회."""
        self.list_failed = False
        try:
            viewer = getattr(self, "viewer", None)
            if viewer is None:
                return self.sheets.query(filters=filters or {}, limit=limit, offset=offset)
            own = {"own_track": self.own_track_markets} if self.own_track_markets else {}
            return self.sheets.query(filters=filters or {}, limit=limit, offset=offset, viewer=viewer, **own)
        except Exception as exc:
            self.list_failed = True
            logger.warning("list_orders 실패: %s", exc)
            return []

    def kpi_summary(self) -> dict:
        """KPI 요약."""
        try:
            viewer = getattr(self, "viewer", None)
            return self.sheets.kpi_summary() if viewer is None else self.sheets.kpi_summary(viewer=viewer)
        except Exception as exc:
            logger.warning("kpi_summary 실패: %s", exc)
            return {
                "today_new": 0,
                "pending_ship": 0,
                "shipped": 0,
                "returned_exchanged": 0,
                "source": "error",
            }


_SYNC_KEY = "orders:last_sync"


def _sync_key(owner=""):
    """동기화 시각은 셀러마다 따로. 신원은 저장 키에 그대로 적지 않는다."""
    from .accounts import tag
    return f"{_SYNC_KEY}:{tag('seller', owner)}" if owner else _SYNC_KEY


_RETRY_CHANGED = "실패한 마켓이 바뀌었어요. 주문 목록을 새로고침해 주세요."
_SYNC_STOPPED = "연결 상태가 바뀌었거나 새 동기화가 시작되어 이전 조회를 중단했어요."


def _claim_current(owner, claim):
    from src.db import image_translate_queue_pg as state
    return state.state_get_fresh(_sync_key(owner)).get("active_sync") == claim


def own_sync_wait(owner, *, fresh=False) -> int:
    return own_sync_progress(owner, fresh=fresh)[1]


def own_sync_progress(owner, *, fresh=False):
    """직접 동기화까지 남은 초. 실제 실행 권한은 _claim_own_sync가 잠금 안에서 판정한다."""
    snapshot = own_sync_snapshot(owner, fresh=fresh)
    return snapshot["active"], snapshot["retry_after"]


def own_sync_snapshot(owner, *, fresh=False, receipt=False):
    """같은 시점의 진행 여부와 실패 마켓을 돌려준다. 진행 중에는 이전 결과를 보내지 않는다."""
    from datetime import timezone
    from math import ceil
    from src.db import image_translate_queue_pg as state
    try:
        read = state.state_get_fresh if fresh else state.state_get
        info = read(_sync_key(owner)) or {}
        now = datetime.now(timezone.utc)
        age = _age(info.get("tried"), now)
        wait = 0 if age is None else max(0, ceil(OWN_SYNC_GAP_SEC - max(0, age)))
        active = bool(info.get("active_sync")) and _sync_blocked(info, now)
        result = {"active": active, "retry_after": wait}
        if receipt and not active:
            failures, token = _failure_receipt(owner, info)
            if failures is not None:
                # record_sync writes at == tried only for a completed or partial import.
                # An expired claim or a disconnect alone is not a new result.
                updated = (bool(info.get("at")) and info["at"] == info.get("tried")
                           and not info.get("active_sync") and not info.get("failed")
                           and info.get("auto") is not False)
                result.update(sync_failures=failures, sync_retry_token=token,
                              orders_updated=updated, last_sync=last_sync_label(owner, info=info))
        return result
    except Exception:
        # 조회 장애를 작업 종료로 표시하지 않는다.
        return {"active": None, "retry_after": 0}


def _release_sync_claim(owner, claim):
    """예외로 중단된 요청의 잠금만 해제하고 시도 시각·실패 기록은 유지한다."""
    from src.db import image_translate_queue_pg as state

    def release(previous):
        if previous.get("active_sync") == claim:
            previous.pop("active_sync", None)
        return previous

    try:
        state.state_update(_sync_key(owner), release)
    except Exception:
        logger.warning("주문 동기화 잠금을 해제하지 못했습니다.")


def _sync_blocked(info, now):
    """완료한 작업은 요청 간격만, 진행 중인 작업은 워커 잠금 시간까지 보호한다."""
    age = _age(info.get("tried"), now)
    limit = OWN_SYNC_LEASE_SEC if info.get("active_sync") else OWN_SYNC_GAP_SEC
    return age is not None and age < limit


def _claim_own_sync(owner, *, auto=False, retry_token=None):
    """셀러 동기화는 1분에 한 번 — 연속으로 눌러 마켓 호출 한도와 서버를 쓰지 않게."""
    from datetime import timezone
    from src.db import image_translate_queue_pg as state
    from uuid import uuid4

    token = uuid4().hex

    def mark(previous):
        now = datetime.now(timezone.utc)
        # 대기 목록을 만든 뒤 직접 동기화하거나 연결을 끊었을 수 있다.
        if auto and not _auto_due(previous, now):
            return previous
        if retry_token is not None and _failure_receipt(owner, previous)[1] != retry_token:
            return previous
        if _sync_blocked(previous, now):
            return previous
        current = {**previous, "tried": now.isoformat(), "active_sync": token}
        if retry_token is not None and previous.get("auto") and not previous.get("failed"):
            # 실패 마켓 재시도로 정상 마켓의 자동 수집 시각을 늦추지 않는다.
            current["retry_anchor"] = previous.get("retry_anchor") or previous.get("tried") or previous.get("at")
        else:
            current.pop("retry_anchor", None)
        return current

    saved = state.state_update(_sync_key(owner), mark)
    if saved.get("active_sync") == token:
        return token
    if retry_token is not None and _failure_receipt(owner, saved)[1] != retry_token:
        return None
    return None if auto else False


def _resting(owner) -> dict:
    """지난번에 못 읽어 쉬는 중인 마켓 → 실패 시각."""
    from datetime import timezone
    from src.db import image_translate_queue_pg as state
    now = datetime.now(timezone.utc)
    return {name: at for name, at in (state.state_get(_sync_key(owner)).get("bad") or {}).items()
            if (_age(at, now) if _age(at, now) is not None else OWN_AUTO_RETRY_SEC) < OWN_AUTO_RETRY_SEC}


def stop_auto(owner, *, cursor=None) -> None:
    """마켓 연결을 풀면 자동 동기화도 멈춘다 — 다른 가게를 이어도 직접 한 번 누르기 전에는 가져오지 않는다."""
    from src.db import image_translate_queue_pg as state

    def stop(previous):
        previous.pop("active_sync", None)
        return {**previous, "auto": False, "bad": {}} if previous else {}

    if cursor is None:
        state.state_update(_sync_key(owner), stop)
    else:
        state.state_update_in_tx(cursor, _sync_key(owner), stop)


def record_sync(results, owner="", *, bad=None, auto=False, claim=None, retry=False):
    """계정 식별자나 오류 원문은 남기지 않고, 일부만 끝난 경우를 구분한다."""
    from datetime import timezone
    from src.db import image_translate_queue_pg as state

    def finish(update):
        def apply(previous):
            if claim and previous.get("active_sync") != claim:
                return previous
            previous.pop("active_sync", None)
            return update(previous)
        state.state_update(_sync_key(owner), apply)

    try:
        statuses = [value.get("status") for value in results.values()]
        if not any(s in ("ok", "partial") for s in statuses):
            finish(lambda previous: {**previous, "failed": not (retry and previous.get("retry_anchor")),
                                     **({"bad": bad} if bad else {})})
            return
        done = {"at": datetime.now(timezone.utc).isoformat(), "partial": any(s != "ok" for s in statuses)}
        if owner:
            done.update(tried=done["at"], bad=bad or {}, partial=done["partial"] or bool(bad))
            if retry:
                done["retried"] = True
            # 자동은 **직접 눌러 성공한 것**만 켠다. 자동이 도는 사이 연동을 풀었으면 꺼진 채로 둔다.
            finish(lambda previous: {**done, "auto": bool(previous.get("auto")) if auto else True,
                                     **({"retry_anchor": previous["retry_anchor"]}
                                        if retry and previous.get("retry_anchor") else {})})
            return
        state.state_set(_sync_key(owner), done)
    except Exception:
        logger.warning("주문 동기화 시각을 저장하지 못했습니다.")
        if owner and claim:
            _release_sync_claim(owner, claim)


def last_sync_label(owner="", *, info=None):
    from datetime import timezone
    from src.db import image_translate_queue_pg as state
    try:
        if info is None:
            info = state.state_get(_sync_key(owner))
        if not info.get("at"):
            return "최근 동기화 실패" if info.get("failed") else "기록 없음"
        elapsed = datetime.now(timezone.utc) - datetime.fromisoformat(info["at"])
        minutes = max(0, int(elapsed.total_seconds() // 60))
        label = f"{minutes}분 전" + (" · 실패 마켓만 재조회" if info.get("retried") else "")
        if info.get("partial"):
            label += " · 일부만 완료"
        return label + (" · 최근 동기화 실패" if info.get("failed") else "")
    except Exception:
        return "시각 확인 불가"


_AUTO_BEAT = "orders:own_auto"
OWN_AUTO_GAP_SEC = 1800          # 셀러 한 명당 30분에 한 번
OWN_AUTO_RETRY_SEC = 21600       # 지난번에 실패했으면 6시간 뒤에 다시(틀린 키로 마켓을 계속 두드리지 않게)
OWN_AUTO_BUDGET_SEC = 120        # 한 번 깨어났을 때 새 셀러를 시작하는 시간 한도 — 남은 셀러는 다음 번에


def _age(stamp, now):
    """`now`까지 몇 초 지났나. 기록이 없거나 못 읽으면 None."""
    try:
        return (now - datetime.fromisoformat(stamp or "")).total_seconds()
    except (ValueError, TypeError):
        return None


def _auto_due(info, now):
    if not info.get("at") or not info.get("auto"):
        return False
    if _sync_blocked(info, now):
        return False
    waited = _age(info.get("retry_anchor") or info.get("tried") or info["at"], now)
    return waited is None or waited >= (OWN_AUTO_RETRY_SEC if info.get("failed") else OWN_AUTO_GAP_SEC)


def _own_auto_due(now) -> list:
    """이번에 돌릴 셀러 — 오래 기다린 순. **직접 한 번 동기화에 성공한 셀러만**(키만 넣은 사람의 주문을 먼저 가져오지 않는다)."""
    from src.db import image_translate_queue_pg as state
    from src.seller_console.market_credentials import linked_sellers, seller_shared_reason
    from .accounts import OWN_MARKETS
    from src.services import account_delete
    leaving = {str(r.get(k) or "").strip().casefold() for r in account_delete.rows() if r.get("state") == "requested"
               for k in ("user_id", "email")} - {""}
    due = []
    for owner in linked_sellers(OWN_MARKETS):
        if seller_shared_reason(owner) or owner.casefold() in leaving:      # 오너·가족은 서버 자격 길 · 계정 삭제를 요청한 사람은 멈춘다
            continue
        info = state.state_get(_sync_key(owner))
        if _auto_due(info, now):
            waited = _age(info.get("retry_anchor") or info.get("tried") or info["at"], now)
            due.append((-(waited or 0), owner))
    return [owner for _, owner in sorted(due)]


def own_sync_tick() -> dict:
    """셀러들의 자기 주문을 **자기 키로** 읽는다(읽기만). 끄기 = `SELLER_ORDER_SYNC_ENABLED=0`."""
    import os
    import time
    from datetime import timezone
    from src.db import image_translate_queue_pg as state
    from src.services import workers
    from .accounts import own_markets
    from .scope import OrderViewer
    if os.getenv("SELLER_ORDER_SYNC_ENABLED", "1") != "1" or not workers.workers_enabled():
        return {"ok": False, "skipped": True}
    if not workers.lease("own-order-sync", ttl=OWN_SYNC_LEASE_SEC):
        return {"ok": False, "skipped": True}
    try:
        now, started, done, failed = datetime.now(timezone.utc), time.monotonic(), 0, 0
        due = _own_auto_due(now)
        for owner in due:
            if done and time.monotonic() - started > OWN_AUTO_BUDGET_SEC:
                break
            done += 1
            try:
                if not own_markets(owner):           # 배송 칸만 남은 셀러 — 읽을 마켓이 없다
                    stop_auto(owner)
                    continue
                viewer = OrderViewer(shared=False, ids=frozenset({owner.casefold()}), owner=owner)
                results = OrderSyncService(viewer=viewer).sync_all(auto=True)
                # A manual request or disconnect may have taken precedence after scheduling.
                if results.get("_scope", {}).get("code") != 409:
                    failed += any(r.get("status") != "ok" for r in results.values())
            except Exception as exc:                 # 한 셀러의 문제가 다음 셀러를 막지 않는다
                failed += 1
                logger.warning("셀러 주문 자동 동기화 실패: %s", type(exc).__name__)
        state.state_set(_AUTO_BEAT, {"at": now.isoformat()})
        workers.record_run("own-order-sync", done, "완료" if not failed else f"{failed}명 미완료")
        return {"ok": not failed, "sellers": done, "failed": failed, "left": len(due) - done}
    finally:
        workers.release("own-order-sync")


def _failure_receipt(owner, info):
    """화면에 표시한 실패 집합과 시각을 판매자별로 대조한다. 권한은 현재 세션으로만 검사한다."""
    import hashlib
    import json
    from .accounts import OWN_MARKETS

    bad = info.get("bad", {})
    if not isinstance(bad, dict):
        return None, None
    codes = [name for name in OWN_MARKETS if bad.get(name)]
    if not codes:
        return [], None
    snapshot = [owner, info.get("tried"), [(name, bad[name]) for name in codes]]
    return codes, hashlib.sha256(json.dumps(snapshot).encode()).hexdigest()


def own_sync_receipt(owner):
    from src.db import image_translate_queue_pg as state
    try:
        return _failure_receipt(owner, state.state_get(_sync_key(owner)))
    except Exception:
        return None, None


def own_sync_failures(owner) -> list[str] | None:
    return own_sync_receipt(owner)[0]


def own_auto_status(owner) -> str:
    """연동 변경으로 멈춘 상태와 첫 동기화 전, 자동 실행 확인 불가를 구별한다."""
    import os
    from datetime import timezone
    from src.db import image_translate_queue_pg as state
    try:
        info = state.state_get(_sync_key(owner))
        if os.getenv("SELLER_ORDER_SYNC_ENABLED", "1") != "1":
            return "disabled"
        if info.get("auto") is False and info.get("at"):
            return "paused"
        if info.get("failed") or info.get("bad"):
            return "retry" if info.get("auto") is True else "unconfirmed"
        age = _age(state.state_get(_AUTO_BEAT).get("at"), datetime.now(timezone.utc))
        if age is None or not 0 <= age < 7200:
            return "stale" if info.get("auto") is True else "unconfirmed"
        if not info.get("at"):
            return "ready"
        return "enabled" if info.get("auto") is True else "unconfirmed"
    except Exception:
        return "unconfirmed"


def own_auto_on(owner) -> bool:
    return own_auto_status(owner) in ("ready", "enabled")


def order_sync_tick():
    """기존 워커 틱에서만 실행. 마켓에서는 네 가게의 주문만 읽는다."""
    import os
    from src.services import workers
    if os.getenv("ORDER_SYNC_ENABLED") != "1" or not workers.workers_enabled():
        return {"ok": False, "skipped": True}
    if not workers.lease("order-sync", ttl=900):
        return {"ok": False, "skipped": True}
    try:
        service = OrderSyncService(viewer=None)
        results = {market: service.sync_one(market) for market in ("coupang", "smartstore")}
        record_sync({(market, label): row for market, result in results.items()
                     for label, row in (result.get("accounts") or {"": result}).items()})
        n = sum(r.get("upserted", 0) for r in results.values())
        ok = all(r.get("status") == "ok" for r in results.values())
        workers.record_run("order-sync", n, "완료" if ok else "미완료")
        return {"ok": ok, "upserted": n}
    finally:
        workers.release("order-sync")
