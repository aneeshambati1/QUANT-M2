"""End-to-end simulation harness.

Drives the complete trading pipeline day-by-day over a historical (or
synthetic) price series:

    for each trading day:
        1. update engine market data (prices/volumes)
        2. orchestrator.run_day(): discovery → market state → adaptive exits
           → joint optimization → order submission (Risk Kernel gates each)
        3. engine.process_day(): simulate fills, mark-to-market, NAV snapshot
        4. record NAV + daily diagnostics

SYNTHETIC DATA ONLY in tests. This harness validates the STRUCTURE of the
pipeline (orders flow, fills occur, NAV is computed, integrity holds).
It does NOT establish profitability. Performance numbers produced on
synthetic data are meaningless for investment decisions.
"""

from datetime import date
from decimal import Decimal
from typing import Dict, List, Optional, Tuple
from uuid import UUID
from dataclasses import dataclass, field
import logging

from quant_next.paper.trading_engine import PaperTradingEngine
from quant_next.integration.orchestrator import TradingOrchestrator

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class SimulationReport:
    """Complete output of one simulation run."""
    start_date: date
    end_date: date
    n_days: int
    initial_nav: float
    final_nav: float
    total_return_pct: float
    max_drawdown_pct: float
    nav_series: List[Tuple[date, float]]
    total_signals: int
    total_exits: int
    total_orders_submitted: int
    regimes_seen: List[str]
    validation_issues: List[str]
    performance_summary: Dict
    data_type: str = "synthetic"
    disclaimer: str = "structural_validation_only_not_a_profitability_claim"


