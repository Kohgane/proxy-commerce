"""src/price.py — 판매가 산정.

## ★★ 목표 마진율은 **실수령 마진(net margin)**이다 (오너 결정 2026-09-20)

예전 식은 **markup**이었다 — 원가 위에 비율을 얹었다. 그래서 「마진 25%」로 올린 상품이
쿠팡 수수료 10.8%와 국내배송 ₩3,000을 빼고 나면 **한참 적게 남았고**, 어떤 건은 적자였다.
볼트 [[가격 정책 — 실마진 기준]]이 재 둔 그대로다: **명목만 보고 흑자로 집계된 건들이
실제로는 적자였다.**

오너 결정: **볼트 정책을 따른다(코드를 고친다).**

    판매가 = ((원가KRW + 배대지수수료 + 국제배송비) × (1 + 관부가세율) + 국내배송비)
             ÷ (1 − 마켓수수료율 − 목표마진율)

이 식의 뜻은 하나다 — **판매가에서 수수료와 배송을 빼면 정확히 목표마진이 남는다.**

    (판매가 − 판매가×마켓수수료율 − 랜딩코스트 − 국내배송비) ÷ 판매가 == 목표마진율

## ★ 마켓수수료율을 모르면 **등록하지 않는다**

마켓마다 다르고, **모르면 지어내지 않는다**(오너 지시). 지금 값이 있는 건 쿠팡뿐이다 —
볼트가 실측해 둔 10.8%. 나머지는 오너가 `MARKET_COMMISSION_PCT_<마켓>`으로 넣어야
그 마켓에 등록된다. 짐작한 수수료로 가격을 매기면 **틀린 값으로 파는 것**이고,
그건 빈칸보다 나쁘다.
"""
import math
import os
from decimal import Decimal

# 기본 환율 (모두 KRW 기준)
DEFAULT_FX_RATES = {
    'USDKRW': Decimal('1350'),
    'JPYKRW': Decimal('9.0'),
    'EURKRW': Decimal('1470'),
    'CNYKRW': Decimal('185'),   # 위안화 (타오바오/1688)
}

# FXCache를 최상위에서 임포트하여 테스트 시 패치 가능하게 함
# fx 패키지가 설치돼 있지 않은 환경(테스트 격리)에서도 안전하게 로드
try:
    from .fx.cache import FXCache
except Exception:  # ImportError / 순환 참조 방어
    FXCache = None


def _build_fx_rates(fx_usdkrw=None, fx_jpykrw=None, fx_eurkrw=None, fx_cnykrw=None, use_live=None):
    """기본 4통화 표 + 오너 12-04 오후 감독 3: 「통화 앱 밖」 통화(GBP·SGD·HKD·TWD·SEK …)를 실시간 환율로만 넓힌다(`src/fx/extra.py`).
    넓힌 표를 못 받으면 그 통화는 예전처럼 「지원하지 않는 통화」 — 기본 4통화 값은 넓힌 표가 덮지 않는다."""
    base = _build_fx_rates_base(fx_usdkrw, fx_jpykrw, fx_eurkrw, fx_cnykrw, use_live)
    try:
        from .fx.extra import pairs as _extra_pairs
        for k, v in _extra_pairs().items():
            base.setdefault(k, v)
    except Exception:                                              # noqa: BLE001
        pass
    return base


def _build_fx_rates_base(fx_usdkrw=None, fx_jpykrw=None, fx_eurkrw=None, fx_cnykrw=None, use_live=None):
    """환율 딕셔너리를 생성한다.

    우선순위:
    1) 파라미터 직접 지정
    2) use_live=True이면 FXCache에서 실시간 환율 (FX_USE_LIVE 환경변수로도 제어)
    3) 환경변수 (FX_USDKRW 등)
    4) DEFAULT_FX_RATES 기본값
    """
    # use_live 기본값: FX_USE_LIVE 환경변수 확인
    if use_live is None:
        use_live = os.getenv('FX_USE_LIVE', '0') == '1'

    # 파라미터가 모두 지정된 경우 바로 반환 (최우선)
    if fx_usdkrw is not None and fx_jpykrw is not None and fx_eurkrw is not None:
        rates = {
            'USDKRW': Decimal(str(fx_usdkrw)),
            'JPYKRW': Decimal(str(fx_jpykrw)),
            'EURKRW': Decimal(str(fx_eurkrw)),
        }
        if fx_cnykrw is not None:
            rates['CNYKRW'] = Decimal(str(fx_cnykrw))
        else:
            rates['CNYKRW'] = Decimal(os.getenv('FX_CNYKRW', str(DEFAULT_FX_RATES['CNYKRW'])))
        return rates

    # use_live=True: FXCache에서 실시간 환율 시도
    if use_live:
        try:
            if FXCache is not None:
                cache = FXCache()
                cached = cache.get()
                if cached:
                    return {
                        'USDKRW': (
                            Decimal(str(fx_usdkrw)) if fx_usdkrw is not None
                            else Decimal(str(cached['USDKRW']))
                        ),
                        'JPYKRW': (
                            Decimal(str(fx_jpykrw)) if fx_jpykrw is not None
                            else Decimal(str(cached['JPYKRW']))
                        ),
                        'EURKRW': (
                            Decimal(str(fx_eurkrw)) if fx_eurkrw is not None
                            else Decimal(str(cached['EURKRW']))
                        ),
                        'CNYKRW': (
                            Decimal(str(fx_cnykrw)) if fx_cnykrw is not None
                            else Decimal(str(cached.get('CNYKRW', DEFAULT_FX_RATES['CNYKRW'])))
                        ),
                    }
        except Exception:
            pass  # 캐시 실패 시 환경변수 폴백

    return {
        'USDKRW': (
            Decimal(str(fx_usdkrw)) if fx_usdkrw is not None
            else Decimal(os.getenv('FX_USDKRW', str(DEFAULT_FX_RATES['USDKRW'])))
        ),
        'JPYKRW': (
            Decimal(str(fx_jpykrw)) if fx_jpykrw is not None
            else Decimal(os.getenv('FX_JPYKRW', str(DEFAULT_FX_RATES['JPYKRW'])))
        ),
        'EURKRW': (
            Decimal(str(fx_eurkrw)) if fx_eurkrw is not None
            else Decimal(os.getenv('FX_EURKRW', str(DEFAULT_FX_RATES['EURKRW'])))
        ),
        'CNYKRW': (
            Decimal(str(fx_cnykrw)) if fx_cnykrw is not None
            else Decimal(os.getenv('FX_CNYKRW', str(DEFAULT_FX_RATES['CNYKRW'])))
        ),
    }


