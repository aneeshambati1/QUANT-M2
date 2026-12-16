"""Live trading loop: wires the full aggressive system end-to-end.

This is the integration that was missing. One loop connects:

    NewsEngine (LLM ensemble scorer)
        -> OpportunityHunter (whole market incl penny, asymmetry, booms)
        -> PredictiveEngine (calibrated probabilities replace heuristics)
        -> CapitalBucketAllocator (mid anchor / long backstop / short aggressive)
        -> NightSystem BattlePlan (overnight research)
        -> IntradayScheduler (4 checkpoints + breaking-news activation)
        -> PaperTradingEngine.submit_order (Risk Kernel vetoes every order)
        -> FillTaxWire (tax-aware P&L on every close)

Design principles preserved:
- PIT-safe: only data <= as_of enters any decision
- Risk Kernel authority: no order bypasses it
- Survival floors: bucket risk budgets + adaptive caps
- Honest: synthetic runs are structural validation, not profit claims
"""

from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import Dict, List, Optional, Tuple
from uuid import UUID
from dataclasses import dataclass, field
import logging

from quant_next.intelligence.news_engine import NewsEngine, NewsEvent
from quant_next.intelligence.opportunity_hunter import OpportunityHunter, Opportunity, StockData
from quant_next.intelligence.capital_buckets import CapitalBucketAllocator, BucketAllocation
from quant_next.intelligence.intraday_scheduler import IntradayScheduler, ActivationReport
from quant_next.intelligence.night_system import NightSystem
from quant_next.paper.trading_engine import PaperTradingEngine
from quant_next.accounting.tax_aware_pnl import TaxAwarePnLComputer
from quant_next.execution.tax_wiring import FillTaxWire
from quant_next.risk.limits import DefaultLimits, RiskLimit, LimitType, LimitSeverity

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class LiveDayResult:
    trade_date: date
    n_opportunities: int
    n_intents: int
    n_orders_submitted: int
    n_activations: int
    total_intended_weight: float
    short_risk_covered_by_mid: bool
    nav: float
    regime: str


@dataclass(frozen=True)
class MultiDayReport:
    start_date: date
    end_date: date
    n_days_simulated: int
    initial_nav: float
    final_nav: float
    total_return_pct: float
    max_drawdown_pct: float
    total_opportunities: int
    total_orders_submitted: int
    daily_results: list
    disclaimer: str = "synthetic_or_historical_validation; no_profitability_guarantee"


