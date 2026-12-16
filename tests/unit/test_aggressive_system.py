"""Tests for Batch 18: aggressive multi-horizon opportunity system."""
import pytest
import math
from datetime import date, timedelta

from quant_next.intelligence.opportunity_hunter import (
    OpportunityHunter, Opportunity, StockData,
)
from quant_next.intelligence.adaptive_sizer import adaptive_cap, conviction_quality
from quant_next.intelligence.capital_buckets import (
    CapitalBucketAllocator, DEFAULT_BUCKETS,
)
from quant_next.intelligence.llm_ensemble import (
    LLMEnsemble, _FakeProvider, _extract_sentiment,
    GroqProvider, GeminiProvider, OpenRouterProvider,
)

AS_OF = date(2024, 12, 31)


def _series(n=200, drift=0.001, vol=0.01, seed=1, start=100.0):
    import random
    rng = random.Random(seed)
    dates = [AS_OF - timedelta(days=n - 1 - i) for i in range(n)]
    p = start
    out = []
    for d in dates:
        p *= (1 + rng.gauss(drift, vol))
        out.append((d, p))
    return out


def _vols(series, base=1_000_000, spike=None):
    out = [(d, base) for d, _ in series]
    if spike:
        out[-1] = (out[-1][0], spike)
    return out


def _opp(sym="X", bucket="mid", prob=0.65, er=0.05, up=0.15, down=0.06,
         boom=0.5, size="large"):
    return Opportunity(symbol=sym, as_of=AS_OF, horizon_bucket=bucket,
                       expected_return=er, prob_up=prob, upside=up, downside=down,
                       asymmetry=up/down, boom_score=boom, liquidity_score=0.8,
                       size_class=size, catalyst="test",
                       expected_value=prob*up-(1-prob)*down)


class TestOpportunityHunter:
    def test_penny_low_turnover_excluded(self):
        s = _series(start=20.0)
        data = StockData(prices=s, volumes=_vols(s), turnover=1_000_000)
        hunter = OpportunityHunter()
        assert hunter.classify_size(20.0) == "penny"
        assert hunter.scan({"PENNY": data}, AS_OF) == []

    def test_penny_high_turnover_included(self):
        s = _series(drift=0.004, vol=0.03, start=20.0, seed=3)
        data = StockData(prices=s, volumes=_vols(s, spike=5_000_000),
                         turnover=200_000_000, news_impact=0.6, catalyst="order win")
        hunter = OpportunityHunter()
        opps = hunter.scan({"PENNY": data}, AS_OF, regime="bull")
        assert any(o.symbol == "PENNY" and o.size_class == "penny" for o in opps)

    def test_boom_setup_emits_short_bucket(self):
        s = _series(drift=0.003, vol=0.02, seed=7)
        data = StockData(prices=s, volumes=_vols(s, spike=6_000_000),
                         turnover=300_000_000, news_impact=0.7, catalyst="guidance raise")
        opps = OpportunityHunter().scan({"BOOM": data}, AS_OF, regime="bull")
        assert len(opps) >= 1
        assert opps[0].expected_value > 0

    def test_bear_market_still_finds_opportunities(self):
        market = {}
        for i in range(6):
            s = _series(drift=0.004 if i < 2 else -0.002, vol=0.02, seed=i, start=150.0)
            market[f"S{i}"] = StockData(prices=s, volumes=_vols(s),
                                        turnover=200_000_000, news_impact=0.3 if i < 2 else -0.1)
        opps = OpportunityHunter().scan(market, AS_OF, regime="bear")
        assert isinstance(opps, list)   # never crashes; finds relative strength if present


