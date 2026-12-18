"""Unit tests for RegimeAwareAllocator."""
import pytest
from datetime import date
from decimal import Decimal
from uuid import uuid4, UUID

from quant_next.portfolio.regime_allocator import (
    RegimeAwareAllocator, RegimeAllocationConfig, DEFAULT_REGIME_CONFIGS,
)
from quant_next.portfolio.strategy_regime_router import RegimeStrategyRoute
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
        assert result.optimization_diagnostics["selected_strategy_family"] == "momentum_cross_sectional"
        assert result.optimization_diagnostics["n_signals_before_route"] == 2
        assert result.optimization_diagnostics["n_signals_after_route"] == 1
        assert {a.family_name for a in result.allocations} == {"momentum_cross_sectional"}
        assert any(a.action == "BUY" and a.symbol == "M" for a in result.allocations)

    def test_mean_reverting_routes_only_reversal_family(self):
        mom = _sig("M", family="momentum_cross_sectional", edge="0.05")
        rev = _sig("R", family="reversal_cross_sectional", edge="0.05")
        alloc = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {})
        result = alloc.optimize(
            [mom, rev], [], _ms(MarketRegime.MEAN_REVERTING),
            prices={"M": Decimal("100"), "R": Decimal("100")},
        )
        assert result.optimization_diagnostics["selected_strategy_family"] == "reversal_cross_sectional"
        assert result.optimization_diagnostics["n_signals_after_route"] == 1
        assert {item.family_name for item in result.allocations} == {"reversal_cross_sectional"}
        assert any(item.action == "BUY" and item.symbol == "R" for item in result.allocations)

    def test_trending_down_holds_new_entries_in_long_only_policy(self):
        mom = _sig("M", family="momentum_cross_sectional", edge="0.05")
        rev = _sig("R", family="reversal_cross_sectional", edge="0.05")
        alloc = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {})
        result = alloc.optimize([mom, rev], [], _ms(MarketRegime.TRENDING_DOWN),
                                prices={"M": Decimal("100"), "R": Decimal("100")})
        assert result.optimization_diagnostics["strategy_route_action"] == "hold_only"
        assert result.optimization_diagnostics["n_selected_family_signals"] == 0
        assert result.optimization_diagnostics["n_signals_observed_only"] == 0
        assert result.optimization_diagnostics["n_signals_after_route"] == 0
        assert not result.optimization_diagnostics["strategy_route_allow_new_entries"]
        assert not any(a.action == "BUY" for a in result.allocations)

    def test_high_vol_selects_volatility_timing_for_observation_only(self):
        mom = _sig("M", family="momentum_cross_sectional", edge="0.05")
        vol = _sig("V", family="volatility_timing", edge="0.05")
        alloc = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {})
        result = alloc.optimize([mom, vol], [], _ms(MarketRegime.HIGH_VOLATILITY),
                                prices={"M": Decimal("100"), "V": Decimal("100")})
        assert result.optimization_diagnostics["selected_strategy_family"] == "volatility_timing"
        assert result.optimization_diagnostics["strategy_route_action"] == "observe_only"
        assert result.optimization_diagnostics["n_selected_family_signals"] == 1
        assert result.optimization_diagnostics["n_signals_observed_only"] == 1
        assert result.optimization_diagnostics["n_signals_after_route"] == 0
        assert not any(a.action == "BUY" for a in result.allocations)


class TestCashReserveOverride:
    def test_high_vol_raises_cash_reserve(self):
        sigs = [_sig(f"S{i}", edge="0.10") for i in range(20)]
        alloc = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {})
        result = alloc.optimize(sigs, [], _ms(MarketRegime.HIGH_VOLATILITY),
                                prices={f"S{i}": Decimal("100") for i in range(20)})
        assert result.cash_weight >= Decimal("0.20")

    def test_low_vol_observes_compression_without_opening_directionless_positions(self):
        sigs = [_sig(f"S{i}", family="volatility_timing", edge="0.10") for i in range(20)]
        alloc = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {})
        result = alloc.optimize(sigs, [], _ms(MarketRegime.LOW_VOLATILITY),
                                prices={f"S{i}": Decimal("100") for i in range(20)})
        assert result.optimization_diagnostics["selected_strategy_family"] == "volatility_timing"
        assert result.optimization_diagnostics["strategy_route_action"] == "observe_only"
        assert result.optimization_diagnostics["n_selected_family_signals"] == 20
        assert result.optimization_diagnostics["n_signals_observed_only"] == 20
        assert result.total_deployed_weight == Decimal("0")
        assert result.cash_weight == Decimal("1")


