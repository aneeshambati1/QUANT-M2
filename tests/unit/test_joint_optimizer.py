"""Unit tests for JointPortfolioOptimizer."""

import pytest
from datetime import date
from decimal import Decimal
from uuid import uuid4, UUID, uuid5, NAMESPACE_DNS

from quant_next.portfolio.joint_optimizer import (
    JointPortfolioOptimizer, OptimizedAllocation, PortfolioOptimizationResult,
)
from quant_next.portfolio.adaptive_exit import ExitSignal, ExitReason
from quant_next.discovery.base import DiscoverySignal, SignalStrength
from quant_next.market_state.aggregate import AggregateMarketState, MarketRegime
from quant_next.research.mechanism_spec import MechanismHorizon


def _make_signal(sym="TEST", strength=SignalStrength.MODERATE, edge="0.05",
                 horizon=MechanismHorizon.SHORT_TERM):
    return DiscoverySignal(
        signal_id=uuid4(), security_id=uuid5(NAMESPACE_DNS, f"quant-m2-test:{sym}"),
        family_name="momentum_cross_sectional", signal_date=date(2024, 12, 31),
        signal_strength=strength, thesis=f"Test {sym}",
        supporting_evidence=["test"], contradicting_evidence=[], bear_case="risk",
        estimated_edge=Decimal(edge), confidence_score=0.8,
        expected_horizon=horizon, causal_entity_id=sym,
    )


def _make_market_state(regime=MarketRegime.TRENDING_UP):
    return AggregateMarketState(
        as_of=date(2024, 12, 31), regime=regime,
        advance_decline_ratio=0.6, pct_above_50dma=0.6, pct_above_200dma=0.5,
        median_realized_vol_20d=0.2, vol_regime_percentile=0.5,
        cross_sectional_return_std_20d=0.05, universe_median_return_60d=0.05,
        n_securities=30, data_quality_flag="ok",
    )


class TestOptimizationBasics:
    def test_empty_signals_returns_empty(self):
        opt = JointPortfolioOptimizer(nav=Decimal("1000000"), available_cash=Decimal("1000000"),
                                      existing_positions={})
        result = opt.optimize([], [])
        assert result.allocations == []
        assert result.cash_weight >= Decimal("0.95")

    def test_single_signal_allocated(self):
        sig = _make_signal("A", SignalStrength.STRONG, edge="0.10")
        opt = JointPortfolioOptimizer(nav=Decimal("1000000"), available_cash=Decimal("1000000"),
                                      existing_positions={})
        result = opt.optimize([sig], [], prices={"A": Decimal("100")})
        buys = [a for a in result.allocations if a.action == "BUY"]
        assert len(buys) == 1
        assert buys[0].target_weight > 0
        assert buys[0].target_weight <= Decimal("0.05")
        assert buys[0].marginal_score != 0

    def test_higher_edge_gets_higher_score(self):
        sig_high = _make_signal("HIGH", edge="0.15")
        sig_low = _make_signal("LOW", edge="0.02")
        opt = JointPortfolioOptimizer(nav=Decimal("1000000"), available_cash=Decimal("1000000"),
                                      existing_positions={})
        result = opt.optimize([sig_low, sig_high], [],
                              prices={"HIGH": Decimal("100"), "LOW": Decimal("100")})
        scores = {a.symbol: a.marginal_score for a in result.allocations}
        assert scores["HIGH"] > scores["LOW"]

    def test_no_price_skips(self):
        sig = _make_signal("X")
        opt = JointPortfolioOptimizer(nav=Decimal("1000000"), available_cash=Decimal("1000000"),
                                      existing_positions={})
        result = opt.optimize([sig], [], prices={})
        assert all(a.action == "SKIP" for a in result.allocations)