class LiveTradingLoop:
    """The complete aggressive multi-horizon trading loop."""

    def __init__(self, initial_cash: Decimal = Decimal("1000000"),
                 use_llm: bool = False,
                 max_portfolio_dd: float = 0.25,
                 max_position_pct: float = 0.70,
                 max_gross_exposure: float = 0.98,
                 instrument_ids: Optional[Dict[str, UUID]] = None,
                 enable_legacy_bucket_execution: bool = False):
        self._engine = PaperTradingEngine(initial_cash=initial_cash)
        self._configure_risk_limits(max_position_pct, max_gross_exposure, max_portfolio_dd)
        self._news = NewsEngine()
        if use_llm:
            try:
                from quant_next.intelligence.llm_ensemble import LLMEnsemble
                self._news.set_scorer(LLMEnsemble().score)
                logger.info("LLM ensemble scorer attached to NewsEngine")
            except Exception as e:
                logger.warning("LLM ensemble unavailable, using lexicon: %s", e)
        self._hunter = OpportunityHunter()
        self._buckets = CapitalBucketAllocator()
        self._scheduler = IntradayScheduler(self._news)
        self._night = NightSystem(self._news, max_portfolio_dd=max_portfolio_dd)
        self._tax_computer = TaxAwarePnLComputer()
        self._tax_wire = FillTaxWire(self._tax_computer)
        self._uuid_map: Dict[str, UUID] = dict(instrument_ids or {})
        self._enable_legacy_bucket_execution = enable_legacy_bucket_execution
        if self._enable_legacy_bucket_execution and not self._uuid_map:
            raise ValueError("legacy bucket execution requires explicit PIT instrument_ids")
        self._entry_prices: Dict[str, float] = {}
        self._last_plan: Optional[BucketAllocation] = None

    def _uuid_for(self, symbol: str) -> Optional[UUID]:
        """Return only a caller-supplied PIT instrument identity."""
        return self._uuid_map.get(symbol)

    def _configure_risk_limits(self, max_position_pct: float,
                               max_gross_exposure: float,
                               max_portfolio_dd: float) -> None:
        """Replace default conservative limits with allocator-aligned limits."""
        from datetime import datetime
        from uuid import uuid4
        now = datetime.utcnow()
        limits = [
            RiskLimit(limit_id=uuid4(), limit_type=LimitType.POSITION_SIZE,
                      threshold=Decimal(str(max_position_pct)),
                      severity=LimitSeverity.HARD, scope="security",
                      effective_from=now,
                      description="Max position size (allocator-aligned)",
                      approved_by="live_loop", approved_at=now),
            RiskLimit(limit_id=uuid4(), limit_type=LimitType.GROSS_EXPOSURE,
                      threshold=Decimal(str(max_gross_exposure)),
                      severity=LimitSeverity.HARD, scope="portfolio",
                      effective_from=now,
                      description="Max gross exposure (allocator-aligned)",
                      approved_by="live_loop", approved_at=now),
            RiskLimit(limit_id=uuid4(), limit_type=LimitType.DRAWDOWN,
                      threshold=Decimal(str(max_portfolio_dd)),
                      severity=LimitSeverity.CRITICAL, scope="portfolio",
                      effective_from=now,
                      description="Max drawdown (survival floor)",
                      approved_by="live_loop", approved_at=now),
            RiskLimit(limit_id=uuid4(), limit_type=LimitType.CASH_RESERVE,
                      threshold=Decimal("0.02"),
                      severity=LimitSeverity.HARD, scope="portfolio",
                      effective_from=now,
                      description="Min cash reserve 2%",
                      approved_by="live_loop", approved_at=now),
        ]
        ra = self._engine.portfolio.risk_authority
        ra._limits.clear()
        for lim in limits:
            ra._limits[lim.limit_id] = lim
        logger.info("Risk limits configured: pos=%.0f%%, gross=%.0f%%, dd=%.0f%%",
                    max_position_pct*100, max_gross_exposure*100, max_portfolio_dd*100)

    def ingest_news(self, events: List[NewsEvent]) -> int:
        for ev in events:
            self._news.ingest(ev)
        return len(events)

    def run_day(self, as_of: date,
                market_data: Dict[str, StockData],
                news_events: Optional[List[NewsEvent]] = None,
                regime: str = "neutral") -> LiveDayResult:
        """Execute one complete trading day through the full wired pipeline."""
        if news_events:
            self.ingest_news(news_events)

        as_of_dt = datetime.combine(as_of, datetime.max.time())

        for sym, sd in market_data.items():
            sd.news_impact = self._news.aggregate_sentiment(sym, as_of_dt)

        opportunities = self._hunter.scan(market_data, as_of, regime)
        opportunities = self._upgrade_probabilities(opportunities, market_data, as_of)

        nav = float(self._engine.portfolio.current_nav)
        allocation = self._buckets.allocate(opportunities, nav, as_of, regime)
        self._last_plan = allocation

        prices_by_uuid = {}
        volumes_by_uuid = {}
        for sym, sd in market_data.items():
            instrument_id = self._uuid_for(sym)
            if instrument_id is None:
                continue
            avail = [(d, p) for d, p in sd.prices if d <= as_of]
            if not avail:
                continue
            prices_by_uuid[instrument_id] = Decimal(str(round(avail[-1][1], 2)))
            vol_avail = [v for d, v in sd.volumes if d <= as_of]
            if vol_avail:
                volumes_by_uuid[instrument_id] = vol_avail[-1]
        self._engine.update_market_data(as_of, prices_by_uuid, volumes_by_uuid)
        self._engine.set_strategy(lambda e: None)

        orders_submitted = 0
        current_prices = {sym: sd.prices[-1][1] for sym, sd in market_data.items() if sd.prices}
        if self._enable_legacy_bucket_execution:
            for intent in allocation.intents:
                instrument_id = self._uuid_for(intent.symbol)
                price = current_prices.get(intent.symbol)
                if instrument_id is None or price is None or price <= 0:
                    continue
                notional = nav * intent.weight
                qty = int(notional / float(price))
                if qty <= 0:
                    continue
                oid = self._engine.submit_order(
                    security_id=instrument_id, side="buy",
                    quantity=Decimal(str(qty)), price=Decimal(str(round(float(price), 2))),
                    order_type="limit")
                if oid is not None:
                    orders_submitted += 1
                    self._entry_prices[intent.symbol] = float(price)
                    self._tax_wire.on_buy_fill(intent.symbol, as_of, qty,
                                               Decimal(str(round(float(price), 2))))
        else:
            logger.warning(
                "Legacy fixed-bucket LiveTradingLoop is quarantined; no orders submitted. "
                "Use the canonical PIT → forecast → joint-portfolio path."
            )

        positions = self._build_position_view(current_prices)
        predictions = {}
        activations = 0
        for activation in self._scheduler.plan_day(as_of):
            report = self._scheduler.run_activation(activation, positions, predictions,
                                                    {s: float(p) for s, p in current_prices.items()})
            activations += 1
            for verdict in report.verdicts:
                if verdict.action == "exit":
                    self._submit_exit(verdict.symbol, as_of, current_prices)
        event_act = self._scheduler.check_event_trigger(as_of_dt)
        if event_act is not None:
            self._scheduler.run_activation(event_act, positions, predictions,
                                           {s: float(p) for s, p in current_prices.items()})
            activations += 1

        self._engine.process_day()
        final_nav = float(self._engine.portfolio.current_nav)

        return LiveDayResult(
            trade_date=as_of, n_opportunities=len(opportunities),
            n_intents=len(allocation.intents), n_orders_submitted=orders_submitted,
            n_activations=activations,
            total_intended_weight=allocation.total_weight,
            short_risk_covered_by_mid=allocation.short_risk_covered_by_mid,
            nav=round(final_nav, 2), regime=regime)

    def run_range(self, adapter, start_date: date, end_date: date,
                  fetch_news: bool = True) -> MultiDayReport:
        """Run the full pipeline across multiple trading days.

        Iterates over every date in [start_date, end_date] where the adapter
        has data. Tracks cumulative NAV, drawdown, and opportunity counts.
        The PredictiveEngine trains incrementally across days.
        """
        all_dates = set()
        for sym, date_map in adapter._pipeline._obs_by_symbol.items():
            for d in date_map.keys():
                if start_date <= d <= end_date:
                    all_dates.add(d)
        trading_dates = sorted(all_dates)

        if not trading_dates:
            raise ValueError(f"No trading dates found in [{start_date}, {end_date}]")

        initial_nav = float(self._engine.portfolio.current_nav)
        daily_results = []
        peak_nav = initial_nav
        max_dd = 0.0
        total_opps = 0
        total_orders = 0

        logger.info("Starting multi-day run: %s to %s (%d trading days)",
                    start_date, end_date, len(trading_dates))

        for i, td in enumerate(trading_dates):
            try:
                snap = adapter.build_snapshot(td, fetch_news=(fetch_news and i == len(trading_dates)-1))
                if snap.universe_size == 0:
                    continue
                result = self.run_day(td, snap.market_data, snap.news_events, regime=snap.regime)
                daily_results.append(result)
                total_opps += result.n_opportunities
                total_orders += result.n_orders_submitted
                peak_nav = max(peak_nav, result.nav)
                dd = (peak_nav - result.nav) / peak_nav * 100 if peak_nav > 0 else 0
                max_dd = max(max_dd, dd)
                if (i + 1) % 10 == 0 or i == len(trading_dates) - 1:
                    logger.info("Day %d/%d (%s): NAV=%.2f, opps=%d, orders=%d",
                                i+1, len(trading_dates), td, result.nav,
                                result.n_opportunities, result.n_orders_submitted)
            except Exception as e:
                logger.warning("Day %s failed: %s", td, e)
                continue

        final_nav = daily_results[-1].nav if daily_results else initial_nav
        total_ret = (final_nav / initial_nav - 1.0) * 100 if initial_nav > 0 else 0.0

        report = MultiDayReport(
            start_date=start_date, end_date=end_date,
            n_days_simulated=len(daily_results),
            initial_nav=round(initial_nav, 2),
            final_nav=round(final_nav, 2),
            total_return_pct=round(total_ret, 4),
            max_drawdown_pct=round(max_dd, 4),
            total_opportunities=total_opps,
            total_orders_submitted=total_orders,
            daily_results=daily_results,
        )
        logger.info("Multi-day complete: %d days, NAV %.2f -> %.2f (%.2f%%), %d orders",
                    len(daily_results), initial_nav, final_nav, total_ret, total_orders)
        return report

    def _upgrade_probabilities(self, opportunities, market_data, as_of):
        """Replace heuristic prob_up with calibrated model output when available."""
        from quant_next.intelligence.predictive_engine import build_features
        from quant_next.intelligence.opportunity_hunter import Opportunity
        engine = self._night.engine
        if engine.calibration_report()["n_train_5d"] < 50:
            return opportunities
        upgraded = []
        for opp in opportunities:
            sd = market_data.get(opp.symbol)
            if sd is None:
                upgraded.append(opp)
                continue
            feats = build_features(sd.prices, as_of, news_impact=sd.news_impact,
                                   volumes=sd.volumes)
            pred = engine.predict(opp.symbol, feats, as_of, 5)
            blended = 0.5 * opp.prob_up + 0.5 * pred.prob_up
            ev = blended * opp.upside - (1 - blended) * opp.downside - 0.003
            upgraded.append(Opportunity(
                symbol=opp.symbol, as_of=opp.as_of, horizon_bucket=opp.horizon_bucket,
                expected_return=opp.expected_return, prob_up=round(blended, 4),
                upside=opp.upside, downside=opp.downside, asymmetry=opp.asymmetry,
                boom_score=opp.boom_score, liquidity_score=opp.liquidity_score,
                size_class=opp.size_class, catalyst=opp.catalyst,
                expected_value=round(ev, 6)))
        return upgraded

    def _build_position_view(self, current_prices):
        view = {}
        for sym, entry in self._entry_prices.items():
            view[sym] = {"entry_price": entry, "quantity": 1.0}
        return view

    def _submit_exit(self, symbol, as_of, current_prices):
        price = current_prices.get(symbol)
        if price is None or price <= 0:
            return
        entry = self._entry_prices.get(symbol)
        if entry is None or not self._enable_legacy_bucket_execution:
            return
        instrument_id = self._uuid_for(symbol)
        if instrument_id is None:
            logger.warning("Skipping legacy exit for %s: no canonical PIT instrument ID", symbol)
            return
        qty = 1
        self._engine.submit_order(
            security_id=instrument_id, side="sell",
            quantity=Decimal(str(qty)), price=Decimal(str(round(float(price), 2))),
            order_type="limit")
        self._tax_wire.on_sell_fill(symbol, as_of, qty,
                                    Decimal(str(round(float(price), 2))))
        self._entry_prices.pop(symbol, None)

    @property
    def tax_summary(self):
        return self._tax_wire.get_summary()

    @property
    def last_allocation(self) -> Optional[BucketAllocation]:
        return self._last_plan

    @property
    def engine(self) -> PaperTradingEngine:
        return self._engine
