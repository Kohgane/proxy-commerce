"""스마트스토어(네이버 커머스) 채널 업로드 브리지.

UploadDispatcher._upload_smartstore()가 `from src.channel_sync import smartstore_uploader`로
로드하여 `smartstore_uploader.upload(product_data)`를 호출한다.
실제 등록 로직은 `src.uploaders.NaverSmartStoreUploader`(Phase 17-2, OAuth2)를 재사용한다.
"""
from __future__ import annotations

import os
from typing import Any, Dict

from ._channel_bridge import ChannelCredentialsMissing, run_upload

MARKET_LABEL = "스마트스토어"


def make_uploader():
    """등록이 쓰는 그 업로더 — 사전검증(Y7-G 상세 이미지 CDN 판정)도 이것으로 만든다(같은 스토어 키·같은 릴레이).

    Raises:
        ChannelCredentialsMissing: 네이버 자격증명 미설정
    """
    from src.uploaders.naver_uploader import NaverSmartStoreUploader
    from src.seller_console.market_cred_view import current_naver_account

    # U0b(오너 2026-10-02 정정): 스토어를 고르면(`smartstore:chezgoga`·`smartstore:gocosmos`) 그 스토어 키로 —
    #   `NAVER_<STORE>_CLIENT_ID/SECRET`(없으면 공용 키 폴백 + 경고 — 업로더 `_acct_env`).
    account = current_naver_account()
    up = NaverSmartStoreUploader(account=account) if account else NaverSmartStoreUploader()
    client_id = getattr(up, "client_id", "") or os.getenv("NAVER_COMMERCE_CLIENT_ID", "")
    client_secret = (getattr(up, "client_secret", "")
                     or os.getenv("NAVER_COMMERCE_CLIENT_SECRET", ""))
    if not client_id or not client_secret:
        raise ChannelCredentialsMissing(
            "스마트스토어 자격증명 미설정: "
            "NAVER_CLIENT_ID(또는 NAVER_COMMERCE_CLIENT_ID) / "
            "NAVER_CLIENT_SECRET(또는 NAVER_COMMERCE_CLIENT_SECRET)"
            + (f" · 스토어 전용 NAVER_{account.upper()}_CLIENT_ID/SECRET" if account else "")
        )
    return up


def upload(product_data: Dict[str, Any]) -> Dict[str, Any]:
    """스마트스토어에 상품을 등록하고 {"product_id", "url"}을 반환한다.

    네이버 커머스 자격증명은 NAVER_CLIENT_ID/SECRET 또는 NAVER_COMMERCE_CLIENT_ID/SECRET
    어느 쪽이든 허용한다(코드 경로별 명명 혼용 흡수).

    Raises:
        ChannelCredentialsMissing: 네이버 자격증명 미설정
        ChannelUploadError: 원화 판매가 0 또는 커머스 API 실패
    """
    up = make_uploader()
    # Y7: SKU마다 그 SKU 원가로 **스마트스토어** 판매가를 낸다(쿠팡과 같은 식 하나, 수수료만 마켓별) —
    #   조합형 옵션의 조합별 추가금이 여기서 나온다. SKU가 없으면 입력 그대로(단일 등록 불변).
    from .coupang_uploader import checked_sku_prices, with_sku_prices
    priced = checked_sku_prices(with_sku_prices(product_data, market="smartstore"), "smartstore")
    # Y11-P(오너 2026-10-15): 옵션 가격 폭이 커서 한 상품에 못 담고(판매가 ±50%), **오너가 나누기를 확인한** 묶음이면
    #   묶음마다 따로 등록한다(상품명 끝 「(꼬리)」). 확인 전·묶음이 바뀌었으면 나누지 않는다(업로더가 보류로 돌려준다).
    from src.uploaders import naver_options as _no
    op = _no.plan(priced)
    if op.get("mode") == "hold" and _no.split_approved(priced, op):
        return _upload_split(up, priced, op)
    return run_upload(up, _single_sku_price(priced), required_envs=[], market_label=MARKET_LABEL)


def _single_sku_price(product):
    # 네이버는 단일 조합(분할 묶음 포함)이면 추가금 없이 대표 판매가만 전송한다.
    from src.uploaders.naver_options import single_option_price
    price = single_option_price(product)
    if price:
        return {**product, "sell_price_krw": price}
    return product


def _upload_split(up, priced: Dict[str, Any], op: Dict[str, Any]) -> Dict[str, Any]:
    """확인된 분할 묶음을 차례로 등록. 하나라도 만들어졌으면 성공(만든 번호 전부 + 못 만든 묶음 사유),
    하나도 못 만들었으면 첫 실패를 그대로 올린다(가짜 성공 0)."""
    from ._channel_bridge import ChannelUploadError
    from src.uploaders import naver_options as _no
    made, failed = [], []
    for part in _no.split_products(priced, op):
        suffix = (part.get("naver_split_part") or {}).get("suffix") or ""
        try:
            r = run_upload(up, _single_sku_price(part), required_envs=[], market_label=MARKET_LABEL)
            made.append({**r, "suffix": suffix, "title": part.get("title")})
        except ChannelUploadError as exc:
            failed.append({"suffix": suffix, "error": str(exc), "exc": exc})
    if not made:
        for failure in failed:
            if getattr(failure["exc"], "reason_code", "") == "registration_unknown":
                raise failure["exc"]
        raise failed[0]["exc"] if failed else ChannelUploadError(f"{MARKET_LABEL} 분할 등록: 나눌 묶음이 없어요")
    out = dict(made[0])
    out["split_products"] = [{k: v for k, v in m.items()} for m in made]
    out["split_failed"] = [{"suffix": f["suffix"], "error": f["error"],
                            "reason_code": getattr(f["exc"], "reason_code", "")} for f in failed]
    return out
