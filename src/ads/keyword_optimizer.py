"""네이버 쇼핑 상품 수와 검색광고 월 검색량. 관측값이 없으면 None을 유지한다."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass
from http.client import HTTPException
from typing import Any, Dict, List

from src.sourcing import naver_shopping

_TARGET_ROAS = float(os.getenv("ADS_TARGET_ROAS", "3.0"))

# 네거티브 키워드 기준: ROAS가 목표의 _NEGATIVE_KW_ROAS_RATIO 이하이면 네거티브 후보
_NEGATIVE_KW_ROAS_RATIO = 0.1  # 목표 ROAS의 10% 이하 → 네거티브 제안

# ---------------------------------------------------------------------------
# 도메인 모델
# ---------------------------------------------------------------------------


@dataclass
class KeywordMetrics:
    """키워드 성과 지표."""
    keyword: str
    monthly_search: int | None = None
    product_count: int | None = None
    competition: float | None = None     # 0.0(낮음) ~ 1.0(높음)
    avg_cpc_krw: float | None = None
    impressions: int = 0
    clicks: int = 0
    cost_krw: float = 0.0
    revenue_krw: float = 0.0
    conversions: int = 0
    match_score: float = 0.0     # 상품-키워드 매칭 점수 (0~1)

    @property
    def roas(self) -> float:
        return self.revenue_krw / self.cost_krw if self.cost_krw > 0 else 0.0

    @property
    def cpa_krw(self) -> float:
        return self.cost_krw / self.conversions if self.conversions > 0 else 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "keyword": self.keyword,
            "monthly_search": self.monthly_search,
            "product_count": self.product_count,
            "competition": self.competition,
            "avg_cpc_krw": self.avg_cpc_krw,
            "impressions": self.impressions,
            "clicks": self.clicks,
            "cost_krw": round(self.cost_krw),
            "revenue_krw": round(self.revenue_krw),
            "conversions": self.conversions,
            "roas": round(self.roas, 2),
            "cpa_krw": round(self.cpa_krw),
            "match_score": round(self.match_score, 2),
        }


def _credentials():
    return (os.getenv("NAVER_SEARCHAD_API_KEY", "").strip(),
            (os.getenv("NAVER_SEARCHAD_API_SECRET") or os.getenv("NAVER_SEARCHAD_SECRET") or "").strip(),
            os.getenv("NAVER_SEARCHAD_CUSTOMER_ID", "").strip())


def keyword_optimizer_stats() -> Dict[str, Any]:
    live = os.getenv("ADAPTER_DRY_RUN") != "1"
    ads = live and all(_credentials())
    shopping = live and naver_shopping.is_configured()
    return {"provider": "naver_searchad" if ads else ("naver_shopping" if shopping else None),
            "ads_connected": ads, "shopping_connected": shopping, "target_roas": _TARGET_ROAS}


def _normalized(keyword):
    return "".join(keyword.split()).casefold()


def _monthly_counts(keywords):
    """검색광고가 함께 반환하는 유사어와 ‘10 미만’은 정확한 검색량에 넣지 않는다."""
    key, secret, customer = _credentials()
    counts = {}
    for start in range(0, len(keywords), 5):
        batch = {_normalized(kw) for kw in keywords[start:start + 5]}
        timestamp = str(int(time.time() * 1000))
        digest = hmac.new(secret.encode(), f"{timestamp}.GET./keywordstool".encode(), hashlib.sha256)
        query = urllib.parse.urlencode({"hintKeywords": ",".join(sorted(batch)), "showDetail": 1})
        req = urllib.request.Request("https://api.naver.com/keywordstool?" + query, headers={
            "X-Timestamp": timestamp, "X-API-KEY": key, "X-Customer": customer,
            "X-Signature": base64.b64encode(digest.digest()).decode("ascii"),
        })
        try:
            with urllib.request.urlopen(req, timeout=4) as response:
                entries = json.load(response)["keywordList"]
            for entry in entries:
                name = _normalized(entry.get("relKeyword") or "")
                pc, mobile = str(entry.get("monthlyPcQcCnt")), str(entry.get("monthlyMobileQcCnt"))
                if name in batch and pc.isdecimal() and mobile.isdecimal():
                    counts[name] = int(pc) + int(mobile)
        except (OSError, HTTPException, KeyError, AttributeError, ValueError, TypeError):
            continue
    return counts


def get_keyword_metrics(keywords: List[str], *, include_shopping=True) -> List[KeywordMetrics]:
    terms = list(dict.fromkeys(k.strip() for k in keywords if isinstance(k, str) and k.strip()))[:10]
    stats = keyword_optimizer_stats()
    counts = _monthly_counts(terms) if stats["ads_connected"] else {}
    metrics = []
    for keyword in terms:
        total = None
        if include_shopping and stats["shopping_connected"]:
            try:
                total = naver_shopping.search_domestic(keyword, limit=1).get("total")
            except (OSError, HTTPException, AttributeError, ValueError, TypeError):
                total = None
        metrics.append(KeywordMetrics(keyword, monthly_search=counts.get(_normalized(keyword)),
                                      product_count=total))
    return metrics


def get_keyword_trends(keywords: List[str], period: str = "month") -> List[Dict[str, Any]]:
    """기존 호출자용. 기간 환산이나 관측되지 않은 시계열은 반환하지 않는다."""
    return [{"keyword": m.keyword, "period": "month", "monthly_search": m.monthly_search,
             "product_count": m.product_count} for m in get_keyword_metrics(keywords)]


def get_rising_keywords(limit: int = 8) -> list:
    return []


def get_related_keywords(keyword: str) -> dict:
    return {"related": [], "expanded": [], "longtail": []}


def match_keywords_to_product(product_name: str, candidate_keywords: List[str]) -> List[KeywordMetrics]:
    """상품명과 키워드의 단어 겹침 정도를 비교한다."""
    metrics_list = get_keyword_metrics(candidate_keywords)
    product_tokens = set(product_name.lower().split())

    for m in metrics_list:
        kw_tokens = set(m.keyword.lower().split())
        overlap = len(product_tokens & kw_tokens)
        union = len(product_tokens | kw_tokens)
        jaccard = overlap / union if union > 0 else 0.0
        m.match_score = jaccard

    # 매칭 점수 내림차순 정렬
    metrics_list.sort(key=lambda x: x.match_score, reverse=True)
    return metrics_list


def recommend_bids(metrics: List[KeywordMetrics], target_cpa_krw: float = 5000.0) -> List[Dict[str, Any]]:
    """목표 CPA 기반 입찰가 추천.

    recommended_bid = target_cpa × conversion_rate (실제 전환율)
    단, avg_cpc 기준 ±30% 범위로 클리핑.
    """
    results = []
    for m in metrics:
        if not m.avg_cpc_krw or not m.clicks or not m.conversions:
            continue
        recommended_bid = int(target_cpa_krw * m.conversions / m.clicks)
        # avg_cpc 기준으로 ±30% 클리핑
        lower = int(m.avg_cpc_krw * 0.7)
        upper = int(m.avg_cpc_krw * 1.3)
        recommended_bid = max(lower, min(recommended_bid, upper))
        recommended_bid = max(recommended_bid, 50)  # 최소 50원

        results.append({
            "keyword": m.keyword,
            "monthly_search": m.monthly_search,
            "competition": m.competition,
            "avg_cpc_krw": m.avg_cpc_krw,
            "recommended_bid_krw": recommended_bid,
            "match_score": m.match_score,
        })
    return results


def suggest_negative_keywords(performance_data: List[Dict[str, Any]]) -> List[str]:
    """네거티브 키워드 자동 제안.

    ROAS=0 (비용 발생, 매출 없음) 이거나 전환율 극히 낮은 검색어를 제안.

    Args:
        performance_data: [{"keyword": str, "cost_krw": float, "revenue_krw": float, ...}]
    Returns:
        네거티브 키워드 목록
    """
    negatives = []
    for item in performance_data:
        cost = item.get("cost_krw", 0.0)
        revenue = item.get("revenue_krw", 0.0)
        keyword = item.get("keyword", "")

        if not keyword:
            continue

        # 비용 발생했는데 매출 0 → 네거티브 후보
        if cost > 0 and revenue == 0:
            negatives.append(keyword)
        # ROAS < 목표의 _NEGATIVE_KW_ROAS_RATIO 이하 → 네거티브 후보
        elif cost > 0 and (revenue / cost) < (_TARGET_ROAS * _NEGATIVE_KW_ROAS_RATIO):
            negatives.append(keyword)

    return list(set(negatives))
