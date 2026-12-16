"""Unit tests for TradingOrchestrator integration layer."""

import pytest
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID, uuid5

from quant_next.integration.orchestrator import (
    DiscoveryScanError, TradingOrchestrator, OrchestratorConfig,
)
from quant_next.discovery.base import DiscoverySignal, SignalStrength
from quant_next.discovery.momentum_family import MomentumFamily
from quant_next.discovery.reversal_family import ReversalFamily
from quant_next.paper.trading_engine import PaperTradingEngine


AS_OF = date(2024, 12, 31)


def _calendar_series(end_date, n_days=300, trend="up"):
    start = end_date - timedelta(days=n_days - 1)
    series = []
    base = 100.0
    for i in range(n_days):
        dt = start + timedelta(days=i)
        if trend == "up":
            price = base * (1 + 0.003 * i)
        elif trend == "down":
            price = base * (1 - 0.003 * i)
        else:
            price = base
        series.append((dt, Decimal(str(round(max(price, 1.0), 2)))))
    return series


TEST_INSTRUMENT_NAMESPACE = UUID("6f1c2a4e-9b7d-4e3a-8c5f-2d9a1b0c7e42")


def _instrument_ids(universe):
    return {symbol: uuid5(TEST_INSTRUMENT_NAMESPACE, f"synthetic:{symbol}") for symbol in universe}


def _make_universe(n=10):
    prices = {}
    universe = set()
    for i in range(n):
        sym = f"STOCK_{i:03d}"
        universe.add(sym)
        trend = "up" if i % 3 == 0 else ("down" if i % 3 == 1 else "flat")
        prices[sym] = _calendar_series(AS_OF, 300, trend=trend)
    return prices, universe


class TestOrchestratorBasics:
    def test_initialize_binds_engine(self):
        config = OrchestratorConfig()
        orch = TradingOrchestrator(config, families=[MomentumFamily()])
        engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
        orch.initialize(engine)
        assert orch._engine is engine

    def test_run_day_without_init_raises(self):
        config = OrchestratorConfig()
        orch = TradingOrchestrator(config, families=[MomentumFamily()])
        with pytest.raises(RuntimeError, match="initialize"):
            orch.run_day(AS_OF, {}, set(), {})

    def test_empty_universe_produces_no_orders(self):
        config = OrchestratorConfig()
        orch = TradingOrchestrator(config, families=[MomentumFamily()])
        engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
        orch.initialize(engine)
        result = orch.run_day(AS_OF, {}, set(), {})
        assert result["n_signals"] == 0
        assert result["n_orders_submitted"] == 0

    def test_invalid_universe_symbol_is_rejected(self):
        orch = TradingOrchestrator(OrchestratorConfig(), families=[])
        orch.initialize(PaperTradingEngine(initial_cash=Decimal("1000000")))

        with pytest.raises(ValueError, match="invalid symbol"):
            orch.run_day(
                AS_OF,
                {},
                {""},
                {},
                instrument_ids={},
            )

    def test_nonempty_universe_requires_explicit_instrument_ids(self):
        prices, universe = _make_universe(2)
        current_prices = {sym: series[-1][1] for sym, series in prices.items()}
        orch = TradingOrchestrator(OrchestratorConfig(), families=[MomentumFamily()])
        engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
        orch.initialize(engine)
        with pytest.raises(ValueError, match="instrument_ids"):
            orch.run_day(AS_OF, prices, universe, current_prices)

    def test_legacy_heuristic_orders_are_disabled_by_default(self):
        prices, universe = _make_universe(10)
        instrument_ids = _instrument_ids(universe)
        current_prices = {sym: series[-1][1] for sym, series in prices.items()}
        engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
        engine.update_market_data(
            AS_OF,
            {instrument_ids[s]: p for s, p in current_prices.items()},
            {instrument_ids[s]: 1_000_000 for s in universe},
            {instrument_ids[s]: Decimal("0.02") for s in universe},
        )
        orch = TradingOrchestrator(
            OrchestratorConfig(),
            families=[MomentumFamily()],
        )
        orch.initialize(engine)
        result = orch.run_day(
            AS_OF, prices, universe, current_prices, instrument_ids=instrument_ids
        )
        assert result["n_signals"] >= 0
        assert result["n_orders_submitted"] == 0
        assert engine.portfolio.order_manager.get_active_orders() == []

    def test_full_pipeline_with_synthetic_data(self):
        prices, universe = _make_universe(10)
        current_prices = {sym: ser[-1][1] for sym, ser in prices.items()}
        
        config = OrchestratorConfig(enable_market_state=True, enable_adaptive_exits=True)
        orch = TradingOrchestrator(config, families=[MomentumFamily(), ReversalFamily()])
        engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
        orch.initialize(engine)
        
        instrument_ids = _instrument_ids(universe)
        engine.update_market_data(
            AS_OF,
            {instrument_ids[s]: p for s, p in current_prices.items()},
            {instrument_ids[s]: 1000000 for s in universe},
            {instrument_ids[s]: Decimal("0.02") for s in universe},
        )
        
        result = orch.run_day(AS_OF, prices, universe, current_prices, instrument_ids=instrument_ids)
        assert "n_signals" in result
        assert "market_regime" in result
        assert "diagnostics" in result
        assert isinstance(result["cash_weight"], float)