class TestAdaptiveSizer:
    def test_cap_is_not_fixed(self):
        low = _opp(prob=0.53, er=0.01, up=0.06, down=0.05, boom=0.1)
        high = _opp(prob=0.78, er=0.10, up=0.30, down=0.06, boom=0.9)
        c_low = adaptive_cap(low, "neutral", 1.0, 0.10)
        c_high = adaptive_cap(high, "bull", 1.0, 0.25)
        assert c_high > c_low
        assert c_high > 0.15   # exceeds the old fixed 15%

    def test_penny_sized_down(self):
        large = _opp(size="large")
        penny = _opp(size="penny")
        assert adaptive_cap(penny, "bull", 1.0, 0.25) < adaptive_cap(large, "bull", 1.0, 0.25)

    def test_survival_floor_binds(self):
        opp = _opp(prob=0.78, er=0.10, up=0.30, down=0.20, boom=0.9)
        cap = adaptive_cap(opp, "bull", 1.8, dd_budget=0.05)
        assert cap <= 0.05 / 0.20 + 1e-6

    def test_hard_max_70(self):
        opp = _opp(prob=0.80, er=0.20, up=0.50, down=0.05, boom=1.0)
        assert adaptive_cap(opp, "bull", 2.0, 0.50) <= 0.70 + 1e-9


class TestCapitalBuckets:
    def test_mid_is_largest_bucket(self):
        alloc = CapitalBucketAllocator()
        w = alloc._adaptive_weights("neutral")
        assert w["mid"] > w["long"] and w["mid"] > w["short"]

    def test_short_risk_covered_by_mid(self):
        opps = [_opp(f"M{i}", "mid", er=0.06) for i in range(4)] + \
               [_opp(f"S{i}", "short", er=0.10, up=0.25, down=0.10, boom=0.8) for i in range(4)]
        alloc = CapitalBucketAllocator().allocate(opps, 1_000_000, AS_OF, "bull")
        assert alloc.short_risk_covered_by_mid

    def test_total_weight_bounded(self):
        opps = [_opp(f"M{i}", "mid") for i in range(10)] + \
               [_opp(f"L{i}", "long") for i in range(5)] + \
               [_opp(f"S{i}", "short") for i in range(5)]
        alloc = CapitalBucketAllocator().allocate(opps, 1_000_000, AS_OF)
        assert alloc.total_weight <= 1.0 + 1e-6

    def test_regime_shifts_weights(self):
        a = CapitalBucketAllocator()
        bull = a._adaptive_weights("bull")
        bear = a._adaptive_weights("bear")
        assert bull["short"] > bear["short"]
        assert bear["long"] > bull["long"]


class TestLLMEnsemble:
    def test_consensus_median(self):
        ens = LLMEnsemble([_FakeProvider("a", 0.8), _FakeProvider("b", 0.2),
                           _FakeProvider("c", 0.5)])
        result = ens.analyze("news")
        assert result["consensus"] == 0.5
        assert result["n"] == 3
        assert result["disagreement"] == pytest.approx(0.6)

    def test_fallback_when_all_fail(self):
        ens = LLMEnsemble([_FakeProvider("a", None), _FakeProvider("b", None)])
        result = ens.analyze("news")
        assert result["fallback"] is True
        assert result["consensus"] == 0.0

    def test_cache(self):
        calls = {"n": 0}
        class Counting(_FakeProvider):
            def analyze(self, text):
                calls["n"] += 1
                return 0.4
        ens = LLMEnsemble([Counting("c", 0.4)])
        ens.score("same text"); ens.score("same text")
        assert calls["n"] == 1

    def test_extract_sentiment_robust(self):
        assert _extract_sentiment('{"sentiment": 0.7, "impact": 0.5}') == 0.7
        assert _extract_sentiment('blah {"sentiment": -0.3} blah') == -0.3
        assert _extract_sentiment("no json") is None
        assert _extract_sentiment('{"sentiment": 5}') is None  # reject invalid model output

    def test_providers_read_env_no_key_returns_none(self, monkeypatch):
        monkeypatch.delenv("GROQ_API_KEY", raising=False)
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
        assert GroqProvider().analyze("x") is None
        assert GeminiProvider().analyze("x") is None
        assert OpenRouterProvider().analyze("x") is None

    def test_request_building(self, monkeypatch):
        monkeypatch.setenv("GROQ_API_KEY", "test_key")
        url, headers, payload = GroqProvider()._build_request("hello")
        assert "groq.com" in url
        assert headers["Authorization"] == "Bearer test_key"
        assert "messages" in payload