class SimulationHarness:
    """Loops the full pipeline across consecutive trading days.

    Usage:
        harness = SimulationHarness(engine, orchestrator)
        report = harness.run(trading_dates, adjusted_prices, universe)
    """

    def __init__(self, engine: PaperTradingEngine, orchestrator: TradingOrchestrator):
        self._engine = engine
        self._orchestrator = orchestrator

    def run(self, trading_dates: List[date],
            adjusted_prices: Dict[str, List[Tuple[date, Decimal]]],
            universe: set,
            volumes: Optional[Dict[str, int]] = None,
            volatilities: Optional[Dict[str, Decimal]] = None,
            instrument_ids: Optional[Dict[str, UUID | str]] = None,
            ) -> SimulationReport:
        """Execute the full multi-day simulation.

        Args:
            trading_dates: Ordered dates to simulate (must be within the
                           price series range; warmup history is used for
                           lookback windows but not simulated).
            adjusted_prices: symbol -> [(date, adjusted_close)] sorted ascending
            universe: Set of eligible symbols
            volumes: Optional per-symbol daily volume. Missing values do not fill.

        Returns:
            Frozen SimulationReport with NAV curve and diagnostics.
        """
        if not trading_dates:
            raise ValueError("trading_dates must not be empty")

        volumes = volumes or {}
        volatilities = volatilities or {}
        if universe and instrument_ids is None:
            raise ValueError(
                "instrument_ids are required; simulation never manufactures IDs from symbols"
            )
        instrument_ids = instrument_ids or {}
        missing_ids = set(universe) - set(instrument_ids)
        if missing_ids:
            raise ValueError(f"Missing canonical IDs for {len(missing_ids)} universe instruments")
        normalized_ids: Dict[str, UUID] = {}
        for symbol in universe:
            value = instrument_ids[symbol]
            if isinstance(value, UUID):
                normalized_ids[symbol] = value
            elif isinstance(value, str) and value.strip():
                try:
                    normalized_ids[symbol] = UUID(value.strip())
                except ValueError:
                    try:
                        normalized_ids[symbol] = UUID(hex=value.strip())
                    except ValueError as exc:
                        raise ValueError(f"Invalid canonical UUID for {symbol}") from exc
            else:
                raise TypeError(f"Invalid canonical instrument ID type for {symbol}")
        instrument_ids = normalized_ids

        # Bind orchestrator to engine; register no-op strategy callback so the
        # engine follows its tested code path (orchestrator submits orders itself).
        self._orchestrator.initialize(self._engine)
        self._engine.set_strategy(lambda e: None)

        initial_nav = float(self._engine.portfolio.current_nav)

        nav_series: List[Tuple[date, float]] = []
        total_signals = 0
        total_exits = 0
        total_orders = 0
        regimes_seen: List[str] = []

        for td in trading_dates:
            # 1. Current prices (last known price on or before td — PIT safe)
            current_prices: Dict[str, Decimal] = {}
            for sym in universe:
                series = adjusted_prices.get(sym, [])
                avail = [(d, p) for d, p in series if d <= td]
                if avail:
                    current_prices[sym] = avail[-1][1]

            # 2. Engine market data (prices + volumes keyed by UUID)
            prices_by_uuid = {instrument_ids[sym]: p for sym, p in current_prices.items()}
            volumes_by_uuid = {
                instrument_ids[sym]: volumes[sym]
                for sym in universe if sym in current_prices and sym in volumes
            }
            volatilities_by_uuid = {
                instrument_ids[sym]: volatilities[sym]
                for sym in universe if sym in current_prices and sym in volatilities
            }
            self._engine.update_market_data(
                td, prices_by_uuid, volumes_by_uuid, volatilities_by_uuid
            )

            # 3. PIT price slices for discovery/optimizer (only data <= td)
            pit_prices = {
                sym: [(d, p) for d, p in series if d <= td]
                for sym, series in adjusted_prices.items() if sym in universe
            }

            # 4. Orchestrator: discovery → exits → optimization → order submission
            summary = self._orchestrator.run_day(
                td, pit_prices, universe, current_prices, instrument_ids=instrument_ids
            )
            total_signals += summary.get("n_signals", 0)
            total_exits += summary.get("n_exits", 0)
            total_orders += summary.get("n_orders_submitted", 0)
            regime = summary.get("market_regime", "unknown")
            if regime not in regimes_seen:
                regimes_seen.append(regime)

            # 5. Engine processes fills, marks-to-market, snapshots NAV
            self._engine.process_day()

            # 6. Record NAV
            nav_series.append((td, float(self._engine.portfolio.current_nav)))

        # Post-simulation integrity check
        validation_issues = self._engine.validate_state()

        # Optional performance summary from engine (best-effort)
        try:
            perf = self._engine.get_performance_summary()
        except Exception as e:
            logger.warning("get_performance_summary unavailable: %s", e)
            perf = {}

        final_nav = nav_series[-1][1] if nav_series else initial_nav
        total_return_pct = (final_nav / initial_nav - 1.0) * 100.0 if initial_nav > 0 else 0.0
        max_dd_pct = _max_drawdown_pct([nav for _, nav in nav_series])

        report = SimulationReport(
            start_date=trading_dates[0], end_date=trading_dates[-1],
            n_days=len(trading_dates),
            initial_nav=round(initial_nav, 2), final_nav=round(final_nav, 2),
            total_return_pct=round(total_return_pct, 4),
            max_drawdown_pct=round(max_dd_pct, 4),
            nav_series=nav_series,
            total_signals=total_signals, total_exits=total_exits,
            total_orders_submitted=total_orders,
            regimes_seen=regimes_seen,
            validation_issues=list(validation_issues),
            performance_summary=perf,
        )
        logger.info(
            "Simulation complete: %d days, NAV %.2f→%.2f (%.2f%%), "
            "%d signals, %d orders, %d exits, regimes=%s",
            report.n_days, initial_nav, final_nav, total_return_pct,
            total_signals, total_orders, total_exits, regimes_seen,
        )
        return report


def _max_drawdown_pct(nav_values: List[float]) -> float:
    if not nav_values:
        return 0.0
    peak = nav_values[0]
    max_dd = 0.0
    for v in nav_values:
        peak = max(peak, v)
        if peak > 0:
            dd = (peak - v) / peak * 100.0
            max_dd = max(max_dd, dd)
    return max_dd