_FX_KEYS = ('USD', 'JPY', 'EUR', 'CNY')


def fx_stale_min() -> int:
    """이 분(分) 넘게 갱신 안 된 환율은 「실시간」이라 부르지 않는다(기본 120분, `FX_STALE_MIN`)."""
    try:
        return max(1, int(os.getenv('FX_STALE_MIN', '120') or 120))
    except ValueError:
        return 120


def fx_age(updated_at: str, now=None):
    """`(KST 'YYYY-MM-DD HH:MM', 경과 분)` — 못 읽으면 `('', None)`.

    Z9: 화면이 UTC ISO 문자열을 그대로 잘라 「16:20 갱신」이라 적었다(01:21 KST = 16:21 UTC — 실제론 1분 전).
    """
    from datetime import datetime, timedelta, timezone
    s = str(updated_at or '').strip()
    if not s:
        return '', None
    try:
        dt = datetime.fromisoformat(s.replace('Z', '+00:00'))
    except ValueError:
        return '', None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    now = now or datetime.now(timezone.utc)
    kst = dt.astimezone(timezone(timedelta(hours=9))).strftime('%Y-%m-%d %H:%M')
    return kst, max(0, int((now - dt).total_seconds() // 60))


def sell_fx_rates():
    """판매가 산정 환율 — `(rates, info)`. **드로어 원화 미리보기와 같은 환율**을 쓴다(F51-b 6).

    예전엔 드로어가 실시간(`FXProvider`)을 보여 주는 동안 판매가 식은 `FX_USE_LIVE`가 켜져야만
    실시간을 읽고, 아니면 서버 설정값·앱 고정값(CNY 185)으로 냈다 — 화면과 값이 다른 환율이었다.

    - `FX_USE_LIVE=0`이 **명시**되면 예전 그대로(설정값 → 고정값). 테스트·오프라인용.
    - 아니면 `get_fx_rates()`(실시간 · 10분 캐시)가 실값을 주면 그것, 못 주면 설정값 → 고정값.
    `info[통화] = {rate, source: live|env|default, label, updated_at}` — 옵션 블록 표가 그대로 싣는다.
    """
    base = _build_fx_rates(use_live=False)
    info = {}
    live = None
    if os.getenv('FX_USE_LIVE', '') != '0':
        try:
            from src.seller_console.data_aggregator import get_fx_rates
            d = get_fx_rates()
            # 실시간 = 실제 API 응답일 때만. FXProvider의 `env` 폴백(고정값)은 실시간이 아니다.
            if d and not d.get('is_mock') and str(d.get('source') or '') not in ('env', 'default', ''):
                live = d
        except Exception:
            live = None
    for cur in _FX_KEYS:
        key = f'{cur}KRW'
        if key not in base:
            continue
        if live and live.get(cur):
            base[key] = Decimal(str(live[cur]))
            _upd = str(live.get('updated_at') or '')
            _kst, _age = fx_age(_upd)
            _label = '실시간 환율'
            _src = 'live'
            # Z9(오너 2026-10-09): 갱신이 묵었으면 「실시간」이라 부르지 않는다 — 「n시간 전 환율」.
            if _age is None or _age >= fx_stale_min():
                _src = 'stale'
                _label = (f'{_age // 60}시간 전 환율' if (_age or 0) >= 60 else f'{_age}분 전 환율') if _age is not None \
                    else '갱신 시각 모름(환율)'
            info[cur] = {'rate': float(base[key]), 'source': _src, 'label': _label,
                         'provider': str(live.get('source') or ''), 'updated_at': _upd,
                         'updated_kst': _kst, 'age_min': _age}
        elif os.getenv(f'FX_{key}'):
            info[cur] = {'rate': float(base[key]), 'source': 'env', 'label': '서버 설정값(고정)',
                         'provider': '', 'updated_at': ''}
        else:
            info[cur] = {'rate': float(base[key]), 'source': 'default', 'label': '앱 기본값(고정)',
                         'provider': '', 'updated_at': ''}
    return base, info


def _to_krw(amount, currency, fx_rates):
    """임의 통화를 KRW로 환산한다."""
    if currency == 'KRW':
        return amount
    key = f'{currency}KRW'
    if key not in fx_rates:
        raise ValueError(f'지원하지 않는 통화: {currency}')
    return amount * fx_rates[key]


def _from_krw(amount_krw, currency, fx_rates):
    """KRW를 임의 통화로 환산한다."""
    if currency == 'KRW':
        return amount_krw
    key = f'{currency}KRW'
    if key not in fx_rates:
        raise ValueError(f'지원하지 않는 통화: {currency}')
    return amount_krw / fx_rates[key]


def calc_price(buy_price, buy_currency, fx_usdkrw, margin_pct, target_currency,
               fx_rates=None):
    """구매가를 목표 통화로 환산하고 마진을 적용한 판매가를 반환한다.

    기존 호출 시그니처(buy_price, buy_currency, fx_usdkrw, margin_pct,
    target_currency)를 그대로 지원하며, 추가로 fx_rates 딕셔너리를
    키워드 인수로 받아 다중통화 환산에 사용한다.
    """
    buy = Decimal(str(buy_price))

    # fx_rates가 없으면 fx_usdkrw 값을 기준으로 생성 (하위호환)
    if fx_rates is None:
        fx_rates = _build_fx_rates(fx_usdkrw=fx_usdkrw)

    base = _from_krw(_to_krw(buy, buy_currency, fx_rates), target_currency, fx_rates)
    sell = base * (Decimal('1') + Decimal(str(margin_pct)) / Decimal('100'))
    return round(sell, 2)


class PricingError(ValueError):
    """판매가를 **정할 수 없다**. 호출부는 등록을 보류한다(원가 폴백 금지)."""


# ── 마켓 판매수수료 (%) ──────────────────────────────────────────────────────
#
# ★ **실측값만 적는다.** 짐작한 수수료로 가격을 매기면 틀린 값으로 파는 것이다.
#   쿠팡 10.8% = 볼트 [[가격 정책 — 실마진 기준]] 실측(2026-09-04).
#   나머지 마켓은 **비어 있는 게 맞다** — 오너가 실측해 env로 넣으면 그때 등록된다.
#
#   ※ `src/channels/percenty.py`의 `MARKET_PRICE_POLICY`에도 수수료 숫자가 있지만
#     (smartstore 5.0·11st 12.0) **출처가 적혀 있지 않다.** 실측이라는 근거가 없는 값을
#     판매가 산정에 끌어다 쓰지 않는다 — 그게 「숫자가 있으니 맞겠지」의 시작이다.
MEASURED_COMMISSION_PCT = {
    "coupang": Decimal("10.8"),
}

# 마켓별 코드 별칭 — 한 마켓이 두 이름으로 불리면 한쪽만 고쳐진다.
_MARKET_ALIASES = {
    "11st": "elevenst",
    "naver": "smartstore",
    "naver_commerce": "smartstore",
    "kohganemultishop": "woocommerce",
    "woo": "woocommerce",
}


def _market_key(market) -> str:
    key = str(market or "").strip().lower()
    return _MARKET_ALIASES.get(key, key)


def commission_pct(market):
    """`(수수료율 %, 사유)` — 모르면 `(None, 사유)`.

    우선순위: `MARKET_COMMISSION_PCT_<마켓>` 환경변수 → 실측 상수.
    **기본값은 없다.** 모르는 채로 0%를 쓰면 수수료만큼 그대로 손해다.
    """
    key = _market_key(market)
    if not key:
        return None, "마켓을 알 수 없어 판매수수료를 적용하지 못했습니다"
    env = os.getenv(f"MARKET_COMMISSION_PCT_{key.upper()}")
    if env is not None and str(env).strip() != "":
        try:
            pct = Decimal(str(env).strip())
            if not pct.is_finite() or not 0 <= pct < 100:
                return None, "판매수수료율은 0% 이상 100% 미만이어야 합니다"
            return pct, ""
        except Exception:
            return None, f"MARKET_COMMISSION_PCT_{key.upper()} 값을 숫자로 읽지 못했습니다: {env!r}"
    if key in MEASURED_COMMISSION_PCT:
        return MEASURED_COMMISSION_PCT[key], ""
    return None, (f"{key} 판매수수료율이 없습니다 — 실측값을 "
                  f"MARKET_COMMISSION_PCT_{key.upper()}에 넣어 주세요"
                  " (짐작한 수수료로 가격을 매기지 않습니다)")


def domestic_shipping_krw(market=None) -> Decimal:
    """국내배송비(KRW). 마켓별로 다르면 `DOMESTIC_SHIPPING_FEE_KRW_<마켓>`."""
    key = _market_key(market)
    if key:
        per = os.getenv(f"DOMESTIC_SHIPPING_FEE_KRW_{key.upper()}")
        if per is not None and str(per).strip() != "":
            return Decimal(str(per).strip())
    return Decimal(os.getenv("DOMESTIC_SHIPPING_FEE_KRW", "3000"))


def _checked_cost(value, label):
    try:
        amount = Decimal(str(value))
        if amount.is_finite() and amount >= 0:
            return amount
    except (ValueError, ArithmeticError):
        pass
    raise PricingError(f"{label} 값이 올바르지 않아 원가를 확인할 수 없어요.")


def landed_cost_krw(buy_price, buy_currency, fx_rates=None, forwarder_fee=None,
                    shipping_fee=None, customs_rate=None, customs_threshold_krw=None):
    """**우리가 치르는 돈**(KRW) — 마진도 마켓수수료도 없다.

        (원가KRW + 배대지수수료KRW + 국제배송비) × (1 + 관부가세율)

    판매가 산정(`calc_sell_price`)과 마진 판정이 **같은 이 값**을 본다 —
    원가가 두 벌이면 한쪽 기준으로만 흑자다.
    """
    if fx_rates is None:
        fx_rates = _build_fx_rates()

    buy = Decimal(str(buy_price))

    if forwarder_fee is None:
        forwarder_fee = Decimal(os.getenv('FORWARDER_FEE_JPY', '300'))
    forwarder_fee = _checked_cost(forwarder_fee, "배대지 수수료")

    if shipping_fee is None:
        shipping_fee = Decimal(os.getenv('SHIPPING_FEE_DEFAULT', '12000'))
    shipping_fee = _checked_cost(shipping_fee, "국제 배송비")

    if customs_threshold_krw is None:
        customs_threshold_krw = Decimal(os.getenv('CUSTOMS_THRESHOLD_KRW', '150000'))
    customs_threshold_krw = _checked_cost(customs_threshold_krw, "관부가세 기준")

    cost_krw = _to_krw(buy, buy_currency, fx_rates)
    forwarder_fee_krw = _to_krw(forwarder_fee, 'JPY', fx_rates) if forwarder_fee else Decimal(0)

    if customs_rate is None:
        if cost_krw > customs_threshold_krw:
            customs_rate = Decimal(os.getenv('CUSTOMS_RATE_DEFAULT', '0.20'))
        else:
            customs_rate = Decimal('0')
    customs_rate = _checked_cost(customs_rate, "관부가세율")

    return (cost_krw + forwarder_fee_krw + shipping_fee) * (Decimal('1') + customs_rate)


def card_fee_mult() -> Decimal:
    """해외 카드 결제 수수료 배수 — 오너 정책 파일(볼트 pricing.py `CARD`)과 같은 1.02. `CARD_FEE_MULT` 로만 바꾼다."""
    try:
        return Decimal(os.getenv('CARD_FEE_MULT', '1.02'))
    except Exception:                                              # noqa: BLE001
        return Decimal('1.02')


def loss_raise_margin_pct() -> float:
    """손해인 줄을 올릴 때의 목표 마진(%) — 오너 12-11 「손해일 때만 27% 값으로」(감독 12-15 14:25 편지 2). `LOSS_RAISE_MARGIN_PCT`."""
    try:
        return float(os.getenv('LOSS_RAISE_MARGIN_PCT', '27'))
    except (TypeError, ValueError):
        return 27.0


def policy_landed_cost_krw(buy_price, buy_currency, ship_krw, duty_krw=None, fx_rates=None):
    """**오너 정책 식**의 도착원가(KRW) — 줄별로 잰 해외배송이 있을 때만 쓴다(감독 12-15 14:25 편지 1·2).

        원가 × 환율 × 카드(1.02) × 관부가세 + 해외배송(줄별 실측)

    - 관부가세: 화면이 보여 준 수입 비용 예치금(`duty_krw` — 아마존 미국 화면)이 있으면 그 값을 더한다. 없으면 카드 포함 원가가
      달러 상품 200 USD · 그 밖 150 USD(목록통관·일반통관 기준)를 넘을 때 18%(`POLICY_DUTY_RATE`).
    - 해외배송을 어림한 값(가게 한 값의 최댓값 · 기본 12,000원 · 20 USD 추정)은 여기에 넣지 않는다 — 못 잰 줄은 부르는 쪽이
      「운임 미확인」으로 따로 세고 값을 올리지도 내리지도 않는다.
    마진도 수수료도 국내 택배도 없다(`net_margin_pct` · `policy_sell_price` 가 뺀다 — `landed_cost_krw` 와 같은 자리).
    """
    if fx_rates is None:
        # 판매가 식과 같은 환율(실시간 우선 · 못 받으면 서버 설정값 → 앱 고정값) — 고정값(USD 1,350 · EUR 1,470)만 쓰면 유로 원가가 8% 낮게 잡힌다
        #   (12-15 실측: 정책 파일 환율 EUR 1,586 로는 손해인 알레시 2줄이 고정값 1,470 으로는 +0.9% 로 보였다)
        fx_rates = sell_fx_rates()[0]
    cur = str(buy_currency or '').upper()
    base = _to_krw(Decimal(str(buy_price)), cur, fx_rates) * card_fee_mult()
    ship = Decimal(str(ship_krw))
    if ship < 0:
        raise ValueError('해외배송은 0 이상이어야 합니다')
    if duty_krw is not None:
        duty = Decimal(str(duty_krw))
    else:
        limit = Decimal(os.getenv('POLICY_DUTY_USD_LIMIT', '200')) if cur == 'USD' else Decimal(os.getenv('POLICY_DUTY_OTHER_LIMIT', '150'))
        over = (base / fx_rates['USDKRW']) > limit
        duty = base * Decimal(os.getenv('POLICY_DUTY_RATE', '0.18')) if over else Decimal('0')
    return base + duty + ship


def policy_sell_price(landed_krw, market, margin_pct, domestic_shipping=None, commission=None):
    """그 도착원가로 목표 마진이 남는 판매가(KRW) — `calc_sell_price` 와 같은 분모(1 − 수수료 − 마진) · 도착원가만 밖에서 받는다."""
    if commission is None:
        commission, why = commission_pct(market)
        if commission is None:
            raise PricingError(why)
    denom = (Decimal('100') - Decimal(str(commission)) - Decimal(str(margin_pct))) / Decimal('100')
    if denom <= 0:
        raise PricingError(f"목표 마진율({margin_pct}%)과 판매수수료율({commission}%)의 합이 100% 이상입니다")
    ship = domestic_shipping_krw(market) if domestic_shipping is None else Decimal(str(domestic_shipping))
    return round((Decimal(str(landed_krw)) + ship) / denom, 2)


def net_margin_pct(sell_price_krw, landed_krw, market, domestic_shipping=None,
                   commission=None):
    """그 판매가로 팔면 **실제로 남는 비율**(%). 수수료율을 모르면 `None`.

    판정과 산정이 **같은 식**을 본다 — 이 함수가 `calc_sell_price`의 역이다.
    """
    sell = Decimal(str(sell_price_krw))
    if sell <= 0:
        return None
    if commission is None:
        commission, _why = commission_pct(market)
        if commission is None:
            return None
    commission = Decimal(str(commission))
    ship = (domestic_shipping_krw(market) if domestic_shipping is None
            else Decimal(str(domestic_shipping)))
    net = sell - (sell * commission / Decimal('100')) - Decimal(str(landed_krw)) - ship
    return net / sell * Decimal('100')


#: M8-8(오너 2026-10-10) — 「마진」 숫자의 **정의 한 곳**. 화면·로그·보고가 이 이름으로 말한다.
#:   - net(목표 마진율 · 실수령)  = (판매가 − 판매가×수수료율 − 랜딩코스트 − 국내배송비) ÷ **판매가**   ← 등록 판매가 식의 목표값
#:   - gross_on_sell(판매가 대비)  = (판매가 − 원가KRW) ÷ **판매가**                                     ← 수수료·배송 안 뺌(크게 나온다)
#:   - markup_on_cost(원가 대비)   = (판매가 − 원가KRW) ÷ **원가KRW**                                    ← 예전 markup(2026-09-20 폐기)
#:   랜딩코스트 = (원가KRW + 배대지수수료 + 국제배송비) × (1 + 관부가세율), 원가KRW = 원가 × 환율(`sell_fx_rates`).
MARGIN_TERMS = {
    "net": "(판매가 − 수수료 − 원가·배대지·국제배송·관부가세 − 국내배송) ÷ 판매가",
    "gross_on_sell": "(판매가 − 원가KRW) ÷ 판매가",
    "markup_on_cost": "(판매가 − 원가KRW) ÷ 원가KRW",
}


def target_margin_pct(product_data=None) -> float:
    """M8-8 — 등록·사전검증·판매가 구성 줄이 **같이 쓰는** 목표 마진율(실수령 · 판매가 기준, %).

    상품에 `target_margin_pct`(등록 창 슬라이더·일괄 가격 설정)가 있으면 그것, 없으면 서버 기본 `IMPORT_MARGIN_PCT`(25).
    예전엔 데스크톱 슬라이더가 22를 하드코딩해 보냈고, 폰·팝업 줄은 서버 기본을 읽었다 — 같은 상품·같은 스토어인데
    경로마다 다른 마진으로 판매가가 나왔다(21:11 vs 22:12 고코스모스 보고).
    """
    try:
        v = (product_data or {}).get("target_margin_pct")
        if v is not None and str(v).strip() != "":
            return float(v)
    except (TypeError, ValueError, AttributeError):
        pass
    try:
        return float(os.getenv("IMPORT_MARGIN_PCT", "25"))
    except (TypeError, ValueError):
        return 25.0


def margin_ratios(sell_krw, cost_krw, landed_krw, market, domestic_shipping=None, commission=None) -> dict:
    """M8-8 — 한 판매가의 마진 세 가지(`MARGIN_TERMS`)를 **분자·분모째** 돌려준다(%). 수수료를 모르면 net은 None."""
    sell, cost = Decimal(str(sell_krw or 0)), Decimal(str(cost_krw or 0))
    out = {"net": None, "gross_on_sell": None, "markup_on_cost": None, "terms": dict(MARGIN_TERMS)}
    if sell > 0:
        n = net_margin_pct(sell, landed_krw, market, domestic_shipping=domestic_shipping, commission=commission)
        out["net"] = None if n is None else float(round(n, 2))
        out["gross_on_sell"] = float(round((sell - cost) / sell * 100, 2))
    if cost > 0:
        out["markup_on_cost"] = float(round((sell - cost) / cost * 100, 2))
    return out


def _registration_quote(market, commission, margin):
    from src.pricing.policy import registration_policy, registration_terms

    policy = registration_policy()
    total, minimum = registration_terms(policy, market, commission)
    card = Decimal(str(policy["fees"]["card_pct"]))
    ads = Decimal(str(policy["margin"]["ad_budget_pct"]))
    return total, max(Decimal(str(margin)), minimum), card, ads


def _ceil_ten(cost, available_pct):
    return math.ceil(cost * 10 / available_pct) * 10


def calc_sell_price(buy_price, buy_currency, market, margin_pct, fx_rates=None,
                    forwarder_fee=None, shipping_fee=None, customs_rate=None,
                    customs_threshold_krw=None, domestic_shipping=None,
                    commission=None, *, registration=False):
    """**실수령 마진 기준** 판매가(KRW). 오너 결정 2026-09-20 · 볼트 정책.

        판매가 = (랜딩코스트 + 국내배송비) ÷ (1 − 마켓수수료율 − 목표마진율)

    `margin_pct`는 **남는 비율**이다(원가 위에 얹는 비율이 아니다).
    판매가에서 수수료·배송을 빼면 **정확히 그 비율**이 남는다.

    수수료율을 모르면 `PricingError`다 — **짐작해서 팔지 않는다.**
    분모가 0 이하(마진+수수료 ≥ 100%)여도 `PricingError`다 — 그 목표는 불가능하다.
    """
    landed = landed_cost_krw(buy_price, buy_currency, fx_rates=fx_rates,
                             forwarder_fee=forwarder_fee, shipping_fee=shipping_fee,
                             customs_rate=customs_rate,
                             customs_threshold_krw=customs_threshold_krw)
    if commission is None:
        commission, why = commission_pct(market)
        if commission is None:
            raise PricingError(why)
    commission = Decimal(str(commission))
    margin = Decimal(str(margin_pct))
    if registration:
        commission, margin, _, _ = _registration_quote(market, commission, margin)
    denom = (Decimal('100') - commission - margin) / Decimal('100')
    if denom <= 0:
        raise PricingError(
            f"목표 마진율({margin}%)과 판매수수료율({commission}%)의 합이 100% 이상입니다 — "
            "이 목표로는 판매가가 나오지 않습니다")
    ship = (domestic_shipping_krw(market) if domestic_shipping is None
            else Decimal(str(domestic_shipping)))
    if registration:
        ship = _checked_cost(ship, "국내 배송비")
        return Decimal(_ceil_ten(landed + ship, denom * 100))
    return round((landed + ship) / denom, 2)


def sell_price_parts(buy_price, buy_currency, market, margin_pct, fx_rates=None, shipping_fee=None, *, registration=False) -> dict:
    """Y7-J(오너 2026-10-10) — `calc_sell_price`와 **같은 입력·같은 식**의 구성 한 줄(판매가가 어디서 왔나).

    반환 `{cost_krw, fx, forwarder_krw, shipping_krw, shipping_src, customs_pct, landed_krw, domestic_krw,
    commission_pct, margin_pct, sell_krw, line}`. 수수료를 모르면 `line`에 그 사유(값은 지어내지 않음).
    """
    if fx_rates is None:
        fx_rates = _build_fx_rates()
    cur = str(buy_currency or "").upper()
    buy = Decimal(str(buy_price))
    cost = _to_krw(buy, cur, fx_rates)
    fwd = _to_krw(Decimal(os.getenv('FORWARDER_FEE_JPY', '300')), 'JPY', fx_rates)
    ship_src = "배송비 엔진" if shipping_fee is not None else "기본값 — 무게·크기를 몰라서"
    ship = Decimal(str(shipping_fee if shipping_fee is not None else os.getenv('SHIPPING_FEE_DEFAULT', '12000')))
    thr = Decimal(os.getenv('CUSTOMS_THRESHOLD_KRW', '150000'))
    customs = Decimal(os.getenv('CUSTOMS_RATE_DEFAULT', '0.20')) if cost > thr else Decimal('0')
    landed = (cost + fwd + ship) * (Decimal('1') + customs)
    dom = domestic_shipping_krw(market)
    comm, why = commission_pct(market)
    rate = fx_rates.get(f"{cur}KRW") if cur != "KRW" else 1
    out = {"cost_krw": float(cost), "fx": float(rate or 0), "forwarder_krw": float(fwd), "shipping_krw": float(ship),
           "shipping_src": ship_src, "customs_pct": float(customs * 100), "landed_krw": float(landed),
           "domestic_krw": float(dom), "commission_pct": None if comm is None else float(comm),
           "margin_pct": float(margin_pct), "sell_krw": None}
    head = (f"원가 {float(buy):g} {cur}×{float(rate or 0):g} = {float(cost):,.0f}원 + 배대지 {float(fwd):,.0f}원 + 국제배송 "
            f"{float(ship):,.0f}원({ship_src})" + (f" × 관부가세 {float(customs * 100):g}%" if customs else "")
            + f" + 국내배송 {float(dom):,.0f}원")
    if comm is None:
        out["line"] = head + " — 이 마켓 수수료율이 등록돼 있지 않아 판매가를 낼 수 없어요"
        return out
    deductions = f"수수료 {float(comm):g}%"
    if registration:
        try:
            landed = landed_cost_krw(buy, cur, fx_rates=fx_rates, shipping_fee=ship)
            dom = _checked_cost(dom, "국내 배송비")
            comm, margin_pct, card, ads = _registration_quote(market, comm, margin_pct)
        except ValueError as exc:
            out["line"] = head + " — " + str(exc)
            return out
        market_fee = comm - card - ads
        out.update(commission_pct=float(market_fee), total_fee_pct=float(comm), card_pct=float(card),
                   ad_budget_pct=float(ads), margin_pct=float(margin_pct))
        deductions = f"판매 수수료 {market_fee:g}% − 결제 수수료 {card:g}% − 광고비 {ads:g}%"
    denom = (Decimal('100') - comm - Decimal(str(margin_pct))) / Decimal('100')
    if denom <= 0:
        out["line"] = head + f" ÷ (1 − {deductions} − 마진 {float(margin_pct):g}%) — 합이 100% 이상이라 판매가가 없어요"
        return out
    sell = (landed + dom) / denom
    out["sell_krw"] = float(round(sell, 2))
    final = _ceil_ten(landed + dom, denom * 100)
    if registration:
        out["sell_krw"] = final
    # M8-8 축소(오너 2026-10-10): 줄은 식과 결과까지만 — 마진 정의 설명·판매가 대비·원가 대비 숫자는 싣지 않는다.
    #   세 비율은 값으로만 남긴다(`ratios` — 로그·진단용, 화면엔 안 씀). 정의는 `MARGIN_TERMS`.
    out["ratios"] = margin_ratios(final, cost, landed, market, domestic_shipping=dom, commission=comm)
    out["line"] = (head + f" = {float(landed + dom):,.0f}원 ÷ (1 − {deductions} − 마진 {float(margin_pct):g}%)"
                   f" = {float(sell):,.0f}원 → 10원 올림 {final:,}원")
    return out


def reference_market() -> str:
    """마켓이 정해지기 **전에** 값을 보여 줘야 하는 자리(수집 초안·카탈로그 내보내기)가
    쓰는 기준 마켓.

    기본은 쿠팡 — **수수료가 실측된 유일한 마켓**이고 우리 주력이다. 이건 짐작이 아니라
    「어느 마켓 기준으로 보여 주는지」를 고른 것이고, 실제 등록가는 **등록 시점에 그 마켓
    수수료로 다시 난다.** 바꾸려면 `PRICING_REFERENCE_MARKET`.
    """
    return os.getenv("PRICING_REFERENCE_MARKET", "coupang")


def calc_landed_cost(buy_price, buy_currency, margin_pct, fx_rates=None,
                     forwarder_fee=None, shipping_fee=None, customs_rate=None,
                     customs_threshold_krw=None, market=None):
    """(옛 이름) 판매가 — 이제 **실수령 마진 기준**이다.

    ⚠️ 2026-09-20 전까지 이 함수는 **markup**이었다:
    `(랜딩코스트) × (1 + 마진율)`. 마켓수수료도 국내배송비도 없었다.
    오너 결정으로 식이 바뀌었다 — `calc_sell_price`를 그대로 부른다.
    **이름은 남겨 둔다**(호출부가 여럿) 지만 새 코드는 `calc_sell_price`를 쓴다.

    `market`을 안 주면 `reference_market()`(쿠팡) 기준이다.
    """
    return calc_sell_price(
        buy_price, buy_currency, market or reference_market(), margin_pct,
        fx_rates=fx_rates, forwarder_fee=forwarder_fee, shipping_fee=shipping_fee,
        customs_rate=customs_rate, customs_threshold_krw=customs_threshold_krw)


def registration_fx_rates(currency, fx_rates=None):
    """등록 원가에 쓰는 매입 통화와 배대지 엔화만 검증한다. 미리보기 기본값은 전송하지 않는다."""
    currency = str(currency or "").strip().upper()
    from .fx.extra import EXTRA, rates as extra_rates
    if currency not in _FX_KEYS + EXTRA:
        raise ValueError(f"지원하지 않는 통화: {currency}")
    info = None
    if fx_rates is None:
        fx_rates, info = sell_fx_rates()
        if not info:
            raise ValueError("환율 출처를 확인할 수 없어요.")
        if currency in EXTRA:
            # 확장 통화는 12시간 갱신 주기를 넘긴 장애용 캐시로 등록하지 않는다.
            current = extra_rates(fresh_only=True).get(currency)
            if current is None or current != fx_rates.get(currency + "KRW"):
                raise ValueError(f"{currency} 최신 환율을 확인할 수 없어요.")
            info = {**info, currency: {"source": "live"}}
    rates = {}
    required = [currency]
    if Decimal(os.getenv("FORWARDER_FEE_JPY", "300")) != 0 and currency != "JPY":
        required.append("JPY")
    for cur in required:
        key = cur + "KRW"
        if info is not None and info.get(cur, {}).get("source") not in ("live", "env"):
            raise ValueError(f"{cur} 환율이 오래됐거나 확인되지 않았어요. 최신 환율을 확인해 주세요.")
        try:
            rate = Decimal(str(fx_rates.get(key)))
        except (ArithmeticError, ValueError, TypeError):
            raise ValueError(f"{cur} 환율을 확인할 수 없어요.") from None
        if not rate.is_finite() or rate <= 0:
            raise ValueError(f"{cur} 환율을 확인할 수 없어요.")
        rates[key] = rate
    return rates


def send_guard(sell_price_krw, market, *, buy_price=None, buy_currency="", landed_krw=None,
               shipping_fee=None, min_margin_pct=0, fx_rates=None, commission=None) -> dict:
    """마켓에 값을 보내기 **직전** 손해 관문 — 값 수정·등록·할인·규칙이 전부 여기를 지난다(오너 12-18 「손해보는건 절대 안돼」).

    원가(`buy_price`+`buy_currency` 또는 이미 낸 `landed_krw`)로 실수령 마진(`net_margin_pct`)을 내고,
    `min_margin_pct`(기본 0 = 손해만 막음) 미만이면 보낸다고 하지 않는다.
    **모르면 막는다**: 원가·환율·수수료율 중 하나라도 없으면 `ok=False` — 손해인지 아닌지 말할 수 없는 값은 보내지 않는다.

    반환 `{ok, code, reason, net_pct, net_krw, landed_krw, floor_krw}`.
    code: ok | bad_price | cost_unknown | fee_unknown | loss | below_min.
    `floor_krw` = `min_margin_pct`가 남는 가장 낮은 판매가(10원 올림).
    """
    out = {"ok": False, "code": "bad_price", "reason": "판매가가 0보다 커야 해요",
           "net_pct": None, "net_krw": None, "landed_krw": None, "floor_krw": None}
    try:
        sell = Decimal(str(sell_price_krw))
        if not sell.is_finite() or sell <= 0:
            return out
    except Exception:                                              # noqa: BLE001
        return out
    if landed_krw is None:
        try:
            buy = Decimal(str(buy_price))
            if not buy.is_finite() or buy <= 0 or not str(buy_currency or "").strip():
                raise ValueError("원가 없음")
            currency = str(buy_currency).strip().upper()
            try:
                rates = registration_fx_rates(currency, fx_rates)
            except ValueError as exc:
                out.update(code="cost_unknown", reason=str(exc))
                return out
            landed_krw = landed_cost_krw(buy, currency, fx_rates=rates, shipping_fee=shipping_fee)
        except PricingError as exc:
            out.update(code="cost_unknown", reason=str(exc))
            return out
        except Exception as exc:                                   # noqa: BLE001
            why = str(exc) if "지원하지 않는 통화" in str(exc) else "매입가나 통화가 비어 있어요"
            out.update(code="cost_unknown", reason=f"원가를 몰라 손해인지 확인할 수 없어요 — {why}")
            return out
    try:
        landed = Decimal(str(landed_krw))
        if not landed.is_finite() or landed <= 0:
            raise ValueError
    except Exception:                                              # noqa: BLE001
        out.update(code="cost_unknown", reason="원가를 몰라 손해인지 확인할 수 없어요")
        return out
    out["landed_krw"] = float(landed)
    if commission is None:
        commission, why = commission_pct(market)
        if commission is None:
            out.update(code="fee_unknown", reason=f"판매수수료를 몰라 손해인지 확인할 수 없어요 — {why}")
            return out
    try:
        commission = Decimal(str(commission))
        if not commission.is_finite() or not 0 <= commission < 100:
            raise ValueError
    except (ArithmeticError, ValueError):
        out.update(code="fee_unknown", reason="판매수수료율을 확인할 수 없어 보내지 않았어요")
        return out
    try:
        ship = _checked_cost(domestic_shipping_krw(market), "국내 배송비")
        least = _checked_cost(min_margin_pct, "최소 마진율")
    except (ValueError, ArithmeticError) as exc:
        out.update(code="cost_unknown", reason=str(exc) if isinstance(exc, PricingError) else "국내 배송비를 확인해 주세요.")
        return out
    net = net_margin_pct(sell, landed, market, domestic_shipping=ship, commission=commission)
    out["net_pct"] = float(round(net, 2))
    out["net_krw"] = int(round(sell * net / Decimal("100")))
    # 0.01원으로 먼저 반올림하면 경계에서 다시 거부되는 가격을 안내할 수 있다.
    available = Decimal("100") - commission - least
    if available > 0:
        out["floor_krw"] = _ceil_ten(landed + ship, available)
    tail = f" {out['floor_krw']:,}원부터 가능해요" if out["floor_krw"] else ""
    if net < 0:
        loss = f"{-out['net_krw']:,}원" if out["net_krw"] else "1원 미만의"
        out.update(code="loss", reason=f"이 값으로 팔면 {loss} 손해라 보내지 않았어요.{tail}")
    elif net < least:
        out.update(code="below_min", reason=f"남는 비율이 {out['net_pct']:g}%로 최소 {float(least):g}%보다 낮아요.{tail}")
    else:
        out.update(ok=True, code="ok", reason="")
    return out