class TestPositionScaling:
    def test_high_vol_reduces_position_sizes(self):
        sig = _sig("X", edge="0.10", strength=SignalStrength.STRONG)
        alloc_normal = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {})
        r_normal = alloc_normal.optimize([sig], [], _ms(MarketRegime.TRENDING_UP),
                                         prices={"X": Decimal("100")})
        alloc_hv = RegimeAwareAllocator(
            Decimal("1000000"), Decimal("1000000"), {},
            strategy_routes={
                MarketRegime.HIGH_VOLATILITY: RegimeStrategyRoute(
                    "momentum_cross_sectional", True,
                    "Test-only override to exercise position scaling.",
                )
            },
        )
        r_hv = alloc_hv.optimize([sig], [], _ms(MarketRegime.HIGH_VOLATILITY),
                                 prices={"X": Decimal("100")})
        w_normal = next(a.target_weight for a in r_normal.allocations if a.action == "BUY")
        w_hv = next(a.target_weight for a in r_hv.allocations if a.action == "BUY")
        assert w_hv < w_normal

    def test_max_positions_override_enforced(self):
        sigs = [_sig(f"S{i}", edge="0.10") for i in range(25)]
        symbols = [f"S{i}" for i in range(25)]
        alloc = RegimeAwareAllocator(
            Decimal("1000000"), Decimal("1000000"), {},
            sector_map={symbol: f"SEC_{i}" for i, symbol in enumerate(symbols)},
            strategy_routes={
                MarketRegime.HIGH_VOLATILITY: RegimeStrategyRoute(
                    "momentum_cross_sectional", True,
                    "Test-only route to exercise the high-volatility position ceiling.",
                )
            },
        )
        result = alloc.optimize(sigs, [], _ms(MarketRegime.HIGH_VOLATILITY),
                                prices={symbol: Decimal("100") for symbol in symbols})
        buys = [a for a in result.allocations if a.action == "BUY"]
        assert len(buys) == 12


class TestPortfolioHardCaps:
    def test_default_single_name_cap_is_never_exceeded(self):
        sig = _sig("X", edge="0.10", strength=SignalStrength.STRONG)
        alloc = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {})
        result = alloc.optimize(
            [sig], [], _ms(MarketRegime.TRENDING_UP),
            prices={"X": Decimal("100")},
        )
        buy = next(item for item in result.allocations if item.action == "BUY")
        assert buy.target_weight <= Decimal("0.05")

    def test_sector_cap_includes_all_new_allocations(self):
        signals = [
            _sig(f"S{i}", edge="0.10")
            for i in range(12)
        ]
        sector_map = {f"S{i}": "TECH" for i in range(12)}
        alloc = RegimeAwareAllocator(
            Decimal("1000000"), Decimal("1000000"), {},
            sector_map=sector_map,
        )
        result = alloc.optimize(
            signals, [], _ms(MarketRegime.TRENDING_UP),
            prices={f"S{i}": Decimal("100") for i in range(12)},
        )
        buys = [item for item in result.allocations if item.action == "BUY"]
        assert sum((item.target_weight for item in buys), Decimal("0")) <= Decimal("0.25")

    def test_sector_cap_counts_marked_existing_positions(self):
        existing_id = UUID(int=999)
        candidate = _sig("NEW", edge="0.10")
        alloc = RegimeAwareAllocator(
            Decimal("1000000"), Decimal("1000000"),
            {existing_id: {"quantity": Decimal("2000"), "symbol": "OLD"}},
            sector_map={"OLD": "TECH", "NEW": "TECH"},
        )
        result = alloc.optimize(
            [candidate], [], _ms(MarketRegime.TRENDING_UP),
            prices={"OLD": Decimal("100"), "NEW": Decimal("100")},
        )
        buy = next(item for item in result.allocations if item.action == "BUY")
        assert buy.target_weight <= Decimal("0.05")
        assert result.total_deployed_weight <= Decimal("0.25")

    def test_extreme_decimal_edge_cannot_overflow_float_score(self):
        sig = _sig("X", edge="1e10000")
        alloc = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {})
        with pytest.raises(ValueError, match="non-finite estimated edge"):
            alloc.optimize(
                [sig], [], _ms(MarketRegime.TRENDING_UP),
                prices={"X": Decimal("100")},
            )

    def test_missing_incumbent_mark_fails_closed(self):
        existing_id = UUID(int=1001)
        alloc = RegimeAwareAllocator(
            Decimal("1000000"), Decimal("800000"),
            {existing_id: {"quantity": Decimal("100"), "symbol": "OLD"}},
        )
        with pytest.raises(ValueError, match="missing or invalid current mark"):
            alloc.optimize(
                [_sig("NEW")], [], _ms(MarketRegime.TRENDING_UP),
                prices={"NEW": Decimal("100")},
            )

    def test_duplicate_same_instrument_signals_only_create_one_buy(self):
        from dataclasses import replace

        original = _sig("X", edge="0.10")
        duplicate = replace(original, signal_id=uuid4())
        alloc = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {})
        result = alloc.optimize(
            [original, duplicate], [], _ms(MarketRegime.TRENDING_UP),
            prices={"X": Decimal("100")},
        )
        assert sum(item.action == "BUY" for item in result.allocations) == 1
        assert result.optimization_diagnostics["n_duplicate_signals_suppressed"] == 1
        assert sum(item.reason == "Duplicate mechanism signal suppressed for same instrument"
                   for item in result.allocations) == 1

    def test_actual_available_cash_limits_new_notional(self):
        sig = _sig("X", edge="0.10")
        available_cash = Decimal("60000")
        alloc = RegimeAwareAllocator(
            Decimal("1000000"), available_cash, {}
        )
        result = alloc.optimize(
            [sig], [], _ms(MarketRegime.TRENDING_UP),
            prices={"X": Decimal("100")},
        )
        assert result.optimization_diagnostics["buy_budget_rupees"] == 10000.0
        assert result.optimization_diagnostics["allocated_notional_rupees"] <= 10000.0
        assert result.cash_weight >= Decimal("0.05")


