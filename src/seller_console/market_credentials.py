"""셀프서비스 마켓 연결 — 셀러별 마켓 자격증명 저장 / 연결 / 주입.

SaaS 다중 셀러 대비: 각 셀러가 자신의 마켓 API 키를 직접 입력·저장·연결 테스트한다.
환경변수(단일 테넌트/오너) 방식과 공존한다.

- 저장: `data/market_credentials/<seller_id>.json` (Fernet 암호화, 키 없으면 평문+경고)
- 주입: `seller_market_env(seller_id, market)` 컨텍스트로 표준 환경변수에 일시 주입
- 폴백: 셀러 저장값이 없으면 전역 환경변수(os.environ) — **공유 사용자(관리자·가족)만**(Z6).
  공개 가입자는 자기 저장값만 쓴다(오너 서버 자격 격리, `env_fallback_allowed`).

암호화 키: `MARKET_CRED_ENC_KEY`(Fernet 키) 우선, 없으면 `SECRET_KEY` 파생.
둘 다 없으면 평문 저장(개발용) — 운영에서는 반드시 키를 설정할 것.
"""
from __future__ import annotations

import base64
import contextvars
import hashlib
import json
import logging
import os
import re
import time
from contextlib import contextmanager
from typing import Any, Dict, List, Optional

from src.markets import registry as _registry
from src.utils import safe_fetch

logger = logging.getLogger(__name__)

_DATA_DIR = os.getenv("MARKET_CRED_DIR") or os.path.join("data", "market_credentials")

# F34-1: **못 읽은 것과 없는 것은 다른 사건이다.** 복호화가 실패하면 예전엔 조용히 `{}`였고,
#   그 빈 dict가 화면·사전검증을 지나 「입력한 적 없음」처럼 보였다(오너 실측 2026-09-19:
#   6칸을 넣고 저장했는데 검증기는 7칸 전부 「비어 있음」이라고 했다).
_FILE_READ_ERROR: dict = {}


# 마켓별 입력 필드 정의 (env = 코드가 실제로 읽는 표준 환경변수 이름).
# secret=True 인 값은 화면에 마스킹해서 표시한다.
MARKET_CRED_FIELDS: Dict[str, List[Dict[str, Any]]] = {
    "coupang": [
        {"env": "COUPANG_ACCESS_KEY", "label": "Access Key", "secret": True, "required": True},
        {"env": "COUPANG_SECRET_KEY", "label": "Secret Key", "secret": True, "required": True},
        {"env": "COUPANG_VENDOR_ID", "label": "업체코드 (Vendor ID)", "secret": False, "required": True},
        # 상품정보제공고시 「수입자」에 나가는 **그 셀러의 상호**. `seller_only` = 오너·공유(서버 자격을 쓰는 사람)에겐 칸을
        #   안 보인다 — 그쪽은 계정별 상호(고가네·우주대행)가 예전 그대로 나간다. 그 밖의 셀러는 비면 쿠팡 등록이 보류된다.
        {"env": "COUPANG_IMPORTER_NAME", "label": "수입자 상호 (상품정보제공고시)", "secret": False, "required": False,
         "seller_only": True,
         "help": "쿠팡 상품정보제공고시의 ‘수입자’ 칸에 그대로 나가는 내 상호(사업자등록증의 상호). "
                 "비어 있으면 쿠팡 등록은 전송 전에 보류됩니다."},
        # 📦 출고지·반품지 — 상품 등록 시 쿠팡이 필수로 요구(없으면 등록 거부). 한 번만 입력하면 됨.
        {"env": "COUPANG_VENDOR_USER_ID", "label": "쿠팡 윙 로그인 아이디", "secret": False, "required": False,
         "section": "출고지·반품지 정보 — 상품 등록에 필수 (한 번만 입력하면 모든 등록에 자동 사용)",
         "help": "쿠팡 윙에 로그인할 때 쓰는 아이디(이메일/ID). Vendor ID(A+숫자)와 다릅니다."},
        {"env": "COUPANG_OUTBOUND_SHIPPING_PLACE_CODE", "label": "출고지 코드 (국내 · 일반배송)", "secret": False, "required": False,
         "help": "국내 주소 출고지 코드 — 배송방법 SEQUENCIAL(일반배송) 전용. 구매대행(AGENT_BUY)은 아래 해외 칸을 씁니다."},
        # F48-a — 구매대행(AGENT_BUY)은 **해외 주소 출고지만** 받는다(오너 문서 정본). 칸을 나눈다.
        {"env": "COUPANG_OVERSEAS_OUTBOUND_SHIPPING_PLACE_CODE", "label": "구매대행 출고지 (해외)", "secret": False, "required": False,
         "help": "배송방법 AGENT_BUY(구매대행) 전용 — 주소 유형이 해외(OVERSEA)인 출고지 코드. "
                 "‘불러오기’에서 해외 출고지만 이 칸 후보로 나옵니다."},
        {"env": "COUPANG_RETURN_CENTER_CODE", "label": "반품지센터코드", "secret": False, "required": False,
         "help": "쿠팡 윙 → 배송정보 → ‘반품지’의 센터코드(숫자). 예: 1000274592"},
        {"env": "COUPANG_RETURN_ZIP_CODE", "label": "반품지 우편번호", "secret": False, "required": False,
         "help": "반품지 주소의 우편번호 5자리. 예: 06236"},
        {"env": "COUPANG_RETURN_ADDRESS", "label": "반품지 주소", "secret": False, "required": False,
         "help": "반품을 받을 기본주소. 예: 서울특별시 강남구 테헤란로 123"},
        {"env": "COUPANG_RETURN_ADDRESS_DETAIL", "label": "반품지 상세주소 (선택)", "secret": False, "required": False,
         "help": "동·호수 등 상세주소. 예: 4층 101호"},
        {"env": "COUPANG_RETURN_CHARGE_NAME", "label": "반품지 담당자명", "secret": False, "required": False,
         "help": "반품을 받는 담당자명 또는 상호. 예: 홍길동"},
        {"env": "COUPANG_COMPANY_CONTACT_NUMBER", "label": "반품지 연락처", "secret": False, "required": False,
         "help": "반품 문의 전화번호. 예: 02-123-4567"},
        {"env": "COUPANG_RETURN_CHARGE", "label": "반품배송비 (선택, 기본 5000원)", "secret": False, "required": False,
         "help": "편도 반품배송비(원). 비워두면 5000원으로 자동 설정됩니다."},
        # F48-a — 구매대행 필수 서류(카테고리 메타 requiredDocumentNames). URL은 **오너 결정 사항**.
        {"env": "COUPANG_INVOICE_DOCUMENT_URL", "label": "인보이스(영수증) 파일 주소 (구매대행)", "secret": False,
         "required": False,
         "help": "카테고리가 ‘인보이스영수증(해외구매대행 선택시)’ 서류를 요구하면 등록에 함께 나갑니다. "
                 "비어 있으면 그 카테고리는 전송 전에 보류됩니다."},
    ],
    "smartstore": [
        {"env": "NAVER_CLIENT_ID", "label": "Client ID", "secret": False, "required": True},
        {"env": "NAVER_CLIENT_SECRET", "label": "Client Secret", "secret": True, "required": True},
        {"env": "NAVER_CHANNEL_ID", "label": "Channel ID (선택)", "secret": False, "required": False},
        # 출고지·반품지 주소록 번호 — **그 셀러의 스토어 주소록**에 있는 번호라 서버 값(오너 스토어)을 물려줄 수 없다.
        #   `seller_only` = 오너·공유에겐 칸이 없다(스토어별 서버 값이 예전 그대로). 그 밖의 셀러는 비면 스마트스토어 등록이 보류된다.
        {"env": "NAVER_SHIP_ADDRESS_ID", "label": "출고지 주소록 번호", "secret": False, "required": False,
         "seller_only": True,
         "section": "출고지·반품지 주소 — 스마트스토어 상품 등록에 필수 (한 번만 입력하면 모든 등록에 자동 사용)",
         "help": "위 「불러오기」로 고르면 자동으로 채워져요. "
                 "비어 있으면 스마트스토어 등록은 전송 전에 보류됩니다."},
        {"env": "NAVER_RETURN_ADDRESS_ID", "label": "반품·교환지 주소록 번호", "secret": False, "required": False,
         "seller_only": True,
         "help": "위 「불러오기」로 고르면 자동으로 채워져요. "
                 "비어 있으면 스마트스토어 등록은 전송 전에 보류됩니다."},
    ],
    "elevenst": [
        # 칸 이름은 우리 말(「연결 키」)로, 11번가 화면에 적힌 이름(‘API Key’)은 찾을 수 있게 도움말에 남긴다.
        {"env": "ELEVENST_API_KEY", "label": "연결 키", "secret": True, "required": True,
         "help": "11번가 셀러오피스의 오픈API 화면에 ‘API Key’라고 적힌 값이에요. 그대로 복사해 붙여 넣어 주세요."},
        {"env": "ELEVENST_DISP_CTGR_NO", "label": "기본 카테고리 번호 (선택)", "secret": False, "required": False},
    ],
    "shopify": [
        {"env": "SHOPIFY_SHOP", "label": "상점 도메인 (xxx.myshopify.com)", "secret": False, "required": True},
        {"env": "SHOPIFY_CLIENT_ID", "label": "Client ID", "secret": False, "required": True},
        {"env": "SHOPIFY_CLIENT_SECRET", "label": "Client Secret", "secret": True, "required": True},
        {"env": "SHOPIFY_AUTO_TOKEN", "label": "연결 키 (선택)", "secret": True, "required": False},
    ],
    "woocommerce": [
        {"env": "WC_URL", "label": "사이트 주소", "secret": False, "required": True},
        {"env": "WC_KEY", "label": "Consumer Key", "secret": True, "required": True},
        {"env": "WC_SECRET", "label": "Consumer Secret", "secret": True, "required": True},
    ],
}