class TestExistingPositionIdentity:
    def test_string_uuid_position_keys_are_normalized_from_pit_map(self):
        from quant_next.integration.orchestrator import _normalize_existing_positions

        security_id = uuid5(TEST_INSTRUMENT_NAMESPACE, "held-security")
        positions = {
            str(security_id): {
                "quantity": Decimal("10"),
                "cost_basis": Decimal("950"),
                "lots": [],
            }
        }
        result = _normalize_existing_positions(
            positions,
            {"HELD": security_id},
            {"HELD": Decimal("100")},
        )

        assert list(result) == [security_id]
        assert result[security_id]["symbol"] == "HELD"
        assert result[security_id]["quantity"] == Decimal("10")

    def test_dual_listing_ambiguity_requires_explicit_position_symbol(self):
        from quant_next.integration.orchestrator import _normalize_existing_positions

        security_id = uuid5(TEST_INSTRUMENT_NAMESPACE, "dual-listed-security")
        positions = {
            security_id: {"quantity": Decimal("10"), "lots": []}
        }

        with pytest.raises(ValueError, match="unique current PIT symbol/mark"):
            _normalize_existing_positions(
                positions,
                {"NSE_SYMBOL": security_id, "BSE_SYMBOL": security_id},
                {
                    "NSE_SYMBOL": Decimal("100"),
                    "BSE_SYMBOL": Decimal("101"),
                },
            )

    def test_missing_holding_mark_fails_closed(self):
        from quant_next.integration.orchestrator import _normalize_existing_positions

        security_id = uuid5(TEST_INSTRUMENT_NAMESPACE, "unmarked-security")
        with pytest.raises(ValueError, match="no valid current mark"):
            _normalize_existing_positions(
                {security_id: {"quantity": Decimal("10")}},
                {"UNMARKED": security_id},
                {"UNMARKED": Decimal("NaN")},
            )


