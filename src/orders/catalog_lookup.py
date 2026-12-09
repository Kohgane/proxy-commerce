"""Google Sheets 카탈로그에서 SKU로 상품을 조회하는 모듈."""

import os
import logging

logger = logging.getLogger(__name__)

# SKU 접두어 → 벤더 이름 매핑
SKU_PREFIX_VENDOR = {
    'PTR': 'porter',
    'MMP': 'memo_paris',
}


#: 화면용(주문 화면의 소싱처·원가 표시) 카탈로그 행을 기억하는 열쇠 — 주문 처리(라우터)는 쓰지 않는다
VIEW_KEY = "catalog:records"
VIEW_TTL = 300.0


def _read_sheet(sheet_id: str, worksheet: str) -> list:
    from ..utils.sheets import open_sheet
    return open_sheet(sheet_id, worksheet).get_all_records()


def _read_sheet_view(sheet_id: str, worksheet: str) -> list:
    """화면용 읽기 — 머리줄이 겹치거나 비어 있어도 읽는다(`get_all_records_safe`). 주문 처리 길(`_read_sheet`)은 그대로다."""
    from ..utils.sheets import get_all_records_safe, open_sheet
    return get_all_records_safe(open_sheet(sheet_id, worksheet))


def warm_view() -> bool:
    """서버가 뜰 때 뒤에서 한 번 — 화면용 카탈로그 행을 미리 읽어 둔다(시트가 없으면 아무것도 안 함)."""
    sheet_id = os.getenv('GOOGLE_SHEET_ID', '')
    if not sheet_id:
        return False
    from ..utils import swr
    swr.get(VIEW_KEY, lambda: _read_sheet_view(sheet_id, 'catalog'), ttl=VIEW_TTL, fail_ttl=VIEW_TTL, fail_behind=True)
    return True


class CatalogLookup:
    """Google Sheets 카탈로그에서 SKU로 상품을 조회하는 클래스."""

    def __init__(self, sheet_id: str = None, worksheet: str = 'catalog', for_view: bool = False):
        """Google Sheets 연결. sheet_id 미지정 시 GOOGLE_SHEET_ID 환경변수 사용.

        `for_view=True` = **보여 주기용**(주문 화면의 소싱처·원가 표시): 시트 행을 기억했다가 쓴다(5분 · 묵으면 뒤에서 갱신).
        감독 12-09 아침: 관리자 주문 화면 1.9초 중 1.5초가 여기였다 — 주문마다 새 객체를 만들어 객체 안 캐시가 한 번도 맞지 않았다.
        주문을 실제로 처리하는 길(라우터)은 기본값(False)으로 원본을 읽는다."""
        self._sheet_id = sheet_id or os.getenv('GOOGLE_SHEET_ID', '')
        self._worksheet = worksheet
        self._for_view = bool(for_view)
        self._cache: list[dict] | None = None  # 시트 전체 행 캐시

    # ── 내부 헬퍼 ───────────────────────────────────────────

    def _load_records(self) -> list[dict]:
        """시트 전체 행을 로드. 이미 캐시되어 있으면 캐시 반환."""
        if self._cache is not None:
            return self._cache
        if self._for_view and self._sheet_id and self._worksheet == 'catalog' and self._sheet_id == os.getenv('GOOGLE_SHEET_ID', ''):
            from ..utils import swr
            sid, wsn = self._sheet_id, self._worksheet
            self._cache = swr.get(VIEW_KEY, lambda: _read_sheet_view(sid, wsn), ttl=VIEW_TTL, fail_ttl=VIEW_TTL, fail_behind=True)
            return self._cache
        self._cache = _read_sheet(self._sheet_id, self._worksheet)
        logger.debug("CatalogLookup: loaded %d rows from sheet", len(self._cache))
        return self._cache

    # ── 공개 API ────────────────────────────────────────────

    def lookup_by_sku(self, sku: str) -> dict | None:
        """SKU로 카탈로그 행을 조회. 없으면 None 반환.

        반환 dict 키: sku, title_ko, title_en, src_url, buy_currency,
        buy_price, source_country, vendor, forwarder, …
        """
        if not sku:
            return None
        records = self._load_records()
        for row in records:
            if str(row.get('sku', '')).strip() == sku.strip():
                return row
        return None

    def lookup_batch(self, skus: list[str]) -> dict[str, dict]:
        """여러 SKU를 한 번에 조회. {sku: catalog_row} 딕셔너리 반환.

        시트 전체를 1회만 읽고 메모리에서 매칭 (API 호출 최소화).
        """
        result: dict[str, dict] = {}
        if not skus:
            return result
        records = self._load_records()
        wanted = {s.strip() for s in skus if s}
        for row in records:
            row_sku = str(row.get('sku', '')).strip()
            if row_sku in wanted:
                result[row_sku] = row
        return result

    def get_vendor_info(self, sku: str) -> dict:
        """SKU에서 벤더 정보를 추출.

        Returns:
            {
                'vendor_name': 'PORTER' or 'MEMO_PARIS',
                'source_country': 'JP' or 'FR',
                'buy_currency': 'JPY' or 'EUR',
                'forwarder': 'zenmarket' or '',
                'src_url': '원본 URL' (카탈로그에 있는 경우),
            }
        """
        row = self.lookup_by_sku(sku) or {}
        prefix = (sku or '').split('-')[0].upper()
        vendor_key = SKU_PREFIX_VENDOR.get(prefix, '')

        if vendor_key == 'porter':
            defaults = {
                'vendor_name': 'PORTER',
                'source_country': 'JP',
                'buy_currency': 'JPY',
                'forwarder': 'zenmarket',
            }
        elif vendor_key == 'memo_paris':
            defaults = {
                'vendor_name': 'MEMO_PARIS',
                'source_country': 'FR',
                'buy_currency': 'EUR',
                'forwarder': '',
            }
        else:
            defaults = {
                'vendor_name': str(row.get('vendor', '')).upper() or 'UNKNOWN',
                'source_country': str(row.get('source_country', '')),
                'buy_currency': str(row.get('buy_currency', '')),
                'forwarder': str(row.get('forwarder', '')),
            }

        return {
            **defaults,
            'src_url': str(row.get('src_url', '')),
        }
