"""Continuous, causal market-state axes (Stage 3 foundation).

Inputs must already be point-in-time filtered to the decision cutoff. The
module returns explicit missingness and uncertainty; unknown liquidity or
surveillance data is never interpreted as healthy/zero. It does not emit
categorical regimes or allocate capital.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from itertools import combinations
from math import log, sqrt
from statistics import median
from typing import Mapping, Optional, Sequence, Tuple
from uuid import UUID


AXES_VERSION = "market-state-axes-v1"
PriceSeries = Sequence[Tuple[date, Decimal]]


@dataclass(frozen=True)
class AxisEstimate:
    """A bounded continuous axis plus its completeness and uncertainty."""

    value: Optional[Decimal]
    uncertainty: Decimal
    sample_count: int
    quality_flags: Tuple[str, ...]
    components: Tuple[Tuple[str, Decimal], ...] = ()

    def __post_init__(self) -> None:
        if not Decimal("0") <= self.uncertainty <= Decimal("1"):
            raise ValueError("axis uncertainty must be in [0, 1]")
        if self.sample_count < 0:
            raise ValueError("axis sample_count cannot be negative")
        if self.value is not None and not Decimal("0") <= self.value <= Decimal("1"):
            raise ValueError("axis value must be in [0, 1]")


@dataclass(frozen=True)
class MarketStateAxes:
    as_of: date
    knowledge_cutoff: datetime
    version: str
    trend_breadth: AxisEstimate
    vol_stress: AxisEstimate
    dispersion_corr: AxisEstimate
    liquidity_surveillance: AxisEstimate
    input_snapshot_id: Optional[str]


def _d(value: float) -> Decimal:
    return Decimal(str(round(min(1.0, max(0.0, value)), 8)))


def _returns(series: PriceSeries, end_index: int, periods: int) -> Optional[float]:
    start = end_index - periods
    if start < 0:
        return None
    p0 = float(series[start][1])
    p1 = float(series[end_index][1])
    if p0 <= 0:
        return None
    return p1 / p0 - 1.0


def _sample_std(values: Sequence[float]) -> Optional[float]:
    if len(values) < 2:
        return None
    avg = sum(values) / len(values)
    return sqrt(sum((value - avg) ** 2 for value in values) / (len(values) - 1))


def _annualized_vol(values: Sequence[float]) -> Optional[float]:
    if len(values) < 10:
        return None
    vol = _sample_std(values)
    return vol * sqrt(252.0) if vol is not None else None


def _pearson(left: Sequence[float], right: Sequence[float]) -> Optional[float]:
    n = min(len(left), len(right))
    if n < 10:
        return None
    x, y = left[-n:], right[-n:]
    mx, my = sum(x) / n, sum(y) / n
    sx = sqrt(sum((v - mx) ** 2 for v in x))
    sy = sqrt(sum((v - my) ** 2 for v in y))
    if sx <= 0 or sy <= 0:
        return None
    return sum((x[i] - mx) * (y[i] - my) for i in range(n)) / (sx * sy)


def _percentile_rank(value: float, history: Sequence[float]) -> Optional[float]:
    if not history:
        return None
    return sum(1 for item in history if item <= value) / len(history)


def _robust_scale(value: float, reference: Sequence[float]) -> Optional[float]:
    """Map value around median using 5th/95th percentile clipping."""
    if len(reference) < 5:
        return None
    ordered = sorted(reference)
    lo = ordered[max(0, int(0.05 * (len(ordered) - 1)))]
    hi = ordered[min(len(ordered) - 1, int(0.95 * (len(ordered) - 1)))]
    if hi <= lo:
        return 0.5
    return min(1.0, max(0.0, (value - lo) / (hi - lo)))


def compute_market_state_axes(
    price_history: Mapping[UUID, PriceSeries],
    as_of: date,
    knowledge_cutoff: datetime,
    *,
    turnover_by_instrument: Optional[Mapping[UUID, Decimal]] = None,
    delivery_pct_by_instrument: Optional[Mapping[UUID, Decimal]] = None,
    surveillance_restricted: Optional[Mapping[UUID, bool]] = None,
    surveillance_coverage_complete: bool = False,
    input_snapshot_id: Optional[str] = None,
    minimum_cross_section: int = 20,
) -> MarketStateAxes:
    """Compute four continuous axes from canonical, already PIT-filtered facts.

    Price series are keyed by canonical instrument UUID and must contain only
    observations available at knowledge_cutoff. The function also truncates by
    as_of. Turnover/delivery/surveillance values are point-in-time facts for
    that same decision snapshot. No defaults are synthesized for missing facts.
    """
    if knowledge_cutoff.tzinfo is None or knowledge_cutoff.utcoffset() is None:
        raise ValueError("knowledge_cutoff must be timezone-aware")
    if knowledge_cutoff.date() > as_of:
        raise ValueError("knowledge_cutoff cannot be after as_of")
    if minimum_cross_section < 2:
        raise ValueError("minimum_cross_section must be at least 2")

    clean: dict[UUID, list[tuple[date, float]]] = {}
    for instrument_id, series in price_history.items():
        if not isinstance(instrument_id, UUID):
            raise TypeError("price history keys must be canonical UUIDs")
        # Stable date order, de-duplicate session by last supplied observation.
        by_day: dict[date, float] = {}
        for day, price in series:
            if day <= as_of and price is not None and Decimal(price) > 0:
                by_day[day] = float(price)
        values = sorted(by_day.items())
        if values:
            clean[instrument_id] = values

    # Trend breadth: participation above a 50-observation mean and positive
    # 63-session trend, each weighted equally.
    trend_components = []
    trend_flags = []
    for values in clean.values():
        closes = [price for _, price in values]
        if len(closes) < 64:
            continue
        ma50 = sum(closes[-50:]) / 50.0
        trend63 = _returns([(day, Decimal(str(price))) for day, price in values], len(values) - 1, 63)
        if trend63 is None:
            continue
        trend_components.append(
            0.5 * float(closes[-1] > ma50) + 0.5 * float(trend63 > 0)
        )
    if len(trend_components) >= minimum_cross_section:
        trend_breadth = AxisEstimate(
            value=_d(sum(trend_components) / len(trend_components)),
            uncertainty=_d(1.0 - min(1.0, len(trend_components) / (minimum_cross_section * 4))),
            sample_count=len(trend_components),
            quality_flags=(),
            components=(("above_50_and_positive_63d_participation", _d(sum(trend_components) / len(trend_components))),),
        )
    else:
        trend_breadth = AxisEstimate(
            value=None, uncertainty=Decimal("1"), sample_count=len(trend_components),
            quality_flags=("insufficient_cross_section",),
        )

    # Volatility stress: median cross-sectional percentile of current 20-session
    # realized volatility against that instrument's own previous rolling values.
    vol_percentiles = []
    for values in clean.values():
        closes = [price for _, price in values]
        if len(closes) < 42:
            continue
        daily = [closes[i] / closes[i - 1] - 1.0 for i in range(1, len(closes))]
        current_vol = _annualized_vol(daily[-20:])
        if current_vol is None:
            continue
        past_vols = []
        first_end = max(20, len(daily) - 252)
        for end in range(first_end, len(daily) - 20, 5):
            candidate = _annualized_vol(daily[end - 20:end])
            if candidate is not None:
                past_vols.append(candidate)
        rank = _percentile_rank(current_vol, past_vols)
        if rank is not None:
            vol_percentiles.append(rank)
    if len(vol_percentiles) >= minimum_cross_section:
        stress = median(vol_percentiles)
        vol_stress = AxisEstimate(
            value=_d(stress),
            uncertainty=_d(1.0 - min(1.0, len(vol_percentiles) / (minimum_cross_section * 4))),
            sample_count=len(vol_percentiles),
            quality_flags=(),
            components=(("median_instrument_20d_volatility_percentile", _d(stress)),),
        )
    else:
        vol_stress = AxisEstimate(
            value=None, uncertainty=Decimal("1"), sample_count=len(vol_percentiles),
            quality_flags=("insufficient_volatility_history",),
        )

    # Dispersion/correlation: cross-sectional dispersion percentile versus the
    # last 60 daily cross-sections, combined with average pairwise correlation.
    daily_by_id: dict[UUID, dict[date, float]] = {}
    for instrument_id, values in clean.items():
        daily_by_id[instrument_id] = {
            values[i][0]: values[i][1] / values[i - 1][1] - 1.0
            for i in range(1, len(values)) if values[i - 1][1] > 0
        }
    common_dates = sorted(set.intersection(*[
        set(items.keys()) for items in daily_by_id.values()
    ])) if len(daily_by_id) >= minimum_cross_section else []
    cross_dispersion = None
    dispersion_history = []
    if len(common_dates) >= 63:
        for end in range(max(20, len(common_dates) - 252), len(common_dates) + 1, 5):
            day = common_dates[end - 1]
            returns = []
            for values in daily_by_id.values():
                dates = [d for d in common_dates if d <= day]
                if len(dates) < 20:
                    continue
                p0, p1 = dates[-20], dates[-1]
                series_returns = [
                    (daily_by_id[next_id][p0], daily_by_id[next_id][p1])
                    for next_id in []
                ]
                _ = series_returns
            # Cross-sectional 20-session cumulative returns ending on this date.
            sample = []
            start_date = common_dates[end - 21] if end >= 21 else None
            if start_date is not None:
                for values in daily_by_id.values():
                    if start_date in values and day in values:
                        sample.append((1.0 + values[day]) / (1.0 + values[start_date]) - 1.0)
            # Daily-return approximation is intentionally left unused; the
            # calculation below uses 20-session price returns from aligned levels.
            if len(sample) >= minimum_cross_section:
                std = _sample_std(sample)
                if std is not None:
                    dispersion_history.append(std)
        current_date = common_dates[-1]
        prev_date = common_dates[-21]
        current_returns = []
        for values in clean.values():
            price_map = dict(values)
            if prev_date in price_map and current_date in price_map:
                current_returns.append(price_map[current_date] / price_map[prev_date] - 1.0)
        cross_dispersion = _sample_std(current_returns)
    pairwise_corr = []
    if len(common_dates) >= 63:
        for left_id, right_id in combinations(daily_by_id.keys(), 2):
            left = [daily_by_id[left_id][day] for day in common_dates[-63:] if day in daily_by_id[left_id] and day in daily_by_id[right_id]]
            right = [daily_by_id[right_id][day] for day in common_dates[-63:] if day in daily_by_id[left_id] and day in daily_by_id[right_id]]
            corr = _pearson(left, right)
            if corr is not None:
                pairwise_corr.append(corr)
    disp_rank = (
        _percentile_rank(cross_dispersion, dispersion_history)
        if cross_dispersion is not None else None
    )
    if disp_rank is not None and pairwise_corr and len(clean) >= minimum_cross_section:
        corr_mean = sum(pairwise_corr) / len(pairwise_corr)
        # High dispersion with lower common correlation indicates broader
        # stock-specific opportunity; keep both raw components for diagnosis.
        dispersion_corr = AxisEstimate(
            value=_d(0.5 * disp_rank + 0.5 * (1.0 - (corr_mean + 1.0) / 2.0)),
            uncertainty=_d(1.0 - min(1.0, len(pairwise_corr) / max(minimum_cross_section * 5, 1))),
            sample_count=len(pairwise_corr),
            quality_flags=(),
            components=(
                ("dispersion_percentile", _d(disp_rank)),
                ("average_pairwise_correlation_rescaled", _d((corr_mean + 1.0) / 2.0)),
            ),
        )
    else:
        dispersion_corr = AxisEstimate(
            value=None, uncertainty=Decimal("1"),
            sample_count=len(pairwise_corr),
            quality_flags=("insufficient_dispersion_or_correlation_history",),
        )

    # Liquidity/surveillance: no input means unknown, not zero restrictions.
    turnover = dict(turnover_by_instrument or {})
    delivery = dict(delivery_pct_by_instrument or {})
    surveillance = dict(surveillance_restricted or {})
    liquidity_inputs = [
        log1p for instrument_id, amount in turnover.items()
        if instrument_id in clean and amount is not None and Decimal(amount) > 0
        for log1p in [log(1.0 + float(amount))]
    ]
    if liquidity_inputs and delivery and surveillance_coverage_complete:
        median_turnover = median(liquidity_inputs)
        turnover_score = _robust_scale(median_turnover, liquidity_inputs)
        delivery_values = [
            float(value) for instrument_id, value in delivery.items()
            if instrument_id in clean and Decimal("0") <= Decimal(value) <= Decimal("100")
        ]
        restriction_universe = set(clean) & set(surveillance.keys())
        restriction_coverage = len(restriction_universe) / max(len(clean), 1)
        if turnover_score is not None and delivery_values and restriction_coverage >= 0.8:
            restriction_density = sum(
                1 for instrument_id in restriction_universe if surveillance[instrument_id]
            ) / len(restriction_universe)
            delivery_score = min(1.0, max(0.0, median(delivery_values) / 100.0))
            score = 0.4 * turnover_score + 0.3 * delivery_score + 0.3 * (1.0 - restriction_density)
            liquidity_surveillance = AxisEstimate(
                value=_d(score),
                uncertainty=_d(1.0 - min(1.0, len(restriction_universe) / max(minimum_cross_section * 4, 1))),
                sample_count=len(restriction_universe),
                quality_flags=(),
                components=(
                    ("median_log_turnover_robust_score", _d(turnover_score)),
                    ("median_delivery_pct_rescaled", _d(delivery_score)),
                    ("unrestricted_instrument_share", _d(1.0 - restriction_density)),
                ),
            )
        else:
            liquidity_surveillance = AxisEstimate(
                value=None, uncertainty=Decimal("1"), sample_count=len(restriction_universe),
                quality_flags=("incomplete_liquidity_or_surveillance_coverage",),
            )
    else:
        liquidity_surveillance = AxisEstimate(
            value=None, uncertainty=Decimal("1"), sample_count=0,
            quality_flags=("liquidity_or_surveillance_inputs_missing",),
        )

    return MarketStateAxes(
        as_of=as_of,
        knowledge_cutoff=knowledge_cutoff,
        version=AXES_VERSION,
        trend_breadth=trend_breadth,
        vol_stress=vol_stress,
        dispersion_corr=dispersion_corr,
        liquidity_surveillance=liquidity_surveillance,
        input_snapshot_id=input_snapshot_id,
    )