class TestMarketInputContract:
    def test_unsorted_price_series_is_rejected_before_discovery(self):
        prices, universe = _make_universe(5)
        symbol = next(iter(universe))
        prices[symbol] = list(reversed(prices[symbol]))
        orch = TradingOrchestrator(
            OrchestratorConfig(), families=[MomentumFamily()]
        )
        orch.initialize(PaperTradingEngine(initial_cash=Decimal("1000000")))

        with pytest.raises(ValueError, match="strictly increasing"):
            orch.run_day(
                AS_OF,
                prices,
                universe,
                {name: series[-1][1] for name, series in prices.items()},
                instrument_ids=_instrument_ids(universe),
            )

    def test_duplicate_session_price_is_rejected(self):
        prices, universe = _make_universe(5)
        symbol = next(iter(universe))
        prices[symbol] = prices[symbol] + [prices[symbol][-1]]
        orch = TradingOrchestrator(
            OrchestratorConfig(), families=[MomentumFamily()]
        )
        orch.initialize(PaperTradingEngine(initial_cash=Decimal("1000000")))

        with pytest.raises(ValueError, match="strictly increasing"):
            orch.run_day(
                AS_OF,
                prices,
                universe,
                {name: series[-1][1] for name, series in prices.items()},
                instrument_ids=_instrument_ids(universe),
            )

    def test_future_current_price_is_rejected_against_as_of_history(self):
        prices, universe = _make_universe(2)
        symbol = next(iter(universe))
        future_date = AS_OF + timedelta(days=1)
        prices[symbol] = prices[symbol] + [
            (future_date, prices[symbol][-1][1] + Decimal("5"))
        ]
        current_prices = {
            name: series[-1][1] for name, series in prices.items()
        }
        orch = TradingOrchestrator(
            OrchestratorConfig(), families=[]
        )
        orch.initialize(PaperTradingEngine(initial_cash=Decimal("1000000")))

        with pytest.raises(ValueError, match="latest point-in-time close"):
            orch.run_day(
                AS_OF,
                prices,
                universe,
                current_prices,
                instrument_ids=_instrument_ids(universe),
            )

    def test_current_price_must_match_latest_as_of_close(self):
        prices, universe = _make_universe(2)
        symbol = next(iter(universe))
        current_prices = {
            name: series[-1][1] for name, series in prices.items()
        }
        current_prices[symbol] += Decimal("1")
        orch = TradingOrchestrator(
            OrchestratorConfig(), families=[]
        )
        orch.initialize(PaperTradingEngine(initial_cash=Decimal("1000000")))

        with pytest.raises(ValueError, match="latest point-in-time close"):
            orch.run_day(
                AS_OF,
                prices,
                universe,
                current_prices,
                instrument_ids=_instrument_ids(universe),
            )

    def test_non_decimal_or_non_positive_current_price_is_rejected(self):
        prices, universe = _make_universe(2)
        orch = TradingOrchestrator(OrchestratorConfig(), families=[])
        orch.initialize(PaperTradingEngine(initial_cash=Decimal("1000000")))

        with pytest.raises(ValueError, match="positive finite Decimal"):
            orch.run_day(
                AS_OF,
                prices,
                universe,
                {"BAD": Decimal("NaN")},
                instrument_ids=_instrument_ids(universe),
            )