# 마켓 표시명 — 등록부(`src/markets/registry.py`)에서 읽는다. 연동 칸이 있는 마켓만.
MARKET_LABELS = {m: lbl for m, lbl in _registry.labels().items() if m in MARKET_CRED_FIELDS}

SUPPORTED_MARKETS = list(MARKET_CRED_FIELDS.keys())

# S1 — 화면마다 다른 마켓 코드를 쓰던 것을 여기서 흡수한다.
#   실측: `/seller/markets`는 `11st`, `/markets/connect`는 `elevenst`를 썼고, 같은 마켓인데
#   판정이 갈렸다(11번가 키가 있어도 한쪽은 False). 표준은 **elevenst**, 나머지는 별칭.
#   별칭 표는 등록부(`src/markets/registry.py`) 한 곳에 있다.
MARKET_ALIASES = _registry.aliases()


def canonical_market(market: str) -> str:
    """마켓 코드 표준형. 모르는 코드는 그대로 돌려준다(조용히 바꾸지 않는다)."""
    m = str(market or "").strip().lower()
    return MARKET_ALIASES.get(m, m)


def credential_source(seller_id: str, market: str) -> str:
    """자격이 **어디서** 왔나 — "seller"(내 키) / "server"(서버 설정) / ""(없음).

    화면이 '연결됨'만 보여주면 셀러는 자기가 넣은 건지 서버가 갖고 있는 건지 모른다.
    판정(연결 여부)과 출처는 **다른 질문**이라 따로 답한다.
    """
    market = canonical_market(market)
    fields = MARKET_CRED_FIELDS.get(market) or []
    if not fields:
        return ""
    stored = _load_all(seller_id).get(market) or {}
    required = [f["env"] for f in fields if f.get("required")] or [f["env"] for f in fields]
    if any(str(stored.get(env, "") or "").strip() for env in required):
        return "seller"
    if any(str(os.getenv(env, "") or "").strip() for env in required):
        return "server"
    return ""


SOURCE_LABEL = {"seller": "내 키", "server": "서버 설정", "": "미설정"}


def _safe_seller_id(seller_id: str) -> str:
    sid = re.sub(r"[^A-Za-z0-9_.@-]", "_", str(seller_id or "default")).strip("_") or "default"
    return sid[:128]


def _fernet():
    """Fernet 인스턴스 반환 (암호화 불가 환경이면 None)."""
    try:
        from cryptography.fernet import Fernet
    except Exception:  # pragma: no cover - cryptography 미설치
        return None

    raw = os.getenv("MARKET_CRED_ENC_KEY")
    if raw:
        try:
            return Fernet(raw.encode() if isinstance(raw, str) else raw)
        except Exception:
            logger.warning("MARKET_CRED_ENC_KEY 형식 오류 — SECRET_KEY 파생으로 폴백")

    secret = os.getenv("SECRET_KEY")
    if secret:
        key = base64.urlsafe_b64encode(hashlib.sha256(secret.encode()).digest())
        return Fernet(key)
    return None


def _pg_links():
    """Postgres 이관 백엔드 활성 시 market_links_pg 반환(스키마 1회), 아니면 None(data/ 파일 폴백)."""
    try:
        from src.db import pg as _pgmod
        if _pgmod.pg_enabled():
            _pgmod.init_schema()
            from src.db import market_links_pg as _ml
            return _ml
    except Exception as exc:
        logger.warning("PG 연동정보 백엔드 확인 실패 — data/ 폴백: %s", exc)
    return None


def backend_state() -> Dict[str, Any]:
    """어느 저장소에 쓰고 읽는가 — `{backend, degraded, reason}` (F34-1).

    ## 왜 이걸 따로 묻나

    `pg.pg_enabled()`는 **워커 수명 동안 첫 접속 결과를 캐시한다.** 그래서 접속이 한 번
    삐끗한 워커는 그 뒤로 계속 `data/<seller>.json`에 쓴다 — 그 파일은 Render에서
    **컨테이너와 함께 사라지고, 옆 워커에는 보이지도 않는다.**

    그러면 셀러 화면엔 「저장됨」이 뜨고, 다음 요청(다른 워커)에서 사전검증은 「비어 있음」이
    된다. 오너가 6칸을 넣고 저장했는데 7칸 전부 비었다고 나온 그 모양이다.

    > ★ **운영에서 DATABASE_URL이 있는데 PG로 못 가면, 파일에 쓰는 것은 저장이 아니라 거짓말이다.**
    > (같은 판정을 F30이 이미 이미지 저장소에 적용했다 — 여기만 예외일 이유가 없다.)
    """
    try:
        from src.db import pg as _pgmod
        url = (_pgmod.db_url() or "").strip()
        if not url:
            return {"backend": "file", "degraded": False, "reason": ""}
        if _pgmod.pg_enabled():
            return {"backend": "pg", "degraded": False, "reason": ""}
        return {"backend": "file", "degraded": True,
                "reason": "DB(Postgres)에 연결하지 못했습니다 — 지금 저장하면 "
                          "재시작 때 사라지고 다른 워커에는 보이지 않습니다"}
    except Exception as exc:
        return {"backend": "file", "degraded": True,
                "reason": f"저장소 상태를 확인하지 못했습니다: {type(exc).__name__}"}


def _path(seller_id: str) -> str:
    return os.path.join(_DATA_DIR, f"{_safe_seller_id(seller_id)}.json")


def _load_all(seller_id: str) -> Dict[str, Dict[str, str]]:
    _b = _pg_links()
    if _b is not None:
        return _b.load_all(seller_id)
    return load_all_from_file(seller_id)


def load_all_from_file(seller_id: str) -> Dict[str, Dict[str, str]]:
    """data/<seller>.json에서 직접 로드(복호화) — 이관 스크립트가 PG 활성 시에도 원본을 읽게."""
    _FILE_READ_ERROR.clear()
    path = _path(seller_id)
    if not os.path.exists(path):
        return {}
    try:
        with open(path, "r", encoding="utf-8") as fp:
            blob = json.load(fp)
    except Exception as exc:
        logger.warning("자격증명 로드 실패(%s): %s", path, exc)
        return {}

    if not isinstance(blob, dict):
        return {}
    if blob.get("_enc"):
        fernet = _fernet()
        if not fernet:
            _FILE_READ_ERROR.update({
                "seller": str(seller_id or ""),
                "reason": "암호화된 값인데 복호화 키가 없습니다"
                          "(MARKET_CRED_ENC_KEY 또는 SECRET_KEY 확인)"})
            logger.warning("암호화된 자격증명이나 복호화 키 없음 — 빈 값 반환")
            return {}
        try:
            decrypted = fernet.decrypt(str(blob.get("data", "")).encode()).decode("utf-8")
            data = json.loads(decrypted)
            return data if isinstance(data, dict) else {}
        except Exception as exc:
            _FILE_READ_ERROR.update({"seller": str(seller_id or ""), "reason": f"복호화 실패: {type(exc).__name__}"})
            logger.warning("자격증명 복호화 실패: %s", exc)
            return {}
    data = blob.get("data")
    return data if isinstance(data, dict) else {}


def _save_all(seller_id: str, data: Dict[str, Dict[str, str]]) -> None:
    os.makedirs(_DATA_DIR, exist_ok=True)
    path = _path(seller_id)
    fernet = _fernet()
    if fernet:
        token = fernet.encrypt(json.dumps(data, ensure_ascii=False).encode("utf-8")).decode("utf-8")
        blob = {"_enc": True, "data": token}
    else:
        logger.warning("암호화 키 없음 — 자격증명을 평문으로 저장합니다(개발용). 운영에서는 MARKET_CRED_ENC_KEY를 설정하세요.")
        blob = {"_enc": False, "data": data}
    tmp = f"{path}.tmp"
    with open(tmp, "w", encoding="utf-8") as fp:
        json.dump(blob, fp, ensure_ascii=False)
    os.replace(tmp, path)


# --------------------------------------------------------------------------
# Public API
# --------------------------------------------------------------------------

def get(seller_id: str, market: str) -> Dict[str, str]:
    """셀러의 특정 마켓 자격증명(환경변수 이름→값) 반환."""
    return dict(_load_all(seller_id).get(market, {}))


def saved_links(seller_id: str) -> Dict[str, Dict[str, str]]:
    """셀러가 저장한 전부(마켓 → 값). 저장은 돼 있는데 못 읽은 마켓은 **빈 dict로 남는다** — 없는 것과 구분된다."""
    return {market: dict(values or {}) for market, values in _load_all(seller_id).items()}


def linked_sellers(markets) -> List[str]:
    """이 마켓들을 연동해 둔 셀러 신원 목록 — 영속 저장소에서만(파일 폴백은 개발용이라 빈 목록)."""
    backend = _pg_links()
    return backend.linked_sellers(markets) if backend is not None else []


