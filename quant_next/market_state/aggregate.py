"""Aggregate market-state classification from universe-wide price data."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Dict, List, Optional, Tuple
from enum import Enum
from dataclasses import dataclass
import math
import logging

logger = logging.getLogger(__name__)


class MarketRegime(Enum):
    """Descriptive aggregate market regimes."""
    TRENDING_UP = "trending_up"
    TRENDING_DOWN = "trending_down"
    MEAN_REVERTING = "mean_reverting"
    HIGH_VOLATILITY = "high_volatility"
    LOW_VOLATILITY = "low_volatility"
    TRANSITIONAL = "transitional"


@dataclass(frozen=True)
class AggregateMarketState:
    """Snapshot of aggregate market conditions at a point in time."""
    as_of: date
    regime: MarketRegime
    advance_decline_ratio: float
    pct_above_50dma: float
    pct_above_200dma: float
    median_realized_vol_20d: float
    vol_regime_percentile: float
    cross_sectional_return_std_20d: float
    universe_median_return_60d: float
    n_securities: int
    data_quality_flag: str


def compute_aggregate_state(
    adjusted_prices: Dict[str, List[Tuple[date, Decimal]]],
    as_of: date,
    min_securities: int = 20,
) -> AggregateMarketState:
    """Compute aggregate market state from adjusted price series."""
    returns_20d: List[float] = []
    returns_60d: List[float] = []
    vols_20d: List[float] = []
    above_50dma = 0
    above_200dma = 0
    total_valid = 0

    for sym, series in adjusted_prices.items():
        avail = [(d, p) for d, p in series if d <= as_of]
        if len(avail) < 60:
            continue
        total_valid += 1
        closes = [float(p) for _, p in avail]

        if len(closes) >= 21:
            r20 = (closes[-1] - closes[-21]) / closes[-21] if closes[-21] > 0 else 0.0
            returns_20d.append(r20)

        if len(closes) >= 61:
            r60 = (closes[-1] - closes[-61]) / closes[-61] if closes[-61] > 0 else 0.0
            returns_60d.append(r60)

        if len(closes) >= 22:
            daily_rets = [(closes[i] - closes[i-1]) / closes[i-1]
                          for i in range(len(closes)-20, len(closes))
                          if closes[i-1] > 0]
            if len(daily_rets) >= 10:
                mean_r = sum(daily_rets) / len(daily_rets)
                var_r = sum((r - mean_r)**2 for r in daily_rets) / max(len(daily_rets)-1, 1)
                vols_20d.append(math.sqrt(var_r * 252))

        if len(closes) >= 50:
            ma50 = sum(closes[-50:]) / 50
            if closes[-1] > ma50:
                above_50dma += 1
        if len(closes) >= 200:
            ma200 = sum(closes[-200:]) / 200
            if closes[-1] > ma200:
                above_200dma += 1

    n = total_valid
    quality = "ok" if n >= min_securities else ("sparse" if n >= 5 else "insufficient")
    ad_ratio = sum(1 for r in returns_20d if r > 0) / max(len(returns_20d), 1)
    pct_50 = above_50dma / max(n, 1)
    pct_200 = above_200dma / max(n, 1)
    med_vol = sorted(vols_20d)[len(vols_20d)//2] if vols_20d else 0.0
    ret_std = _std(returns_20d) if returns_20d else 0.0
    med_ret60 = sorted(returns_60d)[len(returns_60d)//2] if returns_60d else 0.0
    regime = _classify_regime(ad_ratio, pct_50, med_vol, med_ret60, ret_std)

    return AggregateMarketState(
        as_of=as_of, regime=regime,
        advance_decline_ratio=round(ad_ratio, 4),
        pct_above_50dma=round(pct_50, 4),
        pct_above_200dma=round(pct_200, 4),
        median_realized_vol_20d=round(med_vol, 4),
        vol_regime_percentile=0.5,
        cross_sectional_return_std_20d=round(ret_std, 4),
        universe_median_return_60d=round(med_ret60, 4),
        n_securities=n, data_quality_flag=quality,
    )


def _classify_regime(ad_ratio, pct_50, med_vol, med_ret60, ret_std):
    if med_vol > 0.35:
        return MarketRegime.HIGH_VOLATILITY
    if med_vol < 0.12 and ret_std < 0.05:
        return MarketRegime.LOW_VOLATILITY
    if ad_ratio > 0.65 and pct_50 > 0.60 and med_ret60 > 0.03:
        return MarketRegime.TRENDING_UP
    if ad_ratio < 0.35 and pct_50 < 0.40 and med_ret60 < -0.03:
        return MarketRegime.TRENDING_DOWN
    if ret_std > 0.08 and abs(med_ret60) < 0.02:
        return MarketRegime.MEAN_REVERTING
    return MarketRegime.TRANSITIONAL


def _std(values):
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    return math.sqrt(sum((v - mean)**2 for v in values) / (len(values) - 1))