class TestDiagnostics:
    def test_regime_in_diagnostics(self):
        sig = _sig("X", edge="0.05")
        alloc = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {})
        result = alloc.optimize([sig], [], _ms(MarketRegime.MEAN_REVERTING),
                                prices={"X": Decimal("100")})
        assert result.optimization_diagnostics["regime"] == "mean_reverting"
        assert "position_scale" in result.optimization_diagnostics
        assert "cash_reserve_applied" in result.optimization_diagnostics

    def test_sparse_market_state_holds_new_entries(self):
        sig = _sig("X", edge="0.05")
        sparse = AggregateMarketState(
            as_of=date(2024, 12, 31), regime=MarketRegime.TRENDING_UP,
            advance_decline_ratio=0.6, pct_above_50dma=0.6, pct_above_200dma=0.5,
            median_realized_vol_20d=0.2, vol_regime_percentile=0.5,
            cross_sectional_return_std_20d=0.05, universe_median_return_60d=0.05,
            n_securities=8, data_quality_flag="sparse",
        )
        alloc = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {})
        result = alloc.optimize([sig], [], sparse, prices={"X": Decimal("100")})
        assert result.optimization_diagnostics["strategy_route_action"] == "hold_only"
        assert result.optimization_diagnostics["market_state_quality"] == "sparse"
        assert not any(a.action == "BUY" for a in result.allocations)

    def test_market_state_must_match_decision_session(self):
        sig = _sig("X", edge="0.05")
        alloc = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {})
        with pytest.raises(ValueError, match="decision date"):
            alloc.optimize(
                [sig], [], _ms(MarketRegime.TRENDING_UP),
                prices={"X": Decimal("100")}, as_of=date(2025, 1, 2),
            )

    def test_no_market_state_holds_new_entries(self):
        sig = _sig("X", edge="0.05")
        alloc = RegimeAwareAllocator(Decimal("1000000"), Decimal("1000000"), {})
        result = alloc.optimize([sig], [], None, prices={"X": Decimal("100")})
        assert result.optimization_diagnostics["regime"] == "none"
        assert result.optimization_diagnostics["strategy_route_action"] == "hold_only"
        assert result.optimization_diagnostics["n_signals_after_route"] == 0
        assert not any(a.action == "BUY" for a in result.allocations)


class TestRegimeConfigValidation:
    @pytest.mark.parametrize(
        "kwargs",
        [
            {"base_position_scale": float("nan")},
            {"base_position_scale": -0.1},
            {"base_position_scale": 2.1},
            {"cash_reserve_override": float("inf")},
            {"cash_reserve_override": 1.0},
            {"max_positions_override": 0},
            {"family_weight_multiplier": {"momentum_cross_sectional": -1.0}},
        ],
    )
    def test_invalid_regime_parameters_are_rejected(self, kwargs):
        params = {
            "family_weight_multiplier": {"momentum_cross_sectional": 1.0},
            "base_position_scale": 1.0,
            "cash_reserve_override": None,
            "max_positions_override": None,
        }
        params.update(kwargs)
        with pytest.raises(ValueError):
            RegimeAllocationConfig(**params)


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