class TestDuplicateAndDeterministicCandidates:
    def test_multiple_mechanisms_for_one_instrument_create_one_allocation(self):
        instrument_id = UUID("11111111-1111-4111-8111-111111111111")
        weak = _make_signal("SAME", edge="0.03")
        strong = _make_signal("SAME", edge="0.15")
        weak.security_id = instrument_id
        strong.security_id = instrument_id

        optimizer = JointPortfolioOptimizer(
            nav=Decimal("1000000"),
            available_cash=Decimal("1000000"),
            existing_positions={},
        )
        result = optimizer.optimize(
            [weak, strong],
            [],
            prices={"SAME": Decimal("100")},
            as_of=date(2024, 12, 31),
        )

        buys = [item for item in result.allocations if item.action == "BUY"]
        skipped = [item for item in result.allocations if item.action == "SKIP"]
        assert len(buys) == 1
        assert len(skipped) == 1
        assert buys[0].signal_id == strong.signal_id
        assert "Duplicate mechanism signal" in skipped[0].reason
        assert result.optimization_diagnostics["n_unique_candidates"] == 1
        assert result.optimization_diagnostics["n_duplicate_signals_suppressed"] == 1

    def test_equal_score_candidates_have_input_order_independent_output(self):
        signals = [
            _make_signal("AAA", edge="0.10"),
            _make_signal("BBB", edge="0.10"),
            _make_signal("CCC", edge="0.10"),
        ]
        prices = {symbol: Decimal("100") for symbol in ("AAA", "BBB", "CCC")}
        optimizer = JointPortfolioOptimizer(
            nav=Decimal("1000000"),
            available_cash=Decimal("1000000"),
            existing_positions={},
        )

        forward = optimizer.optimize(
            signals, [], prices=prices, as_of=date(2024, 12, 31)
        )
        reverse = optimizer.optimize(
            list(reversed(signals)), [], prices=prices, as_of=date(2024, 12, 31)
        )

        forward_rows = [
            (item.security_id, item.action, item.target_quantity)
            for item in forward.allocations
        ]
        reverse_rows = [
            (item.security_id, item.action, item.target_quantity)
            for item in reverse.allocations
        ]
        assert forward_rows == reverse_rows


class TestCashReserveAndCapital:
    def test_high_vol_increases_cash_reserve(self):
        sigs = [_make_signal(f"S{i}", SignalStrength.STRONG, edge="0.10") for i in range(25)]
        ms = _make_market_state(MarketRegime.HIGH_VOLATILITY)
        opt = JointPortfolioOptimizer(nav=Decimal("1000000"), available_cash=Decimal("1000000"),
                                      existing_positions={})
        result = opt.optimize(sigs, [], market_state=ms,
                              prices={f"S{i}": Decimal("100") for i in range(25)})
        assert result.total_deployed_weight <= Decimal("0.75")

    def test_min_cash_always_maintained(self):
        sigs = [_make_signal(f"S{i}", SignalStrength.STRONG, edge="0.20") for i in range(30)]
        opt = JointPortfolioOptimizer(nav=Decimal("1000000"), available_cash=Decimal("1000000"),
                                      existing_positions={})
        result = opt.optimize(sigs, [], prices={f"S{i}": Decimal("100") for i in range(30)})
        assert result.cash_weight >= Decimal("0.05")


class TestPositionCountConfiguration:
    def test_configured_position_count_is_enforced(self):
        signals = [
            _make_signal("LIMIT_A", edge="0.20"),
            _make_signal("LIMIT_B", edge="0.19"),
            _make_signal("LIMIT_C", edge="0.18"),
        ]
        optimizer = JointPortfolioOptimizer(
            nav=Decimal("1000000"),
            available_cash=Decimal("1000000"),
            existing_positions={},
            max_positions=1,
        )

        result = optimizer.optimize(
            signals,
            [],
            prices={
                "LIMIT_A": Decimal("100"),
                "LIMIT_B": Decimal("100"),
                "LIMIT_C": Decimal("100"),
            },
        )

        assert sum(item.action == "BUY" for item in result.allocations) == 1
        assert sum(item.action == "SKIP" for item in result.allocations) == 2
        assert result.n_positions_target == 1

    def test_invalid_position_count_is_rejected(self):
        with pytest.raises(ValueError, match="positive integer"):
            JointPortfolioOptimizer(
                nav=Decimal("1000000"),
                available_cash=Decimal("1000000"),
                existing_positions={},
                max_positions=0,
            )