def _viewer_admin() -> bool:
    """칸의 안쪽 이름 같은 원문을 문장에 실어도 되는 사람인가 — 요청 밖(서버 작업)은 관리자, 판단을 못 하면 싣지 않는다."""
    try:
        from .smartstore_routing import _viewer_is_admin
        return bool(_viewer_is_admin())
    except Exception:                                       # noqa: BLE001
        return False


def _names_for_viewer(bad: List[str]) -> bool:
    """보낸 값이 전부 이 자리에 없는 이름일 때 — 그 안쪽 이름을 문장에 실어도 되는가. 이름은 늘 기록에 남긴다."""
    logger.warning("연결 정보 저장 거절 — 이 자리에 없는 이름: %s", ", ".join(bad)[:300])
    return _viewer_admin()


def _nothing_to_save() -> str:
    """판매자가 읽는 문장 — 안쪽 이름 없이 무엇을 할지만."""
    from .i18n import tr
    return tr("저장할 값이 없어요. 칸에 값을 넣은 뒤 다시 저장해 주세요.")


def unknown_fields(market: str, values: Dict[str, str]) -> List[str]:
    """이 마켓에 **없는 칸 이름** — 조용히 버리지 않고 이름을 돌려준다 (F34-1)."""
    allowed = {f["env"] for f in MARKET_CRED_FIELDS.get(canonical_market(market), [])}
    return sorted(k for k, v in (values or {}).items()
                  if k not in allowed and str(v or "").strip())


#: 마켓에 **그대로 나가는** 셀러 사업 값의 모양 — 저장할 때 본다(틀린 값이 등록 몸통까지 가서 마켓 거절로 돌아오지 않게).
_DIGIT_ONLY_ENVS = ("NAVER_SHIP_ADDRESS_ID", "NAVER_RETURN_ADDRESS_ID")
_DIGITS = re.compile(r"[0-9]{1,15}")
IMPORTER_NAME_MAX = 50
_NOT_PLAIN = re.compile(r"[<>\x00-\x1f\x7f]")


def _check_business_values(seller_id: str, market: str, cleaned: Dict[str, str]) -> None:
    """주소록 번호는 숫자만, 수입자 상호는 짧은 보통 글자만 — 어긋나면 `ValueError`(화면이 그 문장을 그대로 보인다)."""
    from .i18n import tr
    labels = {f["env"]: f["label"] for f in MARKET_CRED_FIELDS.get(market, [])}
    for env in _DIGIT_ONLY_ENVS:
        if env in cleaned and not _DIGITS.fullmatch(cleaned[env]):
            raise ValueError(tr("「{label}」에는 숫자만 넣어 주세요", label=tr(labels.get(env, env))))
    name = cleaned.get("COUPANG_IMPORTER_NAME")
    if name is None:
        return
    label = tr(labels.get("COUPANG_IMPORTER_NAME", ""))
    if len(name) > IMPORTER_NAME_MAX:
        raise ValueError(tr("「{label}」은 {max}자 이내로 넣어 주세요", label=label, max=IMPORTER_NAME_MAX))
    if _NOT_PLAIN.search(name):
        raise ValueError(tr("「{label}」에는 꺾쇠 기호를 넣을 수 없어요", label=label))
    if not seller_is_shared(seller_id):
        from src.uploaders.coupang_uploader import CoupangUploader
        taken = {re.sub(r"\s+", "", str(v)) for v in CoupangUploader._IMPORTER_NAMES.values()} | {"고가네"}
        if re.sub(r"\s+", "", name) in taken:
            raise ValueError(tr("「{label}」에는 사업자등록증에 적힌 내 상호를 넣어 주세요", label=label))


STORE_IDS = {"smartstore": "NAVER_CLIENT_ID", "coupang": "COUPANG_VENDOR_ID"}


def replacement_keys(market, values):
    """Only the new login keys may cross a store boundary, including diagnostics."""
    from .i18n import tr
    if market == "coupang":
        if not all(values.get(k) for k in _COUPANG_KEY_ENVS):
            raise ValueError(tr("새 업체의 Access Key와 Secret Key를 모두 입력해 주세요."))
        return {k: values[k] for k in _COUPANG_KEY_ENVS}
    if not values.get("NAVER_CLIENT_SECRET"):
        raise ValueError(tr("새 가게의 Client Secret을 입력해 주세요."))
    return {k: values[k] for k in ("NAVER_CLIENT_ID", "NAVER_CLIENT_SECRET")}


def save(seller_id: str, market: str, values: Dict[str, str], *,
         expected_client_id=None, replace_store=False) -> Dict[str, str]:
    """알려진 필드만 추려 저장한다. 빈 값은 제외. 저장된 값 반환.

    ## F34-1 — 저장은 **다시 읽힐 때** 저장이다

    오너 실측(2026-09-19): 드로어에 여섯 칸을 넣고 저장했는데, 다음 날 드로어를 다시 여니
    **여섯 칸이 전부 비어 있었다**(유일하게 차 있던 Wing ID는 저장값이 아니라 제안이었다).
    화면은 「저장했어요」라고 했다.

    쓰기가 어디로 갔든 — 사라질 파일이든, 못 읽을 암호문이든, 아무 칸도 안 남은
    빈 병합이든 — **되읽어서 없으면 그건 저장이 아니다.** 그러면 실패라고 말한다.
    (같은 규율을 수집 이력이 STEP 1-0에서 이미 쓴다 — write-then-verify.)
    """
    if market not in MARKET_CRED_FIELDS:
        raise KeyError(market)
    allowed = {f["env"] for f in MARKET_CRED_FIELDS[market]}
    cleaned = {
        env: str(val).strip()
        for env, val in (values or {}).items()
        if env in allowed and str(val).strip()
    }
    from .i18n import tr                                    # 부른 화면이 영어로 등록돼 있을 때만 영어(그 밖엔 이 문장 그대로)
    _check_business_values(seller_id, market, cleaned)
    # 보낸 값이 **전부** 이 마켓에 없는 이름이면, 아무것도 안 하고 「저장됨」이라 하지 않는다.
    if (values or {}) and not cleaned:
        bad = unknown_fields(market, values)
        if bad and not _names_for_viewer(bad):
            raise ValueError(_nothing_to_save())
        raise ValueError(tr("저장할 값이 없습니다 — 이 마켓에 없는 칸: {names}", names=", ".join(bad)) if bad else
                         tr("저장할 값이 없습니다 — 보낸 값이 모두 비어 있습니다"))
    data = _load_all(seller_id)
    # 병합: 입력한 필드만 갱신하고 나머지(예: 비워둔 비밀값)는 기존 값 유지.
    existing = data.get(market) if isinstance(data.get(market), dict) else {}
    pause_sync = None
    snapshot = existing
    own_store = market in STORE_IDS and not seller_is_shared(seller_id)
    if own_store:
        old_id = existing.get(STORE_IDS[market], "")
        if expected_client_id is not None and expected_client_id != old_id:
            raise ValueError(tr("연결된 가게가 바뀌었어요. 새로고침한 뒤 다시 확인해 주세요."))
        new_id = cleaned.get(STORE_IDS[market], old_id)
        if old_id and new_id != old_id:
            if replace_store is not True or expected_client_id != old_id:
                if market == "coupang":
                    raise ValueError(tr("업체를 변경하려면 새로고침한 뒤 새 Vendor ID와 키 두 개를 입력해 주세요."))
                raise ValueError(tr("가게를 변경하려면 새로고침한 뒤 새 Client ID와 Client Secret을 입력해 주세요."))
            cleaned = replacement_keys(market, cleaned)
            # Invalidate the old fetch and auto opt-in together with the credential change.
            from .orders.sync_service import stop_auto

            def pause_sync(cursor=None):
                stop_auto(seller_id, cursor=cursor)

            existing = {}
    merged = {**existing, **cleaned}
    _b = _pg_links()
    if _b is not None and own_store and expected_client_id is not None:
        if not _b.change_if_current(seller_id, market, snapshot, merged, on_update=pause_sync):
            raise ValueError(tr("연결된 가게가 바뀌었어요. 새로고침한 뒤 다시 확인해 주세요."))
        saved = merged
    elif _b is not None:
        saved = _b.save(seller_id, market, merged)     # PG: (user_id,market) upsert(암호문)
    else:
        # F34-1: **폴백 저장은 성공이 아니다.** DATABASE_URL이 있는데 PG로 못 갔다면, 파일에
        #   써 봐야 다음 요청(다른 워커)에선 없다 — 화면엔 「저장됨」, 검증기엔 「비어 있음」.
        _bs = backend_state()
        if _bs.get("degraded"):
            raise RuntimeError(_bs.get("reason") or "자격 저장소에 연결하지 못했습니다")
        if pause_sync:
            pause_sync()
        data[market] = merged
        _save_all(seller_id, data)
        saved = merged
    _verify_saved(seller_id, market, cleaned)
    return saved


def _verify_saved(seller_id: str, market: str, cleaned: Dict[str, str]) -> None:
    """쓴 값을 **되읽는다.** 안 보이면 실패다 — 사유를 문장에 싣고 올린다 (F34-1)."""
    if not cleaned:
        return
    try:
        back = get(seller_id, market)
    except Exception as exc:                 # 되읽기 자체가 터졌다 = 저장 확인 불가
        raise RuntimeError(f"저장 뒤 확인에 실패했습니다: {type(exc).__name__}") from exc
    gone = sorted(env for env, val in cleaned.items() if str(back.get(env, "")) != val)
    if not gone:
        return
    why = read_state(seller_id)
    raise RuntimeError(
        f"저장한 값이 다시 읽히지 않습니다({len(gone)}칸: {', '.join(gone)})"
        + (f" — {why.get('reason')}" if not why.get("ok") else ""))


