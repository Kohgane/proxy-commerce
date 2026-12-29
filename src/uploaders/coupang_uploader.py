"""Coupang 상품 업로더."""

import hashlib
import hmac
import json
import logging
import math
import os
import re
import time
from datetime import datetime, timezone

import requests

from src.market_relay import RelayError, relay_request

from .base_uploader import BaseUploader
from src.uploaders.coupang_brand import brand_field as coupang_brand_field

logger = logging.getLogger(__name__)


def _record_meta_probe(account: str, vendor_id: str, category: str, ok: bool, raw: str) -> None:
    """X1: 계정별 카테고리 메타 결과를 `app_state coupang:meta_probe`에 최근 20건(키 값 없음 — 업체코드·원문만)."""
    try:
        from datetime import datetime, timezone
        from src.db import image_translate_queue_pg as st
        snap = st.state_get('coupang:meta_probe') or {}
        rows = list(snap.get('rows') or [])
        rows.insert(0, {'at': datetime.now(timezone.utc).isoformat(), 'account': account, 'vendor_id': vendor_id,
                        'category': category, 'ok': ok, 'raw': (raw or '')[:500]})
        st.state_set('coupang:meta_probe', {'rows': rows[:20]})
    except Exception as exc:  # 기록 실패는 판정에 영향 없음
        logger.debug('메타 기록 실패: %s', exc)


def tag_meta_absent(line: str, cat: str, src: str, pwhy: str = '') -> str:
    """Z9 — 「메타 속성에 없어」 줄에 **어느 카테고리를 · 어디서 받아** 쟀는지 단다(같은 데이터가 다시 확인에 통과한 근거)."""
    if not any(k in str(line or '') for k in ('메타 속성에 없어', '카테고리에 없는 옵션')) or not cat:
        return line
    how = '쿠팡 예측' if src == 'predict' else '상품명 규칙(쿠팡 예측 바로잡음)' if src == 'rule' else '오너가 정한 카테고리' if src == 'owner' else (f'저장된 값 — 예측 못 받음: {pwhy[:80]}' if src == 'saved' else src or '출처 모름')
    return f'{line} (쿠팡 카테고리 {cat} · {how})'


# 오너 11-27 ②: 카드가 열릴 때 사전검증을 저절로 돌리면 같은 상품·같은 카테고리를 거듭 묻게 된다 — 업로더는 요청마다 새로 만들어
#   인스턴스 캐시가 비어 있으므로, **성공한** 카테고리 예측·메타만 프로세스 안에 6시간 둔다(실패는 굳히지 않는다 — 다음에 다시 묻는다).
import threading as _threading
import time as _time_mod
_SHARED_TTL = int(os.getenv("COUPANG_META_CACHE_SEC", "21600") or 21600)
_SHARED_MAX = 2000
_SHARED: dict = {}
_SHARED_LOCK = _threading.Lock()
_SHARED_STATS = {"hit": 0, "miss": 0}


def _shared_get(key):
    with _SHARED_LOCK:
        v = _SHARED.get(key)
        if v and _time_mod.time() - v[0] < _SHARED_TTL:
            _SHARED_STATS["hit"] += 1
            return v[1]
        _SHARED_STATS["miss"] += 1
        return None


def _shared_put(key, val) -> None:
    with _SHARED_LOCK:
        _SHARED[key] = (_time_mod.time(), val)
        if len(_SHARED) > _SHARED_MAX:
            for k in sorted(_SHARED, key=lambda k: _SHARED[k][0])[: len(_SHARED) - _SHARED_MAX]:
                _SHARED.pop(k, None)


def shared_cache_stats() -> dict:
    with _SHARED_LOCK:
        return {"size": len(_SHARED), **_SHARED_STATS}


