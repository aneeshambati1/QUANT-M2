"""Per-instrument regime classification."""

from datetime import date
from decimal import Decimal
from typing import List, Tuple
from enum import Enum
from dataclasses import dataclass
import math
import logging

logger = logging.getLogger(__name__)


class InstrumentRegime(Enum):
    TRENDING_UP = "trending_up"
    TRENDING_DOWN = "trending_down"
    MEAN_REVERTING = "mean_reverting"
    HIGH_VOLATILITY = "high_volatility"
    CALM = "calm"
    INSUFFICIENT_DATA = "insufficient_data"


@dataclass(frozen=True)
class InstrumentState:
    symbol: str
    as_of: date
    regime: InstrumentRegime
    realized_vol_20d: float
    trend_strength_60d: float
    autocorrelation_5d: float
    distance_from_50dma: float
    n_observations: int
    data_quality_flag: str


def compute_instrument_state(symbol, price_series, as_of, min_obs=60):
    avail = [(d, p) for d, p in price_series if d <= as_of]
    n = len(avail)
    if n < min_obs:
        return InstrumentState(
            symbol=symbol, as_of=as_of,
            regime=InstrumentRegime.INSUFFICIENT_DATA,
            realized_vol_20d=0.0, trend_strength_60d=0.0,
            autocorrelation_5d=0.0, distance_from_50dma=0.0,
            n_observations=n, data_quality_flag="insufficient",
        )
    closes = [float(p) for _, p in avail]
    daily_rets = [(closes[i] - closes[i-1]) / closes[i-1]
                  for i in range(max(1, n-20), n) if closes[i-1] > 0]
    mean_r = sum(daily_rets) / max(len(daily_rets), 1)
    var_r = sum((r - mean_r)**2 for r in daily_rets) / max(len(daily_rets)-1, 1)
    vol = math.sqrt(var_r * 252) if daily_rets else 0.0
    ret60 = (closes[-1] - closes[-61]) / closes[-61] if n >= 61 and closes[-61] > 0 else 0.0
    trend_str = ret60 / vol if vol > 0 else 0.0
    ac5 = _autocorr(daily_rets, lag=5) if len(daily_rets) >= 10 else 0.0
    ma50 = sum(closes[-50:]) / 50 if n >= 50 else closes[-1]
    dist_ma = (closes[-1] - ma50) / ma50 if ma50 > 0 else 0.0
    regime = _classify_instrument(vol, trend_str, ac5, dist_ma)
    return InstrumentState(
        symbol=symbol, as_of=as_of, regime=regime,
        realized_vol_20d=round(vol, 4), trend_strength_60d=round(trend_str, 4),
        autocorrelation_5d=round(ac5, 4), distance_from_50dma=round(dist_ma, 4),
        n_observations=n, data_quality_flag="ok",
    )


def _classify_instrument(vol, trend_str, ac5, dist_ma):
    if vol > 0.50:
        return InstrumentRegime.HIGH_VOLATILITY
    if vol < 0.15 and abs(trend_str) < 0.3:
        return InstrumentRegime.CALM
    if trend_str > 0.5 and dist_ma > 0.02:
        return InstrumentRegime.TRENDING_UP
    if trend_str < -0.5 and dist_ma < -0.02:
        return InstrumentRegime.TRENDING_DOWN
    if ac5 < -0.15:
        return InstrumentRegime.MEAN_REVERTING
    return InstrumentRegime.CALM


def _autocorr(values, lag):
    n = len(values)
    if n <= lag + 2:
        return 0.0
    mean = sum(values) / n
    num = sum((values[i] - mean) * (values[i-lag] - mean) for i in range(lag, n))
    den = sum((v - mean)**2 for v in values)
    return num / den if den > 0 else 0.0