class StoreChanged(ValueError):
    """A disconnect request belongs to an earlier store connection."""


def delete(seller_id: str, market: str, *, expected_client_id=None) -> bool:
    """셀러의 특정 마켓 자격증명을 삭제한다."""
    _b = _pg_links()
    guarded = market in STORE_IDS and expected_client_id is not None and not seller_is_shared(seller_id)
    if _b is not None and not guarded:
        return _b.delete(seller_id, market)
    if guarded and _b is None:
        backend = backend_state()
        if backend.get("degraded") or backend.get("backend") != "file":
            raise RuntimeError("Credential database unavailable")
    data = _b.load_all(seller_id) if _b is not None else load_all_from_file(seller_id)
    if guarded:
        from .i18n import tr
        snapshot = data.get(market) or {}
        if snapshot.get(STORE_IDS[market], "") != expected_client_id:
            raise StoreChanged(tr("연결된 가게가 바뀌었어요. 새로고침한 뒤 다시 확인해 주세요."))
        if market not in data:
            return False
        from .orders.sync_service import stop_auto

        if _b is not None:
            if not _b.change_if_current(seller_id, market, snapshot, None,
                                        on_update=lambda cur: stop_auto(seller_id, cursor=cur)):
                raise StoreChanged(tr("연결된 가게가 바뀌었어요. 새로고침한 뒤 다시 확인해 주세요."))
            return True
        # File storage has no transaction. Never delete credentials if pausing failed.
        stop_auto(seller_id)
    if market in data:
        del data[market]
        _save_all(seller_id, data)
        return True
    return False


def read_state(seller_id: str = "") -> Dict[str, Any]:
    """저장된 자격을 **읽을 수 있었나**. `{ok, reason}` (F34-1).

    화면·사전검증이 「비어 있음」이라 말하기 전에 **이걸 먼저 묻는다.**
    못 읽은 것을 「없다」고 말하면, 사람은 이미 넣어 둔 값을 또 넣는다(오너가 실제로 그랬다).
    """
    _bs = backend_state()
    if _bs.get("degraded"):
        return {"ok": False, "reason": str(_bs.get("reason") or "저장소 상태 미상")}
    _b = _pg_links()
    if _b is not None:
        try:
            err = _b.last_read_error()
        except Exception:
            err = {}
    else:
        err = dict(_FILE_READ_ERROR)
    if err.get("reason") and _read_error_is_about(err, seller_id):
        return {"ok": False, "reason": str(err["reason"])}
    return {"ok": True, "reason": ""}


def _read_error_is_about(err: Dict[str, Any], seller_id: str = "") -> bool:
    """남아 있는 읽기 실패가 **지금 묻는 사람의 저장값**을 읽다 난 것인가.

    읽기 실패는 프로세스에 하나만 남는다(마지막으로 읽은 사람 것). 그걸 누가 묻든 그대로 돌려주면,
    다른 셀러의 값이 안 읽힌 뒤에 묻는 모든 사람이 — 저장한 적이 없는 사람까지 — 「저장한 값을 읽지 못했어요」를 본다.
    누구 것인지 적혀 있지 않은 실패는 예전 그대로 「못 읽었다」로 둔다(모르면 없다고 말하지 않는다).
    """
    if "seller" not in err:
        return True
    who = {str(seller_id or ""), str(_ENV_SELLER.get() or "")}
    try:
        who.add(str(_session_identity() or ""))
    except Exception:                                            # noqa: BLE001
        pass
    for sid in [s for s in who if s]:
        who.add(_shared_owner_for(sid))                          # 공유 사용자는 오너 저장값을 읽는다
    norm = lambda x: "" if str(x or "") == "default" else str(x or "")   # 이름 없는 사용자의 저장값은 "default" 자리다
    return norm(err.get("seller")) in {norm(w) for w in who}


# ── X0(오너 2026-10-04): 쿠팡 **계정별** 배송 프로필 ─────────────────────────────────────────────
#   한 셀러(오너)가 쿠팡 계정을 여럿(고가네 A01381223 · 우주대행 A01504840) 갖는다. 고가네 배송 프로필은
#   예전부터 `coupang` 자리에 있다 — 같은 저장소에 **계정 키**를 붙여 우주대행은 `coupang@woojoo`.
#   API 키는 여기 담지 않는다(서버 환경변수 · W0 규칙). 출고지·반품지·Wing ID·인보이스만.
COUPANG_ACCOUNT_PREFIX = {"gogane": "COUPANG_GOGANE", "woojoo": "COUPANG_WOOJOO"}
_COUPANG_KEY_ENVS = ("COUPANG_ACCESS_KEY", "COUPANG_SECRET_KEY", "COUPANG_VENDOR_ID")
COUPANG_SHIPPING_ENVS = tuple(f["env"] for f in MARKET_CRED_FIELDS["coupang"]
                              if f["env"] not in _COUPANG_KEY_ENVS and not f.get("seller_only"))


def account_profile_key(account: str) -> str:
    acct = str(account or "").strip().lower()
    return "coupang" if acct in ("", "gogane") else f"coupang@{acct}"


def account_profile(seller_id: str, account: str) -> Dict[str, str]:
    """그 계정의 **저장된** 배송 프로필(무접두 이름 → 값). 키 칸은 빼고 준다."""
    raw = _load_all(seller_id).get(account_profile_key(account)) or {}
    return {k: str(v) for k, v in raw.items() if k in COUPANG_SHIPPING_ENVS and str(v or "").strip()}


def save_account_profile(seller_id: str, account: str, values: Dict[str, str]) -> Dict[str, str]:
    """계정 배송 프로필 저장 — 배송 칸 이름만 받고, 되읽어서 확인한다(F34-1과 같은 규율)."""
    acct = str(account or "").strip().lower()
    if acct not in COUPANG_ACCOUNT_PREFIX:
        raise KeyError(acct)
    cleaned = {k: str(v).strip() for k, v in (values or {}).items()
               if k in COUPANG_SHIPPING_ENVS and str(v or "").strip()}
    if not cleaned:
        bad = sorted(k for k, v in (values or {}).items() if k not in COUPANG_SHIPPING_ENVS and str(v or "").strip())
        from .i18n import tr
        if bad and not _names_for_viewer(bad):
            raise ValueError(_nothing_to_save())
        raise ValueError(tr("저장할 값이 없습니다 — 배송 칸이 아닌 이름: {names}", names=", ".join(bad)) if bad else
                         tr("저장할 값이 없습니다"))
    key = account_profile_key(acct)
    data = _load_all(seller_id)
    merged = {**(data.get(key) if isinstance(data.get(key), dict) else {}), **cleaned}
    _b = _pg_links()
    if _b is not None:
        _b.save(seller_id, key, merged)
    else:
        _bs = backend_state()
        if _bs.get("degraded"):
            raise RuntimeError(_bs.get("reason") or "자격 저장소에 연결하지 못했습니다")
        data[key] = merged
        _save_all(seller_id, data)
    _verify_saved(seller_id, key, cleaned)
    return account_profile(seller_id, acct)


# ── 자동 등록이 안 되는 마켓의 **비밀이 아닌** 칸(등록부 `public_fields`) ────────────────────────────
#   키·비밀번호가 아니다(판매자 ID 같은 값). 저장해도 그 마켓은 「연결됨」이 아니다 — `is_connected`·`all_status`에 들어가지 않는다.
HAND_FIELD_MAX = 100
#: 이 머리로 시작하는 저장 줄은 **연결이 아니다** — 연결 수를 세는 곳(`public_site.stats`)이 이 머리를 보고 뺀다.
HAND_KEY_PREFIX = _registry.HAND_KEY_PREFIX


def hand_fields_key(market: str) -> str:
    return f"{HAND_KEY_PREFIX}{str(market or '').strip().lower()}"


def _hand_field_names(market: str) -> List[str]:
    entry = _registry.hand_market(market)
    return [name for name, _label in (entry.public_fields if entry is not None else ())]


def hand_fields(seller_id: str, market: str) -> Dict[str, str]:
    """그 마켓에 저장한 비밀 아닌 값(등록부에 적힌 이름만)."""
    names = _hand_field_names(market)
    raw = _load_all(seller_id).get(hand_fields_key(market)) or {} if names else {}
    return {k: str(v) for k, v in raw.items() if k in names and str(v or "").strip()}


def save_hand_fields(seller_id: str, market: str, values: Dict[str, str]) -> Dict[str, str]:
    """등록부에 적힌 칸만 받고, 되읽어서 확인한다(F34-1과 같은 규율). 빈 칸은 그 값을 지운다."""
    names = _hand_field_names(market)
    if not names:
        raise KeyError(market)
    from .i18n import tr
    sent = {k: str(v or "").strip() for k, v in (values or {}).items() if k in names}
    for v in sent.values():
        if len(v) > HAND_FIELD_MAX or _NOT_PLAIN.search(v):
            raise ValueError(tr("글자·숫자만 {max}자까지 넣을 수 있어요.", max=HAND_FIELD_MAX))
    key = hand_fields_key(market)
    data = _load_all(seller_id)
    merged = {**(data.get(key) if isinstance(data.get(key), dict) else {}), **sent}
    merged = {k: v for k, v in merged.items() if v}
    _b = _pg_links()
    if _b is not None:
        _b.save(seller_id, key, merged)
    else:
        _bs = backend_state()
        if _bs.get("degraded"):
            raise RuntimeError(_bs.get("reason") or "자격 저장소에 연결하지 못했습니다")
        data[key] = merged
        _save_all(seller_id, data)
    if hand_fields(seller_id, market) != merged:
        raise RuntimeError(tr("저장한 값을 다시 읽지 못했어요. 잠시 뒤 다시 시도해 주세요."))
    return merged


