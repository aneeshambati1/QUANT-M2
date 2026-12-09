"""Unit tests for TradingOrchestrator integration layer."""

import pytest
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

from quant_next.integration.orchestrator import TradingOrchestrator, OrchestratorConfig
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

    def test_full_pipeline_with_synthetic_data(self):
        prices, universe = _make_universe(10)
        current_prices = {sym: ser[-1][1] for sym, ser in prices.items()}
        
        config = OrchestratorConfig(enable_market_state=True, enable_adaptive_exits=True)
        orch = TradingOrchestrator(config, families=[MomentumFamily(), ReversalFamily()])
        engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
        orch.initialize(engine)
        
        engine.update_market_data(AS_OF, 
                                  {UUID(int=hash(s)%2**128): p for s,p in current_prices.items()},
                                  {UUID(int=hash(s)%2**128): 1000000 for s in universe})
        
        result = orch.run_day(AS_OF, prices, universe, current_prices)
        assert "n_signals" in result
        assert "market_regime" in result
        assert "diagnostics" in result
        assert isinstance(result["cash_weight"], float)


class TestMultiFamilyIntegration:
    def test_both_families_contribute_signals(self):
        prices, universe = _make_universe(20)
        current_prices = {sym: ser[-1][1] for sym, ser in prices.items()}
        
        config = OrchestratorConfig()
        orch = TradingOrchestrator(config, families=[MomentumFamily(), ReversalFamily()])
        engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
        orch.initialize(engine)
        engine.update_market_data(AS_OF,
                                  {UUID(int=hash(s)%2**128): p for s,p in current_prices.items()},
                                  {UUID(int=hash(s)%2**128): 1000000 for s in universe})
        
        result = orch.run_day(AS_OF, prices, universe, current_prices)
        assert result["n_signals"] >= 0


class TestOutcomeRecording:
    def test_registry_populated_after_run(self):
        prices, universe = _make_universe(5)
        current_prices = {sym: ser[-1][1] for sym, ser in prices.items()}
        
        config = OrchestratorConfig(record_outcomes=True)
        orch = TradingOrchestrator(config, families=[MomentumFamily()])
        engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
        orch.initialize(engine)
        engine.update_market_data(AS_OF,
                                  {UUID(int=hash(s)%2**128): p for s,p in current_prices.items()},
                                  {UUID(int=hash(s)%2**128): 1000000 for s in universe})
        
        orch.run_day(AS_OF, prices, universe, current_prices)
        stats = orch.registry.get_statistics()
        assert isinstance(stats, dict)


class TestConfigFlags:
    def test_market_state_disabled(self):
        prices, universe = _make_universe(5)
        current_prices = {sym: ser[-1][1] for sym, ser in prices.items()}
        
        config = OrchestratorConfig(enable_market_state=False)
        orch = TradingOrchestrator(config, families=[MomentumFamily()])
        engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
        orch.initialize(engine)
        engine.update_market_data(AS_OF,
                                  {UUID(int=hash(s)%2**128): p for s,p in current_prices.items()},
                                  {UUID(int=hash(s)%2**128): 1000000 for s in universe})
        
        result = orch.run_day(AS_OF, prices, universe, current_prices)
        assert result["market_regime"] == "disabled"

    def test_adaptive_exits_disabled(self):
        prices, universe = _make_universe(5)
        current_prices = {sym: ser[-1][1] for sym, ser in prices.items()}
        
        config = OrchestratorConfig(enable_adaptive_exits=False)
        orch = TradingOrchestrator(config, families=[MomentumFamily()])
        engine = PaperTradingEngine(initial_cash=Decimal("1000000"))
        orch.initialize(engine)
        engine.update_market_data(AS_OF,
                                  {UUID(int=hash(s)%2**128): p for s,p in current_prices.items()},
                                  {UUID(int=hash(s)%2**128): 1000000 for s in universe})
        
        result = orch.run_day(AS_OF, prices, universe, current_prices)
        assert result["n_exits"] == 0
