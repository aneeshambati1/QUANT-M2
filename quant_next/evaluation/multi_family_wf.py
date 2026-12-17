"""Multi-family walk-forward validation runner.

Runs the full trading pipeline across rolling train/test windows for
each discovery family independently AND in combination. Produces honest
out-of-sample metrics with explicit disclaimers.

This is a RESEARCH VALIDATION tool, not a backtest optimizer. Windows
are fixed-size and non-overlapping. No parameter tuning occurs within
the validator — that belongs in a separate hyperparameter search module.

All results carry synthetic-data disclaimers when run on synthetic data.
When run on real historical data, the disclaimer changes to
"historical_validation_only; past_performance_not_predictive".
"""

from datetime import date, timedelta
from uuid import UUID, uuid5
from decimal import Decimal
from typing import Dict, List, Optional, Tuple, Set
from dataclasses import dataclass, field
import math
import logging

from quant_next.discovery.base import DiscoveryFamily
from quant_next.integration.orchestrator import TradingOrchestrator, OrchestratorConfig
from quant_next.integration.simulation import SimulationHarness
from quant_next.paper.trading_engine import PaperTradingEngine

_SYNTHETIC_ID_NAMESPACE = UUID("6f1c2a4e-9b7d-4e3a-8c5f-2d9a1b0c7e42")

logger = logging.getLogger(__name__)

TRADING_DAYS_PER_YEAR = 252


@dataclass(frozen=True)
class WFSplitResult:
    split_id: int
    train_start: date
    train_end: date
    test_start: date
    test_end: date
    test_return_pct: float
    test_max_dd_pct: float
    test_sharpe: float
    test_signals: int
    test_orders: int
    benchmark_return_pct: float
    excess_return_pct: float


@dataclass(frozen=True)
class MultiFamilyWFReport:
    families_tested: List[str]
    n_splits: int
    train_days: int
    test_days: int
    step_days: int
    per_family_results: Dict[str, List[WFSplitResult]]
    combined_results: List[WFSplitResult]
    summary: Dict[str, Dict[str, float]]
    data_type: str
    disclaimer: str