def account_env(seller_id: str, account: str) -> Dict[str, str]:
    """저장된 계정 프로필을 **그 계정 접두 이름**으로 — 업로더가 env보다 먼저 보게 주입한다(DB 우선)."""
    pfx = COUPANG_ACCOUNT_PREFIX.get(str(account or "").strip().lower())
    if not pfx:
        return {}
    return {f"{pfx}_{k[len('COUPANG_'):]}": v for k, v in account_profile(seller_id, account).items()}


def credential_env(seller_id: str, market: str) -> Dict[str, str]:
    """주입용 환경변수 dict (셀러 저장값만). 없으면 빈 dict.
    X0: `coupang:<계정>`이면 그 계정의 저장 배송 프로필을 계정 접두 이름으로."""
    m = str(market or "")
    if m.startswith("coupang:"):
        return account_env(seller_id, m.partition(":")[2])
    return get(seller_id, market)


def all_credential_env(seller_id: str) -> Dict[str, str]:
    """셀러가 저장한 모든 마켓 자격증명을 하나로 합친 env dict.

    마켓별 env 이름은 서로 겹치지 않으므로 단순 병합으로 안전하다.
    진단/현황 화면이 셀러 저장 키를 반영하도록 주입할 때 사용.
    """
    merged: Dict[str, str] = {}
    for market_values in _load_all(seller_id).values():
        if isinstance(market_values, dict):
            merged.update({k: v for k, v in market_values.items() if v})
    return merged


# ── Z6(2026-10-06): 오너 서버 자격(전역 환경변수)은 **공유 사용자만** 쓴다 ──────────────────────────
#   L1(#837) 이후 누구나 가입한다. 예전 폴백(「셀러 저장값이 없으면 전역 환경변수」)이면 갓 가입한 남이
#   `{"markets": ["shopify"]}` 한 줄로 **오너 상점에 등록**했고, 연결 뱃지도 오너 키로 「연결됨」이었다.
#   공유 = 관리자 또는 `FAMILY_EMAILS`(`market_pick.session_is_shared`). 그 밖의 사람은 자기 저장값만.
#
#   격리는 **그 요청의 스레드(컨텍스트) 안에서만** 오너의 마켓 환경변수를 가린다. os.environ 자체를
#   지우면 같은 순간 오너의 다른 요청·크론이 키를 잃고, 동시 요청끼리 복원이 꼬이면 오너 키가 영영
#   사라진다. 그래서 os.environ에 컨텍스트별 겹(overlay)을 씌운다 — 업로더가 os.getenv로 읽는 그대로.
#   접두는 등록부(`src/markets/registry.py`)에서 읽는다 — 마켓 줄을 적으면 그 마켓 이름도 함께 가려진다.
MARKET_ENV_PREFIXES = _registry.env_prefixes()
# 마켓 등록 자격이 아닌 같은 접두 이름(네이버 검색·검색광고 키 = 소싱 화면용, 등록과 무관).
_MARKET_ENV_KEEP = ("NAVER_SEARCH_", "NAVER_SEARCHAD_")


# ── 격리 중에도 **보이는** 서버 설정(허용 목록) ─────────────────────────────────────────────────
#   격리는 마켓 접두 이름을 통째로 가린다. 그런데 그 접두엔 자격이 아닌 **서버 배선**도 있다 — 고정 IP 릴레이 주소,
#   API 주소·버전, 대기 시간, 기능 스위치. 이게 가려지면 남의 셀러 요청은 오너가 검증한 길(릴레이 경유·검증된 스위치)이
#   아니라 코드 기본값으로 나간다. 그래서 **이름을 하나씩** 적어 연다. 여기 없는 마켓 접두 이름은 전부 가려진 그대로다.
#   올리는 기준(셋 다): ① 마켓 자격·오너 신원(키·상점·업체코드·계정 접두)이 아니다 ② 셀러마다 달라야 하는 사업 값
#   (주소·전화·상호·택배사·가격·통화)이 아니다 ③ 「마켓 연결」 칸이 아니다(셀러가 자기 값을 넣는 이름은 겹에서만 읽는다).
#   일부러 **안 올린** 것: 택배사·배송 방식(`COUPANG_DELIVERY_*`·`NAVER_DELIVERY_COMPANY` — 코드 기본값이 검증값),
#   표시 할인율·마진·수수료(`COUPANG_LIST_MARKUP`·`*_MARGIN_ADJUST`·`SHOPIFY_FEE_RATE`·`SHOPEE_FEE_PCT`),
#   오너 상점 속성(`SHOPIFY_*_CURRENCY`·`SHOPIFY_SHOP_LOCALE`·`SHOPIFY_LOCATION_ID`·`NAVER_STORE_SLUG`),
#   오너 파이프 자료(`COUPANG_BLACKLIST85*`), 주문 폴링 스위치(`NAVER_ORDER_POLL` — 주문 동기화는 오너 전용).
#   `SMARTSTORE_LIVE_PROBE` 도 넣지 않는다 — 꺼져 있을 때 나가는 문구에 변수 이름이 들어 있어 셀러 화면에 그대로 뜬다.
SERVER_SETTING_ENVS: Dict[str, str] = {
    # 고정 IP 릴레이 — 네이버는 앱에 등록된 IP에서 온 요청만 받는다. 공통 릴레이(`MARKET_API_RELAY_*`)는 마켓 접두가 아니라 원래 보인다.
    "NAVER_API_RELAY_URL": "네이버 전용 고정 IP 릴레이 주소 — 가려지면 남의 셀러의 네이버 호출만 「릴레이 설정 없음」으로 멈춘다(배포) · 직결로 샌다(그 밖)",
    "NAVER_API_RELAY_KEY": "그 릴레이의 공유 키(서버가 릴레이 봉투 헤더에만 싣는다 · 화면·응답에 싣지 않는다)",
    # API 주소·버전
    "NAVER_COMMERCE_API_BASE": "네이버 커머스 API 주소",
    "COUPANG_IMAGE_CDN_BASE": "쿠팡 이미지 CDN 주소",
    "SHOPIFY_API_VERSION": "Shopify Admin API 버전(오너가 검증한 버전으로 부른다)",
    "SHOPIFY_ADMIN_API_VERSION": "Shopify Admin API 버전의 옛 이름",
    "WOO_API_VERSION": "WooCommerce REST API 버전",
    "WOO_USER_AGENT": "WooCommerce 호출 User-Agent(호스팅 방화벽 406 회피)",
    # 대기 시간·재시도·캐시·상한
    "SHOPIFY_TIMEOUT_SEC": "Shopify 호출 대기 시간",
    "SHOPIFY_RETRY_MAX": "Shopify 재시도 횟수",
    "COUPANG_META_CACHE_SEC": "쿠팡 카테고리 메타 캐시 수명(모듈 상수 — 누가 먼저 불러도 같은 값이어야 한다)",
    "NAVER_CDN_CACHE_DAYS": "네이버 CDN 올린 이미지 캐시 수명",
    "COUPANG_IMAGE_CHECK_CONCURRENCY": "쿠팡 이미지 글자 검사 동시 실행 수(서버 메모리 보호)",
    "COUPANG_REFRESH_DAILY_ITEMS": "쿠팡 상세 갱신 하루 상한",
    "NAVER_OPTION_COMBO_LIMIT": "네이버 조합형 옵션 상한(마켓 규칙)",
    # 기능 스위치·검증된 문구(오너가 실측으로 맞춘 등록 모양)
    "COUPANG_ORIGIN_FALLBACK": "쿠팡 원산지 미확인 때 쓰는 문구(쿠팡이 받는 문구로 맞춰 둔 값)",
    "COUPANG_CERT_NONE_TEXT": "쿠팡 KC 비대상 표준 문구",
    "COUPANG_OVERSEAS_PURCHASED": "쿠팡 해외구매대행 표기 기본 스위치",
    "COUPANG_BRAND_GENERIC": "쿠팡 브랜드 없는 상품 규칙 스위치",
    "COUPANG_BRAND_TABLE": "쿠팡 브랜드 표 파일 경로",
    "COUPANG_IMAGE_SCREEN": "쿠팡 이미지 규격 사전 검사 스위치",
    "COUPANG_IMAGE_CHECK": "쿠팡 이미지 글자 검사 스위치",
    "COUPANG_TEXT_MINOR_AREA": "쿠팡 이미지 글자 검사 기준(면적)",
    "COUPANG_TEXT_MINOR_CONF": "쿠팡 이미지 글자 검사 기준(신뢰도)",
    "COUPANG_DETAIL_IMAGES": "쿠팡 상세 이미지 블록 스위치",
    "COUPANG_DETAIL_IMAGE_CONTENTS_TYPE": "쿠팡 상세 이미지 블록 형식",
    "NAVER_IMAGE_UPLOAD": "네이버 CDN 이미지 올리기 스위치",
    "NAVER_CATEGORY_AUTO_MIN": "네이버 카테고리 자동 선택 기준",
    "NAVER_CATEGORY_SOLE_MIN": "네이버 카테고리 자동 선택 기준(단독 후보)",
    "NAVER_CATEGORY_AUTO_MARGIN": "네이버 카테고리 자동 선택 기준(격차)",
    "NAVER_TEMPLATE_EXAMPLE_TOKENS": "네이버 템플릿 예시값 유출 검사에 더할 낱말",
    "ELEVENST_SELL_METHOD": "11번가 판매 방식 코드",
    "WC_REGISTER_STATUS": "WooCommerce 등록 상태(초안/공개) 스위치",
}
#: 허용 목록 가운데 **값이 비밀인** 이름 — 서버 코드만 읽는다. 화면·API 응답·로그·오류 문장 어디에도 값을 싣지 않는다(테스트가 지킨다).
SERVER_ONLY_SECRET_ENVS = frozenset({"NAVER_API_RELAY_KEY"})

