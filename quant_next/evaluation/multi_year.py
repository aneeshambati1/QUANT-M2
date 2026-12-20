"""Multi-period evaluation runner with honest benchmarking.

Runs the full trading pipeline over an evaluation window and reports
risk/return metrics against an equal-weight buy-and-hold benchmark.

CRITICAL: metrics computed on synthetic data are STRUCTURAL VALIDATION
ONLY. They say nothing about future profitability. Every report carries
an explicit disclaimer and must never be quoted as evidence of edge.
"""

from datetime import date
from uuid import UUID, uuid5
from decimal import Decimal
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass
import math
import logging

from quant_next.discovery.base import DiscoveryFamily

_SYNTHETIC_ID_NAMESPACE = UUID("6f1c2a4e-9b7d-4e3a-8c5f-2d9a1b0c7e42")
from quant_next.integration.orchestrator import TradingOrchestrator, OrchestratorConfig
from quant_next.integration.simulation import SimulationHarness
from quant_next.paper.trading_engine import PaperTradingEngine

logger = logging.getLogger(__name__)

TRADING_DAYS_PER_YEAR = 252

_DISCLAIMER = (
    "synthetic_data_structural_validation_only; "
    "no_profitability_conclusion; not_investment_advice"
)


@dataclass(frozen=True)
class EvaluationReport:
    start_date: date
    end_date: date
    n_days: int
    initial_nav: float
    final_nav: float
    total_return_pct: float
    cagr_pct: float
    max_drawdown_pct: float
    sharpe_ratio: float
    daily_vol_pct: float
    buy_and_hold_return_pct: float
    excess_return_pct: float
    total_signals: int
    total_orders_submitted: int
    total_exits: int
    regimes_seen: List[str]
    validation_issues: List[str]
    verdict: str
    disclaimer: str


class MultiYearEvaluator:
    """Drive the full pipeline over a window and compute honest metrics."""

    def __init__(self, families: List[DiscoveryFamily],
                 sector_map: Optional[Dict[str, str]] = None,
                 config: Optional[OrchestratorConfig] = None):
        self.families = families
        self.sector_map = sector_map
        self.config = config or OrchestratorConfig()

    def evaluate(self, adjusted_prices: Dict[str, List[Tuple[date, Decimal]]],
                 universe: set, trading_dates: List[date],
                 initial_cash: Decimal = Decimal("1000000"),
                 data_type: str = "synthetic",
                 instrument_ids: Optional[Dict[str, UUID]] = None,
                 volumes: Optional[Dict[str, int]] = None,
                 volatilities: Optional[Dict[str, Decimal]] = None) -> EvaluationReport:
        if not trading_dates:
            raise ValueError("trading_dates must not be empty")
        if instrument_ids is None:
            if data_type != "synthetic":
                raise ValueError("real-data evaluation requires canonical PIT instrument_ids")
            instrument_ids = {
                symbol: uuid5(_SYNTHETIC_ID_NAMESPACE, f"synthetic:{symbol}")
                for symbol in universe
            }
        missing_ids = set(universe) - set(instrument_ids)
        if missing_ids:
            raise ValueError(f"missing canonical instrument IDs for {len(missing_ids)} symbols")
        if data_type == "synthetic":
            volumes = volumes or {symbol: 1_000_000 for symbol in universe}
            volatilities = volatilities or {symbol: Decimal("0.02") for symbol in universe}
        elif volumes is None or volatilities is None:
            raise ValueError("real-data evaluation requires observed volume and volatility inputs")

        engine = PaperTradingEngine(initial_cash=initial_cash)
        orchestrator = TradingOrchestrator(self.config, self.families, self.sector_map)
        harness = SimulationHarness(engine, orchestrator)
        sim = harness.run(
            trading_dates, adjusted_prices, universe,
            volumes=volumes, volatilities=volatilities,
            instrument_ids=instrument_ids,
        )

        navs = [nav for _, nav in sim.nav_series]
        daily_returns = [
            (navs[i] - navs[i - 1]) / navs[i - 1]
            for i in range(1, len(navs)) if navs[i - 1] > 0
        ]

        n_years = len(navs) / TRADING_DAYS_PER_YEAR
        cagr_pct = self._cagr(sim.initial_nav, sim.final_nav, n_years)
        sharpe = self._sharpe(daily_returns)
        daily_vol_pct = self._std(daily_returns) * 100.0

        bh_return_pct = self._buy_and_hold_return(
            adjusted_prices, universe, trading_dates[0], trading_dates[-1])
        excess_pct = sim.total_return_pct - bh_return_pct

        return EvaluationReport(
            start_date=sim.start_date, end_date=sim.end_date, n_days=sim.n_days,
            initial_nav=sim.initial_nav, final_nav=sim.final_nav,
            total_return_pct=sim.total_return_pct, cagr_pct=cagr_pct,
            max_drawdown_pct=sim.max_drawdown_pct, sharpe_ratio=sharpe,
            daily_vol_pct=round(daily_vol_pct, 4),
            buy_and_hold_return_pct=round(bh_return_pct, 4),
            excess_return_pct=round(excess_pct, 4),
            total_signals=sim.total_signals,
            total_orders_submitted=sim.total_orders_submitted,
            total_exits=sim.total_exits,
            regimes_seen=sim.regimes_seen,
            validation_issues=list(sim.validation_issues),
            verdict=self._verdict(sim.validation_issues, sim.total_signals),
            disclaimer=_DISCLAIMER,
        )

    @staticmethod
    def _cagr(initial: float, final: float, n_years: float) -> float:
        if n_years <= 0 or initial <= 0 or final <= 0:
            return 0.0
        return round(((final / initial) ** (1.0 / n_years) - 1.0) * 100.0, 4)

    @staticmethod
    def _sharpe(daily_returns: List[float]) -> float:
        if len(daily_returns) < 2:
            return 0.0
        mean = sum(daily_returns) / len(daily_returns)
        var = sum((r - mean) ** 2 for r in daily_returns) / (len(daily_returns) - 1)
        std = math.sqrt(var)
        if std <= 0:
            return 0.0
        return round(mean / std * math.sqrt(TRADING_DAYS_PER_YEAR), 4)

    @staticmethod
    def _std(values: List[float]) -> float:
        if len(values) < 2:
            return 0.0
        mean = sum(values) / len(values)
        var = sum((v - mean) ** 2 for v in values) / (len(values) - 1)
        return math.sqrt(var)

    @staticmethod
    def _buy_and_hold_return(prices, universe, start, end) -> float:
        returns: List[float] = []
        for sym in universe:
            series = [(d, p) for d, p in prices.get(sym, []) if start <= d <= end]
            if len(series) < 2 or series[0][1] <= 0:
                continue
            returns.append(float(series[-1][1] / series[0][1]) - 1.0)
        if not returns:
            return 0.0
        return sum(returns) / len(returns) * 100.0

    @staticmethod
    def _verdict(validation_issues: List[str], total_signals: int) -> str:
        if validation_issues:
            return "structural_failure_detected; investigate before any further use"
        if total_signals == 0:
            return "pipeline_ran_but_no_signals_generated; check data and parameters"
        return "synthetic_structural_validation_complete; no_profitability_conclusion"
