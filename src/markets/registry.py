"""마켓 등록부 — 마켓 한 곳에 대한 사실을 **한 줄**로 적는 자리.

새 마켓을 붙일 때 고칠 곳이 흩어져 있었다(연동 칸·표시 이름·별칭·격리 접두·업로드 목록·진단 표·공개 페이지).
이제는 여기에 한 줄을 적고, 그 마켓이 실제로 가진 기능(`capabilities`)만큼 흩어진 표에 줄을 넣는다.
둘이 어긋나면 `tests/test_market_registry.py`가 CI에서 멈춘다.

- 이 모듈은 **자료만** 담는다(다른 모듈을 부르지 않는다 — 어디서든 안전하게 읽는다).
- `state`는 화면이 정직하게 말할 근거다. `live`가 아닌 마켓에 「연결됨」을 붙이지 않는다.
- `fee_env`는 그 마켓 판매수수료율을 넣는 환경변수 이름이다. 값이 없으면 등록은 보류다 —
  다른 마켓 수수료율로 대신하지 않는다(수수료 숫자는 여기 적지 않는다).
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, FrozenSet, Optional, Tuple

#: 지금 셀러 본인 키로 자동 등록이 도는 마켓.
STATE_LIVE = "live"
#: 마켓의 API 승인(심사)을 기다리는 중 — 자동 등록 불가.
STATE_REVIEW = "review"
#: API 없이 셀러가 마켓 화면에 직접 올리는 길만 있는 마켓.
STATE_MANUAL = "manual"
#: 코드 길은 있거나 준비 중이지만 공개 페이지가 아직 「준비 중」으로 말하는 마켓.
STATE_SOON = "soon"
STATES: Tuple[str, ...] = (STATE_LIVE, STATE_REVIEW, STATE_MANUAL, STATE_SOON)
#: 자동 등록이 안 되는 상태 — 등록 요청은 「준비됨 · 아직 등록 안 됨」으로 끝난다(성공 아님).
HAND_ONLY_STATES: Tuple[str, ...] = (STATE_REVIEW, STATE_MANUAL)

#: 「마켓 연동」에 키 입력 칸이 있다(`market_credentials.MARKET_CRED_FIELDS`).
CAP_CREDENTIALS = "credentials"
#: 업로드 디스패처에 등록 분기가 있다(`upload_dispatcher.SUPPORTED_MARKETS`).
CAP_UPLOAD = "upload"
#: 연동 진단 표에 줄이 있다(`market_integration_diagnostics.MARKET_GUIDES`).
CAP_DIAGNOSTICS = "diagnostics"
CAPABILITIES: Tuple[str, ...] = (CAP_CREDENTIALS, CAP_UPLOAD, CAP_DIAGNOSTICS)

#: 자동 등록이 안 되는 마켓의 **비밀 아닌 칸**을 자격 저장소에 적을 때 쓰는 줄 이름의 머리(`hand@gmarket`).
#: 이 머리로 시작하는 줄은 연결이 아니다 — 「연동한 마켓 수」를 세는 곳은 이 머리를 보고 뺀다.
HAND_KEY_PREFIX = "hand@"

#: 판매수수료율 환경변수 이름의 머리(`src/price.commission_pct`가 읽는 이름과 같다).
FEE_ENV_HEAD = "MARKET_COMMISSION_PCT_"


@dataclass(frozen=True)
class Market:
    """마켓 한 곳."""

    id: str                              # 표준 코드(소문자) — 저장·업로드·화면이 쓰는 이름
    label: str                           # 콘솔 표시 이름
    state: str                           # STATES 가운데 하나
    env_prefixes: Tuple[str, ...]        # 이 마켓 자격·설정 환경변수 이름의 접두(격리가 가리는 범위)
    aliases: Tuple[str, ...] = ()        # 같은 마켓의 다른 코드(옛 화면·외부 표기)
    capabilities: FrozenSet[str] = frozenset()
    public_label: str = ""               # 공개 페이지 표기(비면 label)
    # ── 자동 등록이 안 되는 마켓(review · manual)만 쓰는 칸 ──
    why: str = ""                        # 왜 아직 자동 등록이 안 되나(카드에 그대로 보이는 한 문장)
    manual_url: str = ""                 # 셀러가 직접 올리는 마켓 화면 주소(https) — 없으면 링크를 그리지 않는다
    public_fields: Tuple[Tuple[str, str], ...] = ()   # 비밀이 아닌 입력 칸 (이름, 표시 이름) — 키·비밀번호는 여기 적지 않는다
    notes: Tuple[str, ...] = ()          # 셀러가 먼저 알아야 할 조건(그 마켓 화면에 그대로 보이는 문장들) — 확인된 사실만
    state_line: str = ""                 # 카드 · 화면 첫 문장. 비면 상태(`state`)의 공통 문장 — 그 마켓에 대해 아는 만큼만 말하게 따로 적는다
    fee_note: str = ""                   # 수수료율이 정해졌을 때 그 마켓 화면에 붙는 말(그 한 값이 무엇을 담아야 하는지)

    @property
    def hand_only(self) -> bool:
        """자동 등록 불가 — 「준비」까지만 하고 셀러가 마켓에 직접 올린다. 「연결됨」·등록 성공으로 세지 않는다."""
        return self.state in HAND_ONLY_STATES

    @property
    def fee_env(self) -> str:
        """판매수수료율 환경변수 이름. 값이 없으면 그 마켓 등록은 보류된다."""
        return FEE_ENV_HEAD + self.id.upper()

    @property
    def public_name(self) -> str:
        return self.public_label or self.label

    def has(self, capability: str) -> bool:
        return capability in self.capabilities


_ALL_CAPS = frozenset(CAPABILITIES)

#: 지마켓 · 옥션 카드에 그대로 보이는 한 문장 · 셀러가 직접 등록하는 공식 화면.
_ESM_WHY = "ESM Trading API 이용 승인이 아직 없어요. 그동안은 등록 시트를 보고 ESM PLUS에서 직접 등록해요."
_ESM_PLUS_URL = "https://www.esmplus.com"
#: 카드 첫 문장 — 「승인이 없다」까지만 말한다. 신청을 냈는지는 확인된 바 없어 「기다리는 중」이라 하지 않는다.
_ESM_STATE_LINE = "지마켓 · 옥션(ESM)의 API 이용 승인이 아직 없어요."

#: 카카오 톡스토어 카드에 그대로 보이는 한 문장 · 셀러가 직접 등록하는 화면(이 주소만 — 옛 판매자센터 주소는 2027-01-01부터 막힌다).
_TALKSTORE_WHY = ("자동 등록은 카카오가 이 서비스를 연동대행사로 승인해야 할 수 있는데, 아직 승인 전이에요. "
                  "그동안은 등록 시트를 보고 톡스토어 판매자센터에서 직접 등록해요.")
_TALKSTORE_URL = "https://shopping-seller.kakao.com"
#: 톡스토어 카드 첫 문장 — 「승인이 없다」까지만 말한다. 카카오에 신청을 냈는지는 확인된 바 없어 「기다리는 중」이라 하지 않는다.
_TALKSTORE_STATE_LINE = "카카오의 API 이용 승인이 아직 없어요."
#: 수수료율(`MARKET_COMMISSION_PCT_TALKSTORE`)이 정해졌을 때 톡스토어 화면에 붙는 말.
#:   확인된 것은 수수료가 두 부분(기본수수료 + 노출수수료)이고 톡딜이 따로라는 구조뿐이다. 손해 검사는 운영자가 넣은 **한 값**으로만 한다 —
#:   그 값에 노출수수료가 빠져 있으면 「통과」한 판매가도 손해일 수 있다. 그래서 그 값이 무엇을 담아야 하는지 화면에 적는다.
_TALKSTORE_FEE_NOTE = ("손해 검사는 운영자가 정한 수수료율 한 값으로 해요. 그 값은 기본수수료와 노출수수료를 합친 값이어야 하고, "
                       "톡딜 수수료는 들어 있지 않아요. 톡딜로 팔 때의 손해 여부는 여기서 확인하지 못해요.")
#: 톡스토어 화면에 보이는 조건 — 카카오 공식 안내에서 확인된 것만. 수수료는 구조만(요율 숫자는 적지 않는다).
_TALKSTORE_NOTES: Tuple[str, ...] = (
    "톡스토어는 국내에 사업자등록을 한 판매자만 입점할 수 있어요.",
    "해외배송 상품을 팔려면 판매자마다 카카오의 권한을 따로 받아야 해요. 받는 방법은 확인 필요예요.",
    "수수료는 기본수수료 + 노출수수료이고, 톡딜 수수료는 따로예요. 요율은 확인 필요예요.",
)

# 순서 = 「마켓 연동」 화면에 나오는 순서. 새 마켓은 끝에 붙인다.
_MARKETS: Tuple[Market, ...] = (
    Market(id="coupang", label="쿠팡", state=STATE_LIVE,
           env_prefixes=("COUPANG_",), capabilities=_ALL_CAPS),
    Market(id="smartstore", label="스마트스토어", state=STATE_LIVE,
           env_prefixes=("NAVER_", "SMARTSTORE_"), aliases=("naver", "naver_commerce"),
           capabilities=_ALL_CAPS, public_label="네이버 스마트스토어"),
    # 11번가: 코드 길(칸·업로드·진단)은 있지만 공개 페이지는 「준비 중」이다 — 실제 등록이 확인되기 전까지 soon.
    Market(id="elevenst", label="11번가", state=STATE_SOON,
           env_prefixes=("ELEVENST_",), aliases=("11st", "eleven"), capabilities=_ALL_CAPS),
    Market(id="shopify", label="Shopify", state=STATE_LIVE,
           env_prefixes=("SHOPIFY_",), capabilities=_ALL_CAPS),
    Market(id="woocommerce", label="WooCommerce", state=STATE_LIVE,
           env_prefixes=("WC_", "WOO_", "WOOCOMMERCE_"), aliases=("woo", "wc"), capabilities=_ALL_CAPS),
    # 지마켓 · 옥션(ESM PLUS): ESM Trading API는 마켓의 이용 승인이 있어야 쓴다 — 승인 전에는 자동 등록이 없다.
    #   그동안은 등록 시트(`src/markets/esm_sheet.py`)를 보고 셀러가 ESM PLUS에 직접 올린다. 받는 칸은 비밀이 아닌 ID뿐이다.
    #   ESM+ 마스터 ID는 두 사이트가 함께 쓰는 값이라 지마켓 줄 한 곳에서만 받는다. 수수료율은 적지 않는다(모르면 보류).
    Market(id="gmarket", label="지마켓", state=STATE_REVIEW, env_prefixes=("GMARKET_", "ESM_"),
           public_label="지마켓·옥션(ESM)", why=_ESM_WHY, manual_url=_ESM_PLUS_URL, state_line=_ESM_STATE_LINE,
           public_fields=(("ESM_MASTER_ID", "ESM+ 마스터 ID (지마켓·옥션 공통)"), ("GMARKET_SELLER_ID", "지마켓 판매자 ID"))),
    Market(id="auction", label="옥션", state=STATE_REVIEW, env_prefixes=("AUCTION_",),
           public_label="지마켓·옥션(ESM)", why=_ESM_WHY, manual_url=_ESM_PLUS_URL, state_line=_ESM_STATE_LINE,
           public_fields=(("AUCTION_SELLER_ID", "옥션 판매자 ID"),)),
    # 카카오 톡스토어: 카카오 쇼핑 API는 카카오가 승인한 연동대행사만 부를 수 있다 — 승인 전에는 자동 등록이 없다.
    #   그동안은 등록 시트(`src/markets/talkstore_sheet.py`)를 보고 셀러가 판매자센터에 직접 올린다. 받는 칸이 없다(키도 ID도).
    #   카테고리 표는 두지 않는다(2026-12-30 개편). 수수료율은 적지 않는다(모르면 보류).
    #   `MARKET_COMMISSION_PCT_TALKSTORE` 에 넣는 값은 **기본수수료 + 노출수수료를 합친 값**이어야 한다(톡딜 수수료는 따로 — 이 값이 맡지 않는다).
    Market(id="talkstore", label="카카오 톡스토어", state=STATE_REVIEW, env_prefixes=("TALKSTORE_",),
           why=_TALKSTORE_WHY, manual_url=_TALKSTORE_URL, notes=_TALKSTORE_NOTES,
           state_line=_TALKSTORE_STATE_LINE, fee_note=_TALKSTORE_FEE_NOTE),
)

#: 등록부에 마켓 줄은 없지만 격리가 예전부터 가려 온 접두(콘솔 마켓이 아닌 옛 어댑터의 자격 이름).
LEGACY_HIDDEN_ENV_PREFIXES: Tuple[str, ...] = ("SHOPEE_",)

#: 공개 페이지가 이름만 알리는 곳 — 아직 등록부 줄이 없다(코드 길이 없다). 줄이 생기면 여기서 뺀다.
PUBLIC_ANNOUNCED_ONLY: Tuple[str, ...] = ("롯데온",)


def _build_index() -> Dict[str, Market]:
    index: Dict[str, Market] = {}
    for m in _MARKETS:
        for code in (m.id,) + m.aliases:
            if code in index:
                raise ValueError(f"market code registered twice: {code}")
            index[code] = m
    return index


_BY_CODE: Dict[str, Market] = _build_index()


def all_markets() -> Tuple[Market, ...]:
    return _MARKETS


def ids() -> Tuple[str, ...]:
    return tuple(m.id for m in _MARKETS)


def get(code: str) -> Optional[Market]:
    """표준 코드나 별칭 → 마켓. `coupang:<계정>` 같은 계정 코드는 앞부분으로 찾는다. 모르면 None."""
    key = str(code or "").strip().lower().split(":", 1)[0]
    return _BY_CODE.get(key)


def is_registered(code: str) -> bool:
    return get(code) is not None


def canonical(code: str) -> str:
    """별칭 → 표준 코드. 모르는 코드는 그대로 돌려준다(조용히 바꾸지 않는다)."""
    key = str(code or "").strip().lower()
    m = _BY_CODE.get(key)
    return m.id if m else key


def labels() -> Dict[str, str]:
    return {m.id: m.label for m in _MARKETS}


def aliases() -> Dict[str, str]:
    return {a: m.id for m in _MARKETS for a in m.aliases}


def env_prefixes() -> Tuple[str, ...]:
    """격리가 가리는 마켓 환경변수 접두 전부(등록된 마켓 + 예전부터 가려 온 접두)."""
    out = [p for m in _MARKETS for p in m.env_prefixes]
    out.extend(p for p in LEGACY_HIDDEN_ENV_PREFIXES if p not in out)
    return tuple(out)


def with_capability(capability: str) -> Tuple[str, ...]:
    return tuple(m.id for m in _MARKETS if m.has(capability))


def in_state(state: str) -> Tuple[Market, ...]:
    return tuple(m for m in _MARKETS if m.state == state)


def hand_only() -> Tuple[Market, ...]:
    """자동 등록이 안 되는 마켓(심사 중 · API 없음). 셀러가 직접 올리고 상품번호를 적는 길만 있다."""
    return tuple(m for m in _MARKETS if m.hand_only)


def hand_market(code: str) -> Optional[Market]:
    """표준 코드가 자동 등록 불가 마켓이면 그 마켓. 계정 코드(`x:y`)·별칭·그 밖은 None."""
    key = str(code or "").strip().lower()
    m = _BY_CODE.get(key)
    return m if (m is not None and m.id == key and m.hand_only) else None