_ENV_OVERLAY: "contextvars.ContextVar[Optional[Dict[str, Optional[str]]]]" = contextvars.ContextVar(
    "kgp_market_env_overlay", default=None)

#: 격리 안(공유 사용자가 아닌 셀러의 요청·작업)에서 여는 연결은 공개 인터넷 주소로만 — 마켓 연결의 사이트 주소는 셀러가 적는다.
safe_fetch.also_when(lambda: _ENV_OVERLAY.get() is not None)


#: 지금 컨텍스트가 **누구의 일**인가(`seller_market_env`·`job_market_env`가 적는다) — 셀러별 설정(A/S 전화·고시 기본값)을
#:   읽는 쪽이 세션이 아니라 잡 주인으로 범위를 고르게 한다. 요청 밖 잡에는 세션이 없다.
_ENV_SELLER: "contextvars.ContextVar[Optional[str]]" = contextvars.ContextVar("kgp_market_env_seller", default=None)


@contextmanager
def _working_for(seller_id: str):
    token = _ENV_SELLER.set(str(seller_id or ""))
    try:
        yield
    finally:
        _ENV_SELLER.reset(token)


def env_seller() -> str:
    """이 컨텍스트가 **공유가 아닌** 셀러의 일이면 그 셀러 id, 아니면 ""(오너·가족·서버 자신·컨텍스트 없음 — 예전 그대로)."""
    sid = str(_ENV_SELLER.get() or "")
    return sid if sid and not seller_is_shared(sid) else ""


def _is_market_env(name: str) -> bool:
    """격리 겹이 가리는 이름인가 — 마켓 접두이고, 소싱용 검색 키도 서버 설정 허용 목록도 아닌 이름."""
    return (isinstance(name, str) and name.startswith(MARKET_ENV_PREFIXES) and not name.startswith(_MARKET_ENV_KEEP)
            and name not in SERVER_SETTING_ENVS)


class _OverlayEnviron(getattr(os, "_Environ", type(os.environ))):   # 모듈 재로드에도 겹이 겹겹이 쌓이지 않게 원형 기준
    """격리 중인 컨텍스트에선 마켓 이름을 겹에서만 읽고 쓴다(겹에 없으면 「없음」). 그 밖엔 원래 os.environ."""

    def __getitem__(self, key):
        ov = _ENV_OVERLAY.get()
        if ov is not None and _is_market_env(key):
            val = ov.get(key)
            if val is None:
                raise KeyError(key)
            return val
        return super().__getitem__(key)

    def __setitem__(self, key, value):
        ov = _ENV_OVERLAY.get()
        if ov is not None and _is_market_env(key):
            ov[key] = value                 # 남의 토큰이 오너의 전역 환경변수로 새지 않게
            return
        super().__setitem__(key, value)

    def __delitem__(self, key):
        ov = _ENV_OVERLAY.get()
        if ov is not None and _is_market_env(key):
            if ov.get(key) is None:
                raise KeyError(key)
            ov[key] = None
            return
        super().__delitem__(key)

    def __iter__(self):
        ov = _ENV_OVERLAY.get()
        if ov is None:
            yield from super().__iter__()
            return
        for k in list(super().__iter__()):
            if not _is_market_env(k):
                yield k
        for k, v in list(ov.items()):
            if v is not None:
                yield k

    def __len__(self):
        if _ENV_OVERLAY.get() is None:
            return super().__len__()
        return sum(1 for _ in self.__iter__())


def _install_env_overlay() -> None:
    if not isinstance(os.environ, _OverlayEnviron):
        try:
            os.environ.__class__ = _OverlayEnviron
        except TypeError as exc:     # pragma: no cover - 지원 안 되는 파이썬이면 격리는 판정 쪽 게이트만
            logger.error("마켓 환경변수 격리 겹 설치 실패: %s", exc)


_install_env_overlay()


_SHARED_TTL = 60.0
_shared_cache: Dict[tuple, tuple] = {}               # (sid, 목록 env) → (ts, reason) — 요청마다 정체성 표를 다시 읽지 않게(상한 500)


def seller_shared_reason(seller_id) -> str:
    """Y15 P0-2(오너 2026-10-23 「fail-closed」): 이 **잡 주인**이 오너 서버 자격을 써도 되는 사람인가 — 이유 한 단어, 아니면 "".

    판정 기준은 **user_id(정체성)뿐** — 세션 role·`ADMIN_EMAILS`는 보지 않는다(세션이 admin이어도 목록에 없으면 아니다).
    - `server` — 잡 주인이 없다(크론·부팅·오너 풀 `user_id` 빈 행·인증 꺼진 개발 `default`)
    - `owner` — 정본 오너 user_id · `ADMIN_USER_IDS` — 그 목록 · `FAMILY_EMAILS` — 그 사람의 로그인 이메일(정체성 표) 중 하나
    판정이 깨지면 "" (닫는다)."""
    sid = str(seller_id or "").strip()
    if not sid or sid == "default":
        return "server"
    try:
        from flask import has_request_context, session
        _sm = str(session.get("user_email") or "") if has_request_context() and str(session.get("user_id") or "") == sid else ""
    except Exception:                                          # noqa: BLE001
        _sm = ""
    ck = (sid, _sm, os.getenv("ADMIN_USER_IDS", ""), os.getenv("FAMILY_EMAILS", ""))  # 목록이 바뀌면 바로 다시 잰다
    hit = _shared_cache.get(ck)
    if hit and time.time() - hit[0] < _SHARED_TTL:
        return hit[1]
    reason = ""
    try:
        from src.auth.identity import OWNER_USER_ID
        from src.auth.admin_resolver import admin_user_ids
        from .market_pick import family_emails
        if OWNER_USER_ID and sid == OWNER_USER_ID:
            reason = "owner"
        elif sid.lower() in admin_user_ids():
            reason = "ADMIN_USER_IDS"
        else:
            fam = set(family_emails())
            mails = {sid.lower()} if "@" in sid else set()
            try:                                               # 그 사람 본인의 로그인 세션이면 그 로그인 이메일도(정체성 — role은 안 본다)
                from flask import has_request_context, session
                if has_request_context() and str(session.get("user_id") or "") == sid:
                    mails |= {str(session.get(k) or "").strip().lower() for k in ("user_email", "email")}
            except Exception:                                  # noqa: BLE001
                pass
            if fam:
                try:
                    from src.db import user_identities_pg
                    mails |= {str(m).strip().lower() for m in user_identities_pg.emails_for(sid)}
                except Exception as exc:                       # noqa: BLE001 — 표를 못 읽으면 아는 것만으로(닫는 쪽)
                    logger.debug("[공유 판정] 정체성 표 조회 실패: %s", exc)
            hit = sorted(mails & fam)
            if hit:                                            # 가족 주소는 **확인된 주소일 때만** — 가입 양식에 적기만 한 주소는 아니다
                from src.auth.email_proof import email_proven
                if any(email_proven(m) for m in hit):
                    reason = "FAMILY_EMAILS"
    except Exception as exc:                                   # noqa: BLE001
        logger.warning("[공유 판정] 실패 — 닫음: %s", exc)
        return ""
    if len(_shared_cache) >= 500:
        _shared_cache.clear()
    _shared_cache[ck] = (time.time(), reason)
    return reason


def seller_is_shared(seller_id) -> bool:
    return bool(seller_shared_reason(seller_id))


def _session_identity() -> str:
    """요청 세션의 정본 신원(user_id, 없으면 이메일) — 요청 밖이면 None."""
    from flask import has_request_context, request, session
    if not has_request_context():
        return None
    bearer = str(request.environ.get("kgp.bearer_uid") or "")   # 개인 토큰으로 확인된 요청(공유 확장) — 그 토큰 주인이 신원이다
    if bearer:
        return bearer
    return str(session.get("user_id") or session.get("user_email") or session.get("email") or "")


#: 로그인 게이트(`views.console_login_gate`)를 지나는 블루프린트 — 셀러 콘솔과 `/seller/listing/*`.
_CONSOLE_BLUEPRINTS = ("seller_console", "ai_listing")


