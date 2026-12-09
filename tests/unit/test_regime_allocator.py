"""Unit tests for RegimeAwareAllocator."""
import pytest
from datetime import date
from decimal import Decimal
from uuid import uuid4, UUID

from quant_next.portfolio.regime_allocator import (
    RegimeAwareAllocator, RegimeAllocationConfig, DEFAULT_REGIME_CONFIGS,
)
from quant_next.discovery.base import DiscoverySignal, SignalStrength
from quant_next.market_state.aggregate import AggregateMarketState, MarketRegime
from quant_next.research.mechanism_spec import MechanismHorizon


def _sig(sym, family="momentum_cross_sectional", strength=SignalStrength.MODERATE, edge="0.05"):
    return DiscoverySignal(
        signal_id=uuid4(), security_id=UUID(int=hash(sym) % (2**128)),
        family_name=family, signal_date=date(2024, 12, 31),
        signal_strength=strength, thesis=f"Test {sym}",
        supporting_evidence=[], contradicting_evidence=[], bear_case="risk",
        estimated_edge=Decimal(edge), confidence_score=0.8,
        expected_horizon=MechanismHorizon.SHORT_TERM, causal_entity_id=sym,
    )


def _ms(regime):
    return AggregateMarketState(
        as_of=date(2024, 12, 31), regime=regime,
        advance_decline_ratio=0.6, pct_above_50dma=0.6, pct_above_200dma=0.5,
        median_realized_vol_20d=0.2, vol_regime_percentile=0.5,
        cross_sectional_return_std_20d=0.05, universe_median_return_60d=0.05,
        n_securities=30, data_quality_flag="ok",
    )


class TestRegimeWeighting:
    def test_trending_up_favors_momentum(self):
        mom = _sig("M", family="momentum_cross_sectional", edge="0.05")
        rev = _sig("R", family="reversal_cross_sectional", edge="0.05")
        alloc = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {})
        result = alloc.optimize([mom, rev], [], _ms(MarketRegime.TRENDING_UP),
                                prices={"M": Decimal("100"), "R": Decimal("100")})
        scores = {a.symbol: a.marginal_score for a in result.allocations}
        assert scores["M"] > scores["R"]

    def test_trending_down_favors_reversal(self):
        mom = _sig("M", family="momentum_cross_sectional", edge="0.05")
        rev = _sig("R", family="reversal_cross_sectional", edge="0.05")
        alloc = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {})
        result = alloc.optimize([mom, rev], [], _ms(MarketRegime.TRENDING_DOWN),
                                prices={"M": Decimal("100"), "R": Decimal("100")})
        scores = {a.symbol: a.marginal_score for a in result.allocations}
        assert scores["R"] > scores["M"]

    def test_high_vol_favors_vol_timing(self):
        mom = _sig("M", family="momentum_cross_sectional", edge="0.05")
        vol = _sig("V", family="volatility_timing", edge="0.05")
        alloc = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {})
        result = alloc.optimize([mom, vol], [], _ms(MarketRegime.HIGH_VOLATILITY),
                                prices={"M": Decimal("100"), "V": Decimal("100")})
        scores = {a.symbol: a.marginal_score for a in result.allocations}
        assert scores["V"] > scores["M"]


class TestCashReserveOverride:
    def test_high_vol_raises_cash_reserve(self):
        sigs = [_sig(f"S{i}", edge="0.10") for i in range(20)]
        alloc = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {})
        result = alloc.optimize(sigs, [], _ms(MarketRegime.HIGH_VOLATILITY),
                                prices={f"S{i}": Decimal("100") for i in range(20)})
        assert result.cash_weight >= Decimal("0.20")

    def test_low_vol_minimizes_cash(self):
        sigs = [_sig(f"S{i}", edge="0.10") for i in range(20)]
        sectors = {f"S{i}": f"SEC_{i % 7}" for i in range(20)}
        alloc = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {},
                                     sector_map=sectors)
        result = alloc.optimize(sigs, [], _ms(MarketRegime.LOW_VOLATILITY),
                                prices={f"S{i}": Decimal("100") for i in range(20)})
        buys = [a for a in result.allocations if a.action == "BUY"]
        assert len(buys) >= 8, f"Only {len(buys)} buys; diag={result.optimization_diagnostics}"
        assert result.total_deployed_weight >= Decimal("0.60"), \
            f"Deployed={result.total_deployed_weight}, cash={result.cash_weight}"


class TestPositionScaling:
    def test_high_vol_reduces_position_sizes(self):
        sig = _sig("X", edge="0.10", strength=SignalStrength.STRONG)
        alloc_normal = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {})
        r_normal = alloc_normal.optimize([sig], [], _ms(MarketRegime.TRENDING_UP),
                                         prices={"X": Decimal("100")})
        alloc_hv = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {})
        r_hv = alloc_hv.optimize([sig], [], _ms(MarketRegime.HIGH_VOLATILITY),
                                 prices={"X": Decimal("100")})
        w_normal = next(a.target_weight for a in r_normal.allocations if a.action == "BUY")
        w_hv = next(a.target_weight for a in r_hv.allocations if a.action == "BUY")
        assert w_hv < w_normal

    def test_max_positions_override_enforced(self):
        sigs = [_sig(f"S{i}", edge="0.10") for i in range(25)]
        alloc = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {})
        result = alloc.optimize(sigs, [], _ms(MarketRegime.HIGH_VOLATILITY),
                                prices={f"S{i}": Decimal("100") for i in range(25)})
        buys = [a for a in result.allocations if a.action == "BUY"]
        assert len(buys) <= 12


class TestDiagnostics:
    def test_regime_in_diagnostics(self):
        sig = _sig("X", edge="0.05")
        alloc = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {})
        result = alloc.optimize([sig], [], _ms(MarketRegime.MEAN_REVERTING),
                                prices={"X": Decimal("100")})
        assert result.optimization_diagnostics["regime"] == "mean_reverting"
        assert "position_scale" in result.optimization_diagnostics
        assert "cash_reserve_applied" in result.optimization_diagnostics

    def test_no_market_state_uses_transitional(self):
        sig = _sig("X", edge="0.05")
        alloc = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {})
        result = alloc.optimize([sig], [], None, prices={"X": Decimal("100")})
        assert result.optimization_diagnostics["regime"] == "none"


class TestCustomRegimeConfig:
    def test_custom_config_overrides_default(self):
        custom = {MarketRegime.TRENDING_UP: RegimeAllocationConfig(
            family_weight_multiplier={"momentum_cross_sectional": 0.1},
            base_position_scale=0.3, cash_reserve_override=0.40, max_positions_override=5)}
        sigs = [_sig(f"S{i}", edge="0.10") for i in range(10)]
        alloc = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {},
                                     regime_configs=custom)
        result = alloc.optimize(sigs, [], _ms(MarketRegime.TRENDING_UP),
                                prices={f"S{i}": Decimal("100") for i in range(10)})
        assert result.cash_weight >= Decimal("0.35")
        buys = [a for a in result.allocations if a.action == "BUY"]
        assert len(buys) <= 5
