"""Night system: overnight research loop producing next-day battle plans.

After market close each day, the system:
1. Ingests the day's prices, volumes, and news
2. Updates predictive models on newly RESOLVED labels (leak-guarded)
3. Computes PIT features for the full universe
4. Generates predictions and contrarian scans
5. Runs the conviction allocator to produce intended allocations
6. Emits a BattlePlan: intended weights, watchlist, event triggers

The BattlePlan is a PLAN, not orders. Next-day execution still passes
through the Risk Kernel at each intraday checkpoint.
"""

from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Tuple
from dataclasses import dataclass, field
import logging

from quant_next.intelligence.news_engine import NewsEngine
from quant_next.intelligence.predictive_engine import (
    PredictiveEngine, Prediction, build_features,
)
from quant_next.intelligence.conviction_allocator import (
    ConvictionAllocator, ConvictionDecision,
)
from quant_next.intelligence.contrarian import ContrarianDetector, ContrarianSignal

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BattlePlan:
    as_of: date
    for_session: date
    predictions: List[Prediction]
    allocations: List[ConvictionDecision]
    contrarian_signals: List[ContrarianSignal]
    watchlist: List[str]
    total_intended_weight: float
    model_calibration: Dict[str, float]
    disclaimer: str = "plan_only; execution subject to risk kernel; no profit guarantee"


class NightSystem:
    TRAIN_STRIDE_DAYS = 5
    HORIZON = 5

    def __init__(self, news_engine: Optional[NewsEngine] = None,
                 max_portfolio_dd: float = 0.25):
        self._news = news_engine or NewsEngine()
        self._engine = PredictiveEngine()
        self._contrarian = ContrarianDetector(self._news)
        self._max_dd = max_portfolio_dd
        self._trained_through: Optional[date] = None

    @property
    def engine(self) -> PredictiveEngine:
        return self._engine

    @property
    def news(self) -> NewsEngine:
        return self._news

    def run(self, as_of, adjusted_prices, universe, volumes=None) -> BattlePlan:
        volumes = volumes or {}
        self._train_resolved(as_of, adjusted_prices, universe, volumes)

        predictions: List[Prediction] = []
        news_impacts: Dict[str, float] = {}
        daily_vols: Dict[str, float] = {}
        contrarian: List[ContrarianSignal] = []
        as_of_dt = datetime.combine(as_of, datetime.max.time())

        for sym in sorted(universe):
            series = adjusted_prices.get(sym, [])
            if len([d for d, _ in series if d <= as_of]) < 130:
                continue
            impact = self._news.aggregate_sentiment(sym, as_of_dt)
            news_impacts[sym] = impact
            feats = build_features(series, as_of, news_impact=impact,
                                   volumes=volumes.get(sym))
            pred = self._engine.predict(sym, feats, as_of, self.HORIZON)
            predictions.append(pred)
            daily_vols[sym] = self._daily_vol(series, as_of)

            sig = self._contrarian.detect(sym, series, volumes.get(sym, []),
                                          as_of, as_of_dt)
            if sig is not None and not sig.structural_risk:
                contrarian.append(sig)

        allocator = ConvictionAllocator(nav=1.0, max_portfolio_dd=self._max_dd)
        allocations = allocator.allocate(predictions, news_impacts, daily_vols, as_of)
        total_weight = sum(a.target_weight for a in allocations)

        watchlist = [a.symbol for a in allocations if a.target_weight > 0][:10]
        for cs in contrarian[:3]:
            if cs.symbol not in watchlist:
                watchlist.append(cs.symbol)

        plan = BattlePlan(
            as_of=as_of, for_session=as_of + timedelta(days=1),
            predictions=predictions, allocations=allocations,
            contrarian_signals=contrarian, watchlist=watchlist[:12],
            total_intended_weight=round(total_weight, 4),
            model_calibration=self._engine.calibration_report())
        logger.info("NightSystem %s: %d predictions, %d allocations, %.1f%% intended, %d contrarian",
                    as_of, len(predictions),
                    sum(1 for a in allocations if a.target_weight > 0),
                    total_weight * 100, len(contrarian))
        return plan

    def _train_resolved(self, as_of, adjusted_prices, universe, volumes):
        horizon = self.HORIZON
        for sym in sorted(universe):
            series = adjusted_prices.get(sym, [])
            dates = [d for d, _ in series if d <= as_of]
            prices = {d: float(p) for d, p in series}
            if len(dates) < 130:
                continue
            for i in range(120, len(dates) - horizon, self.TRAIN_STRIDE_DAYS):
                fdate = dates[i]
                ldate = dates[i + horizon]
                if ldate >= as_of:
                    break
                if self._trained_through and fdate <= self._trained_through:
                    continue
                if prices.get(fdate, 0) <= 0:
                    continue
                ret = prices[ldate] / prices[fdate] - 1.0
                impact = self._news.aggregate_sentiment(
                    sym, datetime.combine(fdate, datetime.max.time()))
                feats = build_features(series, fdate, news_impact=impact,
                                       volumes=volumes.get(sym))
                try:
                    self._engine.update(feats, fdate, ret, horizon, ldate)
                except ValueError:
                    continue
        self._trained_through = as_of

    @staticmethod
    def _daily_vol(series, as_of) -> float:
        avail = [float(p) for d, p in series if d <= as_of]
        if len(avail) < 22:
            return 0.025
        rets = [(avail[i] - avail[i-1]) / avail[i-1]
                for i in range(len(avail) - 20, len(avail)) if avail[i-1] > 0]
        if len(rets) < 2:
            return 0.025
        m = sum(rets) / len(rets)
        var = sum((r - m) ** 2 for r in rets) / (len(rets) - 1)
        return max(0.005, var ** 0.5)