def _console_gate_would_block() -> bool:
    """신원 없는 이 요청을 로그인 게이트가 막는 자리인가 — 인증 ON 콘솔이고, 로그인 없이 여는 입구 표에 없는 곳."""
    if not _console_request_without_login():
        return False
    try:
        from flask import request
        from . import views
        ep = request.endpoint or ""
        return ep not in views.CONSOLE_PUBLIC_ENDPOINTS and ep not in views.CONSOLE_SELF_AUTH_ENDPOINTS
    except Exception:                                          # noqa: BLE001 — 못 가리면 닫는다
        return True


def _console_request_without_login() -> bool:
    """로그인을 강제하는 셀러 콘솔(`/seller/*`, 인증 ON) 요청인가 — 신원 없는 요청이 여기까지 오면 게이트가 뚫린 것이다.

    `/cron/*` 같은 서버 내부 요청·인증 꺼진 개발은 False(예전 그대로). 판정이 깨지면 닫는다.
    콘솔인지는 **블루프린트**로 가른다(`/seller` 처럼 끝 빗금 없는 주소도 콘솔이다) — 주소 앞부분은 라우트를 못 찾은 요청용 겹."""
    from flask import request
    path = str(request.path or "")
    if (request.blueprint or "") not in _CONSOLE_BLUEPRINTS and path != "/seller" and not path.startswith("/seller/"):
        return False
    try:
        from . import views
        return bool(views._AUTH_ENABLED)
    except Exception:                                          # noqa: BLE001
        return True


def fallback_reason() -> str:
    """`env_fallback_allowed()`가 고른 갈래(값 없음) — 사전검증 잡 기록 `shared_reason`용.

    `overlay`(격리 중 → 아니오) · `no_request`(요청 밖 = 서버 자신 → 예) · `no_identity`(신원 없는 요청 → 예) ·
    `console_anonymous`(인증 ON 콘솔인데 신원 없음 → 아니오) · `shared:<이유>`(→ 예) · `not_shared`(→ 아니오) · `error`(→ 아니오)."""
    if _ENV_OVERLAY.get() is not None:
        return "overlay"
    try:
        ident = _session_identity()
        if ident is None:
            return "no_request"
        if not ident:
            return "console_anonymous" if _console_request_without_login() else "no_identity"
        why = seller_shared_reason(ident)
        return f"shared:{why}" if why else "not_shared"
    except Exception:                                          # noqa: BLE001
        return "error"


def env_fallback_allowed() -> bool:
    """오너 서버 자격(전역 환경변수)으로 폴백해도 되는가 — Z6 · Y15 P0-2.

    - 격리 컨텍스트 안: 아니오.
    - 요청 밖(크론·부팅·스크립트 = 오너 서버 자신): 예 — 남의 상품을 다루는 잡은 `job_market_env`로 감싼다.
    - 로그인한 사람의 요청: 그 **user_id**가 공유 목록(`seller_shared_reason`)에 있을 때만 예 — 세션 role은 안 본다.
    - 로그인 신원이 없는 요청(`/cron/*` 등 서버 내부 · 인증 꺼진 개발): 예.
    - 인증 ON인 셀러 콘솔(`/seller/*`)에 신원 없이 온 요청: 아니오 — 로그인 게이트가 먼저 막지만, 뚫려도 오너 자격은 닫는다.
    """
    r = fallback_reason()
    if r in ("no_request", "no_identity") or r.startswith("shared:"):
        return True
    if r == "error":
        logger.warning("공유 사용자 판정 실패 — 오너 자격 폴백 거부")
    return False


def isolation_active() -> bool:
    """지금 컨텍스트가 셀러 자격 격리 중인가(오너 전역 마켓 환경변수가 가려진 상태)."""
    return _ENV_OVERLAY.get() is not None


@contextmanager
def isolated_market_env(values: Optional[Dict[str, str]] = None):
    """이 컨텍스트 안에선 마켓 환경변수가 `values`(셀러 자기 값)뿐이다. 오너 전역 값은 안 보인다."""
    outer = _ENV_OVERLAY.get()
    layer: Dict[str, Optional[str]] = dict(outer or {})
    layer.update({k: str(v) for k, v in (values or {}).items() if v and _is_market_env(k)})
    token = _ENV_OVERLAY.set(layer)
    try:
        yield
    finally:
        _ENV_OVERLAY.reset(token)


# Y15 P0-3: 셀러 저장 칸 이름 → 서버 전역에서 읽을 이름. 스마트스토어 칸은 `NAVER_CLIENT_*`인데 서버의 그 이름은 **로그인** OAuth 값이다.
_GLOBAL_ENV_NAME = {"NAVER_CLIENT_ID": "NAVER_COMMERCE_CLIENT_ID", "NAVER_CLIENT_SECRET": "NAVER_COMMERCE_CLIENT_SECRET"}


def _global_env(env: str) -> str:
    return os.getenv(_GLOBAL_ENV_NAME.get(env, env), "")


def _market_ok(stored: Dict[str, str], market: str, allow_env: Optional[bool] = None) -> bool:
    fields = MARKET_CRED_FIELDS.get(market)
    if not fields:
        return False
    if allow_env is None:
        allow_env = env_fallback_allowed()
    for field in fields:
        if not field.get("required"):
            continue
        if not ((stored or {}).get(field["env"]) or (allow_env and _global_env(field["env"]))):
            return False
    return True


def is_connected(seller_id: str, market: str) -> bool:
    """필수 필드가 셀러 저장값(공유 사용자는 + 전역 환경변수)으로 모두 채워졌는지.

    ★ S1 — **연결 판정의 단일 소스**. 다른 화면이 자기 판정을 따로 만들지 않는다
    (계약 `test_s1_single_connection_judge`가 판정기 2개 존재를 금지한다).
    Z6: 전역 환경변수 폴백은 `env_fallback_allowed()`(공유 사용자)일 때만.
    """
    market = canonical_market(market)
    if market not in MARKET_CRED_FIELDS:
        return False
    return _market_ok(get(seller_id, market), market)


def connected_markets(seller_id: str, markets) -> Dict[str, bool]:
    """v51 STEP2: 여러 마켓의 연결 여부를 **_load_all 1회**로 판정(드로어의 5회 왕복 → 1회).

    is_connected를 마켓마다 부르면 _load_all(=PG 쿼리)이 N번 → 대륙 간 RTT가 N배. 한 번 읽어 메모리에서 판정.
    """
    alld = _load_all(seller_id)
    allow_env = env_fallback_allowed()
    return {m: _market_ok(alld.get(m, {}), m, allow_env) for m in markets}


