"""Aggregate market-state classification from universe-wide price data."""

from datetime import date, timedelta
from decimal import Decimal
from typing import Dict, List, Optional, Tuple, Mapping, Sequence
from enum import Enum
from dataclasses import dataclass
import math
from bisect import bisect_right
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

    def __post_init__(self) -> None:
        if type(self.as_of) is not date:
            raise TypeError("as_of must be a datetime.date")
        if not isinstance(self.regime, MarketRegime):
            raise TypeError("regime must be a MarketRegime")
        if isinstance(self.n_securities, bool) or not isinstance(self.n_securities, int) or self.n_securities < 0:
            raise ValueError("n_securities must be a non-negative integer")
        if not isinstance(self.data_quality_flag, str) or not self.data_quality_flag.strip():
            raise ValueError("data_quality_flag must be non-empty")
        bounded = (
            ("advance_decline_ratio", self.advance_decline_ratio),
            ("pct_above_50dma", self.pct_above_50dma),
            ("pct_above_200dma", self.pct_above_200dma),
            ("vol_regime_percentile", self.vol_regime_percentile),
        )
        for name, value in bounded:
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(float(value))
                or not 0.0 <= float(value) <= 1.0
            ):
                raise ValueError(f"{name} must be finite and in [0, 1], or None")
        non_negative = (
            ("median_realized_vol_20d", self.median_realized_vol_20d),
            ("cross_sectional_return_std_20d", self.cross_sectional_return_std_20d),
        )
        for name, value in non_negative:
            if value is not None and (
                isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(float(value)) or value < 0
            ):
                raise ValueError(f"{name} must be a finite non-negative number or None")
        if self.universe_median_return_60d is not None and (
            isinstance(self.universe_median_return_60d, bool)
            or not isinstance(self.universe_median_return_60d, (int, float))
            or not math.isfinite(float(self.universe_median_return_60d))
        ):
            raise ValueError("universe_median_return_60d must be finite or None")


