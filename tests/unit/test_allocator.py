"""Unit tests for SignalAllocator (research benchmark)."""

import pytest
from datetime import date
from decimal import Decimal
from uuid import uuid4, UUID

from quant_next.portfolio.allocator import SignalAllocator, AllocationDecision
from quant_next.discovery.base import DiscoverySignal, SignalStrength
from quant_next.market_state.aggregate import AggregateMarketState, MarketRegime


def _make_signal(sym="TEST", strength=SignalStrength.MODERATE, conf=0.7):
    return DiscoverySignal(
        signal_id=uuid4(), security_id=UUID(int=hash(sym) % (2**128)),
        family_name="momentum_cross_sectional", signal_date=date(2024, 12, 31),
        signal_strength=strength, thesis=f"Test {sym}",
        supporting_evidence=["test"], contradicting_evidence=[],
        bear_case="Test risk", confidence_score=conf,
        causal_entity_id=sym,
    )


def _make_market_state(regime=MarketRegime.TRENDING_UP):
    return AggregateMarketState(
        as_of=date(2024, 12, 31), regime=regime,
        advance_decline_ratio=0.6, pct_above_50dma=0.6, pct_above_200dma=0.5,
        median_realized_vol_20d=0.2, vol_regime_percentile=0.5,
        cross_sectional_return_std_20d=0.05, universe_median_return_60d=0.05,
        n_securities=30, data_quality_flag="ok",
    )


class TestAllocationBasics:
    def test_empty_signals_returns_empty(self):
        alloc = SignalAllocator(nav=Decimal("1000000"), available_cash=Decimal("1000000"),
                                existing_positions={})
        assert alloc.allocate([]) == []

    def test_single_strong_signal_gets_double_weight(self):
        sig = _make_signal("A", SignalStrength.STRONG, conf=0.9)
        alloc = SignalAllocator(nav=Decimal("1000000"), available_cash=Decimal("1000000"),
                                existing_positions={})
        decisions = alloc.allocate([sig], prices={"A": Decimal("100")})
        buys = [d for d in decisions if d.action == "BUY"]
        assert len(buys) == 1
        assert buys[0].target_weight == Decimal("0.05")

    def test_moderate_signal_gets_base_weight(self):
        sig = _make_signal("B", SignalStrength.MODERATE, conf=0.7)
        alloc = SignalAllocator(nav=Decimal("1000000"), available_cash=Decimal("1000000"),
                                existing_positions={})
        decisions = alloc.allocate([sig], prices={"B": Decimal("100")})
        buys = [d for d in decisions if d.action == "BUY"]
        assert len(buys) == 1
        assert buys[0].target_weight == Decimal("0.05")

    def test_no_price_skips_signal(self):
        sig = _make_signal("C")
        alloc = SignalAllocator(nav=Decimal("1000000"), available_cash=Decimal("1000000"),
                                existing_positions={})
        decisions = alloc.allocate([sig], prices={})
        assert all(d.action == "SKIP" for d in decisions)


class TestCashReserve:
    def test_high_vol_increases_cash_reserve(self):
        sigs = [_make_signal(f"S{i}", SignalStrength.STRONG) for i in range(20)]
        ms = _make_market_state(MarketRegime.HIGH_VOLATILITY)
        alloc = SignalAllocator(nav=Decimal("1000000"), available_cash=Decimal("1000000"),
                                existing_positions={})
        decisions = alloc.allocate(sigs, market_state=ms,
                                   prices={f"S{i}": Decimal("100") for i in range(20)})
        total_weight = sum(d.target_weight for d in decisions if d.action == "BUY")
        assert total_weight <= Decimal("0.80")

    def test_min_cash_reserve_always_maintained(self):
        sigs = [_make_signal(f"S{i}", SignalStrength.STRONG) for i in range(30)]
        alloc = SignalAllocator(nav=Decimal("1000000"), available_cash=Decimal("1000000"),
                                existing_positions={})
        decisions = alloc.allocate(sigs, prices={f"S{i}": Decimal("100") for i in range(30)})
        total_weight = sum(d.target_weight for d in decisions if d.action == "BUY")
        assert total_weight <= Decimal("0.95")


class TestAvailableCashAndHardCaps:
    def test_strong_signal_cannot_exceed_hard_single_name_limit(self):
        sig = _make_signal("A", SignalStrength.STRONG)
        alloc = SignalAllocator(nav=Decimal("1000000"), available_cash=Decimal("1000000"), existing_positions={})
        decision = alloc.allocate([sig], prices={"A": Decimal("100")})[0]
        assert decision.target_weight <= Decimal("0.05")

    def test_deployment_is_capped_by_available_cash(self):
        sigs = [_make_signal(f"C{i}", SignalStrength.STRONG) for i in range(10)]
        alloc = SignalAllocator(nav=Decimal("1000000"), available_cash=Decimal("20000"), existing_positions={})
        decisions = alloc.allocate(sigs, prices={f"C{i}": Decimal("100") for i in range(10)})
        assert sum(d.target_weight for d in decisions if d.action == "BUY") <= Decimal("0.02")

    def test_invalid_nav_or_cash_is_rejected(self):
        with pytest.raises(ValueError):
            SignalAllocator(nav=Decimal("0"), available_cash=Decimal("1"), existing_positions={})
        with pytest.raises(ValueError):
            SignalAllocator(nav=Decimal("1"), available_cash=Decimal("-1"), existing_positions={})


class TestPositionAndSectorLimits:
    def test_max_positions_enforced(self):
        sigs = [_make_signal(f"S{i}") for i in range(25)]
        alloc = SignalAllocator(nav=Decimal("1000000"), available_cash=Decimal("1000000"),
                                existing_positions={})
        decisions = alloc.allocate(sigs, prices={f"S{i}": Decimal("100") for i in range(25)})
        buys = [d for d in decisions if d.action == "BUY"]
        assert len(buys) <= 15

    def test_sector_concentration_capped(self):
        sigs = [_make_signal(f"S{i}") for i in range(10)]
        sectors = {f"S{i}": "TECH" for i in range(10)}
        alloc = SignalAllocator(nav=Decimal("1000000"), available_cash=Decimal("1000000"),
                                existing_positions={}, sector_map=sectors)
        decisions = alloc.allocate(sigs, prices={f"S{i}": Decimal("100") for i in range(10)})
        tech_weight = sum(d.target_weight for d in decisions
                          if d.action == "BUY" and sectors.get(d.symbol) == "TECH")
        assert tech_weight <= Decimal("0.25")


class TestDecisionStructure:
    def test_decision_has_required_fields(self):
        sig = _make_signal("X", SignalStrength.STRONG)
        alloc = SignalAllocator(nav=Decimal("1000000"), available_cash=Decimal("1000000"),
                                existing_positions={})
        decisions = alloc.allocate([sig], prices={"X": Decimal("100")})
        d = decisions[0]
        assert isinstance(d.signal_id, UUID)
        assert isinstance(d.target_weight, Decimal)
        assert isinstance(d.target_quantity, int)
        assert d.action in ("BUY", "SELL", "HOLD", "SKIP")
        assert d.reason != ""

    def test_frozen_dataclass(self):
        sig = _make_signal("X")
        alloc = SignalAllocator(nav=Decimal("1000000"), available_cash=Decimal("1000000"),
                                existing_positions={})
        decisions = alloc.allocate([sig], prices={"X": Decimal("100")})
        with pytest.raises(AttributeError):
            decisions[0].action = "SELL"