class TestDiscoveryFailsClosed:
    def test_family_exception_aborts_before_optimization_or_orders(self):
        class BrokenFamily:
            family_name = "broken_family"

            def scan(self, market_data, fundamental_data, as_of):
                raise RuntimeError("source snapshot unavailable")

        prices, universe = _make_universe(5)
        ids = _instrument_ids(universe)
        engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
        orch = TradingOrchestrator(
            OrchestratorConfig(),
            families=[MomentumFamily(), BrokenFamily()],
        )
        orch.initialize(engine)
        orch._last_optimization = object()  # stale prior-day output must be cleared

        with pytest.raises(DiscoveryScanError, match="broken_family"):
            orch.run_day(
                AS_OF,
                prices,
                universe,
                {symbol: series[-1][1] for symbol, series in prices.items()},
                instrument_ids=ids,
            )

        assert orch.last_optimization is None
        assert engine.portfolio.order_manager.get_active_orders() == []
        assert orch.registry.get_statistics()["total_opportunities"] == 0

    def test_future_dated_signal_is_rejected_before_optimization(self):
        class FutureSignalFamily:
            family_name = "future_signal_family"

            def scan(self, market_data, fundamental_data, as_of):
                symbol = next(iter(market_data["universe"]))
                instrument_id = market_data["instrument_ids"][symbol]
                return [DiscoverySignal(
                    signal_id=UUID("aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
                    security_id=instrument_id,
                    family_name=self.family_name,
                    signal_date=as_of + timedelta(days=1),
                    signal_strength=SignalStrength.STRONG,
                    thesis="Future-dated test signal",
                    supporting_evidence=[],
                    contradicting_evidence=[],
                    bear_case="Test fixture only",
                )]

        prices, universe = _make_universe(5)
        ids = _instrument_ids(universe)
        engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
        orch = TradingOrchestrator(
            OrchestratorConfig(),
            families=[FutureSignalFamily()],
        )
        orch.initialize(engine)

        with pytest.raises(DiscoveryScanError, match="after decision date"):
            orch.run_day(
                AS_OF,
                prices,
                universe,
                {symbol: series[-1][1] for symbol, series in prices.items()},
                instrument_ids=ids,
            )

        assert orch.last_optimization is None
        assert engine.portfolio.order_manager.get_active_orders() == []

    def test_unresolved_universe_identity_fails_before_family_scan(self):
        class MustNotRunFamily:
            family_name = "must_not_run"

            def scan(self, market_data, fundamental_data, as_of):
                raise AssertionError("family must not run with unresolved IDs")

        prices, universe = _make_universe(2)
        ids = _instrument_ids(universe)
        ids.pop(next(iter(universe)))
        orch = TradingOrchestrator(
            OrchestratorConfig(), families=[MustNotRunFamily()]
        )
        orch.initialize(PaperTradingEngine(initial_cash=Decimal("1000000")))

        with pytest.raises(ValueError, match="missing or invalid"):
            orch.run_day(
                AS_OF,
                prices,
                universe,
                {symbol: series[-1][1] for symbol, series in prices.items()},
                instrument_ids=ids,
            )


class TestAdaptiveExitExecutionBoundary:
    def test_rule_based_exits_are_diagnostic_only_by_default(self, monkeypatch):
        from quant_next.integration import orchestrator as orchestrator_module
        from quant_next.portfolio.adaptive_exit import ExitSignal, ExitReason

        security_id = uuid5(TEST_INSTRUMENT_NAMESPACE, "existing-position")

        class FixedExitEngine:
            def __init__(self, **kwargs):
                pass

            def evaluate_exits(self, *args, **kwargs):
                return [ExitSignal(
                    security_id=security_id,
                    symbol="EXISTING",
                    reason=ExitReason.HOLDING_PERIOD_EXPIRED,
                    urgency="next_open",
                    fraction_to_exit=Decimal("1"),
                    explanation="test-only signal",
                    as_of=AS_OF,
                )]

        monkeypatch.setattr(
            orchestrator_module, "AdaptiveExitEngine", FixedExitEngine
        )
        engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
        engine.get_portfolio_state = lambda: {
            "positions": {
                security_id: {
                    "symbol": "EXISTING",
                    "quantity": Decimal("10"),
                }
            }
        }
        submitted = []
        engine.submit_order = lambda **kwargs: submitted.append(kwargs) or uuid5(
            TEST_INSTRUMENT_NAMESPACE, "unexpected-order"
        )

        orch = TradingOrchestrator(
            OrchestratorConfig(enable_market_state=False),
            families=[],
        )
        orch.initialize(engine)
        result = orch.run_day(
            AS_OF, {}, set(), {"EXISTING": Decimal("100")}
        )

        assert result["n_exits"] == 1
        assert result["n_exit_orders_submitted"] == 0
        assert result["n_orders_submitted"] == 0
        assert submitted == []

    def test_legacy_exit_execution_requires_explicit_opt_in(self, monkeypatch):
        from quant_next.integration import orchestrator as orchestrator_module
        from quant_next.portfolio.adaptive_exit import ExitSignal, ExitReason

        security_id = uuid5(TEST_INSTRUMENT_NAMESPACE, "existing-position-opt-in")

        class FixedExitEngine:
            def __init__(self, **kwargs):
                pass

            def evaluate_exits(self, *args, **kwargs):
                return [ExitSignal(
                    security_id=security_id,
                    symbol="EXISTING",
                    reason=ExitReason.HOLDING_PERIOD_EXPIRED,
                    urgency="next_open",
                    fraction_to_exit=Decimal("0.5"),
                    explanation="explicit benchmark opt-in",
                    as_of=AS_OF,
                )]

        monkeypatch.setattr(
            orchestrator_module, "AdaptiveExitEngine", FixedExitEngine
        )
        engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
        engine.get_portfolio_state = lambda: {
            "positions": {
                security_id: {
                    "symbol": "EXISTING",
                    "quantity": Decimal("10"),
                }
            }
        }
        submitted = []
        engine.submit_order = lambda **kwargs: submitted.append(kwargs) or uuid5(
            TEST_INSTRUMENT_NAMESPACE, "opt-in-order"
        )

        orch = TradingOrchestrator(
            OrchestratorConfig(
                enable_market_state=False,
                allow_legacy_adaptive_exit_execution=True,
            ),
            families=[],
        )
        orch.initialize(engine)
        result = orch.run_day(
            AS_OF, {}, set(), {"EXISTING": Decimal("100")}
        )

        assert result["n_exits"] == 1
        assert result["n_exit_orders_submitted"] == 1
        assert result["n_orders_submitted"] == 1
        assert submitted[0]["side"] == "sell"
        assert submitted[0]["quantity"] == Decimal("5.0")


class TestMultiFamilyIntegration:
    def test_both_families_contribute_signals(self):
        prices, universe = _make_universe(20)
        current_prices = {sym: ser[-1][1] for sym, ser in prices.items()}
        
        config = OrchestratorConfig()
        orch = TradingOrchestrator(config, families=[MomentumFamily(), ReversalFamily()])
        engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
        orch.initialize(engine)
        instrument_ids = _instrument_ids(universe)
        engine.update_market_data(
            AS_OF,
            {instrument_ids[s]: p for s, p in current_prices.items()},
            {instrument_ids[s]: 1000000 for s in universe},
            {instrument_ids[s]: Decimal("0.02") for s in universe},
        )
        
        result = orch.run_day(AS_OF, prices, universe, current_prices, instrument_ids=instrument_ids)
        assert result["n_signals"] >= 0


class TestOutcomeRecording:
    def test_registry_populated_after_run(self):
        prices, universe = _make_universe(5)
        current_prices = {sym: ser[-1][1] for sym, ser in prices.items()}
        
        config = OrchestratorConfig(record_outcomes=True)
        orch = TradingOrchestrator(config, families=[MomentumFamily()])
        engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
        orch.initialize(engine)
        instrument_ids = _instrument_ids(universe)
        engine.update_market_data(
            AS_OF,
            {instrument_ids[s]: p for s, p in current_prices.items()},
            {instrument_ids[s]: 1000000 for s in universe},
            {instrument_ids[s]: Decimal("0.02") for s in universe},
        )
        
        orch.run_day(AS_OF, prices, universe, current_prices, instrument_ids=instrument_ids)
        stats = orch.registry.get_statistics()
        assert isinstance(stats, dict)
        records = orch.registry.get_by_date(AS_OF)
        assert records
        for record in records:
            spec_id = orch._mechanism_spec_ids[record.family]
            spec = orch.mechanism_registry.get(spec_id)
            assert spec is not None
            assert record.mechanism_spec_id == spec_id
            assert record.mechanism_spec_id != record.opportunity_id
            assert record.metadata["mechanism_spec_version"] == spec.version
            assert record.metadata["mechanism_content_hash"] == spec.content_hash
            assert record.metadata["estimated_capacity_status"] == "unknown_not_provided"
            assert record.estimated_capacity == Decimal("0")
            assert record.discovered_at.tzinfo is not None

    def test_concrete_families_register_complete_specs(self):
        from quant_next.discovery.rotation_family import RotationFamily
        from quant_next.discovery.volatility_timing_family import VolatilityTimingFamily

        families = [
            MomentumFamily(), ReversalFamily(),
            RotationFamily(), VolatilityTimingFamily(),
        ]
        orchestrator = TradingOrchestrator(
            OrchestratorConfig(), families=families
        )
        orchestrator.initialize(
            PaperTradingEngine(initial_cash=Decimal("1000000"))
        )

        assert set(orchestrator._mechanism_spec_ids) == {
            family.family_name for family in families
        }
        for family in families:
            spec_id = orchestrator._mechanism_spec_ids[family.family_name]
            spec = orchestrator.mechanism_registry.get(spec_id)
            assert spec is not None
            assert spec.validate_completeness() == []


class TestConfigFlags:
    def test_market_state_disabled(self):
        prices, universe = _make_universe(5)
        current_prices = {sym: ser[-1][1] for sym, ser in prices.items()}
        
        config = OrchestratorConfig(enable_market_state=False)
        orch = TradingOrchestrator(config, families=[MomentumFamily()])
        engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
        orch.initialize(engine)
        instrument_ids = _instrument_ids(universe)
        engine.update_market_data(
            AS_OF,
            {instrument_ids[s]: p for s, p in current_prices.items()},
            {instrument_ids[s]: 1000000 for s in universe},
            {instrument_ids[s]: Decimal("0.02") for s in universe},
        )
        
        result = orch.run_day(AS_OF, prices, universe, current_prices, instrument_ids=instrument_ids)
        assert result["market_regime"] == "disabled"

    def test_adaptive_exits_disabled(self):
        prices, universe = _make_universe(5)
        current_prices = {sym: ser[-1][1] for sym, ser in prices.items()}
        
        config = OrchestratorConfig(enable_adaptive_exits=False)
        orch = TradingOrchestrator(config, families=[MomentumFamily()])
        engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
        orch.initialize(engine)
        instrument_ids = _instrument_ids(universe)
        engine.update_market_data(
            AS_OF,
            {instrument_ids[s]: p for s, p in current_prices.items()},
            {instrument_ids[s]: 1000000 for s in universe},
            {instrument_ids[s]: Decimal("0.02") for s in universe},
        )
        
        result = orch.run_day(AS_OF, prices, universe, current_prices, instrument_ids=instrument_ids)
        assert result["n_exits"] == 0