class MultiFamilyWalkForwardValidator:
    """Rolling walk-forward validation across discovery families."""

    def __init__(self, families: List[DiscoveryFamily],
                 train_days: int = 252, test_days: int = 63,
                 step_days: int = 63,
                 sector_map: Optional[Dict[str, str]] = None,
                 config: Optional[OrchestratorConfig] = None):
        if not isinstance(families, (list, tuple)) or not families:
            raise ValueError("families must be a non-empty sequence")
        if any(not isinstance(family, DiscoveryFamily) for family in families):
            raise TypeError("families must contain DiscoveryFamily instances")
        family_names = [family.family_name for family in families]
        if any(not isinstance(name, str) or not name.strip() for name in family_names):
            raise ValueError("every discovery family must have a non-empty family_name")
        if len(set(family_names)) != len(family_names):
            raise ValueError("discovery family names must be unique")
        for name, value in (
            ("train_days", train_days),
            ("test_days", test_days),
            ("step_days", step_days),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                raise ValueError(f"{name} must be a positive integer")
        if config is not None and not isinstance(config, OrchestratorConfig):
            raise TypeError("config must be an OrchestratorConfig or None")
        self.families = list(families)
        self.train_days = train_days
        self.test_days = test_days
        self.step_days = step_days
        self.sector_map = sector_map
        self.config = config or OrchestratorConfig()

    def run(self, adjusted_prices: Dict[str, list],
            universe: set, all_dates: List[date],
            initial_cash: Decimal = Decimal("1000000"),
            data_type: str = "synthetic",
            instrument_ids: Optional[Dict[str, UUID]] = None,
            volumes: Optional[Dict[str, int]] = None,
            volatilities: Optional[Dict[str, Decimal]] = None,
            ) -> MultiFamilyWFReport:
        if data_type not in {"synthetic", "real"}:
            raise ValueError("data_type must be exactly 'synthetic' or 'real'")
        if not isinstance(universe, (set, frozenset)) or not universe:
            raise ValueError("universe must be a non-empty set of symbols")
        if any(not isinstance(symbol, str) or not symbol.strip() for symbol in universe):
            raise TypeError("universe symbols must be non-empty strings")
        if not isinstance(all_dates, (list, tuple)) or not all_dates:
            raise ValueError("all_dates must be a non-empty ordered exchange-session sequence")
        if any(type(day) is not date for day in all_dates):
            raise TypeError("all_dates must contain datetime.date values")
        if any(current <= previous for previous, current in zip(all_dates, all_dates[1:])):
            raise ValueError("all_dates must be strictly increasing and unique")

        if instrument_ids is None:
            if data_type != "synthetic":
                raise ValueError("real-data validation requires canonical PIT instrument_ids")
            instrument_ids = {
                symbol: uuid5(_SYNTHETIC_ID_NAMESPACE, f"synthetic:{symbol}")
                for symbol in universe
            }
        missing_ids = set(universe) - set(instrument_ids)
        if missing_ids:
            raise ValueError(f"missing canonical instrument IDs for {len(missing_ids)} symbols")

        if data_type == "synthetic":
            # Explicit assumptions for synthetic-only structural tests.
            volumes = volumes or {symbol: 1_000_000 for symbol in universe}
            volatilities = volatilities or {symbol: Decimal("0.02") for symbol in universe}
        elif volumes is None or volatilities is None:
            raise ValueError("real-data validation requires observed volume and volatility inputs")

        splits = self._generate_splits(all_dates)
        if not splits:
            raise ValueError(
                f"Insufficient dates ({len(all_dates)}) for "
                f"train={self.train_days}+test={self.test_days}")

        per_family: Dict[str, List[WFSplitResult]] = {}
        for family in self.families:
            fname = family.family_name
            logger.info("Validating family: %s (%d splits)", fname, len(splits))
            family_results = []
            for i, (train_start, train_end, test_start, test_end) in enumerate(splits):
                result = self._run_split(
                    [family], adjusted_prices, universe,
                    test_start, test_end, initial_cash, instrument_ids, volumes, volatilities,
                    all_dates)
                family_results.append(WFSplitResult(
                    split_id=i, train_start=train_start, train_end=train_end,
                    test_start=test_start, test_end=test_end, **result))
            per_family[fname] = family_results

        combined_names = "+".join(f.family_name for f in self.families)
        logger.info("Validating combined: %s (%d splits)", combined_names, len(splits))
        combined_results = []
        for i, (train_start, train_end, test_start, test_end) in enumerate(splits):
            result = self._run_split(
                self.families, adjusted_prices, universe,
                test_start, test_end, initial_cash, instrument_ids, volumes, volatilities,
                all_dates)
            combined_results.append(WFSplitResult(
                split_id=i, train_start=train_start, train_end=train_end,
                test_start=test_start, test_end=test_end, **result))

        summary = self._build_summary(per_family, combined_results, combined_names)

        disclaimer = (
            "synthetic_structural_validation_only; no_profitability_conclusion"
            if data_type == "synthetic"
            else "historical_validation_only; past_performance_not_predictive"
        )

        return MultiFamilyWFReport(
            families_tested=[f.family_name for f in self.families],
            n_splits=len(splits), train_days=self.train_days,
            test_days=self.test_days, step_days=self.step_days,
            per_family_results=per_family, combined_results=combined_results,
            summary=summary, data_type=data_type, disclaimer=disclaimer,
        )

    def _generate_splits(self, all_dates):
        min_needed = self.train_days + self.test_days
        if len(all_dates) < min_needed:
            return []
        splits = []
        idx = 0
        while idx + min_needed <= len(all_dates):
            train_start = all_dates[idx]
            train_end = all_dates[idx + self.train_days - 1]
            test_start = all_dates[idx + self.train_days]
            test_end_idx = min(idx + self.train_days + self.test_days - 1, len(all_dates) - 1)
            test_end = all_dates[test_end_idx]
            splits.append((train_start, train_end, test_start, test_end))
            idx += self.step_days
        return splits

    def _run_split(self, families, adjusted_prices, universe,
                   test_start, test_end, initial_cash, instrument_ids, volumes, volatilities,
                   all_dates):
        # Use the caller's authoritative exchange-session calendar. Generating
        # calendar days here would simulate weekends and holidays as if they
        # were trading sessions, distorting order counts and daily risk metrics.
        test_dates = [d for d in all_dates if test_start <= d <= test_end]
        if not test_dates:
            return self._empty_result()

        engine = PaperTradingEngine(initial_cash=initial_cash)
        orchestrator = TradingOrchestrator(self.config, families, self.sector_map)
        harness = SimulationHarness(engine, orchestrator)

        try:
            sim = harness.run(
                test_dates, adjusted_prices, universe,
                volumes=volumes, volatilities=volatilities,
                instrument_ids=instrument_ids,
            )
        except Exception as exc:
            logger.exception(
                "Walk-forward split simulation failed for %s through %s",
                test_start,
                test_end,
            )
            # A failed split is missing evidence, not a zero-return observation.
            # Propagate the failure so the caller cannot accidentally include a
            # fabricated performance row in the aggregate report.
            raise RuntimeError(
                f"walk-forward split simulation failed for {test_start} through {test_end}"
            ) from exc

        navs = [nav for _, nav in sim.nav_series]
        daily_rets = [(navs[i] - navs[i-1]) / navs[i-1]
                      for i in range(1, len(navs)) if navs[i-1] > 0]

        total_ret = sim.total_return_pct
        max_dd = sim.max_drawdown_pct
        sharpe = self._sharpe(daily_rets)
        bh = self._buy_and_hold(adjusted_prices, universe, test_start, test_end)

        return {
            "test_return_pct": round(total_ret, 4),
            "test_max_dd_pct": round(max_dd, 4),
            "test_sharpe": round(sharpe, 4),
            "test_signals": sim.total_signals,
            "test_orders": sim.total_orders_submitted,
            "benchmark_return_pct": round(bh, 4),
            "excess_return_pct": round(total_ret - bh, 4),
        }

    def _empty_result(self):
        return {
            "test_return_pct": 0.0, "test_max_dd_pct": 0.0, "test_sharpe": 0.0,
            "test_signals": 0, "test_orders": 0,
            "benchmark_return_pct": 0.0, "excess_return_pct": 0.0,
        }

    def _build_summary(self, per_family, combined_results, combined_name):
        summary = {}
        for fname, results in per_family.items():
            summary[fname] = self._aggregate(results)
        summary[combined_name] = self._aggregate(combined_results)
        return summary

    @staticmethod
    def _aggregate(results):
        if not results:
            return {"mean_return": 0.0, "mean_sharpe": 0.0, "mean_excess": 0.0,
                    "positive_splits": 0, "total_splits": 0}
        returns = [r.test_return_pct for r in results]
        sharpes = [r.test_sharpe for r in results]
        excesses = [r.excess_return_pct for r in results]
        positive = sum(1 for r in returns if r > 0)
        return {
            "mean_return": round(sum(returns) / len(returns), 4),
            "mean_sharpe": round(sum(sharpes) / len(sharpes), 4),
            "mean_excess": round(sum(excesses) / len(excesses), 4),
            "positive_splits": positive,
            "total_splits": len(results),
        }

    @staticmethod
    def _sharpe(daily_returns):
        if len(daily_returns) < 2:
            return 0.0
        mean = sum(daily_returns) / len(daily_returns)
        var = sum((r - mean)**2 for r in daily_returns) / (len(daily_returns) - 1)
        std = math.sqrt(var)
        return mean / std * math.sqrt(TRADING_DAYS_PER_YEAR) if std > 0 else 0.0

    @staticmethod
    def _buy_and_hold(prices, universe, start, end):
        rets = []
        for sym in universe:
            series = [(d, p) for d, p in prices.get(sym, []) if start <= d <= end]
            if len(series) >= 2 and series[0][1] > 0:
                rets.append(float(series[-1][1] / series[0][1]) - 1.0)
        return sum(rets) / len(rets) * 100.0 if rets else 0.0

    @staticmethod
    def _all_dates_between(start, end):
        dates = []
        d = start
        while d <= end:
            dates.append(d)
            d += timedelta(days=1)
        return dates