class CoupangUploader(BaseUploader):
    """Coupang Wing API를 통한 상품 업로더."""

    uploader_name = 'coupang'
    marketplace = 'coupang'

    CATEGORY_MAP = {
        'ELC': '76001',
        'HOM': '76002',
        'BTY': '76003',
        'HLT': '76004',
        'TOY': '76005',
        'SPT': '76006',
        'CLO': '76007',
        'BAG': '76008',
        'BBY': '76009',
        'PET': '76010',
        'FOD': '76011',
        'OFC': '76012',
        'DIG': '76001',
    }

    API_BASE = 'https://api-gateway.coupang.com'

    # 쿠팡 등록에 필요한 셀러 고유 출고지/반품지 설정(Wing 배송정보).
    # 추측 불가 — 환경변수로 받고 없으면 정직하게 실패시킨다.
    SHIPPING_ENV_FIELDS = {
        'COUPANG_VENDOR_USER_ID': 'vendor_user_id',          # Wing 로그인 ID
        'COUPANG_RETURN_CENTER_CODE': 'return_center_code',  # 반품지센터코드
        'COUPANG_OUTBOUND_SHIPPING_PLACE_CODE': 'outbound_place_code',  # 출고지코드
        'COUPANG_RETURN_ZIP_CODE': 'return_zip',             # 반품지우편번호
        'COUPANG_RETURN_ADDRESS': 'return_addr',             # 반품지주소
        'COUPANG_RETURN_CHARGE_NAME': 'return_charge_name',  # 반품지담당자명
        'COUPANG_COMPANY_CONTACT_NUMBER': 'company_contact',  # 반품지연락처
    }

    # 계정별 배송 env 접두 — `_account_creds`(coupang_replicate)와 동일 규약(COUPANG_GOGANE_*/COUPANG_WOOJOO_*).
    ACCOUNT_PREFIXES = {'gogane': 'COUPANG_GOGANE', 'woojoo': 'COUPANG_WOOJOO'}

    # ── F48-a 구매대행 출고지(해외) ─────────────────────────────────────────
    #   오너 문서 정본: deliveryMethod=AGENT_BUY(구매대행)면 outboundShippingPlaceCode는 **해외 주소지만**.
    #   국내 출고지(22796911 장말로)를 AGENT_BUY로 보내 거부됐다. 볼트에도 같은 사실이 있다
    #   (00_운영상태: `25099966 ForAmazon ★AGENT_BUY 전용` · `22796911 장말로 국내배송용 — 쓰면 400`).
    #   그래서 **칸을 나눈다** — AGENT_BUY는 이 칸만, 국내 칸은 SEQUENCIAL 전용.
    OVERSEAS_OUTBOUND_ENV = 'COUPANG_OVERSEAS_OUTBOUND_SHIPPING_PLACE_CODE'
    # 구매대행 필수 서류(인보이스) 파일 URL — **오너 결정 사항**. 없으면 전송 전 보류.
    INVOICE_URL_ENV = 'COUPANG_INVOICE_DOCUMENT_URL'
    INVOICE_TEMPLATE_MARK = '해외구매대행'
    #   requiredDocuments 한 줄에서 **파일 주소를 싣는 키 이름** — 오너 브리프 F48-b(2026-09-25)가
    #   문서 정본으로 준 이름: `requiredDocuments[templateName="인보이스영수증(해외구매대행 선택시)"].documentPath`.
    #   (그 전엔 이름을 못 봐서 비워 두고 보류했다 — 지어내지 않았다.)
    REQUIRED_DOC_PATH_KEY = 'documentPath'

    # 고시정보 실값 배선(P3 카나리 반려 대응) — 수입자 = 계정별 상호(발명 금지·사실).
    _IMPORTER_NAMES = {'gogane': '고가네', 'woojoo': '우주대행'}
    # 카테고리 예측 + 카테고리별 고시정보 스키마 조회(동적·권위) — '기타 재화' 기본값 폐기.
    CATEGORY_PREDICT_PATH = '/v2/providers/openapi/apis/api/v1/categorization/predict'
    NOTICE_META_PATH = ('/v2/providers/seller_api/apis/api/v1/marketplace/'
                        'meta/category-related-metas/display-category-codes/{code}')
    # 택배사 코드 정본 — 쿠팡 메타 API가 유효 코드 목록을 준다(**새 값 발명 금지**·카나리 6차 거부 대응).
    DELIVERY_COMPANIES_PATH = ('/v2/providers/openapi/apis/api/v1/marketplace/'
                               'meta/coupang-delivery-companies')
    # ★ 배송 페이로드 **정본**(오너 SSH grep 실측 — coupang_upload.py:125, 5,691건 등록 검증값).
    #   구매대행이므로 AGENT_BUY. SEQUENCIAL(구 기본값)은 구매대행에 부적합해 폐기(오너 지시).
    DEFAULT_DELIVERY_METHOD = 'AGENT_BUY'
    DEFAULT_DELIVERY_COMPANY_CODE = 'CJGLS'

    def __init__(self, access_key: str = None, secret_key: str = None, vendor_id: str = None,
                 account: str = None, overseas_purchased: bool = None):
        """Coupang 업로더 초기화. 기본은 환경변수, **인자로 계정별 자격 오버라이드 가능**(P3 양계정 라우팅).

        access_key/secret_key/vendor_id를 넘기면 그 계정으로 등록(고가네/우주대행 라우팅). 미지정이면 무접두 env.
        **P2 계정별 배송 env(출고지/반품지):** account="gogane"|"woojoo"면 접두 `COUPANG_GOGANE_*`/
        `COUPANG_WOOJOO_*`를 우선 읽고, 없으면 무접두 `COUPANG_*`로 폴백(단, 폴백은 무접두 키가 이 계정
        소유일 때만 — `resolve_base_account` 일치 or account 미지정. 계정 간 배송정보 혼입 방지·정직).
        overseas_purchased=True면 해외구매대행 표기(pccNeeded·고시정보) — 등록 파이프(구매대행)가 명시 전달.
        """
        self.account = (account or '').strip().lower() or None
        self.access_key = access_key if access_key is not None else os.getenv('COUPANG_ACCESS_KEY', '')
        self.secret_key = secret_key if secret_key is not None else os.getenv('COUPANG_SECRET_KEY', '')
        self.vendor_id = vendor_id if vendor_id is not None else os.getenv('COUPANG_VENDOR_ID', '')
        # 셀러 고유 출고지/반품지/Wing ID (Wing > 업체정보 > 배송정보에서 확인) — 계정별 접두 우선.
        self.vendor_user_id = self._ship_env('COUPANG_VENDOR_USER_ID')
        self.return_center_code = self._ship_env('COUPANG_RETURN_CENTER_CODE')
        self.outbound_place_code = self._ship_env('COUPANG_OUTBOUND_SHIPPING_PLACE_CODE')
        # F48-a — 구매대행(AGENT_BUY) 전용 해외 출고지. 국내 칸과 **섞지 않는다.**
        self.overseas_outbound_place_code = self._ship_env(self.OVERSEAS_OUTBOUND_ENV)
        self.invoice_document_url = self._ship_env(self.INVOICE_URL_ENV)
        self._address_type_cache = {}
        self.return_zip = self._ship_env('COUPANG_RETURN_ZIP_CODE')
        self.return_addr = self._ship_env('COUPANG_RETURN_ADDRESS')
        self.return_addr_detail = self._ship_env('COUPANG_RETURN_ADDRESS_DETAIL')
        self.return_charge_name = self._ship_env('COUPANG_RETURN_CHARGE_NAME')
        self.company_contact = self._ship_env('COUPANG_COMPANY_CONTACT_NUMBER')
        try:
            self.return_charge = int(self._ship_env('COUPANG_RETURN_CHARGE', '5000') or 5000)
        except (TypeError, ValueError):
            self.return_charge = 5000
        # 해외구매대행 여부(기본: env). 인자로 명시하면 우선(등록 파이프=구매대행이라 True 전달).
        if overseas_purchased is not None:
            self.overseas_purchased = bool(overseas_purchased)
        else:
            self.overseas_purchased = str(
                os.getenv('COUPANG_OVERSEAS_PURCHASED', '0')
            ).lower() in ('1', 'true', 'yes')
        # 고시정보 실값(발명 금지) — 수입자=계정별 상호, 인증=KC 비대상 표준 문구(오너 실측 확인 후 env 조정).
        #   남의 셀러(격리 중)는 자기가 「마켓 연결 › 쿠팡」에 넣은 상호만 — 비면 빈 값(=보류). 오너 상호로 내려가지 않는다.
        self.importer_name = (os.getenv('COUPANG_IMPORTER_NAME', '').strip()
                              or ('' if self._seller_isolated()
                                  else self._IMPORTER_NAMES.get(self.account, '고가네')))
        self.cert_none_text = os.getenv('COUPANG_CERT_NONE_TEXT', '').strip() or '인증 대상 아님'
        # 원산지 폴백(오너 지시: 미확인 = 등록 보류 폐기). 빈 문자열로 명시하면 폴백 끔(=보류 복귀).
        #   쿠팡이 어느 문구를 받는지는 카나리 응답이 실측 — 거부되면 응답 원문 허용 문구로 env 교체.
        _fb = os.getenv('COUPANG_ORIGIN_FALLBACK')
        self.origin_fallback = ('해외' if _fb is None else _fb.strip())
        # 택배사·배송 방식 — **정본 = 오너 SSH grep 실측**(coupang_upload.py:125, 5,691건 등록에 쓰인 값).
        #   deliveryMethod=AGENT_BUY(구매대행) · deliveryCompanyCode=CJGLS. 기본값이 곧 검증값이라
        #   env 미설정이어도 정본으로 등록된다. 계정별로 다르면 접두 env로 덮어쓴다(하드코딩 아님·오버라이드 가능).
        #   ※ SEQUENCIAL(예전 기본값)은 **구매대행에 부적합** — 오너 지시로 폐기.
        self.delivery_company_code = self._ship_env('COUPANG_DELIVERY_COMPANY_CODE')
        # 명시적으로 빈 값을 준 경우 = 폴백 끔(정본 기본값도 안 씀 → 등록 전 정직 보류).
        self._delivery_code_disabled = (
            self._raw_env_present('COUPANG_DELIVERY_COMPANY_CODE') and not self.delivery_company_code)
        self.delivery_company_name = self._ship_env('COUPANG_DELIVERY_COMPANY_NAME')   # 예: 우체국
        self.delivery_method = self._ship_env('COUPANG_DELIVERY_METHOD',
                                              self.DEFAULT_DELIVERY_METHOD)
        self.delivery_charge_type = self._ship_env('COUPANG_DELIVERY_CHARGE_TYPE', 'FREE')
        # 이미지 규격 실측 게이트(반려 1호). 등록당 이미지 수만큼 HTTP 헤더 조회가 붙으므로
        #   env로 끌 수 있게 둔다(기본 ON — 규격 미달 전송이 더 비싸다).
        self.image_screen_enabled = os.getenv('COUPANG_IMAGE_SCREEN', '1').strip().lower() not in (
            '0', 'false', 'no', 'off')
        self._delivery_companies_cache = None
        self._meta_cache = {}            # displayCategoryCode → 카테고리 메타 원문(고시정보+속성 단일 소스)
        self._meta_errors = {}           # X1: displayCategoryCode → 실패 원문(HTTP 코드·본문)
        self._notice_schema_cache = {}   # displayCategoryCode → 고시정보 스키마(메타 API, 1회 조회)
        self._predict_cache = {}         # (상품명, 설명) → 예측 결과 {id, name, type, why}
        if not self.access_key:
            logger.warning('COUPANG_ACCESS_KEY is not set')
        if not self.secret_key:
            logger.warning('COUPANG_SECRET_KEY is not set')
        if not self.vendor_id:
            logger.warning('COUPANG_VENDOR_ID is not set')

    @staticmethod
    def _seller_isolated() -> bool:
        """지금 **오너·공유가 아닌 셀러**의 격리 안인가(`market_credentials.isolation_active`). 못 물으면 닫는다(True)."""
        try:
            from src.seller_console.market_credentials import isolation_active
            return bool(isolation_active())
        except Exception as exc:                          # noqa: BLE001 — 모르면 오너 상호를 싣지 않는 쪽
            logger.warning('쿠팡 수입자 — 셀러 격리 판정 실패(닫음): %s', exc)
            return True

    @classmethod
    def importer_missing(cls) -> bool:
        """격리 중인 셀러가 수입자(상호)를 안 넣었나 — 업로더를 만들지 않고 묻는다(사전검증용). 오너·공유는 늘 False."""
        return not os.getenv('COUPANG_IMPORTER_NAME', '').strip() and cls._seller_isolated()

    def importer_hold(self) -> str:
        """수입자(상호)가 비어 고시정보를 채울 수 없으면 보류 문장, 아니면 ''. 문장은 `user_messages` 한 곳."""
        name = getattr(self, 'importer_name', None)      # 생성자를 안 거친 객체(None)는 판정하지 않는다
        if name is None or str(name).strip():
            return ''
        from src.seller_console.user_messages import coupang_importer_missing
        return coupang_importer_missing()

    def _ship_env(self, base_env: str, default: str = '') -> str:
        """배송 env를 계정 접두 우선으로 읽는다.

        base_env='COUPANG_RETURN_CENTER_CODE' → 계정 gogane이면 'COUPANG_GOGANE_RETURN_CENTER_CODE' 우선,
        없으면 무접두 'COUPANG_RETURN_CENTER_CODE'로 폴백(무접두가 이 계정 소유일 때만 — 혼입 방지).
        """
        prefix = self.ACCOUNT_PREFIXES.get(self.account or '')
        if prefix:
            suffix = base_env[len('COUPANG_'):]
            val = os.getenv(f'{prefix}_{suffix}', '').strip()
            if val:
                return val
            # 무접두 폴백은 무접두 자격이 이 계정 소유일 때만(다른 계정 배송정보 도용 금지).
            if not self._unprefixed_owned_by_account():
                return default
        return os.getenv(base_env, default)

    @staticmethod
    def _as_int(v):
        """정본 규약상 int로 보내야 하는 값(출고지코드 등). 숫자가 아니면 원본 유지(정직)."""
        try:
            return int(str(v).strip())
        except (TypeError, ValueError):
            return v

    def _raw_env_present(self, base_env: str) -> bool:
        """해당 배송 env가 (접두/무접두 중 하나라도) **정의되어 있는가**. 빈 문자열도 '정의됨'으로 본다."""
        prefix = self.ACCOUNT_PREFIXES.get(self.account or '')
        if prefix and (f'{prefix}_' + base_env[len('COUPANG_'):]) in os.environ:
            return True
        return base_env in os.environ

    def _unprefixed_owned_by_account(self) -> bool:
        """무접두 COUPANG_* 배송/자격이 self.account 소유인가(resolve_base_account 일치)? account 미지정=허용."""
        if not self.account:
            return True
        try:
            from src.pipeline.coupang_replicate import resolve_base_account
            return resolve_base_account() == self.account
        except Exception:
            return True   # 판별 불가 시 기존 동작(폴백 허용) 유지 — 무회귀

    def _missing_shipping_config(self) -> list:
        """쿠팡 등록 필수 출고지/반품지 설정 중 누락된 환경변수명 목록.

        계정(gogane/woojoo) 지정 시 **계정 접두 키명**을 돌려준다(오너가 어느 계정 키를 넣어야 하는지 정직).
        """
        prefix = self.ACCOUNT_PREFIXES.get(self.account or '')
        missing = []
        for env, attr in self.SHIPPING_ENV_FIELDS.items():
            if str(getattr(self, attr, '') or '').strip():
                continue
            missing.append(f'{prefix}_{env[len("COUPANG_"):]}' if prefix else env)
        return missing

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    # 전송 블록 계측 — 저장처는 **기존 로그 관례**(logger). 등록 대장(market_registrations)
    #   스키마는 건드리지 않는다(오너 지시 C2 — 스키마는 별도 결정 사안).
    ATTR_LOG_LIMIT = 1200

    @classmethod
    def _log_attr_block(cls, sku: str, payload: dict, *, outcome: str, detail: str = '') -> str:
        """전송한 attributes·옵션(items) 블록 원문을 로그에 남기고 그 줄을 반환한다.

        카나리 실패 부검이 막힌 근원: **보낸 페이로드가 어디에도 남지 않았다**(대장에 payload 컬럼
        없음·성공 시에만 record). 실패는 물론 성공도 남겨야 "통과한 모양"과 대조가 된다.
        비밀은 담기지 않는다 — attributes/옵션은 상품 값이고 인증 헤더는 여기 없다.
        """
        try:
            items = payload.get('items') or []
            block = [{'itemName': (it or {}).get('itemName', ''),
                      'attributes': (it or {}).get('attributes') or []} for it in items]
            body = json.dumps(block, ensure_ascii=False)[:cls.ATTR_LOG_LIMIT]
        except Exception as exc:                       # 계측이 등록을 죽이지 않게
            body = f'<직렬화 실패: {type(exc).__name__}>'
        line = (f'쿠팡 전송블록 outcome={outcome} sku={sku or "-"} items={len(payload.get("items") or [])} '
                f'attributes={body}' + (f' detail={detail}' if detail else ''))
        (logger.warning if outcome == 'fail' else logger.info)('%s', line)
        return line

    @classmethod
    def _ledger_fail(cls, sku: str, reason: str, *, held: bool = False) -> str:
        """P4 — **실패 건 누적 대장**(기존 로그 관례. 대장 스키마는 건드리지 않는다).

        `market_registrations`는 성공만 적는다 — 그 구조가 "같은 상품 3회 클릭, 실패 3회가
        어디에도 없다"를 만들었다. 성공 대장은 그대로 두고, 실패는 여기서 **1줄씩 누적**한다:
        클릭 3회면 줄 3개(집계가 1로 뭉개지지 않는다). payload 컬럼 결정은 계속 보류.
        """
        at = datetime.now(timezone.utc).isoformat(timespec='seconds')
        line = (f'쿠팡 등록실패대장 at={at} sku={sku or "-"} '
                f'kind={"held" if held else "rejected"} reason={str(reason or "")[:300]}')
        logger.warning('%s', line)
        return line

    def upload_product(self, product: dict) -> dict:
        """Coupang 등록 — **단일 관문**. 실패는 어느 경로로 나가든 여기서 대장에 누적된다.

        반환 계약은 그대로다(`_upload_product_inner`가 실제 로직). 실패 return이 10곳이라
        각 자리에 로그를 흩뿌리면 한 곳을 빠뜨린다 — 관문 하나로 묶는다(v86-L echo 봉인과 동형).
        """
        out = self._upload_product_inner(product)
        if isinstance(out, dict) and not out.get('success'):
            self._ledger_fail(out.get('sku') or product.get('sku', ''),
                              out.get('error', ''), held=bool(out.get('held')))
        return out

    def _upload_product_inner(self, product: dict) -> dict:
        """Coupang에 상품을 업로드한다.

        Returns:
            성공: {'success': True, 'product_id': '...', 'url': '...'}
            실패: {'success': False, 'error': '...'}
        """
        try:
            missing = self._missing_shipping_config()
            if missing:
                # 출고지/반품지 미설정 → 쿠팡이 반드시 거부. 가짜 성공 금지(정직).
                # M1-1(2026-09-26): 화면 문장에 env 이름을 싣지 않는다 — 셀러가 고칠 수 없는 이름이다.
                #   env 이름은 로그에만. 문장은 `user_messages` 한 곳이 만든다.
                from src.seller_console.user_messages import connect_url, coupang_shipping_missing
                logger.info('쿠팡 배송정보 누락 env=%s', ','.join(missing))
                return {
                    'success': False,
                    # 전송 전 차단이므로 **보류**다 — 다른 사전 게이트(고시정보·옵션·카테고리)는 전부
                    #   held를 달고 나가는데 여기만 빠져 있었다(대장 누적에서 rejected로 오분류).
                    'held': True,
                    'error': coupang_shipping_missing(missing),
                    'action_url': connect_url('coupang'),
                    'sku': product.get('sku', ''),
                }
            # 수입자(상호) 미입력 — 오너·공유가 아닌 셀러만 해당. 남의 상호(오너)로 고시정보를 내지 않는다.
            _ih = self.importer_hold()
            if _ih:
                from src.seller_console.user_messages import connect_url
                return {'success': False, 'held': True, 'sku': product.get('sku', ''),
                        'error': _ih, 'error_code': 'coupang_importer_missing',
                        'action_url': connect_url('coupang')}
            # 택배사 코드 미확정 → 등록 전 정직 실패(카나리 6차 거부 재발 방지). 유효 코드는 쿠팡 목록이 정본.
            if not self.resolve_delivery_company_code():
                pfx = self.ACCOUNT_PREFIXES.get(self.account or '') or 'COUPANG'
                from src.seller_console.user_messages import connect_url, coupang_courier_missing
                # env 이름·관리자 경로는 **로그에만**(M1-1). 유효 코드 목록: GET /admin/coupang-delivery-companies
                logger.info('쿠팡 택배사 코드 미설정 — %s_DELIVERY_COMPANY_CODE / _NAME 확인', pfx)
                return {
                    'success': False, 'held': True, 'sku': product.get('sku', ''),
                    'error': coupang_courier_missing(), 'action_url': connect_url('coupang'),
                }
            # SKU 유효성(카나리 8차 근원) — itemName/externalVendorSku로 그대로 나가는 값이다.
            #   URL 파편('…&ref_=pd_hp_…')이 들어오면 쿠팡이 옵션명으로 거부한다. 쓰레기 값 전송 금지.
            # F39: 「(아마존 ASIN 등)」 한 문장은 **타오바오 상품 앞에서 헷갈린다** — 그 상품엔
            #   ASIN이 있을 리 없다. 이 주소에서 **무엇을 찾으려 했는지**를 호스트별로 말한다.
            from src.collectors.product_key import is_valid_vendor_sku, sku_failure_message
            sku = str(product.get('sku', '') or '').strip()
            if not is_valid_vendor_sku(sku):
                _why = sku_failure_message(str(product.get('url') or ''))
                return {'success': False, 'held': True, 'sku': sku,
                        # 오너 11-23 23:58 ⑤: 사람 말 먼저 — 무엇이 없고 어디서 고치나. 원인 문장은 뒤에 그대로(괄호).
                        'error': (('지금 상품 주소로는' if str(product.get('url') or '').strip() else '원본 상품 주소가 없어')
                                  + ' 쿠팡 상품코드를 만들 수 없어요 — 사전검증의 「원본 주소 넣기」로 넣어 주세요. '
                                  f'(SKU 추출 실패 — 등록 중단(쓰레기 SKU 전송 금지). {_why} 뽑힌 값: {sku!r})'),
                        'error_code': 'coupang_sku_missing'}
            # 이미지 규격 게이트(반려 1호) — 대형본 치환 후 **실치수** 심사. 미달 이미지는 제외하고,
            #   대표이미지가 전멸하면 등록 중단(규격 미달 이미지로 카나리 태우지 않는다·동형 게이트 3번째).
            #   측정 불가는 제외하지 않는다 — '확인 실패'를 '미달'로 단정하지 않는다(정직).
            if self.image_screen_enabled:
                from src.collectors.image_norm import screen_images
                shot = screen_images(product.get('images') or [])
                if not shot['ok']:
                    return {'success': False, 'held': True, 'sku': product.get('sku', ''),
                            'error': f"이미지 규격 미달 — 등록 중단: {shot['reason']}",
                            'images_dropped': shot['dropped']}
                if shot['dropped']:
                    logger.info('이미지 규격 미달 %d장 제외(sku=%s): %s', len(shot['dropped']),
                                product.get('sku', ''), shot['dropped'][:3])
                product = {**product, 'images': shot['images']}
            # 판매가 하한(쿠팡: 옵션 10원 이상) — POST 전 차단으로 왕복 절약(카나리 7차 거부 재발 방지).
            price = self._as_int(product.get('price', 0)) or 0
            if price < 10:
                return {'success': False, 'held': True, 'sku': sku,
                        'error': (f'판매가 미확정({price}원) — 등록 중단. 쿠팡은 옵션 판매가 10원 이상을 '
                                  '요구합니다. 검수표 판매가가 등록 내용까지 전달됐는지 확인하세요.')}
            # ★ F48-d — 배송(a)·구매옵션(b)·고시정보·필수서류는 **사전검증과 같은 함수**로 판정한다.
            #   여기서 다시 계산하면 「사전검증이 통과시킨 것」과 「보내는 것」이 갈릴 수 있다.
            chk = self.precheck(product)
            if not chk['ok']:
                return {'success': False, 'held': True, 'sku': product.get('sku', ''),
                        'error': ' · '.join(chk['holds']),
                        'error_lines': list(chk['holds'])}
            product = {**product, 'category_id': chk['category']}
            schema = self.get_category_notice_schema(chk['category']) or None
            payload = self._build_product_payload(
                product, notice_schema=schema, attributes=chk['attributes'],
                outbound_code=chk['outbound_code'], documents=chk['documents'],
                search_extra=chk['search_extra'], items_plan=chk.get('items_plan') or None)
            path = '/v2/providers/seller_api/apis/api/v1/marketplace/seller-products'
            from src.uploaders import create_result
            result = self._api_request('POST', path, data=payload)
            if not isinstance(result, dict) or result.get('reason_code') == create_result.UNKNOWN:
                return create_result.unknown()
            result, payload, img_check = self._detail_image_guard('POST', path, payload, result,
                                                                  where=f"등록 {product.get('sku', '')}")
            if not isinstance(result, dict) or result.get('reason_code') == create_result.UNKNOWN:
                return create_result.unknown()
            if 'error' in result:
                # 실패 = 무조건 전송 블록 원문을 남긴다(다음 세션이 로그 고고학을 반복하지 않게).
                self._log_attr_block(product.get('sku', ''), payload,
                                     outcome='fail', detail=str(result['error']))
                from src.uploaders.coupang_options import error_lines
                out = {'success': False, 'error': result['error'], 'sku': product.get('sku', ''),
                       'error_lines': error_lines(result.get('error_body') or ''), 'detail_image': img_check}
                return self._quota_tag(out, result.get('error_body') or result['error'])
            # 쿠팡 응답의 data는 sellerProductId(숫자) 또는 {"sellerProductId": ...} 또는 null일 수 있다.
            data = result.get('data')
            if isinstance(data, dict):
                product_id = str(data.get('sellerProductId') or '')
            elif isinstance(data, (int, str)):
                product_id = str(data)
            else:
                product_id = ''
            code = str(result.get('code') or '').upper()
            if code and code not in ('SUCCESS', '200', 'OK'):
                # data null + 비성공 코드 = 등록 거부 → 가짜 성공 금지(정직)
                msg = result.get('message') or f'코드 {code}'
                self._log_attr_block(product.get('sku', ''), payload, outcome='fail',
                                     detail=f'code={code} message={msg}')
                from src.uploaders.coupang_options import error_lines
                return self._quota_tag({'success': False, 'error': f'쿠팡 등록 거부: {msg}', 'sku': product.get('sku', ''),
                                        'error_lines': error_lines(result)}, msg)
            if not create_result.valid_id(product_id):
                return create_result.unknown()
            # 성공분도 남긴다 — 다음 실패의 **대조 정본**(통과한 attributes가 어떤 모양이었나).
            self._log_attr_block(product.get('sku', ''), payload, outcome='ok',
                                 detail=f'sellerProductId={product_id}')
            # ★ 정본 2단계: 등록(POST) 성공 후 **승인요청(PUT approvals)** 별도 호출.
            #   누락하면 상품이 SAVED로 방치된다(심사 진입 안 함). 호출 간 0.4s(레이트리밋).
            approval = None
            if product_id:
                time.sleep(0.4)
                approval = self.request_approval(product_id)
                if not approval.get('success'):
                    logger.warning('승인요청 실패(등록은 됨) sid=%s: %s', product_id, approval.get('error'))
            url = f'https://www.coupang.com/vp/products/{product_id}' if product_id else ''
            return {'success': True, 'product_id': product_id, 'url': url, 'sku': product.get('sku', ''),
                    'sent': self.sent_summary(payload), 'detail_image': img_check,
                    'approval_requested': bool(approval and approval.get('success')),
                    'approval_error': (None if (approval or {}).get('success') else (approval or {}).get('error'))}
        except Exception as exc:
            logger.error('upload_product failed for sku=%s: %s', product.get('sku', ''), exc)
            return {'success': False, 'error': str(exc), 'sku': product.get('sku', '')}

    def update_product(self, product_id: str, updates: dict) -> dict:
        """Coupang 상품 정보를 업데이트한다."""
        try:
            path = f'/v2/providers/seller_api/apis/api/v1/marketplace/seller-products/{product_id}'
            result = self._api_request('PUT', path, data=updates)
            if 'error' in result:
                return {'success': False, 'error': result['error']}
            return {'success': True}
        except Exception as exc:
            logger.error('update_product failed for product_id=%s: %s', product_id, exc)
            return {'success': False, 'error': str(exc)}

    def delete_product(self, product_id: str) -> bool:
        """Coupang 상품을 삭제한다."""
        try:
            path = f'/v2/providers/seller_api/apis/api/v1/marketplace/seller-products/{product_id}'
            result = self._api_request('DELETE', path)
            return 'error' not in result
        except Exception as exc:
            logger.error('delete_product failed for product_id=%s: %s', product_id, exc)
            return False

    def get_categories(self) -> list:
        """Coupang 카테고리 목록을 반환한다."""
        try:
            path = '/v2/providers/seller_api/apis/api/v1/marketplace/meta/category-related-metas/display-categories'
            result = self._api_request('GET', path)
            if 'error' in result:
                logger.warning('get_categories failed: %s', result['error'])
                return []
            return result.get('data') or []
        except Exception as exc:
            logger.error('get_categories failed: %s', exc)
            return []

    def prepare_product(self, collected: dict) -> dict:
        """수집된 상품을 Coupang 업로드 형식으로 변환한다."""
        if not collected:
            return {}
        # F53(오너 2026-09-28): 쿠팡 전용 상품명 — 「브랜드 + 제품 유형 + 핵심 속성」(조사·나열·중복 없음, 100자).
        #   캐너리 16397045086엔 `[해외직구] ` + 번역 문장 앞 50자가 갔다(문장형·검색어 나열·말 중간 절단).
        #   오너가 드로어에서 확인·수정한 `coupang_name`이 먼저, 없으면 규칙안. 규칙안도 못 만들면(제품 유형
        #   못 찾음) 예전 모양 그대로 — 사전검증이 경고와 함께 직접 적으라고 말한다.
        from src.uploaders.coupang_title import effective_name
        _nm = effective_name(collected)
        coupang_name_source = _nm.get('source') or ''
        title = _nm.get('name') or ''
        if not title:
            title = collected.get('title_ko') or collected.get('title_original', '')
            title = '[해외직구] ' + title
            if len(title) > 50:
                title = title[:50]
            coupang_name_source = 'fallback'

        category_code = collected.get('category_code', 'GEN')
        category_id = self.CATEGORY_MAP.get(category_code, '76001')
        sell_price = collected.get('sell_price_krw', 0) or 0
        # 100원 단위로 올림
        price = int(math.ceil(sell_price / 100) * 100)
        images = (collected.get('images') or [])[:10]
        return {
            'sku': collected.get('sku', ''),
            'title': title,
            'coupang_name_source': coupang_name_source,          # F53: manual|auto|rule|llm|fallback
            'title_ko': collected.get('title_ko') or '',
            # F48-d: 자르기 전 원제목 — 적용모델 선채움은 여기서 모델 토큰을 뽑는다(50자 자르기에 Ultra2가 잘렸다).
            'title_original': collected.get('title_original') or collected.get('title_ko') or '',
            'description_html': collected.get('description_html', ''),
            'price': price,
            'original_price': collected.get('price_krw', price),
            'images': images,
            'detail_images': [u for u in (collected.get('detail_images') or []) if isinstance(u, str) and u],   # Y11-R
            'category_id': category_id,
            'brand': collected.get('brand', ''),
            'origin': collected.get('origin') or collected.get('brand_country', ''),   # 제조국(고시정보 실값)
            'weight_kg': collected.get('weight_kg'),
            'stock': 999,
            'options': collected.get('options', {}),
            # F48-c — 오너가 정한 속성(쿠팡 필수 옵션). `plan_attributes`가 가장 먼저 본다.
            'attributes': collected.get('attributes') or [],
            # F51 — SKU별 판매가는 대표가와 같은 규칙(100원 올림)으로.
            'skus': [{**k, 'sell_price_krw': (int(math.ceil(float(k['sell_price_krw']) / 100) * 100)
                                              if k.get('sell_price_krw') else k.get('sell_price_krw'))}
                     for k in (collected.get('skus') or []) if isinstance(k, dict)],
            # F51-b — 옵션 값 해석 재료(번역기 값 · 오너가 고친 값).
            '_values_ko': collected.get('_values_ko') or {},
            'option_value_overrides': collected.get('option_value_overrides') or {},
            '_names_ko': collected.get('_names_ko') or {},
            'option_name_overrides': collected.get('option_name_overrides') or {},
            'coupang_option_names': collected.get('coupang_option_names') or {},          # Y7-I
            'coupang_category_no_override': bool(collected.get('coupang_category_no_override')),   # Y11O-1 되돌림
            'coupang_category_id': str(collected.get('coupang_category_id') or '').strip(),        # Y13-H 오너 지정
            'tags': collected.get('tags', []),
            'lead_time_days': int(collected.get('lead_time_days') or 0),        # Y7-O: 선주문 출고소요일(0이면 정본 7일)
            'shipping_fee': 0,
            'delivery_days': '7-14',
            'return_info': '해외직구 상품으로 반품/교환이 불가합니다',
        }

    # ------------------------------------------------------------------
    # 반려감시 (P4) — 상태이력 조회 · 재승인 요청
    # ------------------------------------------------------------------

    def get_status_histories(self, seller_product_id: str) -> dict:
        """상품 상태변경 이력 조회 — 반려 사유(comment)는 여기에만 있다([[반려 사유 요약 오독 지뢰]]).

        반환: 쿠팡 응답 dict(그대로) 또는 {'error': ...}. reject_watch.latest_rejection_comment가 파싱.
        """
        try:
            path = (f'/v2/providers/seller_api/apis/api/v1/marketplace/'
                    f'seller-products/{seller_product_id}/histories')
            return self._api_request('GET', path)
        except Exception as exc:
            logger.error('get_status_histories failed for sid=%s: %s', seller_product_id, exc)
            return {'error': str(exc)}

    # ── U2(오너 2026-10-02): 등록 후 검토 상태 ─────────────────────────────────────────────
    #   상품 조회 `GET …/seller-products/{sellerProductId}` 의 `data.statusName`. 값(쿠팡 문서 상태 목록):
    #   심사중(IN_REVIEW)·임시저장(SAVED)·승인대기중(APPROVING)·승인완료(APPROVED)·부분승인완료(PARTIAL_APPROVED)·
    #   승인반려(DENIED)·상품삭제(DELETED). 반려 **사유**는 이력(`/histories`)의 comment에만 있다(반려 사유 오독 지뢰).
    #   ※ 「상품 페이지 열기」(vp/products/{sellerProductId})는 **구매자 상품번호가 아니라** 셀러 상품번호라
    #     승인 전엔 「상품을 찾을 수 없습니다」가 정상이다(오너 10-02 실측). 승인 뒤 `productId`가 생기면 그걸로 연다.
    REVIEW_STATES = {
        '승인완료': 'approved', '부분승인완료': 'approved', 'APPROVED': 'approved', 'PARTIAL_APPROVED': 'approved',
        '심사중': 'pending', '승인대기중': 'pending', 'IN_REVIEW': 'pending', 'APPROVING': 'pending',
        '임시저장': 'saved', 'SAVED': 'saved',
        '승인반려': 'rejected', 'DENIED': 'rejected',
        '상품삭제': 'deleted', 'DELETED': 'deleted',
    }
    # Y12-A(오너 2026-10-17): 상태 낱말은 **Wing 표기 그대로 하나** — 승인대기·승인완료·승인반려(+임시저장·상품삭제).
    #   「승인대기」는 쿠팡이 실제로 「승인대기중」「심사중」을 돌려줬을 때만. 조회가 막힌 400 DEFAULT(`reviewing`)는
    #   상태가 아니라 「조회 잠시 막힘」 — 화면은 마지막으로 성공한 조회 값을 그대로 쓴다(listing_status.query).
    REVIEW_LABELS = {'approved': '승인완료', 'pending': '승인대기', 'saved': '임시저장', 'rejected': '승인반려',
                     'deleted': '상품삭제', 'unknown': '확인 못 함', 'reviewing': '조회 잠시 막힘'}

    @staticmethod
    def is_review_lock(err) -> bool:
        """조회 400 + 본문 code DEFAULT — 수정 요청(재심사) 중 쿠팡이 상품 조회를 막는 응답(오너 실측 10-16)."""
        s = str(err or '')
        return bool(re.search(r'http_status=400\b|\b400\b', s)) and bool(re.search(r'"code"\s*:\s*"DEFAULT"', s))
    @staticmethod
    def list_markup_pct() -> float:
        """쿠팡 표시 할인율(%) — 오너 설정 `COUPANG_LIST_MARKUP`(기본 15 · 「15」「15%」「0.15」 모두 15%). 음수·이상값은 기본."""
        raw = str(os.getenv('COUPANG_LIST_MARKUP', '') or '').strip().rstrip('%').strip()
        try:
            v = float(raw) if raw else 15.0
        except ValueError:
            return 15.0
        if 0 < v < 1:
            v *= 100
        return v if 0 <= v <= 300 else 15.0

    @classmethod
    def list_price(cls, sale) -> int:
        """Y11-U 번복(오너 2026-10-16): 정가 = 판매가 × (1 + 표시 할인율) · 100원 반올림. 판매가가 없으면 0."""
        try:
            sp = int(sale or 0)
        except (TypeError, ValueError):
            return 0
        if sp <= 0:
            return 0
        return max(sp, int(round(sp * (1 + cls.list_markup_pct() / 100.0) / 100) * 100))

    PRODUCT_PATH = '/v2/providers/seller_api/apis/api/v1/marketplace/seller-products/{sid}'
    MODIFY_PATH = '/v2/providers/seller_api/apis/api/v1/marketplace/seller-products'

    @staticmethod
    def wing_search_url(sid) -> str:
        """WING 상품조회(오너 스크린샷 실측 형식 — reject_watch N3와 같은 것)."""
        return f'https://wing.coupang.com/vendor-inventory/list?searchKeywords={sid}'

    @staticmethod
    def wing_modify_url(sid) -> str:
        """M6: WING 상품 수정 화면 — 오너가 준 실제 주소에서 ID 자리만 바꾼다(2026-10-08)."""
        return f'https://wing.coupang.com/tenants/seller-web/vendor-inventory/modify?vendorInventoryId={sid}'

    def get_product(self, seller_product_id: str) -> dict:
        """상품 조회 원문 `data`(dict) 또는 `{'error': …}`."""
        sid = str(seller_product_id or '').strip()
        if not sid:
            return {'error': '상품 번호 없음'}
        try:
            res = self._api_request('GET', self.PRODUCT_PATH.format(sid=sid))
        except Exception as exc:
            return {'error': str(exc)}
        if not isinstance(res, dict) or 'error' in res:
            return {'error': (res or {}).get('error') if isinstance(res, dict) else '응답 없음'}
        data = res.get('data')
        return data if isinstance(data, dict) else {'error': '응답에 상품 정보가 없습니다'}

    VENDOR_ITEM_PATH = '/v2/providers/seller_api/apis/api/v1/marketplace/vendor-items/{vid}'

    def stop_sale(self, vendor_item_id: str) -> dict:
        """Y14-f — 옵션(vendorItemId) 판매중지 `PUT …/vendor-items/{vid}/sales/stop`. 되돌리기는 `sales/resume`.
        경로는 운영에서 쓰던 그대로(볼트 `scripts/srv/stop_sids.py`·`ipr_stop.py`·`dup_src_stop.py`, 10-05 실사용). 지우지 않는다."""
        vid = str(vendor_item_id or '').strip()
        if not vid.isdigit():
            return {'ok': False, 'error': '옵션 번호 없음'}
        res = self._api_request('PUT', self.VENDOR_ITEM_PATH.format(vid=vid) + '/sales/stop')
        ok = isinstance(res, dict) and 'error' not in res and str(res.get('code') or '').upper() not in ('ERROR',)
        return {'ok': ok, 'error': '' if ok else str((res or {}).get('error') or (res or {}).get('message') or res)[:300]}

    def on_sale(self, vendor_item_id: str):
        """옵션이 지금 판매중인가 — `GET …/vendor-items/{vid}/inventories` 의 `data.onSale`(모르면 None)."""
        vid = str(vendor_item_id or '').strip()
        if not vid.isdigit():
            return None
        res = self._api_request('GET', self.VENDOR_ITEM_PATH.format(vid=vid) + '/inventories')
        if not isinstance(res, dict) or 'error' in res:
            return None
        return (res.get('data') or {}).get('onSale') if isinstance(res.get('data'), dict) else None

    def review_status(self, seller_product_id: str) -> dict:
        """`{state, label, status_raw, comment, product_id, link, wing_url, name, search_tags, foreign, error}`.

        모르면 `unknown`(가짜 확정 0). 반려면 이력에서 사유를 읽는다. 지금 쿠팡에 **올라가 있는 칸**(이름·검색어·한자 칸)도
        같이 돌려준다 — 「보낸 게 뭐였나」를 우리 로그가 아니라 **쿠팡 원본**으로 본다(U1 실측의 정본).
        """
        sid = str(seller_product_id or '').strip()
        out = {'sid': sid, 'state': 'unknown', 'label': self.REVIEW_LABELS['unknown'], 'status_raw': '',
               'comment': '', 'product_id': '', 'link': '', 'wing_url': self.wing_modify_url(sid) if sid else '',
               'name': '', 'search_tags': [], 'foreign': [], 'error': ''}
        data = self.get_product(sid)
        if 'error' in data:
            if self.is_review_lock(data['error']):
                # Y11-U(오너 2026-10-16 14:57 확인): 상품 수정(재심사) 중엔 조회가 400 {"code":"DEFAULT"} — 일시 현상이다.
                #   「확인 못 함」(빨강)이 아니라 「심사 중 — 잠시 후 조회」(회색). 원문은 note로 남긴다.
                out.update(state='reviewing', label=self.REVIEW_LABELS['reviewing'], note=str(data['error'])[:300])
                return out
            out['error'] = str(data['error'])[:300]
            return out
        raw = str(data.get('statusName') or data.get('status') or '').strip()
        state = self.REVIEW_STATES.get(raw) or self.REVIEW_STATES.get(raw.upper(), '')
        if not state and raw:
            state = 'approved' if re.search(r'판매\s*중|승인\s*완료', raw) else ('rejected' if '반려' in raw else
                     ('pending' if re.search(r'심사|대기|검토', raw) else ''))
        out.update(status_raw=raw, state=state or 'unknown', label=self.REVIEW_LABELS.get(state or 'unknown'))
        pid = str(data.get('productId') or '').strip()
        out['product_id'] = pid
        if pid and out['state'] == 'approved':
            out['link'] = f'https://www.coupang.com/vp/products/{pid}'
        if out['state'] == 'rejected':
            try:
                from src.pipeline.reject_watch import latest_rejection_comment
                out['comment'] = latest_rejection_comment(self.get_status_histories(sid))[:500]
            except Exception as exc:
                logger.warning('[검토 상태] 반려 사유 조회 실패 sid=%s: %s', sid, exc)
        out['name'] = str(data.get('sellerProductName') or '')
        out['live'] = self.sent_summary(data)            # Y11-Q: 쿠팡에 지금 올라가 있는 상세 줄·이미지·옵션·카테고리
        items = data.get('items') or []
        out['search_tags'] = list((items[0] or {}).get('searchTags') or []) if items else []
        out['foreign'] = [list(x) for x in self.foreign_fields(data)]
        return out

    @staticmethod
    def sent_summary(payload: dict) -> dict:
        """Y11-Q(오너 2026-10-16) — 실제로 나간 몸통 요약(등록 기록에 남김): 상세 줄 수·글자 수·이미지 수·옵션 수·카테고리.
        쿠팡 원본 조회(`get_product`) 응답에도 같은 함수를 쓴다 — 보낸 것과 쿠팡에 올라간 것을 같은 잣대로 잰다."""
        p = payload or {}
        items = [it for it in (p.get('items') or []) if isinstance(it, dict)]
        it0 = items[0] if items else {}
        text, detail_imgs = '', 0
        for c in it0.get('contents') or []:
            for d in (c or {}).get('contentDetails') or []:
                if str((d or {}).get('detailType') or '').upper() == 'IMAGE':
                    detail_imgs += 1                       # Y11-R: 상세 이미지 블록은 줄이 아니라 장으로 센다
                    continue
                text += str((d or {}).get('content') or '') + '\n'
        detail_imgs += len(re.findall(r'<img\b', text, re.I))
        plain = re.sub(r'<[^>]+>', '\n', text)
        lines = [ln for ln in (x.strip() for x in plain.split('\n')) if ln]
        imgs = it0.get('images') or []
        _sp = [CoupangUploader._as_int(it.get('salePrice')) or 0 for it in items]
        _sp = [x for x in _sp if x > 0]
        return {'category': str(p.get('displayCategoryCode') or ''), 'items': len(items),
                'sale_price': min(_sp) if _sp else 0, 'name': str(p.get('sellerProductName') or ''),   # Y11-S: 실제 판매가·이름
                'images': len(imgs), 'image_types': sorted({str((i or {}).get('imageType') or '') for i in imgs if isinstance(i, dict)}),
                'detail_lines': len(lines), 'detail_chars': len(plain.strip()), 'detail_images': detail_imgs,
                'detail_head': (lines[0][:40] if lines else ''),
                'foreign': [list(x)[:1] for x in CoupangUploader.foreign_fields(p)][:4],
                'sent_images': _sent_images_of(p)}        # Y11X: 보낸 사진 주소 목록(해시+URL — 네이버와 같은 꼴)

    def live_fix_plan(self, data: dict, *, name: str = '', search_tags=None, brand=None) -> dict:
        """U1b — 쿠팡 원본(`data`)을 **고칠 칸만** 바꾼 수정 몸통 + 바뀌는 것 목록. 아무것도 안 바뀌면 `changes` 빈 목록.

        - 상품명(seller/display/general) → `name`(F53 정본)
        - 검색어(모든 item) → `search_tags`(정리된 값 — 한자·지어낸 이름·상표 낱말 뺀 것)
        - 브랜드(M8 오너 2026-10-10 22:13): 원본 `brand`가 **비어 있으면** 등록과 같은 해석(`coupang_brand_field` —
          `COUPANG_BRAND_GENERIC=1`이면 매칭 실패·빈 브랜드 → "GENERIC"). 쿠팡은 빈 brand로 올린 상품의 **수정**을
          「brandId … GENERIC」 400으로 거부한다(5,691건 예전 정본 `""`). 원본에 브랜드가 있으면 손대지 않는다.
        나머지 칸(가격·재고·옵션·이미지)은 **손대지 않는다** — 승인 상품의 가격·재고는 수정 API로 못 바꾼다(쿠팡 문서).
        """
        body = json.loads(json.dumps(data or {}))
        changes = []
        if brand is not None and not str(body.get('brand') or '').strip():
            b = coupang_brand_field(str(brand or ''))
            if b:
                changes.append({'field': '브랜드', 'before': '(비어 있음)', 'after': b})
                body['brand'] = b
        if name and name != body.get('sellerProductName'):
            changes.append({'field': '상품명', 'before': body.get('sellerProductName') or '', 'after': name})
            for k in ('sellerProductName', 'displayProductName', 'generalProductName'):
                if k in body or k == 'sellerProductName':
                    body[k] = name
        if search_tags is not None:
            from src.collectors.ko_polish import has_foreign
            tags = [str(t) for t in search_tags if str(t).strip() and not has_foreign(t)][:10]
            for it in body.get('items') or []:
                before = list(it.get('searchTags') or [])
                if before != tags:
                    if not any(c['field'] == '검색어' for c in changes):
                        changes.append({'field': '검색어', 'before': ', '.join(before), 'after': ', '.join(tags)})
                    it['searchTags'] = tags
        body['requested'] = True                      # 수정은 승인필요 API — 고친 뒤 다시 심사를 받는다
        dropped = CoupangUploader.strip_empty_barcode_attrs(body)  # Y14: 조회 원문의 빈 GTIN·MPN 칸은 돌려보내지 않는다(바뀜 목록엔 안 넣음)
        return {'body': body, 'changes': changes, 'dropped_barcode': dropped}

    def modify_product(self, body: dict) -> dict:
        """상품 수정(승인필요) `PUT …/seller-products` — 몸통은 **조회 원문에 고칠 칸만 바꾼 것**(sellerProductId 포함).
        반환 `{success, error}`. 오너 버튼 뒤에서만 부른다(비가역 — 승인 상품은 다시 심사)."""
        if not str((body or {}).get('sellerProductId') or '').strip():
            return {'success': False, 'error': '수정 몸통에 sellerProductId가 없습니다(조회 원문이 아님)'}
        try:
            res = self._api_request('PUT', self.MODIFY_PATH, data=body)
            # Y11-R 보강: 상세 이미지 블록 응답 판정 · 거부면 글만으로 한 번 더(받아진 몸통의 contents를 돌려준다)
            res, sent_body, img = self._detail_image_guard('PUT', self.MODIFY_PATH, body, res, where='상세 갱신',
                                                           sid=str(body.get('sellerProductId') or ''))
        except Exception as exc:
            return {'success': False, 'error': str(exc)}
        extra = {'detail_image': img}
        _it = (sent_body.get('items') or [{}])[0] if isinstance(sent_body, dict) else {}
        if img and _it.get('contents') is not None:
            extra['contents_sent'] = _it.get('contents')
        # M8: 쿠팡이 **답을 했는지**(HTTP 상태·본문 원문)를 같이 돌려준다 — 거부(4xx)는 마켓의 답, 응답 없음은 우리 쪽 장애
        status = (getattr(self, 'last_sign', None) or {}).get('status')
        if not isinstance(res, dict) or 'error' in res:
            out = {'success': False, 'error': (res or {}).get('error') if isinstance(res, dict) else '응답 없음',
                   'market_status': status, 'body': (res or {}).get('error_body', '') if isinstance(res, dict) else '', **extra}
            return self._quota_tag(out, out['body'] or out['error'])
        code = str(res.get('code') or '').upper()
        if code and code not in ('SUCCESS', '200', 'OK'):
            return self._quota_tag({'success': False, 'error': f"쿠팡 수정 거부: {res.get('message') or code}",
                                    'market_status': status, 'body': json.dumps(res, ensure_ascii=False)[:8000], **extra},
                                   res.get('message') or '')
        return {'success': True, 'market_status': status, 'body': json.dumps(res, ensure_ascii=False)[:2000], **extra}

    def request_approval(self, seller_product_id: str) -> dict:
        """SAVED(반려/임시저장) 상품 재승인 요청 — `PUT .../seller-products/{sid}/approvals` 한 방.

        오너 승인 게이트 뒤에서만 호출(비가역). 성공/실패 정직 반환(가짜 성공 0).
        """
        try:
            path = (f'/v2/providers/seller_api/apis/api/v1/marketplace/'
                    f'seller-products/{seller_product_id}/approvals')
            result = self._api_request('PUT', path)
            if 'error' in result:
                return {'success': False, 'error': result['error'], 'sku': seller_product_id}
            return {'success': True, 'product_id': seller_product_id}
        except Exception as exc:
            logger.error('request_approval failed for sid=%s: %s', seller_product_id, exc)
            return {'success': False, 'error': str(exc), 'sku': seller_product_id}

    def rebuild_images_for_resubmit(self, images) -> dict:
        """반려분 **이미지 교체 페이로드**. 대형본 치환 + 실치수 심사 후 items[].images 형태로.

        반환 {ok, images(전송용), dropped, unknown, reason}. ok=False면 교체할 이미지가 없다는 뜻이라
        호출부가 재제출을 중단해야 한다(미달 이미지로 재반려되는 왕복 금지).
        """
        from src.collectors.image_norm import screen_images
        shot = screen_images(images or [])
        if not shot['ok']:
            return {'ok': False, 'images': [], 'dropped': shot['dropped'],
                    'unknown': shot['unknown'], 'reason': shot['reason']}
        return {'ok': True, 'images': self._build_images({'images': shot['images']}),
                'dropped': shot['dropped'], 'unknown': shot['unknown'], 'reason': ''}

    def resubmit_product(self, seller_product_id: str, updates: dict = None) -> dict:
        """반려분 **재승인 제출** — 수정이 필요하면 PUT 수정 후, 아니면 승인요청만.

        쿠팡 반려 상품은 SAVED로 내려온다. 사유가 값 문제면 **수정(PUT seller-products) → 승인요청
        (PUT approvals)** 2단계, 사유 없이 재심사만 필요하면 승인요청 1단계.
        비가역이므로 **오너 승인 게이트 뒤에서만** 호출한다. 어느 단계에서 멈췄는지까지 정직 표기.
        """
        sid = str(seller_product_id or '').strip()
        if not sid:
            return {'success': False, 'error': '상품 id 없음'}
        updated = False
        if updates:
            up = self.update_product(sid, updates)
            if not up.get('success'):
                # 수정 실패 상태로 승인요청하면 같은 사유로 또 반려된다 → 여기서 멈춘다.
                return {'success': False, 'product_id': sid, 'stage': 'update',
                        'error': f"상품 수정 실패 — 승인요청 안 함: {up.get('error')}"}
            updated = True
            time.sleep(0.4)                       # 레이트리밋(정본 승계 — 등록 2단계와 동일)
        appr = self.request_approval(sid)
        if not appr.get('success'):
            return {'success': False, 'product_id': sid, 'stage': 'approval',
                    'updated': updated, 'error': appr.get('error')}
        return {'success': True, 'product_id': sid, 'stage': 'approval', 'updated': updated}

    # ------------------------------------------------------------------
    # Private helpers
    # ------------------------------------------------------------------

    # 쿠팡 '기타 재화' 상품고시정보 표준 항목 — **최후 폴백**(메타 API 조회 실패 시). 기본값 아님.
    _NOTICE_CATEGORY = '기타 재화'
    _NOTICE_DETAILS = [
        '품명 및 모델명',
        '법에 의한 인증·허가 등을 받았음을 확인할 수 있는 경우 그에 대한 사항',
        '제조국 또는 원산지',
        '제조자/수입자',
        'A/S 책임자와 전화번호 또는 소비자상담 관련 전화번호',
    ]

    def get_delivery_companies(self) -> list:
        """쿠팡 택배사 코드 **정본 목록** 조회(메타 API). 실패/미지원 시 [](폴백 신호).

        반환: [{"code","name"}]. 카나리 6차 거부("유효하지 않은 택배사 코드") 대응 — 코드를 지어내지 않고
        쿠팡이 주는 목록에서 고른다. `/admin/coupang-delivery-companies`로 오너가 직접 조회 가능.
        """
        if self._delivery_companies_cache is not None:
            return self._delivery_companies_cache
        out = []
        try:
            res = self._api_request('GET', self.DELIVERY_COMPANIES_PATH)
            data = res.get('data') if isinstance(res, dict) else None
            rows = data if isinstance(data, list) else ((data or {}).get('deliveryCompanies') or [])
            for r in rows:
                if not isinstance(r, dict):
                    continue
                code = str(r.get('deliveryCompanyCode') or r.get('code') or '').strip()
                name = str(r.get('deliveryCompanyName') or r.get('name') or '').strip()
                if code:
                    out.append({'code': code, 'name': name})
        except Exception as exc:
            logger.warning('택배사 코드 목록 조회 실패: %s', exc)
        self._delivery_companies_cache = out
        return out

    def resolve_delivery_company_code(self) -> str:
        """전송할 택배사 코드 확정. ① 명시 env 코드 → ② env 이름 힌트로 쿠팡 목록 매칭 → ③ **정본 기본값**.

        ③ = DEFAULT_DELIVERY_COMPANY_CODE(오너 SSH grep 실측 CJGLS·5,691건 등록 검증값).
        env를 **명시적으로 빈 값**으로 두면 ''를 돌려주고 호출부가 등록 전 정직 보류시킨다.
        """
        if self.delivery_company_code:                     # ① 명시 env 코드(최우선)
            return self.delivery_company_code
        hint = (self.delivery_company_name or '').strip()
        if hint:                                           # ② 이름 힌트 → 쿠팡 목록 매칭(발명 0)
            for row in self.get_delivery_companies():
                name = row.get('name') or ''
                if hint == name or hint in name:
                    self.delivery_company_code = row['code']    # 1회 확정 후 캐시
                    return row['code']
        if self._delivery_code_disabled:                   # 명시적으로 비움 → 보류(정직)
            return ''
        return self.DEFAULT_DELIVERY_COMPANY_CODE          # ③ 정본 기본값(오너 SSH 실측·5,691건 검증)

    #: Z9 — 예측·메타 실패가 **통신 문제**(시간 초과·연결·5xx·릴레이)인가. 그렇다면 「없음/실패」가 아니라 「확인 못 함」.
    _TRANSPORT_RE = re.compile(r'Timeout|timed out|Connection|RemoteDisconnected|HTTP 5\d\d|\b50[0234]\b|relay|릴레이', re.I)

    @classmethod
    def is_transport_error(cls, why: str) -> bool:
        return bool(cls._TRANSPORT_RE.search(str(why or '')))

    def category_for(self, product: dict) -> tuple:
        """Z9 — `(카테고리, 출처, 예측 실패 사유)`. 출처 = predict(쿠팡 예측) | saved(예측 실패 → 저장된 값) | ''.

        01:21 KST 쿠팡 SKU 칸이 「옵션 패션의류/잡화 사이즈가 이 카테고리 메타 속성에 없어」 → 다시 확인 「통과」(같은 데이터).
        어느 카테고리로 쟀는지 남지 않아 근거를 못 댔다 — 이제 줄마다 카테고리·출처를 단다.
        """
        # Y13-H(10-20 피샹리 고가네): 오너가 「등록본 고치기」로 정한 카테고리가 있으면 예측보다 먼저(다음 계정 등록도 같게).
        pin = str((product or {}).get('coupang_category_id', '') or '').strip() if isinstance(product, dict) else ''
        if pin.isdigit():
            return pin, 'owner', ''
        title = str((product or {}).get('title', '') or '') if isinstance(product, dict) else ''
        from src.uploaders.naver_categories import strip_gift
        title = strip_gift(title) or title                  # Y14-4: 증정품(「(과일키링 증정)」)이 예측을 끌지 않게 — 카테고리 재료에서만 뺀다
        cid = self.predict_category(title)
        if cid:
            # Y14 R2: 예측이 도서인데 상품명에 책 낱말이 없으면 버린다(리브러쉬 구강스프레이 → 「도서>…건강에세이」 52046)
            from src.uploaders.naver_categories import is_book_guess
            try:
                from src.uploaders.coupang_categories import path_of
                _path = path_of(str(cid))
            except Exception:
                _path = ''
            _leaf = str(((getattr(self, '_predict_cache', None) or {}).get((title.strip(), '')) or {}).get('name') or '')
            if is_book_guess(_path, _leaf, title):
                logger.warning('쿠팡 카테고리 예측 %s(%s) — 상품명에 책 낱말 없음, 쓰지 않음', cid, _path or _leaf)
                saved = str((product or {}).get('category_id', '') or '') if isinstance(product, dict) else ''
                return saved, ('saved' if saved else ''), f'쿠팡 예측이 「{_path or _leaf}」인데 상품명에 책 낱말이 없어요'
        if cid:
            # ISBN1123(오너 11-23 「카테고리를 애초에 왜 잘못 설정하냐」): 영어 상품명이면 예측이 외국도서 리프(「Fashion & Accessories」
            #   「General」 — 경로가 「도서」로 안 잡혀 위 거름을 지나감)로 간다 → ISBN 필수라 승인 뒤 상세·옵션 저장이 막히고 카테고리는
            #   PUT 으로 못 바꾼다. 메타에 ISBN 필수인데 상품명에 책 낱말이 없으면 한글 상품명으로 다시 묻고, 그래도면 쓰지 않는다.
            if self.requires_isbn(cid) and not self._is_book_title(title):
                alt = ''
                if isinstance(product, dict):
                    for k in ('title_ko', 'coupang_name', 'name_ko'):
                        v = strip_gift(str(product.get(k) or '')).strip()
                        if v and v != title:
                            alt = v
                            break
                cid2 = self.predict_category(alt) if alt else ''
                if cid2 and not self.requires_isbn(cid2):
                    logger.warning('쿠팡 카테고리 예측 %s 은 ISBN 필수(책 아님) — 한글 상품명으로 다시 물어 %s', cid, cid2)
                    cid = cid2
                else:
                    logger.warning('쿠팡 카테고리 예측 %s 은 ISBN 필수인데 상품명에 책 낱말이 없음 — 쓰지 않음', cid)
                    saved = str((product or {}).get('category_id', '') or '') if isinstance(product, dict) else ''
                    if saved and self.requires_isbn(saved):
                        saved = ''
                    return saved, ('saved' if saved else ''), f'쿠팡 예측 카테고리 {cid} 은 ISBN 필수(도서)인데 상품명에 책 낱말이 없어요'
        if cid:
            # Y11O-1(오너): 상품명 리클라이너·라운지·안락·오토만 + 의자류 예측 → 안락의자(되돌리면 규칙 끔)
            from src.uploaders.category_rules import coupang_fix
            fx = coupang_fix(product if isinstance(product, dict) else {}, cid)
            if fx:
                logger.info('쿠팡 카테고리 상품명 규칙 — 예측 %s → %s(%s)', cid, fx['id'], fx['why'])
                return fx['id'], 'rule', ''
            return str(cid), 'predict', ''
        # 사유는 방금 물은 결과(같은 업로더 캐시)에서 — 다시 묻지 않는다
        why = str((self._predict_cache.get((title.strip(), '')) or {}).get('why') or '예측 없음')
        saved = str((product or {}).get('category_id', '') or '') if isinstance(product, dict) else ''
        return saved, ('saved' if saved else ''), why

    @staticmethod
    def _is_book_title(title: str) -> bool:
        from src.uploaders.naver_categories import _BOOK_SIGNAL
        return bool(_BOOK_SIGNAL.search(str(title or '')))

    def requires_isbn(self, code) -> bool:
        """ISBN1123 — 그 카테고리 메타에 ISBN 이 필수(MANDATORY) 속성으로 있으면 참(도서 리프). 메타를 못 읽으면 거짓(막지 않음)."""
        try:
            meta = self.get_category_meta(str(code or '')) or {}
        except Exception:
            return False
        for a in meta.get('attributes') or []:
            if 'ISBN' in str((a or {}).get('attributeTypeName') or '').upper() and str((a or {}).get('required') or '').upper() == 'MANDATORY':
                return True
        return False

    def predict_category(self, product_name: str, description: str = '') -> str:
        """쿠팡 카테고리 예측 API로 상품명 → **실 카테고리ID**(리프). 실패/미지원 시 '' (폴백 CATEGORY_MAP)."""
        return self.predict(product_name, description).get('id', '')

    def predict(self, product_name: str, description: str = '') -> dict:
        """Y7-C — 예측 한 번의 결과 `{id, name, type, why}`. 네이버 카테고리 다리(`naver_categories`)도 **같은 호출**을 쓴다.

        같은 (상품명, 설명)은 이 업로더에서 한 번만 묻는다(예전 `_predict_cache`와 같은 범위).
        설명(`productDescription`)은 오너 지시(상품명+설명)로 싣는다 — 필드 이름을 쿠팡 문서 원문으로 확인하지 못해,
        그 요청이 예측을 못 내면 **상품명만으로 한 번 더** 묻는다(예전 동작 그대로).
        """
        name = str(product_name or '').strip()
        if not name:
            return {'id': '', 'name': '', 'type': '', 'why': '상품명 없음'}
        desc = str(description or '').strip()[:300]
        key = (name, desc)
        if key in self._predict_cache:
            return dict(self._predict_cache[key])
        hit = _shared_get(('predict', self.account or '', self.vendor_id or '', name, desc))
        if hit is not None:
            self._predict_cache[key] = dict(hit)
            return dict(hit)
        out = self._predict_once({'productName': name, 'productDescription': desc} if desc else {'productName': name})
        if not out['id'] and desc:
            plain = self._predict_once({'productName': name})
            if plain['id']:
                logger.info('쿠팡 카테고리 예측 — 설명 포함 요청은 못 냄(%s), 상품명만으로 %s', out['why'][:80], plain['id'])
                out = plain
        self._predict_cache[key] = dict(out)
        if out.get('id'):
            _shared_put(('predict', self.account or '', self.vendor_id or '', name, desc), dict(out))
        return out

    def _predict_once(self, body: dict) -> dict:
        try:
            res = self._api_request('POST', self.CATEGORY_PREDICT_PATH, data=body)
        except Exception as exc:
            logger.warning('카테고리 예측 실패(폴백 사용): %s', exc)
            return {'id': '', 'name': '', 'type': '', 'why': f'{type(exc).__name__}: {str(exc)[:120]}'}
        data = res.get('data') if isinstance(res, dict) else None
        if isinstance(data, dict):
            cid = str(data.get('predictedCategoryId') or data.get('categoryId') or '')
            return {'id': cid, 'name': str(data.get('predictedCategoryName') or ''),
                    'type': str(data.get('autoCategorizationPredictionResultType') or ''),
                    'why': '' if cid else str(data.get('comment') or data.get('autoCategorizationPredictionResultType') or '예측 없음')[:160]}
        why = str((res or {}).get('error') or (res or {}).get('message') or res)[:160] if isinstance(res, dict) else str(res)[:160]
        return {'id': '', 'name': '', 'type': '', 'why': why}

    # ------------------------------------------------------------------
    # F48 — 사전검증과 등록이 **같은 판정**을 쓴다(precheck)
    # ------------------------------------------------------------------

    def is_agent_buy(self) -> bool:
        return str(self.delivery_method or '').strip().upper() == 'AGENT_BUY'

    def outbound_for_delivery(self) -> tuple:
        """배송방법에 맞는 출고지 코드 — `(코드, 보류사유)`.

        ★ AGENT_BUY는 **해외 칸만** 본다. 국내 칸으로 떨어지지 않는다 — 그게 바로 이번 거부다.
        """
        who = self.account_label()
        if self.is_agent_buy():
            code = str(self.overseas_outbound_place_code or '').strip()
            if not code:
                # 오너 11-27 오후 ②(OKNIFE 실측: 두 계정 다 이 칸이 비어 보류) — 쿠팡에 등록된 출고지를 읽어(읽기만) 해외(OVERSEA)가
                #   **딱 하나**면 그걸 쓴다. 저장하지 않는다(설정 쓰기 0) · 여럿이면 고르게 · 없으면 윙 등록 안내.
                auto, n_over = self.auto_overseas_outbound()
                if auto:
                    self.overseas_outbound_place_code = auto
                    return auto, ''
                if n_over > 1:
                    pl = _shared_get(('oversea_places', self.account or '', str(self.vendor_id or ''))) or []
                    lines = ' · '.join(f"{'①②③④⑤⑥⑦⑧⑨'[i] if i < 9 else i + 1} {p.get('name') or '이름 없음'}({p.get('code')})"
                                       + (f" {p['address']}" if p.get('address') else '') + (f" [{p['country']}]" if p.get('country') else '')
                                       for i, p in enumerate(pl[:9]))
                    return '', ((f'{who} ' if who else '') + f'쿠팡에 해외(OVERSEA) 출고지가 {n_over}곳 있어 하나를 골라야 합니다'
                                + (f' — {lines}' if lines else '') + ' — '
                                '마켓 연결 › 쿠팡 › ' + (f'{who} 카드 ' if who else '') + '「불러오기」에서 「구매대행 출고지 (해외)」를 고르세요.')
            if not code:
                # 화면에 나가는 문장이다 — env 이름·마크다운 기호를 넣지 않는다(F48 캡처 자기비평).
                #   칸 이름은 연동 화면의 라벨 그대로 쓴다. X0: 출고지 번호 옆에 **어느 계정 것인지**.
                dom = str(self.outbound_place_code or '').strip()
                return '', ('구매대행 출고지는 해외 주소지만 받습니다 — '
                            + (f'{who} ' if who else '') + '「구매대행 출고지 (해외)」가 비어 있습니다. '
                            '마켓 연결 › 쿠팡 › ' + (f'{who} 카드 ' if who else '')
                            + '「불러오기」에서 해외(OVERSEA) 출고지를 고르세요'
                            + (f'({who + " " if who else ""}국내 출고지 {dom}는 국내 배송 전용입니다)' if dom else '') + '.')
            return code, ''
        code = str(self.outbound_place_code or '').strip()
        return code, ('' if code else (f'{who} ' if who else '') + '출고지 코드가 비어 있습니다')

    def auto_overseas_outbound(self) -> tuple:
        """쿠팡에 등록된 출고지 중 해외(OVERSEA)·사용 가능한 것 — `(코드, 해외 출고지 수)`. 하나일 때만 코드(여럿·없음·못 읽음은 '').
        불러오기와 **같은 경로·같은 행 읽기**(`coupang_shipping_lookup`) · 성공만 6시간 공유 캐시(계정·업체코드별)."""
        key = ('oversea', self.account or '', str(self.vendor_id or ''))
        hit = _shared_get(key)
        if hit is not None:
            return hit
        try:
            from src.seller_console.coupang_shipping_lookup import (ADDRESS_TYPE_KEYS, OUTBOUND_PLACES_PATH,
                                                                    OUTBOUND_PLACES_QUERY, _flatten, _pick, _rows)
            payload = self._api_request('GET', OUTBOUND_PLACES_PATH + OUTBOUND_PLACES_QUERY)
            if not isinstance(payload, dict) or payload.get('error'):
                return '', 0
            codes, places = [], []
            for row in _rows(payload):
                flat = _flatten(row)
                at = next((str(v).strip() for k, v in flat.items()
                           if (k in ADDRESS_TYPE_KEYS or any(k.endswith('.' + t) for t in ADDRESS_TYPE_KEYS)) and str(v or '').strip()), '')
                usable = str(flat.get('usable', '')).strip().lower()
                if at.upper() != 'OVERSEA' or usable in ('false', '0', 'n'):
                    continue
                c = _pick(row, ('outboundShippingPlaceCode', 'shippingPlaceCode', 'placeCode'))
                if c and c not in codes:
                    codes.append(c)
                    # 오너 11-28 감독 4: 여럿이면 고르기 쉽게 — 이름·주소를 카드에 그대로(응답에 있는 키만 · 지어내지 않음)
                    places.append({'code': c,
                                   'name': _pick(row, ('shippingPlaceName', 'placeName', 'outboundShippingPlaceName', 'name')),
                                   'address': ' '.join(x for x in (_pick(row, ('returnAddress', 'address', 'roadAddress', 'addressLine1')),
                                                                     _pick(row, ('returnAddressDetail', 'addressDetail', 'addressLine2'))) if x)[:120],
                                   'country': _pick(row, ('countryCode', 'country'))})
            out = (codes[0] if len(codes) == 1 else '', len(codes))
            _shared_put(key, out)
            _shared_put(('oversea_places',) + key[1:], places)
            return out
        except Exception as exc:                                   # noqa: BLE001 — 못 읽으면 예전처럼 보류(지어내지 않음)
            logger.warning('쿠팡 해외 출고지 자동 찾기 실패: %s', exc)
            return '', 0

    _ACCOUNT_LABELS = {'gogane': '고가네', 'woojoo': '우주대행'}

    def account_label(self) -> str:
        return self._ACCOUNT_LABELS.get(self.account or '', '')

    def outbound_address_type(self, code: str) -> str:
        """출고지 코드의 `addressType`(예: OVERSEA). 못 알아내면 빈 문자열 — **모른다**.

        조회 경로와 파라미터는 F32-2 실측 400 문장이 준 이름(`placeCodes`)을 그대로 쓴다.
        응답에서 행을 찾는 방식은 불러오기와 **같은 함수**(구조로 찾기)다 — 두 벌 금지.
        """
        code = str(code or '').strip()
        if not code:
            return ''
        if code in self._address_type_cache:
            return self._address_type_cache[code]
        at = ''
        try:
            from src.seller_console.coupang_shipping_lookup import OUTBOUND_PLACES_PATH, _pick, _rows
            payload = self._api_request('GET', f'{OUTBOUND_PLACES_PATH}?placeCodes={code}')
            if isinstance(payload, dict) and not payload.get('error'):
                for row in _rows(payload):
                    rc = _pick(row, ('outboundShippingPlaceCode', 'shippingPlaceCode', 'placeCode'))
                    if not rc or rc == code:
                        at = _pick(row, ('addressType',))
                        if at:
                            break
        except Exception as exc:
            logger.warning('쿠팡 출고지 주소유형 조회 실패(모름으로 둔다): %s', exc)
        self._address_type_cache[code] = at
        return at

    @staticmethod
    def required_document_templates(meta: dict) -> list:
        """카테고리 메타 `requiredDocumentNames`의 서류 이름들. 모양을 모르니 둘 다 받는다(문자열·dict)."""
        out = []
        for d in (meta or {}).get('requiredDocumentNames') or []:
            if isinstance(d, str) and d.strip():
                out.append(d.strip())
            elif isinstance(d, dict):
                n = str(d.get('templateName') or d.get('name') or '').strip()
                if n:
                    out.append(n)
        return out

    def required_documents_plan(self, meta: dict) -> tuple:
        """구매대행 필수 서류 — `(requiredDocuments, 보류사유)`.

        오너: 인보이스 URL은 **오너 결정 사항** — 없으면 전송 전 보류 + 사유.
        URL이 있어도 **주소를 싣는 키 이름**을 문서 원문으로 못 봤으면 보류한다(지어내지 않는다).
        """
        if not self.is_agent_buy():
            return [], ''
        tpl = [n for n in self.required_document_templates(meta) if self.INVOICE_TEMPLATE_MARK in n]
        if not tpl:
            return [], ''
        if not str(self.invoice_document_url or '').strip():
            return [], (f'구매대행 필수 서류 「{tpl[0]}」의 파일 URL이 없습니다 — '
                        '인보이스 URL은 오너 결정 사항입니다(결정 전까지 전송 보류).')
        if not self.REQUIRED_DOC_PATH_KEY:
            return [], (f'「{tpl[0]}」 파일 주소를 싣는 requiredDocuments 필드 이름을 문서 원문으로 '
                        '확인하지 못했습니다 — 전송 보류(필드 이름을 지어내지 않는다).')
        return [{'templateName': tpl[0], self.REQUIRED_DOC_PATH_KEY: self.invoice_document_url}], ''

    def precheck(self, product: dict) -> dict:
        """F48-d — **등록을 누르기 전에** a(배송)·b(구매옵션)를 판정한다.

        `_upload_product_inner`도 **이 함수를 그대로** 부른다 — 사전검증이 통과시킨 것과
        등록이 보내는 것이 갈리면 둘 중 하나는 거짓말을 한다.

        반환: `{ok, holds, notes, category, meta_ok, attributes, outbound_code, documents,
                search_extra, notice_hold}`
        """
        from src.uploaders.coupang_options import plan_for
        holds, notes = [], []
        out = {'ok': False, 'holds': holds, 'notes': notes, 'category': '', 'meta_ok': False,
               'attributes': [], 'outbound_code': '', 'documents': [], 'search_extra': [],
               'items_plan': []}

        _ih = self.importer_hold()                     # 수입자(상호) — 격리 중인 셀러가 안 넣었으면 보류(오너 상호 폴백 없음)
        if _ih:
            holds.append(_ih)
        # a) 배송 — 방법에 맞는 출고지, 그리고 AGENT_BUY면 **정말 해외인가**.
        code, hold = self.outbound_for_delivery()
        out['outbound_code'] = code
        if hold:
            holds.append(hold)
        elif self.is_agent_buy():
            at = self.outbound_address_type(code)
            _who = (self.account_label() + ' ') if self.account_label() else ''
            if at and at.upper() != 'OVERSEA':
                holds.append(f'「구매대행 출고지 (해외)」 {_who}{code}의 주소 유형이 {at}입니다 — '
                             'AGENT_BUY는 해외(OVERSEA) 출고지만 받습니다.')
            elif not at:
                notes.append(f'출고지 {_who}{code}의 주소 유형을 확인하지 못했습니다(조회 실패) — 해외인지 모릅니다.')

        # b) 카테고리 → 메타(고시정보·구매옵션·필수서류 단일 소스)
        cat, cat_src, pwhy = self.category_for(product)
        out['category'] = cat
        out['category_source'] = cat_src
        _who = self.account_label() or '무접두 키'
        if not cat:
            if self.is_transport_error(pwhy):
                # Z9: 쿠팡이 답을 안 준 것 — 「예측 실패(막힘)」가 아니라 「확인 못 함 — 다시 확인」
                out['meta_unavailable'] = True
                out['unavailable_line'] = f'쿠팡 카테고리 예측 확인 못 함 — 다시 확인 ({_who} · 쿠팡 응답: {pwhy[:200]})'
            holds.append('쿠팡 카테고리 예측 실패 — 임의 카테고리 전송 금지.' + (f' ({pwhy[:160]})' if pwhy else ''))
            return out
        if cat_src == 'saved' and self.is_transport_error(pwhy):
            # 예측이 통신 문제로 안 왔는데 저장된 카테고리로 재면, 그 카테고리 기준 「없음」이 거짓일 수 있다.
            out['meta_unavailable'] = True
            out['unavailable_line'] = (f'쿠팡 카테고리 예측 확인 못 함 — 다시 확인 (저장된 카테고리 {cat}로는 판정하지 않아요 · '
                                       f'{_who} · 쿠팡 응답: {pwhy[:200]})')
        meta = self.get_category_meta(cat)
        out['meta_ok'] = bool(meta)
        if not meta:
            out['meta_error'] = self.meta_error(cat)
            # Z9: 메타를 못 받았다 — 「없음」이 아니라 「확인 못 함 — 다시 확인」(통과도 멈춤도 아님)
            out['meta_unavailable'] = True
            out['unavailable_line'] = (f'쿠팡 카테고리 메타 확인 못 함 — 다시 확인 ({_who} · 카테고리 {cat} · '
                                       f'쿠팡 응답: {(out.get("meta_error") or "알 수 없음")[:200]})')
        docs, dhold = self.required_documents_plan(meta)
        out['documents'] = docs
        if dhold:
            holds.append(dhold)
        _n, nhold = self._build_notices(product, self.get_category_notice_schema(cat) or None)
        if nhold:
            holds.append(nhold)
        self._log_meta_attributes(cat, meta.get('attributes') or [])
        # F51 — SKU별 판매가가 다 있으면 SKU마다 item(`plan_for`가 판정 한 곳).
        plan = plan_for(meta.get('attributes') or [], product, meta_ok=bool(meta))
        plan['holds'] = [tag_meta_absent(h, cat, cat_src, pwhy) for h in plan['holds']]
        if not meta:
            # X1: 「메타를 읽지 못했습니다」 옆에 **어느 계정 키로 · 쿠팡이 뭐라 했는지** 원문을 붙인다.
            _tail = f' ({_who} · 카테고리 {cat} · 쿠팡 응답: {(out.get("meta_error") or "알 수 없음")[:300]})'
            plan['holds'] = [h + _tail if '카테고리 메타를 읽지 못했습니다' in h else h for h in plan['holds']]
        holds.extend(plan['holds'])
        notes.extend(plan['notes'])
        out.update(attributes=plan['attributes'], search_extra=plan['search_extra'])
        out['name_picks'] = list(plan.get('name_picks') or [])      # Y8 f: 메타에 없는 옵션 축 — AI가 메타 속성 하나를 고른다
        if plan.get('multi'):
            out['items_plan'] = list(plan.get('items') or [])
            low = [it for it in out['items_plan'] if (self._as_int(it.get('sell_price_krw')) or 0) < 10]
            if low:
                holds.append('옵션 판매가 미확정: ' + ', '.join(' / '.join(it['spec']) for it in low)
                             + ' — 쿠팡은 옵션 판매가 10원 이상을 요구합니다')
            notes.insert(0, f"옵션별 등록 {len(out['items_plan'])}개(옵션마다 판매가·재고·이미지)")
        elif plan.get('sku_why') and plan['sku_why'] != '옵션별 가격 없음':
            notes.append(f"옵션별 등록 안 함 — {plan['sku_why']}(대표 1개로 판정)")
        # F53 — 상품명 규칙(문장형·나열·중복·길이)은 **보류가 아니라 경고 + 자동안**이다.
        try:
            from src.uploaders.coupang_title import build_name, check_name
            _name = str(product.get('title') or '')
            _warn = check_name(_name)
            _src = str(product.get('coupang_name_source') or '')
            out['name'] = {'value': _name, 'source': _src, 'warnings': _warn}
            if _warn:
                _auto = build_name(product).get('name') or ''
                notes.append('상품명 규칙: ' + ' · '.join(_warn)
                             + (f' → 자동안 「{_auto}」' if _auto and _auto != _name else ''))
            elif _src in ('rule', 'auto', 'llm'):
                notes.append(f'상품명 자동 생성 — 확인: 「{_name}」')
        except Exception as exc:                      # 이름 검사가 등록을 막지 않는다(경고 자리)
            logger.warning('[precheck] 상품명 검사 실패: %s', exc)
        # U1(오너 2026-10-02): **보낼 몸통 그대로** 만들어 한자·가나가 남은 칸을 잰다(상품명·옵션 이름/값·고시정보·상세).
        #   예전엔 등록 결과에 「미현지화: 원문 사용」 꼬리만 붙었고(옛 현지화 묶음 유무였다) 칸의 언어는 아무도 안 쟀다.
        #   원문 폴백은 금지 — 남으면 **보류**하고 어느 칸인지 말한다.
        if not holds:
            try:
                probe = self._build_product_payload(
                    {**product, 'category_id': cat}, notice_schema=self.get_category_notice_schema(cat) or None,
                    attributes=out['attributes'], outbound_code=out['outbound_code'], documents=out['documents'],
                    search_extra=out['search_extra'], items_plan=out.get('items_plan') or None)
                fx = self.foreign_fields(probe)
                out['foreign_fields'] = fx
                if fx:
                    holds.append('원문(외국어)이 남은 칸: '
                                 + ' · '.join(f'{lab} 「{val[:24]}」' for lab, val in fx[:4])
                                 + ' — 한국어로 옮긴 뒤 등록합니다(원문을 대신 보내지 않음)')
            except Exception as exc:                  # 계측이 사전검증을 죽이지 않게(몸통 조립 실패는 등록에서 다시 드러난다)
                logger.warning('[precheck] 전송 칸 언어 검사 실패: %s', exc)
        # Y13-F F1: 오늘 이 판매자 계정의 구매옵션 사용(브릿지분) — 한도는 계정 공용(브릿지 밖 요청도 같이 센다).
        try:
            from src.services import coupang_option_quota as _coq
            _n = len(out.get('items_plan') or []) or 1
            out['option_quota'] = _coq.usage(str(self.vendor_id or ''))
            notes.append(_coq.caution(str(self.vendor_id or ''), _n))
        except Exception as exc:                      # 안내 한 줄이라 검증을 막지 않는다
            logger.warning('[precheck] 쿠팡 옵션 사용 줄 실패: %s', exc)
        out['ok'] = not holds
        return out

    @staticmethod
    def foreign_fields(payload: dict) -> list:
        """쿠팡 등록 몸통에서 한자·가나가 남은 칸 `[(칸 이름, 값)]`. 검색어는 빌더가 이미 뺀다(선택 칸)."""
        from src.collectors.ko_polish import has_foreign
        out = []
        def chk(label, val):
            if isinstance(val, str) and has_foreign(val) and (label, val) not in out:
                out.append((label, val))
        p = payload or {}
        chk('상품명', p.get('sellerProductName'))
        chk('노출 상품명', p.get('displayProductName'))
        chk('상세', p.get('description'))
        for it in p.get('items') or []:
            chk('옵션 이름', it.get('itemName'))
            for a in it.get('attributes') or []:
                chk('옵션 속성명', a.get('attributeTypeName'))
                chk('옵션 값', a.get('attributeValueName'))
            for c in it.get('contents') or []:
                for d in c.get('contentDetails') or []:
                    chk('상세', d.get('content'))
            for n in it.get('notices') or []:
                chk('고시정보', n.get('content'))
            for t in it.get('searchTags') or []:
                chk('검색어', t)
        return out

    def get_category_meta(self, display_category_code: str) -> dict:
        """카테고리 메타 API 응답 `data` 원문(고시정보·속성 스키마의 **단일 소스**). 실패 시 {}.

        같은 응답에 `noticeCategories`(고시정보)와 `attributes`(구매 옵션 스키마)가 함께 온다 —
        카테고리당 1회만 호출해 둘 다 여기서 파생한다(왕복 절약·스키마 불일치 0).
        """
        code = str(display_category_code or '').strip()
        if not code:
            return {}
        if code in self._meta_cache:
            return self._meta_cache[code]
        hit = _shared_get(('meta', self.account or '', self.vendor_id or '', code))
        if hit is not None:
            self._meta_cache[code] = hit
            return hit
        data = {}
        raw = ''
        try:
            res = self._api_request('GET', self.NOTICE_META_PATH.format(code=code))
            d = res.get('data') if isinstance(res, dict) else None
            if isinstance(d, dict):
                data = d
            elif isinstance(res, dict) and res.get('error'):
                raw = str(res['error'])            # _api_request가 남긴 HTTP 코드·본문 원문(4xx·401·릴레이)
            else:
                raw = f'응답에 data 없음: {str(res)[:300]}'
        except Exception as exc:
            raw = f'{type(exc).__name__}: {str(exc)[:300]}'
        if not data:
            # X1(오너 2026-10-04): 사유만 남기고 **원문을 버렸다** — 키·권한 문제인지 카테고리 문제인지 갈리지 않았다.
            self._meta_errors[code] = raw or '알 수 없음'
            logger.warning('쿠팡 카테고리 메타 실패 — 계정 %s · 업체코드 %s · 카테고리 %s · 원문 %s',
                           self.account or '무접두', self.vendor_id, code, (raw or '')[:500])
            _record_meta_probe(self.account or '', self.vendor_id, code, False, raw)
            return data                             # Z9: 실패는 굳히지 않는다 — 다음 확인에서 다시 묻는다
        self._meta_cache[code] = data
        _shared_put(('meta', self.account or '', self.vendor_id or '', code), data)
        return data

    def meta_error(self, display_category_code: str) -> str:
        """그 카테고리 메타 실패 원문(없으면 빈 문자열)."""
        return self._meta_errors.get(str(display_category_code or '').strip(), '')

    def get_category_attribute_schema(self, display_category_code: str) -> list:
        """이 카테고리의 **구매 옵션(attributes) 스키마**. 카나리 9차 거부('필수 구매 옵션 없음') 대응.

        반환: [{'attributeTypeName', 'required'(bool), 'exposed', 'dataType'}] · 조회 실패 시 [].
        `required`는 쿠팡 표기(MANDATORY/필수/true) 정규화. 발명 0 — 응답에 있는 것만.
        """
        raw = self.get_category_meta(display_category_code).get('attributes') or []
        # P1 — 메타 attributes[] **원문**을 남긴다(전송블록 계측과 동형).
        #   여태 이 응답은 코드 안에서만 소비되고 흔적이 0이었다 → 다음 카나리에서 메타를 확보한다.
        self._log_meta_attributes(display_category_code, raw)
        out = []
        for a in raw:
            if not isinstance(a, dict):
                continue
            name = str(a.get('attributeTypeName') or '').strip()
            if not name:
                continue
            req = str(a.get('required') or '').strip().upper()
            out.append({
                'attributeTypeName': name,
                'required': req in ('MANDATORY', 'REQUIRED', 'TRUE', 'Y', '필수'),
                'exposed': str(a.get('exposed') or '').strip() or 'EXPOSED',
                'dataType': str(a.get('dataType') or '').strip(),
                # ★ P1 — 여태 **버리던** 세 필드. 단위·허용값 판정의 유일한 근거다.
                #   (이걸 버려서 "단위가 붙을 경로 자체가 없다"가 됐다 — 카나리 실패 부검 결론.)
                'basicUnit': str(a.get('basicUnit') or '').strip(),
                'inputType': str(a.get('inputType') or '').strip(),
                'usableUnits': [str(u).strip() for u in (a.get('usableUnits') or [])
                                if str(u or '').strip()],
            })
        return out

    META_LOG_LIMIT = 2000

    @classmethod
    def _log_meta_attributes(cls, code: str, raw) -> str:
        """카테고리 메타 attributes[] 원문 1줄. 비밀 없음(카테고리 규격 = 공개 스키마)."""
        try:
            body = json.dumps(raw, ensure_ascii=False)[:cls.META_LOG_LIMIT]
        except Exception as exc:
            body = f'<직렬화 실패: {type(exc).__name__}>'
        line = f'쿠팡 카테고리 메타 code={code or "-"} attributes={body}'
        logger.info('%s', line)
        return line

    def get_category_notice_schema(self, display_category_code: str) -> list:
        """카테고리 메타 API로 **이 카테고리의 필수 고시정보 스키마**(동적·권위). '기타 재화' 기본값 폐기.

        반환: [{'noticeCategoryName', 'details':[detailName,...]}] · 조회 실패/미지원 시 [](폴백 신호).
        """
        code = str(display_category_code or '').strip()
        if not code:
            return []
        if code in self._notice_schema_cache:
            return self._notice_schema_cache[code]
        out = []
        for nc in (self.get_category_meta(code).get('noticeCategories') or []):
            names = [d.get('noticeCategoryDetailName')
                     for d in (nc.get('noticeCategoryDetailNames') or [])
                     if d.get('noticeCategoryDetailName')]
            if nc.get('noticeCategoryName') and names:
                out.append({'noticeCategoryName': nc['noticeCategoryName'], 'details': names})
        self._notice_schema_cache[code] = out
        return out

    def _notice_value_for(self, detail: str, product: dict):
        """고시정보 상세명 → **실값**(발명 금지·사실만). 원산지 미확인이면 None(등록 보류 신호).

        제조자=수집 브랜드 · 수입자=계정 상호 · 원산지=수집값(없으면 None·추정 금지) ·
        A/S·전화=COMPANY_CONTACT_NUMBER env · 인증=KC 비대상 표준 문구 · 품명=상품명.
        """
        d = str(detail or '')
        brand = str(product.get('brand') or '').strip()
        origin = str(product.get('origin') or product.get('brand_country') or '').strip()
        phone = str(self.company_contact or '').strip()
        if '품명' in d or '모델' in d:
            return product.get('title') or '상세페이지 참조'
        if '인증' in d or '허가' in d:
            return self.cert_none_text                       # KC 비대상 표준 문구(오너 실측 확인)
        if '원산지' in d or '제조국' in d:
            # 실측 원산지 우선. 미확인이면 **폴백 문구로 등록 시도**(오너 지시: 보류 폐기).
            #   폴백을 빈 문자열로 껐을 때만 None(=보류) — 특정 국가 추정은 여전히 금지.
            return origin or self.origin_fallback or None
        if '수입자' in d and ('제조자' in d or '제조사' in d):
            return f'{brand or "상세페이지 참조"} / {self.importer_name}'   # 결합 필드
        if '수입자' in d:
            return self.importer_name
        if '제조자' in d or '제조사' in d:
            return brand or '상세페이지 참조'
        if 'A/S' in d or 'AS' in d.upper() or '전화' in d or '상담' in d or '연락' in d:
            return phone or '상세페이지 참조'
        return '상세페이지 참조'

    def _build_notices(self, product: dict, schema=None):
        """옵션 상품고시정보(notices) + **등록 보류 사유**. 반환: (notices:list, hold_reason:str|None).

        P3 카나리 반려 수리: '기타 재화' 기본값 폐기 → **메타 API 고시정보 스키마**로 유형 동적 결정(발명 금지).
        상세명마다 실값(제조자/수입자/원산지/AS/인증). **원산지 미확인이면 등록 보류**(추정 금지).
        schema는 `upload_product`가 메타 API로 조회해 주입(네트워크는 그 경로에만). 미주입 시 '기타 재화' 폴백.
        """
        if not schema:                                       # 폴백: 기타 재화 표준(스키마 미주입/메타 미가용)
            schema = [{'noticeCategoryName': self._NOTICE_CATEGORY, 'details': list(self._NOTICE_DETAILS)}]
        nc = schema[0]                                       # 첫 필수 고시 카테고리
        notices, missing = [], []
        for detail in nc['details']:
            val = self._notice_value_for(detail, product)
            if val is None:                                  # 원산지 등 미확인 필수값 → 보류
                missing.append(detail)
                val = ''                                     # 전송 안 됨(보류로 차단)
            notices.append({'noticeCategoryName': nc['noticeCategoryName'],
                            'noticeCategoryDetailName': detail, 'content': val})
        hold = (f'고시정보 실값 미확인({", ".join(missing)}) — 등록 보류(추정 금지, 원산지 등 확인 필요)'
                if missing else None)
        return notices, hold

    #: Y11-R — 상세 이미지 블록의 contentsType(쿠팡 문서 값: IMAGE·IMAGE_NO_SPACE·TEXT·IMAGE_TEXT·HTML). 첫 실전송 전이라
    #:   쿠팡이 거부하면 env `COUPANG_DETAIL_IMAGE_CONTENTS_TYPE`로 바꾸고, `COUPANG_DETAIL_IMAGES=0`이면 예전처럼 글만.
    DETAIL_IMAGE_MAX = 40

    @staticmethod
    def detail_image_urls(product: dict) -> list:
        """쿠팡 상세에 실을 이미지 — `//`는 https로, 가게 아이콘·추적 픽셀 빼고, http(s)만, 순서 유지·중복 제거."""
        out = []
        for u in (product or {}).get('detail_images') or []:
            u = str(u or '').strip()
            if u.startswith('//'):
                u = 'https:' + u
            if u.startswith(('http://', 'https://')) and u not in out:
                out.append(u)
        try:
            from src.collectors.collect_status import real_detail_images
            out = real_detail_images(out)
        except Exception:
            pass
        return out[:CoupangUploader.DETAIL_IMAGE_MAX]

    # ── Y11-R 보강(오너 2026-10-16): 이미지 블록 첫 응답 판정 · 거부면 텍스트로 자동 재전송 · 이후 자동 끔 ─────
    DETAIL_IMG_VERDICT_KEY = 'coupang_detail_image:verdict'
    _IMG_VERDICT = {'at': 0.0, 'v': None}
    _CONTENTS_HINT = re.compile(r'content|컨텐츠|콘텐츠|상세|이미지|image', re.I)

    @classmethod
    def detail_image_verdict(cls) -> dict:
        """`{state, first, last, history}` — state: accepted(받음)·rejected(거부 → 이후 글만)·unclear. 60초 캐시."""
        if cls._IMG_VERDICT['v'] is not None and time.time() - cls._IMG_VERDICT['at'] < 60:
            return cls._IMG_VERDICT['v']
        try:
            from src.db import image_translate_queue_pg as st
            v = st.state_get(cls.DETAIL_IMG_VERDICT_KEY) or {}
        except Exception:                                         # noqa: BLE001 — 못 읽으면 판정 없음(보낸다)
            v = {}
        cls._IMG_VERDICT.update(at=time.time(), v=v)
        return v

    @classmethod
    def note_detail_image_verdict(cls, state: str, *, raw: str, where: str = '', retry_raw: str = '', sid: str = '') -> dict:
        """판정을 남긴다 — 한 번 `rejected`면 그대로(오너가 풀기 전까지 글만 보낸다). 첫 응답(`first`)은 덮지 않는다."""
        from datetime import datetime, timezone
        try:
            from src.db import image_translate_queue_pg as st
            cur = st.state_get(cls.DETAIL_IMG_VERDICT_KEY) or {}
        except Exception:                                         # noqa: BLE001
            st, cur = None, {}
        row = {'state': state, 'at': datetime.now(timezone.utc).isoformat(), 'where': str(where)[:80], 'sid': str(sid or ''),
               'raw': str(raw or '')[:1500], **({'retry_raw': str(retry_raw)[:1500]} if retry_raw else {})}
        keep = cur.get('state') == 'rejected'
        v = {'state': 'rejected' if keep else (state if state in ('accepted', 'rejected') else (cur.get('state') or state)),
             'first': cur.get('first') or row, 'last': row, 'history': (list(cur.get('history') or []) + [row])[-10:]}
        try:
            if st is not None:
                st.state_set(cls.DETAIL_IMG_VERDICT_KEY, v)
        except Exception as exc:                                  # noqa: BLE001 — 기록 실패는 로그만
            logger.warning('[쿠팡 상세 이미지] 판정 기록 실패: %s', exc)
        cls._IMG_VERDICT.update(at=time.time(), v=v)
        logger.info('[쿠팡 상세 이미지] %s (%s) 응답: %s%s', state, where, str(raw)[:300],
                    f' · 글만 재전송: {str(retry_raw)[:300]}' if retry_raw else '')
        return v

    @staticmethod
    def has_image_block(contents) -> bool:
        return any(str((d or {}).get('detailType') or '').upper() == 'IMAGE'
                   for c in (contents or []) if isinstance(c, dict) for d in (c.get('contentDetails') or []))

    @staticmethod
    def text_only(contents) -> list:
        out = [c for c in (contents or []) if isinstance(c, dict)
               and not any(str((d or {}).get('detailType') or '').upper() == 'IMAGE' for d in (c.get('contentDetails') or []))]
        return out or [{'contentsType': 'TEXT', 'contentDetails': [{'content': '상품 상세페이지를 참조해 주세요.', 'detailType': 'TEXT'}]}]

    @staticmethod
    def _outcome(result) -> tuple:
        """`(ok, 원문)` — 쿠팡이 받았나와 그 응답 원문(앞 1,500자)."""
        if not isinstance(result, dict):
            return False, '응답 없음'
        if 'error' in result:
            return False, (str(result.get('error') or '') + ' ' + str(result.get('error_body') or ''))[:1500]
        code = str(result.get('code') or '').upper()
        raw = json.dumps(result, ensure_ascii=False)[:1500]
        return (not code or code in ('SUCCESS', '200', 'OK')), raw

    def _detail_image_guard(self, method: str, path: str, body: dict, result, *, where: str = '', sid: str = ''):
        """이미지 블록을 실은 몸통의 응답을 본다 → `(result, 실제로 받아진 몸통, 판정|None)`.

        받았으면 accepted(첫 응답 원문 저장). 거부 사유가 상세·이미지 쪽이면 **이미지 블록을 빼고 한 번 더** 보낸다 —
        글만으로 통과(또는 다른 이유로 거부)되면 rejected(이후 `_build_contents`가 글만 만든다), 글만으로도 같은
        종류로 거부되면 unclear(이미지 탓이 아니었다 — 끄지 않는다). 상세와 무관한 거부는 다시 보내지 않는다.
        """
        items = (body or {}).get('items') or []
        if not items or not self.has_image_block((items[0] or {}).get('contents')):
            return result, body, None
        ok, raw = self._outcome(result)
        if ok:
            self.note_detail_image_verdict('accepted', raw=raw, where=where, sid=sid)
            return result, body, {'state': 'accepted', 'raw': raw}
        if not self._CONTENTS_HINT.search(raw):
            return result, body, {'state': 'other_error', 'raw': raw}
        text_body = json.loads(json.dumps(body))
        for it in text_body.get('items') or []:
            it['contents'] = self.text_only(it.get('contents'))
        r2 = self._api_request(method, path, data=text_body)
        ok2, raw2 = self._outcome(r2)
        state = 'rejected' if (ok2 or not self._CONTENTS_HINT.search(raw2)) else 'unclear'
        self.note_detail_image_verdict(state, raw=raw, retry_raw=raw2, where=where, sid=sid)
        if state == 'unclear':
            return result, body, {'state': state, 'raw': raw, 'retry_raw': raw2, 'retry_ok': ok2}
        return r2, text_body, {'state': state, 'raw': raw, 'retry_raw': raw2, 'retry_ok': ok2}

    def _build_contents(self, product: dict) -> list:
        """옵션 상세컨텐츠(contents). 비우면 쿠팡이 거부 → 상세설명 HTML/텍스트로 채운다.

        Y11-R(오너 결정 2026-10-16): **번역·다듬은 상세 이미지를 이미지 블록으로 먼저**, 텍스트(규격 줄)는 그 아래.
        예전엔 TEXT 하나 고정(5,691건 검증 형태)이라 상세 이미지가 쿠팡엔 한 장도 안 나갔다 — 그 5,691건은 다시 보내지 않는다.
        """
        body = (product.get('description_html') or '').strip()
        if not body:
            body = product.get('title', '') or '상품 상세페이지를 참조해 주세요.'
        text_block = {
            'contentsType': 'TEXT',
            'contentDetails': [{'content': body, 'detailType': 'TEXT'}],
        }
        off = (os.getenv('COUPANG_DETAIL_IMAGES', '1').strip() == '0'
               or self.detail_image_verdict().get('state') == 'rejected')      # 쿠팡이 한 번 거부했으면 글만
        imgs = [] if off else self.detail_image_urls(product)
        if not imgs:
            return [text_block]
        ctype = os.getenv('COUPANG_DETAIL_IMAGE_CONTENTS_TYPE', 'IMAGE').strip() or 'IMAGE'
        return [{'contentsType': ctype,
                 'contentDetails': [{'content': u, 'detailType': 'IMAGE'} for u in imgs]},
                text_block]

    # ── attributes(필수 구매 옵션) 정본 — 오너 SSH 실측 `build_opt.py::attr_safe`(5,691건 통과) ──────
    #   카나리 9차 거부: "필수 구매 옵션 (미입력시 등록/노출 제한) 존재하지 않습니다."
    #   처방은 **삭제가 아니라 실값 대체**(반려 처리 표준). 아래 규칙은 실증값이라 그대로 승계한다.
    ATTR_BAD_VALUES = frozenset({'', '없음', '-', 'None', 'null',
                                 '상세설명 참조', '상세페이지 참조', '상세참조'})
    _ATTR_COLOR_RE = re.compile(
        r'(Black|White|Blue|Red|Green|Gold|Silver|Brown|Navy|Gray|Grey|Pink|Ivory|Beige|Clear)', re.I)
    _ATTR_SHOE_RE = re.compile(r'\b(2[2-9]0|3[0-1]0)\b')
    _ATTR_NIB_RE = re.compile(r'\b(EF|MF|F|M|B|BB)\b')
    ATTR_VALUE_MAX = 30                                  # U3: 쿠팡 문서 한도 30자(오너 실측 10-01) — 값은 계획 단계에서 이미 30자 안(자르는 일 없음)
    ATTR_NAME_MAX = 25                                   # 쿠팡 문서 attributeTypeName 「max length: 25 characters」
    ATTR_FALLBACK = ({'attributeTypeName': '수량', 'attributeValueName': '1'},)
    #: Y14(오너 10-20) — 바코드 계열 속성(등록은 안 보냄 · 수정 PUT은 조회 원문의 **빈** 칸을 뺀다). 쿠팡 조회 원문엔
    #:   「Global Trade Item Number」·「Manufacturer Part Number」·「Parent Manufacturer Part Number」 빈 칸이 붙어 오고,
    #:   그대로 돌려보낸 수정 PUT이 「GTIN 속성이 유효하지 않습니다」 경고를 받았다(BLACKHOLES·피샹리). 예전 필터는 「gtin」 낱말만 봤다.
    BARCODE_ATTR_RE = re.compile(r'gtin|global\s*trade\s*item|manufacturer\s*part\s*number|\bmpn\b|바코드', re.I)

    @classmethod
    def is_barcode_attr(cls, name) -> bool:
        return bool(cls.BARCODE_ATTR_RE.search(str(name or '')))

    @classmethod
    def strip_empty_barcode_attrs(cls, body: dict) -> int:
        """수정 몸통 `items[].attributes`에서 값이 빈 바코드 계열 칸을 뺀다 → 뺀 칸 수(값이 있는 칸은 그대로)."""
        n = 0
        for it in (body or {}).get('items') or []:
            attrs = it.get('attributes')
            if not isinstance(attrs, list):
                continue
            keep = [a for a in attrs if not (isinstance(a, dict) and cls.is_barcode_attr(a.get('attributeTypeName'))
                                             and not str(a.get('attributeValueName') or '').strip())]
            n += len(attrs) - len(keep)
            it['attributes'] = keep
        return n

    def reshape_attrs_for_category(self, body: dict, schema: list, name: str = '') -> dict:
        """Y14(피샹리 77903→77914 · Y13-G PUT은 SUCCESS인데 카테고리만 그대로) — 카테고리를 바꾸는 수정 몸통의 옵션 속성을
        **새 카테고리 메타**에 맞춘다(등록 `build_attrs`와 같은 정제). 값 있는 칸은 메타에 있거나 노출(EXPOSED) 옵션이면 남기고,
        새 메타에 없는 **빈** 칸은 빼고, 새 메타 필수 칸은 `attr_safe`가 채운다. 메타를 못 받았으면 손대지 않는다.
        → `{"before": 칸 수, "after": 칸 수}`(첫 품목 기준)."""
        if not schema:
            return {}
        names = {str(s.get('attributeTypeName') or '').strip() for s in schema}
        out = {}
        for i, it in enumerate((body or {}).get('items') or []):
            attrs = [a for a in (it.get('attributes') or []) if isinstance(a, dict)]
            keep = [a for a in attrs if str(a.get('attributeValueName') or '').strip()
                    and (str(a.get('attributeTypeName') or '').strip() in names or str(a.get('exposed') or '') == 'EXPOSED')]
            it['attributes'] = self.build_attrs({'title': name or body.get('sellerProductName') or '', 'attributes': keep}, schema)
            if i == 0:
                out = {'before': len(attrs), 'after': len(it['attributes'])}
        return out

    @classmethod
    def _attr_value_from_name(cls, type_name: str, product_name: str) -> str:
        """속성명 + 상품명 → 실값. 상품명에서 못 뽑으면 속성별 기본값(정본 표 그대로)."""
        an, name = str(type_name or ''), str(product_name or '')
        if '색상' in an:
            m = cls._ATTR_COLOR_RE.search(name)
            return m.group(1) if m else '블랙'
        if '신발사이즈' in an:                            # ※ FREE/프리는 쿠팡이 거부 — 숫자만
            m = cls._ATTR_SHOE_RE.search(name)
            return m.group(1) if m else '260'
        if '펜촉' in an or '닙' in an or '굵기' in an:
            m = cls._ATTR_NIB_RE.search(name)
            return m.group(1) if m else 'M'
        if '수량' in an or '개수' in an:
            return '1'
        if '중량' in an or '무게' in an:
            return '100'
        if '세트' in an:
            return '단품'
        if '구성품' in an:
            return '본품'
        if '사이즈' in an or '크기' in an:
            return 'FREE'
        return '기타'

    # 수치형 판정 — 값이 **순수 숫자**면 수치로 본다(쿠팡 메타의 타입 표기가 카테고리마다 달라
    #   선언 타입만 믿지 않는다). 결합 여부의 최종 근거는 메타의 basicUnit 존재다.
    _PURE_NUMBER_RE = re.compile(r'^\d+(?:\.\d+)?$')
    _NUM_UNIT_RE = re.compile(r'^\d+(?:\.\d+)?\s*(.*)$')

    @classmethod
    def _schema_index(cls, attr_schema) -> dict:
        """attributeTypeName 기준 스키마 색인 — 단위·허용값 판정의 단일 소스."""
        out = {}
        for e in (attr_schema or []):
            if isinstance(e, dict):
                an = str(e.get('attributeTypeName') or '').strip()
                if an:
                    out[an] = e
        return out

    @classmethod
    def _combine_unit(cls, value: str, entry: dict) -> str:
        """P2 — 수치형 값에 **메타의 basicUnit**을 결합한다('1' -> '1개').

        단위 문자열은 **전부 메타 유래**(하드코딩 0). 메타에 단위가 없으면 결합하지 않는다(발명 0).
        이미 단위가 붙어 있으면(순수 숫자가 아니면) 손대지 않는다 — 이중 결합 방지.
        """
        v = str(value or '').strip()
        unit = str((entry or {}).get('basicUnit') or '').strip()
        if not v or not unit or not cls._PURE_NUMBER_RE.match(v):
            return v
        return f'{v}{unit}'

    @classmethod
    def _unit_allowed(cls, value: str, entry: dict):
        """P3 — 메타가 **허용 단위 목록**(usableUnits)을 주면 그 밖의 값은 차단한다.

        반환 (ok, reason). 목록을 안 주면 통과 — 우리가 목록을 만들지 않는다(발명 0).
        값에서 숫자를 떼어낸 뒤쪽을 단위로 본다: '1개' -> '개', '45' -> ''(단위 없음).
        ※ 값 자체의 enum(색상 등)이 메타 응답에 **어떤 키로 오는지 아직 미확인**이라 판정하지 않는다.
          P1이 남기는 메타 원문 로그에서 그 키가 확인되면 여기에 같은 방식으로 추가한다(추측 금지).
        """
        units = [u for u in ((entry or {}).get('usableUnits') or []) if u]
        if not units:
            return True, ''
        v = str(value or '').strip()
        m = cls._NUM_UNIT_RE.match(v)
        tail = (m.group(1).strip() if m else v)
        if not tail:
            return False, '단위 없음(허용 ' + '/'.join(units) + ')'
        if tail in units:
            return True, ''
        return False, f'허용 밖 단위 {tail!r}(허용 ' + '/'.join(units) + ')'

    @classmethod
    def attr_safe(cls, attrs, name: str = '', attr_schema=None) -> list:
        """구매 옵션 속성 정제 — **정본 승계**(발명 0).

        규칙: gtin 속성 스킵 · BAD 값(및 신발사이즈의 FREE/프리)은 상품명에서 실값 추출 후 기본값 ·
        값 30자 안전선(계획 단계에서 이미 30자 안) · `exposed` 보존 · 같은 attributeTypeName은 **먼저 온 것만** ·
        결과가 비면 **`[{수량: 1}]` 반환**(빈 배열 전송 금지 — 9차 거부의 직접 처방).
        """
        out, seen, blocked = [], set(), []
        idx = cls._schema_index(attr_schema)
        for a in (attrs or []):
            if not isinstance(a, dict):
                continue
            an = str(a.get('attributeTypeName') or '').strip()
            if not an or cls.is_barcode_attr(an):         # gtin·GTIN·MPN = 바코드 계열 → 전송 안 함(정본 · Y14 수정 PUT과 같은 판정)
                continue
            if an in seen:                                # 중복 차원은 먼저 온 것만(정본)
                continue
            if len(an) > cls.ATTR_NAME_MAX:               # K-0: 쿠팡 옵션명 25자 — 자르면 다른 속성이 된다 → 빼고 남김
                blocked.append(f'{an}(옵션명 {cls.ATTR_NAME_MAX}자 초과)')
                continue
            av = a.get('attributeValueName')
            av = '' if av is None else str(av).strip()
            bad = av in cls.ATTR_BAD_VALUES
            if not bad and '신발사이즈' in an and av.upper() in ('FREE', '프리'):
                bad = True                                # 신발사이즈 FREE = 쿠팡 거부(실증)
            if bad:
                av = cls._attr_value_from_name(an, name)
            entry = idx.get(an) or {}
            av = cls._combine_unit(av, entry)             # P2 — 메타 basicUnit 결합
            ok, why = cls._unit_allowed(av, entry)        # P3 — 메타 허용 단위 밖이면 차단
            if not ok:
                # 조용히 버리지 않는다 — 무엇을 왜 뺐는지 남긴다(다음 거부의 대조 근거).
                logger.debug('쿠팡 옵션 차단 attr=%s value=%r 사유=%s', an, av, why)
                blocked.append(f'{an}={av}({why})')
                continue
            item = {'attributeTypeName': an, 'attributeValueName': str(av)[:cls.ATTR_VALUE_MAX]}
            if a.get('exposed'):
                item['exposed'] = a['exposed']            # 원본 exposed 보존(정본)
            out.append(item)
            seen.add(an)
        if blocked:
            logger.warning('쿠팡 옵션 차단 요약 %d건: %s', len(blocked), ' · '.join(blocked))
        return out or [dict(x) for x in cls.ATTR_FALLBACK]

    def build_attrs(self, product: dict, attr_schema=None) -> list:
        """전송할 attributes. 상품이 준 속성 + **카테고리 메타 필수 속성**을 합쳐 `attr_safe`로 정제.

        메타에 필수 속성이 있으면 값이 비어 있어도 **항목을 만들어** attr_safe가 실값으로 채운다
        (빈 배열 = 카나리 9차 거부). 메타 조회 실패 시에도 fallback(수량 1)이 남는다.
        """
        name = str(product.get('title') or '')
        attrs = [a for a in (product.get('attributes') or []) if isinstance(a, dict)]
        have = {str(a.get('attributeTypeName') or '').strip() for a in attrs}
        for s in (attr_schema or []):
            if not s.get('required'):
                continue                                  # 선택 속성은 만들지 않음(발명 최소)
            an = s.get('attributeTypeName')
            if an and an not in have:
                attrs.append({'attributeTypeName': an, 'attributeValueName': '',
                              'exposed': s.get('exposed') or 'EXPOSED'})
        return self.attr_safe(attrs, name, attr_schema)

    def missing_required_attrs(self, attributes, attr_schema=None) -> list:
        """전송 직전 검증 — 메타가 요구하는 **필수 속성 중 실값이 없는 것**의 이름 목록.

        gtin은 전송 대상이 아니므로 제외(정본). 비어 있지 않으면 호출부가 등록을 중단한다
        (택배사·SKU 게이트와 동형 — 쓰레기 값으로 카나리 태우지 않는다).
        """
        filled = {str(a.get('attributeTypeName') or '').strip()
                  for a in (attributes or [])
                  if str(a.get('attributeValueName') or '').strip() not in self.ATTR_BAD_VALUES}
        return [s['attributeTypeName'] for s in (attr_schema or [])
                if s.get('required') and not self.is_barcode_attr(s.get('attributeTypeName', ''))
                and s.get('attributeTypeName') not in filled]

    def _build_images(self, product: dict) -> list:
        """옵션 이미지. 첫 장은 REPRESENTATION(대표), 나머지는 DETAIL이어야 한다.

        반려 1호 수리: 아마존 사이즈 토큰을 **대형본(_SS1600_)으로 치환**한다(규격 미달 URL 전송 금지).
        쿼리스트링 제거도 정규화 함수가 담당(정본 동일).
        """
        from src.collectors.image_norm import normalize_image_url
        images = []
        for i, url in enumerate(product.get('images', [])):
            if not url:
                continue
            images.append({
                'imageOrder': i,
                'imageType': 'REPRESENTATION' if i == 0 else 'DETAIL',
                'vendorPath': normalize_image_url(url),
            })
        return images

    @staticmethod
    def search_tags_for(product: dict, search_extra=None) -> list:
        """정본: searchTags = [브랜드 정규화[:20] or "수입", "해외직구"] + 키워드, 최대 10. 등록·등록본 교정(U1b) 공용."""
        brand = str((product or {}).get('brand', '') or '').strip()
        tags = (product or {}).get('tags') or []
        kw = [str(t).strip() for t in tags if str(t).strip()] if isinstance(tags, list) else []
        # F48-b — 옵션으로 못 보낸 원 옵션 값은 **검색어로만**(자유옵션은 노출 제한).
        extra = [str(t).strip() for t in (search_extra or []) if str(t).strip()]
        # U1(오너 2026-10-02): 검색어는 선택 칸이다 — 한자·가나가 남은 낱말(옵션으로 못 보낸 **원문 값** 등)은 보류 대신 뺀다.
        from src.collectors.ko_polish import has_foreign
        return [t for t in ([(brand[:20] or '수입'), '해외직구'] + kw + extra) if not has_foreign(t)][:10]

    def _build_product_payload(self, product: dict, notice_schema=None, attr_schema=None,
                               attributes=None, outbound_code=None, documents=None,
                               search_extra=None, items_plan=None) -> dict:
        """Coupang Wing API용 상품 페이로드를 구성한다.

        쿠팡 createProduct 필수 필드를 모두 채운다(null/누락 시 등록 거부).
        - 옵션(items[])별: 과세/성인/단위수량/최대구매수량기간/해외구매대행/이미지/고시정보/컨텐츠
        - 상품(root): 묶음배송/도서산간/반품지(주소·우편번호·담당자·연락처·배송비)/출고지/vendorUserId
        """
        title = (product.get('title', '') or '상품')[:100]     # 정본: name[:100]
        category_code = product.get('category_id', '')        # 예측은 upload_product에서 해결(없으면 FAIL)
        try:
            category_code = int(str(category_code).strip())    # 정본: displayCategoryCode = int
        except (TypeError, ValueError):
            pass
        sku = str(product.get('sku', '') or '').strip() or title
        try:
            price = int(product.get('price', 0) or 0)
        except (TypeError, ValueError):
            price = 0
        # 정본: 정가 = 판매가 × (1 + 표시 할인율 · 오너 설정, 기본 15%) 100원 반올림(할인 표기용). Y11-U 번복(오너 결정).
        original_price = self.list_price(price)
        brand = str(product.get('brand', '') or '').strip()
        search_tags = self.search_tags_for(product, search_extra)

        # ★ items[] — 5,691건 검증 정본(오너 SSH 실측 coupang_upload.py:122~145). 카나리 7차 거부
        #   "옵션(...): 10원 이상의 판매가를 입력해주세요"의 정답지. 필드명·값 전부 정본 그대로.
        item = {
            'itemName': sku,                                # 정본: itemName = sku(제목 아님)
            'originalPrice': original_price,                 # 정본: 판매가 × (1+표시 할인율) 100원 반올림
            'salePrice': price,                              # 정본: 옵션 판매가(누락 시 7차 거부)
            'maximumBuyCount': 3,                            # 정본
            'maximumBuyForPerson': 0,
            'maximumBuyForPersonPeriod': 1,
            # 정본(구매대행 출고 7일) · Y7-O: 선주문(옵션 값 「2-3周发货」)이면 그 일수(쿠팡 상한 20일까지 — 「그래도 등록」 뒤)
            'outboundShippingTimeDay': max(7, int(product.get('lead_time_days') or 0)),
            'unitCount': 1,
            'adultOnly': 'EVERYONE',
            'taxType': 'TAX',
            'parallelImported': 'NOT_PARALLEL_IMPORTED',
            'overseasPurchased': 'OVERSEAS_PURCHASED',       # 정본(구매대행 고정)
            'pccNeeded': True,                               # 정본(개인통관고유부호 필요)
            'externalVendorSku': sku,
            'emptyBarcode': True,                            # 정본(구 emptyBarcodeYn:'Y' 폐기)
            'emptyBarcodeReason': '구매대행상품 바코드없음',
            # 정본: 인증 실측 정답 — 추정 문구(env) 대신 NOT_REQUIRED 구조를 보낸다.
            'certifications': [{'certificationType': 'NOT_REQUIRED', 'certificationCode': ''}],
            'searchTags': search_tags,
            'images': self._build_images(product),
            'notices': self._build_notices(product, notice_schema)[0],  # 고시정보(실값). 보류판정=upload_product.
            'contents': self._build_contents(product),      # 상세컨텐츠(필수)
            # 필수 구매 옵션 — 정본 attr_safe(빈 배열 전송 금지·BAD 값 실값 대체·카나리 9차 거부 대응).
            # 게이트(upload_product)가 이미 만든 블록을 그대로 쓴다 — 두 번 만들면
            #   '게이트가 본 값'과 '보낸 값'이 갈릴 수 있다(이중 구현 금지).
            'attributes': (attributes if attributes is not None
                           else self.build_attrs(product, attr_schema)),
        }
        items = [item]
        if items_plan:
            items = [self._sku_item(item, it, product) for it in items_plan]
        return {
            'displayCategoryCode': category_code,
            'sellerProductName': title,
            'vendorId': self.vendor_id,
            # 정본: 판매 시작 = 오늘 00:00:00, 종료 = 2099-01-01T23:59:59.
            'saleStartedAt': datetime.now().strftime('%Y-%m-%dT00:00:00'),
            'saleEndedAt': '2099-01-01T23:59:59',
            'displayProductName': title,
            'generalProductName': title,
            # Y6-B(오너 결정 2026-10-05 · 적용 2026-10-07): brand 칸 = GENERIC 규칙 — 비었거나·비한글 원문·쿠팡 브랜드
            #   목록 매칭 실패 → "GENERIC", 매칭되면 그 쿠팡 표기. 예전 정본 `""`(5,691건)은 올리기는 통과했지만 그 뒤
            #   수정이 「브랜드가 없는 상품은 brand 필드에 GENERIC을 입력」으로 막혔다. 기존 등록분은 소급하지 않는다.
            #   productGroup·manufacture는 그대로. 플래그 COUPANG_BRAND_GENERIC(기본 0 → 예전 `""`, 1 → GENERIC 규칙).
            'brand': coupang_brand_field(brand),
            'manufacture': brand or '상세페이지 참조',
            'productGroup': brand,
            'description': product.get('description_html', ''),
            # 배송
            'deliveryMethod': self.delivery_method,          # env COUPANG_[계정_]DELIVERY_METHOD
            'deliveryCompanyCode': self.resolve_delivery_company_code(),   # env 코드 → 쿠팡 목록 매칭(발명 0)
            'deliveryChargeType': self.delivery_charge_type,  # env COUPANG_[계정_]DELIVERY_CHARGE_TYPE
            'deliveryCharge': 0,
            'freeShipOverAmount': 0,
            'deliveryChargeOnReturn': self.return_charge,
            'remoteAreaDeliverable': 'N',                   # 도서산간 배송여부
            'unionDeliveryType': 'NOT_UNION_DELIVERY',      # 묶음배송 여부
            'remoteAreaDeliveryCharge': 0,
            'underPriceGuarantee': False,
            # 출고지/반품지 (셀러 Wing 배송정보)
            # F48-a — 배송방법에 맞는 칸(AGENT_BUY=해외 칸). 호출부가 precheck로 정해 넘긴다.
            'outboundShippingPlaceCode': self._as_int(
                outbound_code if outbound_code is not None else self.outbound_for_delivery()[0]),
            'returnCenterCode': self.return_center_code,
            'returnChargeName': self.return_charge_name,    # 반품지담당자명
            'companyContactNumber': self.company_contact,   # 반품지연락처
            'returnZipCode': self.return_zip,               # 반품지우편번호
            'returnAddress': self.return_addr,              # 반품지주소
            'returnAddressDetail': self.return_addr_detail or self.return_addr,
            'returnCharge': self.return_charge,             # 반품배송비
            'vendorUserId': self.vendor_user_id,            # Wing 로그인 ID
            'requested': True,                              # 자동승인 요청
            'mediumCategoryType': category_code,
            'items': items,
            # F48-a — 구매대행 필수 서류. 준비가 안 됐으면 precheck가 이미 보류시켰다.
            **({'requiredDocuments': list(documents)} if documents else {}),
        }

    def _sku_item(self, base: dict, plan_item: dict, product: dict) -> dict:
        """F51 — 정본 item 하나를 SKU 하나로. 바뀌는 것은 **이름·가격·재고·이미지·속성·SKU 번호**뿐이다.

        - itemName: 그 SKU의 옵션 값(한국어 — 계획이 용어집으로 바꾼 값). 없으면 SKU 번호.
        - salePrice: 그 SKU 원가로 낸 판매가(100원 올림은 prepare_product가 했다) · originalPrice = 정본 규칙(×1.15).
        - maximumBuyCount: 재고(quantity). 재고를 모르면 정본 3.
        - images: 그 SKU 값의 이미지를 대표로, 상품 이미지를 뒤에(중복 제거).
        """
        from src.collectors.image_norm import normalize_image_url
        price = self._as_int(plan_item.get('sell_price_krw')) or 0
        attrs = list(plan_item.get('attributes') or [])
        # 옵션(축) 값만 이름으로 — 수량 「1개」 같은 공통 속성은 이름에 넣지 않는다.
        name = str(plan_item.get('label') or '').strip() or str(plan_item.get('sku_id') or base.get('itemName'))
        stock = plan_item.get('stock')
        imgs, seen = [], set()
        for u in ([plan_item.get('image')] if plan_item.get('image') else []) + list(product.get('images') or []):
            nu = normalize_image_url(u) if u else ''
            if nu and nu not in seen:
                seen.add(nu)
                imgs.append(nu)
        return {
            **base,
            'itemName': name[:150],
            'salePrice': price,
            'originalPrice': self.list_price(price),        # 정본: 판매가 × (1+표시 할인율)
            'maximumBuyCount': int(stock) if isinstance(stock, int) and stock > 0 else base.get('maximumBuyCount', 3),
            'externalVendorSku': str(plan_item.get('sku_id') or base.get('externalVendorSku')),
            'images': [{'imageOrder': i, 'imageType': 'REPRESENTATION' if i == 0 else 'DETAIL', 'vendorPath': u}
                       for i, u in enumerate(imgs[:10])],
            'attributes': attrs,
        }

    def _generate_hmac_signature(self, method: str, url_path: str, date: str) -> str:
        """Coupang Wing API용 HMAC-SHA256 서명을 생성한다.

        message = date + method + path + query — **물음표는 빼고** (CEA 규칙)

        ## F37 실측 (2026-09-19, 라이브)

        | 경로 | 결과 |
        |---|---|
        | 반품지 `…/returnShippingCenters` (쿼리 **없음**) | **200** |
        | 출고지 `…/outbound?pageNum=1&pageSize=50` | **401 Invalid signature** |

        갈린 것은 **쿼리가 있느냐**뿐이었다. 우리는 `url_path`를 통째로 이어 붙였고,
        거기엔 `?`가 들어 있었다. 쿠팡은 `?`를 **빼고** 서명한다
        (`datetime + method + path + query`). 그래서 쿼리 없는 경로는 두 계산이
        우연히 같아 200이었고, 쿼리가 붙는 순간에만 어긋났다.

        > ★ **쿼리 없는 경로에서 통과한 서명은 「서명이 맞다」의 증거가 아니다.**
        > 두 규칙이 같은 답을 내는 입력에서만 재 본 것이다.

        레포 안의 독립 구현이 같은 규칙을 쓴다 —
        `seller_console/market_adapters/coupang_adapter._hmac_sign`은
        `f"{datetime_str}{method}{url_path}{query}"`로 잇고, 호출부가 `query`를
        **`?` 없이**(`urlencode(params)`) 넘긴다. 이쪽만 어긋나 있었다.

        첫 `?` 하나만 지운다 — 쿼리 **값** 안에 들어 있는 `?`는 서명 대상 문자열의
        일부라 건드리면 안 된다.
        """
        message = date + method + url_path.replace('?', '', 1)
        signature = hmac.new(
            self.secret_key.encode('utf-8'),
            message.encode('utf-8'),
            hashlib.sha256,
        ).hexdigest()
        return signature

    def _key_names_hint(self) -> str:
        """Z1: 401일 때 **어느 이름의 키로 서명했는지**(값 없음) — 「키 쌍은 맞는데 왜」를 바로 가른다."""
        if not getattr(self, 'account', None):
            return ' (서명 키 = 무접두 COUPANG_ACCESS_KEY · COUPANG_SECRET_KEY)'
        try:
            from src.pipeline.coupang_replicate import coupang_key_source
            ks = coupang_key_source(self.account)
            return (f" (서명 키 = {ks['access_env'] or '?'} {ks['access_tail']} · {ks['secret_env'] or '?'} "
                    f"{ks['secret_len']}자 — 같은 쌍인지 Wing 「API 키」와 대조)")
        except Exception:
            return ''

    def _quota_tag(self, out: dict, text) -> dict:
        """Y13-F F1 — 「오늘 등록할 수 있는 구매옵션 개수(5000) 초과」면 사유 코드를 달고 쿠팡이 알려 준 수를 남긴다."""
        from src.services import coupang_option_quota as oq
        parsed = oq.parse(text) or oq.parse(out.get('error'))
        if parsed:
            oq.observe(parsed.get('vendor') or str(self.vendor_id or ''), parsed)
            out.update(reason_code=oq.CODE, quota=parsed)
        return out

    def _count_options(self, method: str, path: str, data, status: int, text: str = '') -> None:
        """Y13-F F1 — 브릿지가 쿠팡에 보낸 구매옵션(items) 수(등록 POST · 수정 PUT · 상세 갱신 큐). 한도 거부 응답은 안 센다."""
        m = method.upper()
        if m not in ('POST', 'PUT') or not path.rstrip('/').endswith('/marketplace/seller-products'):
            return
        items = (data or {}).get('items') if isinstance(data, dict) else None
        if not isinstance(items, list) or not items:
            return
        from src.services import coupang_option_quota as oq
        if oq.parse(text):
            return
        kind = 'post' if m == 'POST' else (getattr(self, 'count_kind', '') or 'put')
        oq.count(str(self.vendor_id or ''), len(items), kind)

    def _api_request(self, method: str, path: str, data: dict = None, *, max_attempts: int = 3) -> dict:
        """Coupang Wing API에 요청을 전송한다.

        Authorization: CEA algorithm=HmacSHA256, access-key={key}, signed-date={date}, signature={sig}

        **계측(스마트스토어 #676과 동형):** 실패 사유는 generic 문구가 아니라
        `stage / attempt / error_type / http_status / body 원문`으로만 말한다.
        429=재시도 · 4xx=즉시 반환(되풀이해도 같은 답 — 원문 버리고 3회 삼키던 것이 로그 고고학의 근원)
        · 5xx=원문 실어 반환. 조립 헬퍼는 `BaseUploader` 단일 소스(재구현 금지).
        """
        if type(max_attempts) is not int or not 1 <= max_attempts <= 3:
            raise ValueError('max_attempts must be between 1 and 3')
        if not self.access_key or not self.secret_key:
            # Z1: 계정 키를 서명 전에 막았으면(두 이름 다른 값·섞인 쌍·깨진 값) 그 사유를 그대로.
            why = ''
            if getattr(self, 'account', None):
                try:
                    from src.pipeline.coupang_replicate import account_cred_problem
                    why = account_cred_problem(self.account)
                except Exception:
                    why = ''
            return {'error': f'쿠팡 키 사용 안 함 — {why}' if why else 'Missing Coupang API credentials'}
        url = self.API_BASE + path
        date = datetime.now(timezone.utc).strftime('%y%m%dT%H%M%SZ')
        signature = self._generate_hmac_signature(method, path, date)
        # Z1(오너 2026-10-04): 서명한 문장(시크릿 없음)과 액세스 키 끝 4자 — 고가네·우주대행 같은 요청을 나란히 비교.
        self.last_sign = {'account': getattr(self, 'account', None) or '', 'vendor_id': str(self.vendor_id or ''),
                          'access_tail': f'…{str(self.access_key)[-4:]} ({len(str(self.access_key))}자)',
                          'secret_len': len(str(self.secret_key)),
                          'message': date + method + path.replace('?', '', 1), 'status': None}
        logger.info('쿠팡 서명 — 계정=%s 업체=%s 액세스=%s 서명문=%r', self.last_sign['account'] or '무접두',
                    self.last_sign['vendor_id'], self.last_sign['access_tail'], self.last_sign['message'])
        auth_header = (
            f'CEA algorithm=HmacSHA256, access-key={self.access_key}, '
            f'signed-date={date}, signature={signature}'
        )
        headers = {
            'Authorization': auth_header,
            'Content-Type': 'application/json;charset=UTF-8',
        }
        body = data
        if data is None and method.upper() in ('PUT', 'POST', 'PATCH'):
            # F' 411 수리: 바디 없는 PUT(승인요청 `/approvals`)은 requests가 **Content-Length를
            #   아예 안 붙인다** → 쿠팡 게이트웨이가 `411 Length Required`로 끊는다.
            #   페이로드를 발명하지 않고 **빈 바디 + 길이 0**을 명시한다(HMAC은 path+date만
            #   서명하므로 바디를 바꿔도 서명은 불변 — `_generate_hmac_signature` 참조).
            body = b''
            headers['Content-Length'] = '0'
        from src.uploaders import create_result
        creating = method.upper() == "POST" and path.rstrip("/").endswith("/seller-products")
        if creating:
            max_attempts = 1  # 릴레이에도 retries=0 전달
        stage = f'{method.upper()} {path}'
        last = ''
        for attempt in range(max_attempts):
            try:
                # 고정 IP 릴레이 경유 — 쿠팡 호출 IP 화이트리스트 대응(v8 / v87-S6-2 mkt.php).
                # 미설정이면 직접 호출(폴백). 서명은 위에서 이미 끝났고 릴레이는 포워딩만.
                _kw = ({'data': body} if isinstance(body, (bytes, bytearray)) else {'json': body})
                resp = relay_request(method, url, headers=headers, timeout=30,
                                     market="coupang", key=str(self.vendor_id or ""),
                                     **({"retries": 0} if max_attempts == 1 else {}), **_kw)
                self.last_sign['status'] = resp.status_code
                if resp.status_code < 500 and resp.status_code not in (401, 429):
                    try:
                        self._count_options(method, path, data, resp.status_code, self._resp_body(resp, limit=4000))
                    except Exception as exc:                     # noqa: BLE001 — 세는 일은 전송을 막지 않는다
                        logger.warning('쿠팡 옵션 수 기록 실패: %s', exc)
                if creating and (resp.status_code >= 500 or resp.status_code == 408 or 300 <= resp.status_code < 400):
                    last = self._fail_detail(stage, attempt + 1, status=resp.status_code,
                                             body=self._resp_body(resp))
                    logger.warning("상품 등록 결과 미확인 — %s", last)
                    return create_result.unknown(last)
                if resp.status_code == 429:
                    last = self._fail_detail(stage, attempt + 1, status=429,
                                             body=self._resp_body(resp))
                    logger.warning('쿠팡 재시도 — %s', last)
                    if attempt + 1 < max_attempts:
                        time.sleep(5 * (attempt + 1))
                    continue
                if resp.status_code == 401:
                    last = self._fail_detail(stage, attempt + 1, status=401,
                                             body=self._resp_body(resp))
                    logger.error('쿠팡 인증 실패 — %s · 서명문=%r · 액세스=%s', last,
                                 self.last_sign['message'], self.last_sign['access_tail'])
                    return {'error': f'쿠팡 인증 실패 — {last}{self._key_names_hint()}'}
                if resp.status_code >= 500:
                    last = self._fail_detail(stage, attempt + 1, status=resp.status_code,
                                             body=self._resp_body(resp))
                    logger.warning('쿠팡 서버 오류 — %s', last)
                    return {'error': f'쿠팡 서버 오류 — {last}'}
                if resp.status_code >= 400:
                    # 4xx는 되풀이해도 같은 답 → 본문을 그대로 실어 즉시 반환(3회 삼키기 금지).
                    last = self._fail_detail(stage, attempt + 1, status=resp.status_code,
                                             body=self._resp_body(resp))
                    logger.warning('쿠팡 거부 — %s', last)
                    # F48-c — 본문을 **따로** 싣는다. 사유 한 줄에 섞으면 문장별로 못 나눈다.
                    return {'error': f'쿠팡 거부 — {last}',
                            'error_body': self._resp_body(resp, limit=8000)}
                resp.raise_for_status()
                if creating:
                    try:
                        result = resp.json()
                    except ValueError:
                        return create_result.unknown()
                    return result if isinstance(result, dict) else create_result.unknown()
                return resp.json()
            except RelayError as exc:
                # v87-S6-2: 릴레이 계층 실패는 재시도해도 같다(설정·릴레이 다운) → 즉시 정직 반환.
                #   '쿠팡이 거부함'과 '우리 릴레이가 죽음'을 마켓 카드에서 구분하기 위함(error_type).
                last = self._fail_detail(stage, attempt + 1, exc=exc)
                logger.error('쿠팡 릴레이 실패 — %s', last)
                if creating:
                    return create_result.unknown(last)
                return {'error': f'쿠팡 릴레이 실패 — {last}'}
            except requests.exceptions.RequestException as exc:
                last = self._fail_detail(stage, attempt + 1, exc=exc,
                                         status=getattr(getattr(exc, 'response', None),
                                                        'status_code', None),
                                         body=self._resp_body(getattr(exc, 'response', None)))
                logger.warning('쿠팡 요청 실패 — %s', last)
                if creating:
                    return create_result.unknown(last)
                if attempt + 1 < max_attempts:
                    time.sleep(3)
        return {'error': f'쿠팡 요청 실패(최대 {max_attempts}회) — {last or "사유 미상"}'}


def _sent_images_of(payload: dict) -> dict:
    """Y11X — 등록·조회 몸통의 사진 주소 목록. 실패해도 등록 기록은 그대로(빈 목록)."""
    try:
        from src.services.sent_images import from_coupang
        return from_coupang(payload or {})
    except Exception:                                            # noqa: BLE001
        return {"hash": "", "n": 0, "images": []}
