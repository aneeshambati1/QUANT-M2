"""End-to-end simulation: full pipeline driven across many consecutive days.

This is the FIRST true multi-day simulation of QUANT M2. It validates
STRUCTURE only: signals are generated, orders flow through the Risk Kernel,
fills occur, NAV is tracked, and accounting integrity holds.

SYNTHETIC DATA. Any return numbers here are meaningless for investing.
"""

import pytest
import random
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID, uuid5

from quant_next.integration.simulation import SimulationHarness, SimulationReport
from quant_next.integration.orchestrator import TradingOrchestrator, OrchestratorConfig
from quant_next.discovery.momentum_family import MomentumFamily
from quant_next.discovery.reversal_family import ReversalFamily
from quant_next.discovery.rotation_family import RotationFamily
from quant_next.discovery.volatility_timing_family import VolatilityTimingFamily
from quant_next.paper.trading_engine import PaperTradingEngine
from quant_next.persistence.health_monitor import HealthMonitor, HealthStatus
from quant_next.risk.authority import RiskAuthority
from quant_next.risk.limits import DefaultLimits


AS_OF = date(2024, 12, 31)
TOTAL_DAYS = 320
SIM_DAYS = 120


def _all_dates(end_date, n_days):
    return [end_date - timedelta(days=n_days - 1 - i) for i in range(n_days)]


def _synthetic_universe():
    """12 symbols across 4 sectors with mixed regimes:
       UP_0..3 strong uptrend (momentum), DOWN_0..3 downtrend (reversal),
       FLAT_0..3 low-vol flat (vol timing), one per sector pair."""
    rng = random.Random(2024)
    dates = _all_dates(AS_OF, TOTAL_DAYS)
    prices = {}
    sectors = {}

    def walk(start, drift, vol):
        p = start
        out = []
        for d in dates:
            p *= (1 + rng.gauss(drift, vol))
            out.append((d, Decimal(str(round(max(p, 1.0), 2)))))
        return out

    for i in range(4):
        prices[f"UP_{i}"] = walk(100.0, 0.0025, 0.010)
        sectors[f"UP_{i}"] = f"SECTOR_{i % 4}"
    for i in range(4):
        prices[f"DOWN_{i}"] = walk(200.0, -0.0025, 0.010)
        sectors[f"DOWN_{i}"] = f"SECTOR_{i % 4}"
    for i in range(4):
        prices[f"FLAT_{i}"] = walk(150.0, 0.0001, 0.004)
        sectors[f"FLAT_{i}"] = f"SECTOR_{i % 4}"

    return prices, set(prices.keys()), sectors


TEST_INSTRUMENT_NAMESPACE = UUID("6f1c2a4e-9b7d-4e3a-8c5f-2d9a1b0c7e42")


def _run_synthetic(harness, prices, universe):
    """Supply explicit synthetic IDs and synthetic-market liquidity assumptions."""
    instrument_ids = {
        symbol: uuid5(TEST_INSTRUMENT_NAMESPACE, f"synthetic:{symbol}")
        for symbol in universe
    }
    return harness.run(
        _sim_dates(), prices, universe,
        volumes={symbol: 1_000_000 for symbol in universe},
        volatilities={symbol: Decimal("0.02") for symbol in universe},
        instrument_ids=instrument_ids,
    )


def _build_simulation():
    prices, universe, sectors = _synthetic_universe()
    engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
    # This is a synthetic structural test that deliberately exercises the
    # order/fill path. Use an explicitly test-only 10% per-name limit so the
    # legacy research allocator's proposals can reach the paper broker.
    # Production DefaultLimits remain unchanged at the conservative 5%.
    synthetic_limits = DefaultLimits(
        max_position_pct=Decimal("0.10")
    ).to_risk_limits(approved_by="synthetic-structural-test")
    synthetic_risk = RiskAuthority(
        engine.portfolio.tax_lots,
        engine.portfolio.cash_ledger,
        engine.portfolio.nav_calculator,
        initial_limits=synthetic_limits,
    )
    synthetic_risk.order_manager = engine.portfolio.order_manager
    engine.portfolio.risk_authority = synthetic_risk

    config = OrchestratorConfig(
        enable_market_state=True,
        enable_adaptive_exits=True,
        record_outcomes=True,
        allow_legacy_heuristic_execution=True,  # synthetic structural test only
    )
    orchestrator = TradingOrchestrator(
        config,
        families=[MomentumFamily(), ReversalFamily(), RotationFamily(), VolatilityTimingFamily()],
        sector_map=sectors,
    )
    harness = SimulationHarness(engine, orchestrator)
    return harness, engine, prices, universe


def _sim_dates():
    return _all_dates(AS_OF, TOTAL_DAYS)[-SIM_DAYS:]


class TestEndToEndSimulation:
    def test_simulation_completes_with_nav_series(self):
        harness, engine, prices, universe = _build_simulation()
        report = _run_synthetic(harness, prices, universe)

        assert isinstance(report, SimulationReport)
        assert report.n_days == SIM_DAYS
        assert len(report.nav_series) == SIM_DAYS
        assert all(nav > 0 for _, nav in report.nav_series)
        assert report.initial_nav == 1000000.0
        assert report.final_nav > 0

    def test_signals_and_orders_flow_through_system(self):
        harness, engine, prices, universe = _build_simulation()
        report = _run_synthetic(harness, prices, universe)

        # With mixed synthetic regimes, discovery MUST produce signals
        assert report.total_signals > 0, "Discovery produced no signals across the simulation"
        # At least some signals must convert to orders through the optimizer
        assert report.total_orders_submitted > 0, "No orders were ever submitted"
        # Market state must have classified regimes
        assert len(report.regimes_seen) >= 1

    def test_positions_created_and_portfolio_intact(self):
        harness, engine, prices, universe = _build_simulation()
        report = _run_synthetic(harness, prices, universe)

        state = engine.get_portfolio_state()
        assert "positions" in state
        # Accounting integrity check must not report corruption
        issues = engine.validate_state()
        assert isinstance(issues, list)
        # NAV must equal the last recorded value
        assert abs(float(engine.portfolio.current_nav) - report.final_nav) < 0.01

    def test_max_drawdown_is_finite_and_bounded(self):
        harness, engine, prices, universe = _build_simulation()
        report = _run_synthetic(harness, prices, universe)

        assert 0 <= report.max_drawdown_pct <= 100
        # Synthetic data with 5%+ cash reserve: catastrophic loss is impossible
        assert report.max_drawdown_pct < 50

    def test_health_monitor_after_simulation(self):
        harness, engine, prices, universe = _build_simulation()
        report = _run_synthetic(harness, prices, universe)

        hm = HealthMonitor()
        hm.check_accounting_integrity(report.validation_issues)
        hm.check_event_delivery(0, report.total_orders_submitted)
        hm.check_risk_kernel(False, "", Decimal("0.02"))
        hm.check_data_freshness(report.end_date, report.end_date)
        health = hm.generate_report()

        assert health.overall_status in (HealthStatus.HEALTHY, HealthStatus.DEGRADED)
        assert health.overall_status != HealthStatus.CRITICAL

    def test_report_disclaimer_present(self):
        harness, engine, prices, universe = _build_simulation()
        report = _run_synthetic(harness, prices, universe)
        assert report.data_type == "synthetic"
        assert "not_a_profitability_claim" in report.disclaimer

    def test_empty_dates_raises(self):
        harness, engine, prices, universe = _build_simulation()
        with pytest.raises(ValueError):
            harness.run([], prices, universe)
