"""tests/test_keyword_optimizer.py — 키워드 입찰 최적화 테스트 (Phase 144)."""
from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setenv("ADAPTER_DRY_RUN", "1")


@pytest.fixture
def connected(monkeypatch):
    from src.ads import keyword_optimizer as kw
    monkeypatch.setenv("ADAPTER_DRY_RUN", "0")
    monkeypatch.setattr(kw, "_credentials", lambda: ("test", "test", "test"))
    monkeypatch.setattr(kw.naver_shopping, "is_configured", lambda: True)
    monkeypatch.setattr(kw.naver_shopping, "search_domestic", lambda term, limit: {"total": 4321})
    return kw


@pytest.mark.parametrize("term", ["에코백", "유니클로", "처음 보는 단어"])
def test_no_synthetic_metrics(term):
    from src.ads.keyword_optimizer import get_keyword_metrics, recommend_bids
    result = get_keyword_metrics([term])
    metric, = result
    assert metric.keyword == term
    assert metric.monthly_search is metric.product_count is None
    assert metric.competition is metric.avg_cpc_krw is None
    assert recommend_bids(result) == []
    assert metric.to_dict()["monthly_search"] is None


def test_exact_keyword_only_and_independent_shopping_totals(connected, monkeypatch):
    import base64
    import io
    import json
    def response(req, timeout):
        assert len(base64.b64decode(req.get_header("X-signature"))) == 32
        return io.BytesIO(json.dumps({"keywordList": [
            dict(relKeyword="다른키워드", monthlyPcQcCnt=9999, monthlyMobileQcCnt=20000),
            dict(relKeyword="에코백", monthlyPcQcCnt=1000, monthlyMobileQcCnt=234),
            dict(relKeyword="나이키", monthlyPcQcCnt="< 10", monthlyMobileQcCnt=25),
            dict(relKeyword="가방", monthlyPcQcCnt=0, monthlyMobileQcCnt=0),
        ]}).encode())
    monkeypatch.setattr(connected.urllib.request, "urlopen", response)
    metrics = connected.get_keyword_metrics(["에코 백", "나이키", "가방", "신발"])
    assert [m.monthly_search for m in metrics] == [1234, None, 0, None]
    assert all(m.product_count == 4321 and m.avg_cpc_krw is None for m in metrics)


def test_ads_failure_never_masks_shopping_total(connected, monkeypatch):
    def fail(*args, **kwargs):
        raise TimeoutError()
    monkeypatch.setattr(connected.urllib.request, "urlopen", fail)
    m, = connected.get_keyword_metrics(["신발"])
    assert m.monthly_search is None and m.product_count == 4321


def test_missing_customer_does_not_call_ads(connected, monkeypatch):
    monkeypatch.setattr(connected, "_credentials", lambda: ("test", "test", ""))
    monkeypatch.setattr(connected.urllib.request, "urlopen", lambda *a, **kw: pytest.fail("unexpected call"))
    assert connected.get_keyword_metrics(["신발"])[0].monthly_search is None


class TestMatchKeywordsToProduct:
    def test_returns_sorted_by_match_score(self):
        from src.ads.keyword_optimizer import match_keywords_to_product
        kws = ["유니클로", "나이키", "에어포스", "에코백"]
        result = match_keywords_to_product("나이키 에어포스 240", kws)
        scores = [m.match_score for m in result]
        assert scores == sorted(scores, reverse=True), "매칭 점수 내림차순 정렬 실패"

    def test_high_overlap_keyword_gets_high_score(self):
        from src.ads.keyword_optimizer import match_keywords_to_product
        result = match_keywords_to_product("유니클로 플리스 자켓", ["유니클로"])
        m = result[0]
        assert m.match_score > 0, "유니클로 ↔ 유니클로 플리스 자켓 매칭 점수=0"


class TestRecommendBids:
    def test_recommended_bid_within_bounds(self):
        from src.ads.keyword_optimizer import KeywordMetrics, recommend_bids
        metrics = [KeywordMetrics("상품", avg_cpc_krw=250, clicks=100, conversions=4)]
        bids = recommend_bids(metrics, target_cpa_krw=5000)
        assert len(bids) == 1
        for b in bids:
            avg_cpc = b["avg_cpc_krw"]
            rec_bid = b["recommended_bid_krw"]
            assert rec_bid >= 50, "최소 입찰가 50원 미만"
            assert rec_bid >= avg_cpc * 0.7 - 1, f"입찰가 {rec_bid} < avg_cpc*0.7 {avg_cpc*0.7}"
            assert rec_bid <= avg_cpc * 1.3 + 1, f"입찰가 {rec_bid} > avg_cpc*1.3 {avg_cpc*1.3}"

    def test_returns_list_of_dicts(self):
        from src.ads.keyword_optimizer import KeywordMetrics, recommend_bids
        metrics = [KeywordMetrics("에코백", avg_cpc_krw=250, clicks=100, conversions=4)]
        bids = recommend_bids(metrics)
        assert len(bids) == 1
        assert "keyword" in bids[0]
        assert "recommended_bid_krw" in bids[0]


class TestSuggestNegativeKeywords:
    def test_zero_revenue_keyword_is_negative(self):
        from src.ads.keyword_optimizer import suggest_negative_keywords
        data = [
            {"keyword": "브랜드명 짝퉁", "cost_krw": 5000.0, "revenue_krw": 0.0},
            {"keyword": "유니클로", "cost_krw": 3000.0, "revenue_krw": 15000.0},
        ]
        negatives = suggest_negative_keywords(data)
        assert "브랜드명 짝퉁" in negatives
        assert "유니클로" not in negatives

    def test_very_low_roas_is_negative(self):
        from src.ads.keyword_optimizer import suggest_negative_keywords
        data = [
            {"keyword": "저효율 키워드", "cost_krw": 10000.0, "revenue_krw": 100.0},  # ROAS=0.01
        ]
        negatives = suggest_negative_keywords(data)
        assert "저효율 키워드" in negatives

    def test_empty_keyword_ignored(self):
        from src.ads.keyword_optimizer import suggest_negative_keywords
        data = [{"keyword": "", "cost_krw": 1000.0, "revenue_krw": 0.0}]
        negatives = suggest_negative_keywords(data)
        assert "" not in negatives

    def test_no_cost_not_negative(self):
        from src.ads.keyword_optimizer import suggest_negative_keywords
        data = [{"keyword": "아직 시작 안 함", "cost_krw": 0.0, "revenue_krw": 0.0}]
        negatives = suggest_negative_keywords(data)
        assert "아직 시작 안 함" not in negatives


class TestKeywordOptimizerStats:
    def test_stats_returns_dict(self):
        from src.ads.keyword_optimizer import keyword_optimizer_stats
        s = keyword_optimizer_stats()
        assert isinstance(s, dict)
        assert "provider" in s
        assert "target_roas" in s
        assert not s["shopping_connected"] and not s["ads_connected"]
        assert s["provider"] is None


def test_shopping_failure_does_not_mask_search_volume(connected, monkeypatch):
    def fail(*args, **kwargs):
        raise TimeoutError()
    monkeypatch.setattr(connected.naver_shopping, "search_domestic", fail)
    monkeypatch.setattr(connected, "_monthly_counts", lambda words: {"신발": 20})
    metric, = connected.get_keyword_metrics(["신발"])
    assert metric.monthly_search == 20 and metric.product_count is None
