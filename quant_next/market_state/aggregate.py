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
    INSUFFICIENT_DATA = "insufficient_data"


@dataclass(frozen=True)
class AggregateMarketState:
    """Snapshot of aggregate market conditions at a point in time."""
    as_of: date
    regime: MarketRegime
    advance_decline_ratio: Optional[float]
    pct_above_50dma: Optional[float]
    pct_above_200dma: Optional[float]
    median_realized_vol_20d: Optional[float]
    vol_regime_percentile: Optional[float]
    cross_sectional_return_std_20d: Optional[float]
    universe_median_return_60d: Optional[float]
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
    valid_50dma = 0
    valid_200dma = 0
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
            valid_50dma += 1
            ma50 = sum(closes[-50:]) / 50
            if closes[-1] > ma50:
                above_50dma += 1
        if len(closes) >= 200:
            valid_200dma += 1
            ma200 = sum(closes[-200:]) / 200
            if closes[-1] > ma200:
                above_200dma += 1

    n = total_valid
    quality = "ok" if n >= min_securities else ("sparse" if n >= 5 else "insufficient")
    ad_ratio = (
        sum(1 for value in returns_20d if value > 0) / len(returns_20d)
        if returns_20d else None
    )
    pct_50 = above_50dma / valid_50dma if valid_50dma else None
    pct_200 = above_200dma / valid_200dma if valid_200dma else None
    med_vol = (
        sorted(vols_20d)[len(vols_20d) // 2] if vols_20d else None
    )
    ret_std = _std(returns_20d) if len(returns_20d) >= 2 else None
    med_ret60 = (
        sorted(returns_60d)[len(returns_60d) // 2] if returns_60d else None
    )
    if n < min_securities or None in (ad_ratio, pct_50, med_vol, med_ret60, ret_std):
        regime = MarketRegime.INSUFFICIENT_DATA
    else:
        regime = _classify_regime(ad_ratio, pct_50, med_vol, med_ret60, ret_std)

    return AggregateMarketState(
        as_of=as_of, regime=regime,
        advance_decline_ratio=round(ad_ratio, 4) if ad_ratio is not None else None,
        pct_above_50dma=round(pct_50, 4) if pct_50 is not None else None,
        pct_above_200dma=round(pct_200, 4) if pct_200 is not None else None,
        median_realized_vol_20d=round(med_vol, 4) if med_vol is not None else None,
        vol_regime_percentile=None,  # Requires a causal trailing reference distribution.
        cross_sectional_return_std_20d=round(ret_std, 4) if ret_std is not None else None,
        universe_median_return_60d=round(med_ret60, 4) if med_ret60 is not None else None,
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