class TestCashBudgetAndExistingExposure:
    def test_available_cash_and_cash_reserve_cap_buy_notional(self):
        signal = _make_signal("CASH_LIMIT", SignalStrength.STRONG, edge="0.20")
        optimizer = JointPortfolioOptimizer(
            nav=Decimal("1000000"),
            available_cash=Decimal("60000"),
            existing_positions={},
            min_cash_reserve=Decimal("0.05"),
        )

        result = optimizer.optimize(
            [signal], [], prices={"CASH_LIMIT": Decimal("100")}
        )
        buys = [allocation for allocation in result.allocations if allocation.action == "BUY"]

        assert len(buys) == 1
        assert buys[0].target_quantity <= 100
        assert buys[0].target_weight <= Decimal("0.01")
        assert result.cash_weight >= Decimal("0.05")
        assert result.optimization_diagnostics["allocated_notional_rupees"] <= 10000

    def test_no_buy_when_available_cash_is_below_required_reserve(self):
        signal = _make_signal("NO_CASH", SignalStrength.STRONG, edge="0.20")
        optimizer = JointPortfolioOptimizer(
            nav=Decimal("1000000"),
            available_cash=Decimal("49000"),
            existing_positions={},
            min_cash_reserve=Decimal("0.05"),
        )

        result = optimizer.optimize(
            [signal], [], prices={"NO_CASH": Decimal("100")}
        )

        assert not any(allocation.action == "BUY" for allocation in result.allocations)
        assert result.cash_weight == Decimal("0.049")

    def test_existing_sector_exposure_consumes_sector_capacity(self):
        existing_id = UUID(int=1001)
        positions = {
            existing_id: {
                "symbol": "OLD_TECH",
                "quantity": Decimal("2500"),
            }
        }
        signal = _make_signal("NEW_TECH", SignalStrength.STRONG, edge="0.20")
        optimizer = JointPortfolioOptimizer(
            nav=Decimal("1000000"),
            available_cash=Decimal("750000"),
            existing_positions=positions,
            sector_map={"OLD_TECH": "TECH", "NEW_TECH": "TECH"},
        )

        result = optimizer.optimize(
            [signal],
            [],
            prices={
                "OLD_TECH": Decimal("100"),
                "NEW_TECH": Decimal("100"),
            },
        )
        buys = [allocation for allocation in result.allocations if allocation.action == "BUY"]

        assert buys == []  # The incumbent already consumes the 25% hard sector limit.
        assert result.total_deployed_weight <= Decimal("0.25")

    def test_missing_incumbent_mark_rejects_optimization(self):
        existing_id = UUID(int=1002)
        optimizer = JointPortfolioOptimizer(
            nav=Decimal("1000000"),
            available_cash=Decimal("500000"),
            existing_positions={
                existing_id: {
                    "symbol": "UNMARKED",
                    "quantity": Decimal("100"),
                }
            },
        )

        with pytest.raises(ValueError, match="missing or invalid current mark"):
            optimizer.optimize(
                [_make_signal("CHALLENGER")],
                [],
                prices={"CHALLENGER": Decimal("100")},
            )

    def test_incumbent_candidate_is_not_double_counted_as_a_new_buy(self):
        existing_id = UUID(int=1003)
        signal = _make_signal("INCUMBENT", SignalStrength.STRONG, edge="0.20")
        signal.security_id = existing_id
        optimizer = JointPortfolioOptimizer(
            nav=Decimal("1000000"),
            available_cash=Decimal("500000"),
            existing_positions={
                existing_id: {
                    "symbol": "INCUMBENT",
                    "quantity": Decimal("100"),
                }
            },
        )

        result = optimizer.optimize(
            [signal], [], prices={"INCUMBENT": Decimal("100")}
        )

        assert len(result.allocations) == 1
        assert result.allocations[0].action == "SKIP"
        assert "Incumbent requires" in result.allocations[0].reason
        assert result.n_positions_target == 1

    def test_optimizer_result_uses_explicit_decision_cutoff(self):
        signal = _make_signal("DATED")
        cutoff = date(2025, 1, 15)
        optimizer = JointPortfolioOptimizer(
            nav=Decimal("1000000"),
            available_cash=Decimal("1000000"),
            existing_positions={},
        )

        result = optimizer.optimize(
            [signal],
            [],
            prices={"DATED": Decimal("100")},
            as_of=cutoff,
        )

        assert result.as_of == cutoff


class TestExitIntegration:
    def test_exit_frees_capital_for_new_signals(self):
        sec_id = uuid5(NAMESPACE_DNS, "quant-m2-test:OLD")
        positions = {sec_id: {"symbol": "OLD", "quantity": Decimal("1000")}}
        exit_sig = ExitSignal(
            security_id=sec_id, symbol="OLD", reason=ExitReason.HOLDING_PERIOD_EXPIRED,
            urgency="next_open", fraction_to_exit=Decimal("1.0"),
            explanation="expired", as_of=date(2024, 12, 31),
        )
        new_sig = _make_signal("NEW", SignalStrength.STRONG, edge="0.15")
        opt = JointPortfolioOptimizer(nav=Decimal("1000000"), available_cash=Decimal("50000"),
                                      existing_positions=positions)
        result = opt.optimize([new_sig], [exit_sig],
                              prices={"OLD": Decimal("100"), "NEW": Decimal("100")})
        assert len(result.exits) == 1
        assert result.optimization_diagnostics["freed_capital_pct"] > 0


class TestSectorCorrelation:
    def test_sector_concentration_capped(self):
        sigs = [_make_signal(f"S{i}", edge="0.10") for i in range(10)]
        sectors = {f"S{i}": "TECH" for i in range(10)}
        opt = JointPortfolioOptimizer(nav=Decimal("1000000"), available_cash=Decimal("1000000"),
                                      existing_positions={}, sector_map=sectors)
        result = opt.optimize(sigs, [], prices={f"S{i}": Decimal("100") for i in range(10)})
        tech_weight = sum(a.target_weight for a in result.allocations
                          if a.action == "BUY" and sectors.get(a.symbol) == "TECH")
        assert tech_weight <= Decimal("0.25")


