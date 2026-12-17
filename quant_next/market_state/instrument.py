"""Per-instrument regime classification."""

from datetime import date
from decimal import Decimal
from typing import List, Tuple, Optional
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
    realized_vol_20d: Optional[float]
    trend_strength_60d: Optional[float]
    autocorrelation_5d: Optional[float]
    distance_from_50dma: Optional[float]
    n_observations: int
    data_quality_flag: str

    def __post_init__(self) -> None:
        if not isinstance(self.symbol, str) or not self.symbol.strip():
            raise ValueError("instrument symbol must be non-empty")
        if type(self.as_of) is not date:
            raise TypeError("as_of must be a datetime.date")
        if not isinstance(self.regime, InstrumentRegime):
            raise TypeError("regime must be an InstrumentRegime")
        if isinstance(self.n_observations, bool) or not isinstance(self.n_observations, int) or self.n_observations < 0:
            raise ValueError("n_observations must be a non-negative integer")
        if not isinstance(self.data_quality_flag, str) or not self.data_quality_flag.strip():
            raise ValueError("data_quality_flag must be non-empty")
        for name, value in (
            ("realized_vol_20d", self.realized_vol_20d),
            ("trend_strength_60d", self.trend_strength_60d),
            ("autocorrelation_5d", self.autocorrelation_5d),
            ("distance_from_50dma", self.distance_from_50dma),
        ):
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
            ):
                raise ValueError(f"{name} must be finite or None")
        if self.realized_vol_20d is not None and self.realized_vol_20d < 0:
            raise ValueError("realized_vol_20d cannot be negative")
        if self.autocorrelation_5d is not None and not -1.0 <= self.autocorrelation_5d <= 1.0:
            raise ValueError("autocorrelation_5d must be in [-1, 1] or None")


def compute_instrument_state(symbol, price_series, as_of, min_obs=61):
    if not isinstance(symbol, str) or not symbol.strip():
        raise ValueError("symbol must be a non-empty string")
    if type(as_of) is not date:
        raise TypeError("as_of must be a datetime.date")
    if isinstance(min_obs, bool) or not isinstance(min_obs, int) or min_obs < 61:
        raise ValueError("min_obs must be an integer of at least 61 for a 60-session return")
    if not isinstance(price_series, (tuple, list)):
        raise TypeError("price_series must be a tuple or list of (date, Decimal) pairs")
    avail = []
    previous_date = None
    for observation in price_series:
        if not isinstance(observation, (tuple, list)) or len(observation) != 2:
            raise ValueError("price_series must contain (date, Decimal) pairs")
        session_date, price = observation
        if type(session_date) is not date:
            raise TypeError("price_series dates must be datetime.date values")
        if previous_date is not None and session_date <= previous_date:
            raise ValueError("price_series dates must be strictly increasing and unique")
        previous_date = session_date
        if not isinstance(price, Decimal) or not price.is_finite() or price <= 0:
            raise ValueError("price_series prices must be positive finite Decimals")
        if session_date <= as_of:
            avail.append((session_date, price))
    n = len(avail)
    if n < min_obs:
        return InstrumentState(
            symbol=symbol, as_of=as_of,
            regime=InstrumentRegime.INSUFFICIENT_DATA,
            realized_vol_20d=None, trend_strength_60d=None,
            autocorrelation_5d=None, distance_from_50dma=None,
            n_observations=n, data_quality_flag="insufficient",
        )
    closes = [float(price) for _, price in avail]
    if any(not math.isfinite(value) or value <= 0 for value in closes):
        raise ValueError("price_series values are outside finite numeric range")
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
    if not all(math.isfinite(value) for value in (vol, trend_str, ac5, dist_ma)):
        raise ValueError("instrument state metrics must be finite")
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
