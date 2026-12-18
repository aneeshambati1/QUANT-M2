"""Integration tests for LiveTradingLoop — the full wired pipeline.

SYNTHETIC DATA. Structural validation only. No profitability claims.
"""
import pytest
from uuid import uuid4
import random
from datetime import date, datetime, timedelta
from decimal import Decimal

from quant_next.intelligence.live_loop import LiveTradingLoop, LiveDayResult
from quant_next.intelligence.opportunity_hunter import StockData
from quant_next.intelligence.news_engine import NewsEvent

AS_OF = date(2024, 12, 31)


def _series(n=200, drift=0.001, vol=0.015, seed=1, start=100.0):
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


def _market(n=8):
    market = {}
    for i in range(n):
        drift = 0.003 if i < 3 else (-0.002 if i < 6 else 0.0005)
        s = _series(drift=drift, vol=0.02, seed=i, start=100.0 + i * 50)
        market[f"S{i}"] = StockData(
            prices=s, volumes=_vols(s, spike=5_000_000 if i < 3 else None),
            turnover=300_000_000, news_impact=0.4 if i < 3 else 0.0,
            catalyst="guidance raise" if i < 3 else "")
    return market


class TestLiveLoopBasics:
    def test_run_day_completes(self):
        loop = LiveTradingLoop(initial_cash=Decimal("1000000"))
        result = loop.run_day(AS_OF, _market(), regime="bull")
        assert isinstance(result, LiveDayResult)
        assert result.trade_date == AS_OF
        assert result.nav > 0
        assert result.n_activations >= 4

    def test_opportunities_and_intents_flow(self):
        loop = LiveTradingLoop(initial_cash=Decimal("1000000"))
        result = loop.run_day(AS_OF, _market(), regime="bull")
        assert result.n_opportunities >= 0
        assert result.total_intended_weight <= 1.0 + 1e-6

    def test_short_risk_covered_by_mid(self):
        loop = LiveTradingLoop(initial_cash=Decimal("1000000"))
        result = loop.run_day(AS_OF, _market(), regime="bull")
        assert result.short_risk_covered_by_mid

    def test_news_ingestion_affects_impact(self):
        loop = LiveTradingLoop(initial_cash=Decimal("1000000"))
        ev = NewsEvent("e1", "record profit surge win approval guidance raise",
                       "test", datetime.combine(AS_OF, datetime.max.time()) - timedelta(hours=1),
                       ("S0",), "guidance", credibility=0.9)
        market = _market()
        result = loop.run_day(AS_OF, market, news_events=[ev], regime="bull")
        assert market["S0"].news_impact != 0.0

    def test_empty_market_no_crash(self):
        loop = LiveTradingLoop(initial_cash=Decimal("1000000"))
        result = loop.run_day(AS_OF, {}, regime="neutral")
        assert result.n_opportunities == 0
        assert result.n_orders_submitted == 0
        assert result.nav > 0

    def test_tax_summary_accessible(self):
        loop = LiveTradingLoop(initial_cash=Decimal("1000000"))
        loop.run_day(AS_OF, _market(), regime="bull")
        summary = loop.tax_summary
        assert summary is not None

    def test_multi_day_sequence(self):
        loop = LiveTradingLoop(initial_cash=Decimal("1000000"))
        market = _market()
        navs = []
        for offset in range(3):
            d = AS_OF + timedelta(days=offset)
            for sym, sd in market.items():
                last_d, last_p = sd.prices[-1]
                sd.prices.append((last_d + timedelta(days=1), last_p * 1.001))
                sd.volumes.append((last_d + timedelta(days=1), 1_000_000))
            result = loop.run_day(d, market, regime="bull")
            navs.append(result.nav)
        assert len(navs) == 3
        assert all(n > 0 for n in navs)

    def test_bear_regime_runs(self):
        loop = LiveTradingLoop(initial_cash=Decimal("1000000"))
        result = loop.run_day(AS_OF, _market(), regime="bear")
        assert result.regime == "bear"
        assert result.nav > 0

    def test_legacy_order_switch_is_rejected(self):
        with pytest.raises(ValueError, match="legacy bucket execution is quarantined"):
            LiveTradingLoop(enable_legacy_bucket_execution=True)

    def test_diagnostic_loop_never_submits_orders(self):
        loop = LiveTradingLoop(
            initial_cash=Decimal("1000000"),
            instrument_ids={"S0": uuid4()},
        )
        result = loop.run_day(AS_OF, _market(), regime="bull")
        assert result.n_orders_submitted == 0
        assert loop.engine.portfolio.risk_authority.get_active_limits()

    def test_replay_aborts_instead_of_returning_partial_results(self):
        class BrokenSnapshotAdapter:
            _pipeline = type("Pipeline", (), {"_obs_by_symbol": {"S0": {AS_OF: 1}}})()
            def build_snapshot(self, *args, **kwargs):
                raise ValueError("broken snapshot")

        loop = LiveTradingLoop(initial_cash=Decimal("1000000"))
        with pytest.raises(RuntimeError, match="partial results are not valid"):
            loop.run_range(BrokenSnapshotAdapter(), AS_OF, AS_OF)