class TestResultStructure:
    def test_result_has_required_fields(self):
        sig = _make_signal("X", SignalStrength.STRONG, edge="0.10")
        opt = JointPortfolioOptimizer(nav=Decimal("1000000"), available_cash=Decimal("1000000"),
                                      existing_positions={})
        result = opt.optimize([sig], [], prices={"X": Decimal("100")})
        assert isinstance(result.as_of, date)
        assert isinstance(result.allocations, list)
        assert isinstance(result.exits, list)
        assert isinstance(result.cash_weight, Decimal)
        assert isinstance(result.optimization_diagnostics, dict)
        assert "n_candidates" in result.optimization_diagnostics
        assert "top_marginal_score" in result.optimization_diagnostics

    def test_allocation_frozen(self):
        sig = _make_signal("X")
        opt = JointPortfolioOptimizer(nav=Decimal("1000000"), available_cash=Decimal("1000000"),
                                      existing_positions={})
        result = opt.optimize([sig], [], prices={"X": Decimal("100")})
        with pytest.raises(AttributeError):
            result.allocations[0].action = "SELL"

    def test_holding_days_from_horizon(self):
        sig_short = _make_signal("S", horizon=MechanismHorizon.SHORT_TERM)
        sig_med = _make_signal("M", horizon=MechanismHorizon.MEDIUM_TERM)
        opt = JointPortfolioOptimizer(nav=Decimal("1000000"), available_cash=Decimal("1000000"),
                                      existing_positions={})
        result = opt.optimize([sig_short, sig_med], [],
                              prices={"S": Decimal("100"), "M": Decimal("100")})
        days = {a.symbol: a.expected_holding_days for a in result.allocations}
        assert days["S"] < days["M"]

class TestOptimizerConstructorValidation:
    def test_financial_inputs_must_be_finite_decimals(self):
        with pytest.raises(ValueError, match="nav must be a positive finite Decimal"):
            JointPortfolioOptimizer(
                nav=Decimal("NaN"),
                available_cash=Decimal("100"),
                existing_positions={},
            )
        with pytest.raises(ValueError, match="available_cash"):
            JointPortfolioOptimizer(
                nav=Decimal("100"),
                available_cash=Decimal("Infinity"),
                existing_positions={},
            )
        with pytest.raises(ValueError, match="min_cash_reserve"):
            JointPortfolioOptimizer(
                nav=Decimal("100"),
                available_cash=Decimal("100"),
                existing_positions={},
                min_cash_reserve=Decimal("NaN"),
            )

    def test_optimizer_exposure_caps_are_validated_and_customizable(self):
        with pytest.raises(ValueError, match="max_position_weight"):
            JointPortfolioOptimizer(
                nav=Decimal("100"), available_cash=Decimal("100"), existing_positions={},
                max_position_weight=Decimal("0"),
            )
        with pytest.raises(ValueError, match="cannot exceed"):
            JointPortfolioOptimizer(
                nav=Decimal("100"), available_cash=Decimal("100"), existing_positions={},
                max_position_weight=Decimal("0.30"), max_sector_weight=Decimal("0.25"),
            )
        signal = _make_signal("CAP", SignalStrength.STRONG, edge="0.20")
        optimizer = JointPortfolioOptimizer(
            nav=Decimal("1000000"), available_cash=Decimal("1000000"), existing_positions={},
            max_position_weight=Decimal("0.03"), max_sector_weight=Decimal("0.20"),
        )
        result = optimizer.optimize([signal], [], prices={"CAP": Decimal("100")})
        buy = next(item for item in result.allocations if item.action == "BUY")
        assert buy.target_weight <= Decimal("0.03")

    def test_universe_and_risk_metadata_must_be_well_typed(self):
        with pytest.raises(TypeError, match="UUID keys"):
            JointPortfolioOptimizer(
                nav=Decimal("100"),
                available_cash=Decimal("100"),
                existing_positions={"RELIANCE": {"quantity": Decimal("1")}},
            )
        with pytest.raises(TypeError, match="sector_map"):
            JointPortfolioOptimizer(
                nav=Decimal("100"),
                available_cash=Decimal("100"),
                existing_positions={},
                sector_map={"RELIANCE": ""},
            )
        with pytest.raises(ValueError, match="instrument_vols"):
            JointPortfolioOptimizer(
                nav=Decimal("100"),
                available_cash=Decimal("100"),
                existing_positions={},
                instrument_vols={"RELIANCE": float("nan")},
            )