def _mask(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 4:
        return "••••"
    return value[:2] + "••••" + value[-2:]


def _suggest_value(env: str) -> str:
    """빈 칸에 미리 채워 줄 값 — **아는 것만**. 모르면 빈 문자열(추측 0).

    F29: 오너가 채워야 할 칸을 줄이는 게 목적이다. 다만 **이 서버의 자격이 오너 계정일 때만**
    제안한다 — 모르는 업체코드면 아무것도 제안하지 않는다(남의 Wing 아이디를 남의 칸에
    채우지 않는다).

    F32-3 실측: 처음엔 `resolve_upload_account()`로 물었는데, 그건 「**어느 이름으로 읽나**」다.
    오너 Render엔 접두와 무접두가 **둘 다** 있어 그 답이 `""`였고, 제안이 통째로 사라졌다.
    물어야 할 것은 「이 자격이 **누구 것인가**」 — `business_account()`가 그 질문이다
    (무접두여도 업체코드로 사업체를 안다).
    """
    if env != "COUPANG_VENDOR_USER_ID":
        return ""
    try:
        from src.seller_console.market_cred_view import WING_USER_IDS, business_account
        return WING_USER_IDS.get(business_account(), "")
    except Exception:
        return ""


def status(seller_id: str, market: str) -> Dict[str, Any]:
    """화면 표시용 상태 (마스킹된 값 포함, 비밀값 노출 금지)."""
    stored = get(seller_id, market)
    allow_env = env_fallback_allowed()     # Z6: 남에게 오너 서버 값(상점 도메인·업체코드·반품지 주소)을 보이지 않는다
    fields = []
    for field in MARKET_CRED_FIELDS.get(market, []):
        if field.get("seller_only") and allow_env:   # 오너·공유에겐 없는 칸(서버 쪽 값이 예전 그대로 쓰인다)
            continue
        env = field["env"]
        stored_val = stored.get(env, "")
        global_val = _global_env(env) if allow_env else ""
        has_value = bool(stored_val or global_val)
        display = ""
        if stored_val:
            display = _mask(stored_val) if field.get("secret") else stored_val
        elif global_val:
            display = "(고가브릿지에 저장된 값)" if field.get("secret") else global_val
        fields.append({
            "env": env,
            "label": field["label"],
            "secret": field.get("secret", False),
            "required": field.get("required", False),
            "has_value": has_value,
            "from_global": bool(global_val and not stored_val),
            "display": display,
            "help": field.get("help", ""),
            "section": field.get("section", ""),
            # F29: 아는 값은 **미리 채워 둔다**(비어 있는 칸에 한해). 사람이 고칠 수 있고,
            #   고친 값을 상수가 덮지 않는다. 비밀값엔 절대 제안을 붙이지 않는다.
            "suggest": ("" if (has_value or field.get("secret") or not allow_env)
                        else _suggest_value(env)),
        })
    return {
        "market": market,
        "label": MARKET_LABELS.get(market, market),
        "connected": _market_ok(stored, market, allow_env) if market in MARKET_CRED_FIELDS else False,
        "has_seller_credentials": bool(stored),
        "fields": fields,
    }


def all_status(seller_id: str) -> List[Dict[str, Any]]:
    return [status(seller_id, m) for m in SUPPORTED_MARKETS]


@contextmanager
def temp_env(updates: Dict[str, Optional[str]]):
    """주어진 환경변수를 일시 주입하고 종료 시 원복한다 (빈 값/None은 건너뜀)."""
    applied = {k: v for k, v in (updates or {}).items() if v}
    original = {name: os.environ.get(name) for name in applied}
    try:
        for name, value in applied.items():
            os.environ[name] = value
        yield
    finally:
        for name, value in original.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def _shared_owner_for(seller_id: str) -> str:
    """이 잡 주인이 **공유 사용자**(오너 외 — 두 번째 로그인·가족)일 때만 오너 계정 id. 그 밖은 "".
    Y15 P0-2: 세션이 아니라 잡 주인 user_id로 판정한다(`seller_shared_reason`) — 크론·일반 가입자는 오너 저장값을 쓰지 않는다."""
    try:
        sid = str(seller_id or "")
        from src.auth.identity import OWNER_USER_ID
        if not sid or not OWNER_USER_ID or sid == OWNER_USER_ID:
            return ""
        return OWNER_USER_ID if seller_shared_reason(sid) not in ("", "server") else ""
    except Exception:                                            # noqa: BLE001
        return ""


def _commerce_aliases(values: Dict[str, str]) -> Dict[str, str]:
    """Y15 P0-3: 셀러가 「마켓 연결」에 넣은 스마트스토어 키(`NAVER_CLIENT_*` 칸)는 **커머스 이름**(`NAVER_COMMERCE_CLIENT_*`)으로도 싣는다.
    접미 없는 스토어는 커머스 이름만 읽는다 — 서버의 `NAVER_CLIENT_*`는 네이버 **로그인** OAuth 값이라 커머스 서명에 쓰면 bcrypt 오류만 난다."""
    out = dict(values or {})
    for a, b in (("NAVER_CLIENT_ID", "NAVER_COMMERCE_CLIENT_ID"), ("NAVER_CLIENT_SECRET", "NAVER_COMMERCE_CLIENT_SECRET")):
        if out.get(a) and not out.get(b):
            out[b] = out[a]
    return out


@contextmanager
def seller_market_env(seller_id: str, markets, extra: Optional[Dict[str, str]] = None):
    """선택 마켓들의 셀러 자격증명을 환경변수에 일시 주입한다.

    셀러 저장값이 있으면 그것으로. 없을 때 전역 환경변수(= 오너 서버 자격)로 폴백하는 건
    **공유 사용자(관리자·가족)만**이다(Z6). 그 밖의 셀러는 이 컨텍스트 안에서 마켓 환경변수가
    자기 저장값뿐이다 — 없으면 업로더·사전검증이 「키 없음」이라고 정직하게 말한다.
    `extra`로 입력 중(미저장) 값을 추가 주입할 수 있다. 종료 시 원래 값으로 복원.
    """
    with _working_for(seller_id):
        with _seller_market_env(seller_id, markets, extra):
            yield


@contextmanager
def _seller_market_env(seller_id: str, markets, extra: Optional[Dict[str, str]] = None):
    if isinstance(markets, str):
        markets = [markets]
    updates: Dict[str, str] = {}
    owner = _shared_owner_for(seller_id)
    for market in markets or []:
        mine = credential_env(seller_id, market)
        if not mine and owner:
            # Y15(오너 2026-10-22): 공유 사용자(두 번째 로그인·가족)는 마켓 키를 오너 서버 자격으로 쓰는데 쿠팡 배송 프로필(해외
            #   출고지)은 **계정별 저장**이라 비어 「구매대행 출고지 (해외)가 비어 있습니다」로 막혔다. 키와 출고지가 같은 곳에서 오게 —
            #   자기 저장값이 없는 마켓은 오너 계정 저장값을 통째로.
            mine = credential_env(owner, market)
        updates.update(mine)
    if extra:
        updates.update({k: v for k, v in extra.items() if v})
    updates = _commerce_aliases(updates)

    # Y15 P0-2(fail-closed): 오너 서버 자격은 **잡 주인 user_id**가 공유 목록에 있을 때만 — 세션 판정과 무관하게.
    #   (세션이 공유여도 다른 사람의 잡이면 닫고, 이미 격리 중이면 그대로 격리)
    if _ENV_OVERLAY.get() is not None or not seller_is_shared(seller_id) or not env_fallback_allowed():
        with isolated_market_env(updates):
            yield
        return
    with temp_env(updates):
        yield


@contextmanager
def job_market_env(seller_id: str):
    """Y15 P0-2: 요청 밖(틱·큐·일회성 작업)에서 **남의 상품**에 마켓 API를 부를 때 — 잡 주인이 공유 목록에 없으면
    그 셀러 저장값만 보이는 격리 안에서. 공유(오너·가족·서버 자신)면 지금 그대로(영향 0)."""
    if seller_is_shared(seller_id) and _ENV_OVERLAY.get() is None:
        yield
        return
    with _working_for(seller_id), isolated_market_env(_commerce_aliases(all_credential_env(str(seller_id or "")))):
        yield


_REQ_SKIP = ("/static/", "/health", "/favicon", "/sw.js", "/manifest")


def request_isolation_begin():
    """Y15 P0-2: 로그인한 **비공유** 사람의 요청은 처음부터 격리(빈 겹) — 어느 화면·잡 스레드(copy_context)가 os.environ을 직접 읽어도
    오너 마켓 키가 안 보인다. 반환 = 되돌릴 토큰(없으면 None). `request_isolation_end(token)`로 닫는다."""
    try:
        from flask import request
        #   감독 12-09 아침 4: `/seller/static/…` 같은 블루프린트 정적 파일도 건너뛴다 — 여기서 세션을 읽으면 응답에
        #   `Vary: Cookie`가 붙어, 세션 쿠키가 바뀔 때마다 브라우저·앱이 같은 파일을 다시 확인한다(캐시가 헛돈다).
        if request.path.startswith(_REQ_SKIP) or "/static/" in request.path:
            return None
        ident = _session_identity()
        if not ident:
            # 신원 없는 요청은 서버 자신(크론 · 인증 꺼진 개발)이라 격리하지 않는다. 다만 **로그인 게이트가 막아야 하는 콘솔 요청**이
            #   여기 왔으면 빈 겹으로 닫는다 — 게이트가 뚫려도 뷰가 os.environ에서 오너 마켓 키를 읽지 못한다.
            return _ENV_OVERLAY.set({}) if _console_gate_would_block() else None
        if seller_is_shared(ident):
            return None
        # 빈 겹 — 요청마다 저장값을 읽지 않는다(페이지 쿼리 예산). 그 셀러 키가 필요한 길은 `seller_market_env`가 저장값을 얹는다.
        return _ENV_OVERLAY.set({})
    except Exception as exc:                                   # noqa: BLE001 — 판정이 깨지면 닫는다(빈 겹)
        logger.warning("[격리] 요청 격리 판정 실패 — 빈 겹으로 닫음: %s", exc)
        try:
            return _ENV_OVERLAY.set({})
        except Exception:                                      # noqa: BLE001
            return None


#: 개인 토큰으로 확인된 요청이 연 격리 겹의 되돌릴 토큰을 싣는 자리(이 요청의 environ — 요청이 끝나면 `token_isolation_end`가 닫는다).
_TOKEN_ISO_KEY = "kgp.env_iso_token"


def token_isolation_begin(user_id) -> None:
    """개인 토큰(`Authorization: Bearer`)으로 신원이 확인된 요청 — 토큰 주인이 **공유 사용자가 아니면** 이 요청의 나머지를 격리한다.

    토큰 요청은 세션이 없어 `request_isolation_begin`(요청 시작)이 누구인지 모른 채 지나간다. 신원이 확인된 그 자리에서
    로그인 세션과 같은 판정을 한 번 더 한다. 공유 사용자(오너 · 가족)의 토큰 · 이미 격리된 요청 · 요청 밖은 그대로.
    """
    try:
        from flask import has_request_context, request
        if not has_request_context() or _ENV_OVERLAY.get() is not None:
            return
        sid = str(user_id or "")
        if not sid:
            return
        try:
            if seller_is_shared(sid):
                return
        except Exception as exc:                               # noqa: BLE001 — 판정이 깨지면 닫는다(빈 겹)
            logger.warning("[격리] 토큰 요청 공유 판정 실패 — 빈 겹으로 닫음: %s", exc)
        request.environ[_TOKEN_ISO_KEY] = _ENV_OVERLAY.set({})
    except Exception as exc:                                   # noqa: BLE001
        logger.warning("[격리] 토큰 요청 격리 실패: %s", exc)


def token_isolation_end() -> None:
    """요청 끝 — `token_isolation_begin`이 연 겹을 닫는다(`request_isolation_end`보다 먼저 부른다: 나중에 연 겹이 먼저 닫힌다)."""
    try:
        from flask import has_request_context, request
        if has_request_context():
            request_isolation_end(request.environ.pop(_TOKEN_ISO_KEY, None))
    except Exception:                                          # noqa: BLE001
        pass


def request_isolation_end(token) -> None:
    if token is None:
        return
    try:
        _ENV_OVERLAY.reset(token)
    except Exception:                                          # noqa: BLE001 — 다른 컨텍스트에서 불리면 무시(새 요청은 새로 판정)
        pass
