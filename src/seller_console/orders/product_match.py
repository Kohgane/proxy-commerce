"""src/seller_console/orders/product_match.py — 주문 상품 줄 ↔ 우리가 아는 상품(사진·원본 주소·원가) 잇기. 읽기만.

주문 화면(사진·구매하러 가기)과 순이익(원가)이 **같은 답**을 보게 한 곳에 둔다. 잇는 순서:
  1. 수집 상품 — 등록 기록의 마켓 상품번호, 판매자 SKU
  2. 원가 장부(`relist_ledger`) — 채널 번호·판매자 관리 코드. 줄별로 잰 해외배송·관세가 여기 있다
  3. 예전 상품 시트(`CatalogLookup`)
제목은 사진에만 쓴다(같은 이름이 하나뿐일 때). 제목이 같다고 원가나 살 곳까지 같다고 하지 않는다.
"""
from __future__ import annotations

import json
import logging
from typing import Dict, Optional

logger = logging.getLogger(__name__)

SRC_COLLECT = "수집한 값"
SRC_LEDGER = "원가 장부"
SRC_SHEET = "상품 시트"
_LEDGER_STORES = ("gocosmos", "chezgoga")
_LOOKBACK_DAYS = 730


def _s(v) -> str:
    return str(v or "").strip()


def _price(v) -> str:
    """「1,234.50」 같은 글자도 숫자로. 못 읽거나 0 이하면 빈 값(모름)."""
    t = _s(v).replace(",", "")
    try:
        return t if float(t) > 0 else ""
    except ValueError:
        return ""


def _title_key(t) -> str:
    return " ".join(_s(t).split()).casefold()


class ProductMatcher:
    """요청 하나 동안 쓰는 잇기표. 자료는 처음 물을 때 한 번만 읽는다."""

    def __init__(self, sheet_fn=None):
        self._hist: Optional[Dict[str, Dict]] = None
        self._ledger: Optional[list] = None
        self._sheet_fn = sheet_fn
        self._viewer = self._load_viewer()

    @staticmethod
    def _load_viewer():
        from .scope import current_viewer
        return current_viewer()

    def _history(self) -> Dict[str, Dict]:
        if self._hist is not None:
            return self._hist
        idx: Dict[str, Dict] = {}
        titles: Dict[str, list] = {}
        try:
            from src.collectors.product_key import vendor_sku
            from src.seller_console import collect_history_store as store
            ids = None
            if self._viewer is not None:
                from flask import session
                ids = {str(v) for v in (session.get("user_id"), session.get("user_email"), session.get("email")) if v}
            rows = store.list_items(days=_LOOKBACK_DAYS, seller_ids=ids, extra_keys=["vendor_sku", "uploaded", "title_ko"])
            for r in rows:                                  # 최신순 — 같은 열쇠면 먼저 온(최근) 줄을 쓴다
                try:
                    ex = json.loads(r.get("extra_json") or "{}") or {}
                except ValueError:
                    ex = {}
                sku = _s(ex.get("vendor_sku")) or vendor_sku(_s(r.get("url")))
                if sku:
                    idx.setdefault("sku:" + sku, r)
                for u in ex.get("uploaded") or []:
                    if not isinstance(u, dict):
                        continue
                    mk = _s(u.get("market")).partition(":")[0]
                    for no in (u.get("product_id"), u.get("channel_product_no")):
                        if _s(no):
                            idx.setdefault(f"{mk}:{_s(no)}", r)
                for t in {_title_key(r.get("title")), _title_key(ex.get("title_ko"))} - {""}:
                    titles.setdefault(t, []).append(r)
        except Exception as exc:                            # noqa: BLE001 — 사진·원가가 빠질 뿐 화면은 떠야 한다
            logger.warning("주문 상품 잇기 — 수집 상품을 못 읽었어요: %s", exc)
        for t, rs in titles.items():
            if len({_s(r.get("image_url")) for r in rs}) == 1:
                idx.setdefault("title:" + t, rs[0])
        self._hist = idx
        return idx

    def _ledger_row(self, sku: str) -> Optional[Dict]:
        if not sku or not (self._viewer is None or self._viewer.shared):      # 장부는 오너 스토어 자료
            return None
        if self._ledger is None:
            self._ledger = []
            try:
                from src.services import relist_ledger
                self._ledger = [relist_ledger.index(s) for s in _LEDGER_STORES]
            except Exception as exc:                        # noqa: BLE001
                logger.warning("주문 상품 잇기 — 원가 장부를 못 읽었어요: %s", exc)
        if not any(self._ledger):
            return None
        from src.services import relist_ledger
        for idx in self._ledger:
            hit = relist_ledger.find(idx, {"channel_no": sku, "origin_no": sku, "seller_code": sku})
            if hit:
                return hit
        return None

    def find(self, marketplace: str, item: dict) -> Dict:
        """상품 줄 하나 → `{title, url, image, buy_price, buy_currency, ship_krw, duty_krw, source}`. 모르는 칸은 빈 값."""
        out = {"title": "", "url": "", "image": "", "buy_price": "", "buy_currency": "",
               "ship_krw": None, "duty_krw": None, "source": ""}
        item = item or {}
        sku = _s(item.get("sku"))
        mk = {"kohganemultishop": "woocommerce"}.get(_s(marketplace), _s(marketplace))
        hist = self._history()
        row = (hist.get("sku:" + sku) or hist.get(f"{mk}:{sku}")) if sku else None
        if row:
            out.update(title=_s(row.get("title")), url=_s(row.get("url")), image=_s(row.get("image_url")))
            if _price(row.get("price")) and _s(row.get("currency")):
                out.update(buy_price=_price(row["price"]), buy_currency=_s(row["currency"]).upper(), source=SRC_COLLECT)
        led = self._ledger_row(sku) if mk == "smartstore" and not row else None
        if led:
            out["url"] = out["url"] or _s(led.get("url"))
            # 장부의 원가는 사람이 넣었거나 소싱처에서 다시 잰 값 — 해외배송 실측도 이 원가와 한 벌이라 함께 쓴다
            if _price(led.get("cost")) and _s(led.get("currency")):
                out.update(buy_price=_price(led["cost"]), buy_currency=_s(led["currency"]).upper(), source=SRC_LEDGER,
                           ship_krw=led.get("ship_krw"), duty_krw=led.get("duty_krw"))
        if sku and (self._viewer is None or self._viewer.shared) and self._sheet_fn and not (out["url"] and out["buy_price"]):
            try:
                sh = self._sheet_fn(sku) or {}
            except Exception as exc:                        # noqa: BLE001
                logger.debug("주문 상품 잇기 — 상품 시트 조회 실패: %s", exc)
                sh = {}
            out["title"] = out["title"] or _s(sh.get("title_ko") or sh.get("title_en"))
            out["url"] = out["url"] or _s(sh.get("src_url"))
            if not out["buy_price"] and _price(sh.get("buy_price")) and _s(sh.get("buy_currency")):
                out.update(buy_price=_price(sh["buy_price"]), buy_currency=_s(sh["buy_currency"]).upper(), source=SRC_SHEET)
        if not out["image"]:
            t = hist.get("title:" + _title_key(item.get("title")))
            out["image"] = _s((t or {}).get("image_url"))
        if not out["image"].startswith(("https://", "http://", "/")):
            out["image"] = ""
        if not out["url"].startswith(("https://", "http://")):
            out["url"] = ""
        return out