def compute_aggregate_state(
    adjusted_prices: Mapping[str, Sequence[Tuple[date, Decimal]]],
    as_of: date,
    min_securities: int = 20,
    volatility_lookback_sessions: int = 252,
    minimum_volatility_reference_sessions: int = 60,
) -> AggregateMarketState:
    """Compute aggregate market state from validated chronological PIT prices."""
    if type(as_of) is not date:
        raise TypeError("as_of must be a datetime.date")
    if isinstance(min_securities, bool) or not isinstance(min_securities, int) or min_securities < 2:
        raise ValueError("min_securities must be an integer of at least 2")
    for name, value, minimum in (
        ("volatility_lookback_sessions", volatility_lookback_sessions, 2),
        ("minimum_volatility_reference_sessions", minimum_volatility_reference_sessions, 2),
    ):
        if isinstance(value, bool) or not isinstance(value, int) or value < minimum:
            raise ValueError(f"{name} must be an integer of at least {minimum}")
    if not isinstance(adjusted_prices, Mapping):
        raise TypeError("adjusted_prices must be a mapping of symbol to price history")

    returns_20d: List[float] = []
    returns_60d: List[float] = []
    vols_20d: List[float] = []
    above_50dma = 0
    above_200dma = 0
    valid_50dma = 0
    valid_200dma = 0
    total_valid = 0
    available_dates: set[date] = set()
    available_series: dict[str, list[tuple[date, float]]] = {}

    for sym, series in adjusted_prices.items():
        if not isinstance(sym, str) or not sym.strip():
            raise ValueError("adjusted price history symbols must be non-empty strings")
        if not isinstance(series, (tuple, list)):
            raise TypeError(f"price history for {sym} must be a tuple or list")
        avail = []
        previous_date = None
        for observation in series:
            if not isinstance(observation, (tuple, list)) or len(observation) != 2:
                raise ValueError(f"price history for {sym} must contain (date, Decimal) pairs")
            session_date, price = observation
            if type(session_date) is not date:
                raise TypeError(f"price history dates for {sym} must be datetime.date values")
            if previous_date is not None and session_date <= previous_date:
                raise ValueError(
                    f"price history for {sym} must be strictly increasing and unique"
                )
            previous_date = session_date
            if not isinstance(price, Decimal) or not price.is_finite() or price <= 0:
                raise ValueError(f"adjusted prices for {sym} must be positive finite Decimals")
            if session_date <= as_of:
                avail.append((session_date, price))
                available_dates.add(session_date)
        if len(avail) < 60:
            continue
        available_series[sym] = [(day, float(price)) for day, price in avail]
        total_valid += 1
        closes = [float(price) for _, price in avail]
        if any(not math.isfinite(value) or value <= 0 for value in closes):
            raise ValueError(f"adjusted price history for {sym} cannot be represented as finite floats")

        if len(closes) >= 21:
            r20 = (closes[-1] - closes[-21]) / closes[-21] if closes[-21] > 0 else 0.0
            returns_20d.append(r20)

        if len(closes) >= 61:
            r60 = (closes[-1] - closes[-61]) / closes[-61] if closes[-61] > 0 else 0.0
            returns_60d.append(r60)

        if len(closes) >= 21:
            daily_rets = [(closes[i] - closes[i-1]) / closes[i-1]
                          for i in range(len(closes)-20, len(closes))
                          if closes[i-1] > 0]
            if len(daily_rets) == 20:
                mean_r = sum(daily_rets) / len(daily_rets)
                var_r = sum((r - mean_r)**2 for r in daily_rets) / (len(daily_rets)-1)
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

    # Build one cross-sectional median volatility observation per historical
    # exchange session. Each constituent uses only its own latest 20 observed
    # daily returns at that session. The percentile compares today's universe
    # median with prior session medians; future prices are removed above.
    session_days = sorted(available_dates)
    selected_days = session_days[-(volatility_lookback_sessions + 1):]
    selected_set = set(selected_days)
    volatility_by_day: dict[date, list[float]] = {day: [] for day in selected_days}
    for observations in available_series.values():
        dates = [item[0] for item in observations]
        prices = [item[1] for item in observations]
        for day in selected_days:
            end_index = bisect_right(dates, day) - 1
            if end_index < 20 or dates[end_index] != day:
                continue
            returns = [
                (prices[index] - prices[index - 1]) / prices[index - 1]
                for index in range(end_index - 19, end_index + 1)
                if prices[index - 1] > 0
            ]
            if len(returns) != 20:
                continue
            mean_return = sum(returns) / 20
            variance = sum((value - mean_return) ** 2 for value in returns) / 19
            volatility = math.sqrt(variance * 252)
            if math.isfinite(volatility):
                volatility_by_day[day].append(volatility)

    daily_medians = {
        day: sorted(values)[len(values) // 2]
        for day, values in volatility_by_day.items()
        if len(values) >= min_securities
    }
    prior_reference = [
        daily_medians[day]
        for day in selected_days
        if day < as_of and day in daily_medians
    ]
    vol_regime_percentile = None
    if (
        med_vol is not None
        and len(prior_reference) >= minimum_volatility_reference_sessions
    ):
        vol_regime_percentile = sum(
            value <= med_vol for value in prior_reference
        ) / len(prior_reference)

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
        vol_regime_percentile=(
            round(vol_regime_percentile, 4)
            if vol_regime_percentile is not None else None
        ),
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
    if not isinstance(values, (tuple, list)) or any(
        isinstance(value, bool) or not isinstance(value, (int, float))
        or not math.isfinite(float(value))
        for value in values
    ):
        raise ValueError("standard deviation input must contain finite numeric values")
    if len(values) < 2:
        return 0.0
    mean = sum(values) / len(values)
    variance = sum((value - mean) ** 2 for value in values) / (len(values) - 1)
    if not math.isfinite(variance) or variance < 0:
        raise ValueError("standard deviation variance is invalid")
    result = math.sqrt(variance)
    if not math.isfinite(result):
        raise ValueError("standard deviation result is invalid")
    return result
