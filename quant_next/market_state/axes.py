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
_MIN_REFERENCE_OBSERVATIONS = 30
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
        if not isinstance(self.uncertainty, Decimal) or not self.uncertainty.is_finite():
            raise ValueError("axis uncertainty must be a finite Decimal")
        if not Decimal("0") <= self.uncertainty <= Decimal("1"):
            raise ValueError("axis uncertainty must be in [0, 1]")
        if isinstance(self.sample_count, bool) or not isinstance(self.sample_count, int) or self.sample_count < 0:
            raise ValueError("axis sample_count must be a non-negative integer")
        if self.value is not None:
            if not isinstance(self.value, Decimal) or not self.value.is_finite():
                raise ValueError("axis value must be a finite Decimal or None")
            if not Decimal("0") <= self.value <= Decimal("1"):
                raise ValueError("axis value must be in [0, 1]")
        if not isinstance(self.quality_flags, tuple) or any(
            not isinstance(flag, str) or not flag.strip()
            for flag in self.quality_flags
        ):
            raise ValueError("axis quality_flags must be a tuple of non-empty strings")
        if not isinstance(self.components, tuple):
            raise TypeError("axis components must be a tuple")
        component_names = []
        for component in self.components:
            if not isinstance(component, tuple) or len(component) != 2:
                raise ValueError("each axis component must be a (name, Decimal) pair")
            name, component_value = component
            if not isinstance(name, str) or not name.strip():
                raise ValueError("axis component name must be non-empty")
            if not isinstance(component_value, Decimal) or not component_value.is_finite():
                raise ValueError("axis component values must be finite Decimals")
            component_names.append(name)
        if len(component_names) != len(set(component_names)):
            raise ValueError("axis component names must be unique")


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

    def __post_init__(self) -> None:
        if type(self.as_of) is not date:
            raise TypeError("as_of must be a datetime.date")
        if (
            not isinstance(self.knowledge_cutoff, datetime)
            or self.knowledge_cutoff.tzinfo is None
            or self.knowledge_cutoff.utcoffset() is None
        ):
            raise ValueError("knowledge_cutoff must be timezone-aware")
        if self.knowledge_cutoff.date() > self.as_of:
            raise ValueError("knowledge_cutoff cannot be after as_of")
        if not isinstance(self.version, str) or not self.version.strip():
            raise ValueError("market-state axes version must be non-empty")
        for name in (
            "trend_breadth",
            "vol_stress",
            "dispersion_corr",
            "liquidity_surveillance",
        ):
            if not isinstance(getattr(self, name), AxisEstimate):
                raise TypeError(f"{name} must be an AxisEstimate")
        if self.input_snapshot_id is not None and (
            not isinstance(self.input_snapshot_id, str)
            or not self.input_snapshot_id.strip()
        ):
            raise ValueError("input_snapshot_id must be a non-empty string or None")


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
    turnover_history_by_instrument: Optional[Mapping[UUID, Sequence[Decimal]]] = None,
    delivery_history_by_instrument: Optional[Mapping[UUID, Sequence[Decimal]]] = None,
    input_snapshot_id: Optional[str] = None,
    minimum_cross_section: int = 20,
) -> MarketStateAxes:
    """Compute four continuous axes from canonical, already PIT-filtered facts.

    Price series are keyed by canonical instrument UUID and must contain only
    observations available at knowledge_cutoff. The function also truncates by
    as_of. Turnover/delivery/surveillance values are point-in-time facts for
    that same decision snapshot. No defaults are synthesized for missing facts.
    """
    if type(as_of) is not date:
        raise TypeError("as_of must be a datetime.date")
    if (
        not isinstance(knowledge_cutoff, datetime)
        or knowledge_cutoff.tzinfo is None
        or knowledge_cutoff.utcoffset() is None
    ):
        raise ValueError("knowledge_cutoff must be timezone-aware")
    if knowledge_cutoff.date() > as_of:
        raise ValueError("knowledge_cutoff cannot be after as_of")
    if (
        isinstance(minimum_cross_section, bool)
        or not isinstance(minimum_cross_section, int)
        or minimum_cross_section < 2
    ):
        raise ValueError("minimum_cross_section must be an integer of at least 2")
    if not isinstance(price_history, Mapping):
        raise TypeError("price_history must be a mapping keyed by instrument UUID")
    if input_snapshot_id is not None and (
        not isinstance(input_snapshot_id, str) or not input_snapshot_id.strip()
    ):
        raise ValueError("input_snapshot_id must be a non-empty string or None")

    auxiliary_mappings = (
        ("turnover_by_instrument", turnover_by_instrument),
        ("delivery_pct_by_instrument", delivery_pct_by_instrument),
        ("surveillance_restricted", surveillance_restricted),
        ("turnover_history_by_instrument", turnover_history_by_instrument),
        ("delivery_history_by_instrument", delivery_history_by_instrument),
    )
    for name, mapping in auxiliary_mappings:
        if mapping is not None and not isinstance(mapping, Mapping):
            raise TypeError(f"{name} must be a mapping keyed by instrument UUID")
        if mapping is not None and any(not isinstance(key, UUID) for key in mapping):
            raise TypeError(f"{name} keys must be canonical instrument UUIDs")

    if not isinstance(surveillance_coverage_complete, bool):
        raise TypeError("surveillance_coverage_complete must be a boolean")

    for instrument_id, value in (turnover_by_instrument or {}).items():
        if not isinstance(value, Decimal) or not value.is_finite() or value <= 0:
            raise ValueError("turnover values must be positive finite Decimals")
    for instrument_id, value in (delivery_pct_by_instrument or {}).items():
        if (
            not isinstance(value, Decimal) or not value.is_finite()
            or not Decimal("0") <= value <= Decimal("100")
        ):
            raise ValueError("delivery percentages must be finite Decimals in [0, 100]")
    for instrument_id, restricted in (surveillance_restricted or {}).items():
        if not isinstance(restricted, bool):
            raise TypeError("surveillance restriction values must be booleans")
    for name, histories, lower_bound in (
        ("turnover", turnover_history_by_instrument, Decimal("0")),
        ("delivery", delivery_history_by_instrument, Decimal("0")),
    ):
        for instrument_id, history in (histories or {}).items():
            if not isinstance(history, (tuple, list)):
                raise TypeError(f"{name} histories must be tuple/list sequences")
            for value in history:
                if not isinstance(value, Decimal) or not value.is_finite():
                    raise ValueError(f"{name} history values must be finite Decimals")
                if name == "turnover" and value <= 0:
                    raise ValueError("turnover history values must be positive")
                if name == "delivery" and not Decimal("0") <= value <= Decimal("100"):
                    raise ValueError("delivery history values must be in [0, 100]")

    clean: dict[UUID, list[tuple[date, float]]] = {}
    for instrument_id, series in price_history.items():
        if not isinstance(instrument_id, UUID):
            raise TypeError("price history keys must be canonical UUIDs")
        by_day: list[tuple[date, float]] = []
        previous_day: Optional[date] = None
        for observation in series:
            if not isinstance(observation, (tuple, list)) or len(observation) != 2:
                raise ValueError("each price observation must be a (date, Decimal) pair")
            day, price = observation
            if type(day) is not date:
                raise TypeError("price observation dates must be datetime.date values")
            if previous_day is not None and day <= previous_day:
                raise ValueError(
                    f"price sessions for {instrument_id} must be strictly increasing and unique"
                )
            previous_day = day
            if not isinstance(price, Decimal) or not price.is_finite() or price <= 0:
                raise ValueError("price observations must be positive finite Decimals")
            if day <= as_of:
                by_day.append((day, float(price)))
        if by_day:
            clean[instrument_id] = by_day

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
        if len(past_vols) >= _MIN_REFERENCE_OBSERVATIONS:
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

    # Dispersion/correlation: use aligned dates across securities. Dispersion
    # is a 20-session cross-sectional return standard deviation and is ranked
    # against preceding 20-session cross-sections; correlation is a pairwise
    # average over the preceding 63 aligned daily-return observations.
    price_maps = {instrument_id: dict(values) for instrument_id, values in clean.items()}
    daily_by_id: dict[UUID, dict[date, float]] = {}
    for instrument_id, values in clean.items():
        returns = {}
        for index in range(1, len(values)):
            previous = values[index - 1][1]
            current = values[index][1]
            if previous > 0:
                returns[values[index][0]] = current / previous - 1.0
        daily_by_id[instrument_id] = returns
    # Use the union of exchange sessions, then calculate each cross-section
    # from securities that have both endpoint observations. This avoids one
    # missing or newly listed instrument deleting every other security's date.
    all_sessions = sorted(set().union(*(set(items.keys()) for items in price_maps.values())))
    dispersion_history: list[float] = []
    cross_dispersion = None
    if len(all_sessions) >= 21:
        # Reference cross-sections must end strictly before the current
        # decision session; never rank the current observation against itself.
        for end_idx in range(21, len(all_sessions), 5):
            start_day = all_sessions[end_idx - 21]
            end_day = all_sessions[end_idx - 1]
            cross_returns = [
                prices[end_day] / prices[start_day] - 1.0
                for prices in price_maps.values()
                if start_day in prices and end_day in prices and prices[start_day] > 0
            ]
            if len(cross_returns) >= minimum_cross_section:
                value = _sample_std(cross_returns)
                if value is not None:
                    dispersion_history.append(value)
        start_day = all_sessions[-21]
        end_day = all_sessions[-1]
        current_returns = [
            prices[end_day] / prices[start_day] - 1.0
            for prices in price_maps.values()
            if start_day in prices and end_day in prices and prices[start_day] > 0
        ]
        if len(current_returns) >= minimum_cross_section:
            cross_dispersion = _sample_std(current_returns)

    # Pairwise correlation is quadratic in universe size. Use all eligible
    # instruments up to 200; above that, use a stable evenly spaced sample
    # sorted by canonical UUID. The deterministic sample is clearly flagged.
    eligible_ids = sorted(
        (instrument_id for instrument_id, returns in daily_by_id.items() if len(returns) >= 20),
        key=str,
    )
    max_correlation_instruments = 200
    sampled_for_correlation = len(eligible_ids) > max_correlation_instruments
    if sampled_for_correlation:
        last_index = len(eligible_ids) - 1
        selected_ids = [
            eligible_ids[round(i * last_index / (max_correlation_instruments - 1))]
            for i in range(max_correlation_instruments)
        ]
    else:
        selected_ids = eligible_ids

    pairwise_corr = []
    for left_id, right_id in combinations(selected_ids, 2):
        common_days = sorted(set(daily_by_id[left_id]) & set(daily_by_id[right_id]))
        if len(common_days) < 20:
            continue
        selected_days = common_days[-63:]
        left = [daily_by_id[left_id][day] for day in selected_days]
        right = [daily_by_id[right_id][day] for day in selected_days]
        corr = _pearson(left, right)
        if corr is not None:
            pairwise_corr.append(corr)

    disp_rank = (
        _percentile_rank(cross_dispersion, dispersion_history)
        if (
            cross_dispersion is not None
            and len(dispersion_history) >= _MIN_REFERENCE_OBSERVATIONS
        )
        else None
    )
    if disp_rank is not None and pairwise_corr and len(selected_ids) >= minimum_cross_section:
        corr_mean = sum(pairwise_corr) / len(pairwise_corr)
        corr_uncertainty = 1.0 - min(
            1.0, len(selected_ids) / max(minimum_cross_section * 2, 1)
        )
        quality_flags = (
            ("pairwise_correlation_uses_deterministic_200_instrument_sample",)
            if sampled_for_correlation else ()
        )
        dispersion_corr = AxisEstimate(
            value=_d(0.5 * disp_rank + 0.5 * (1.0 - (corr_mean + 1.0) / 2.0)),
            uncertainty=_d(max(
                corr_uncertainty,
                0.25 if sampled_for_correlation else 0.0,
            )),
            sample_count=len(pairwise_corr),
            quality_flags=quality_flags,
            components=(
                ("dispersion_percentile", _d(disp_rank)),
                ("average_pairwise_correlation_rescaled", _d((corr_mean + 1.0) / 2.0)),
                ("correlation_instrument_sample_count", Decimal(len(selected_ids))),
            ),
        )
    else:
        dispersion_corr = AxisEstimate(
            value=None, uncertainty=Decimal("1"),
            sample_count=len(pairwise_corr),
            quality_flags=("insufficient_dispersion_or_correlation_history",),
        )

    # Liquidity/surveillance only becomes numeric when each contributing input
    # has its own past-only reference history and surveillance coverage is
    # explicitly attested. No cross-sectional median is mislabeled as a normal
    # historical liquidity level.
    turnover = dict(turnover_by_instrument or {})
    delivery = dict(delivery_pct_by_instrument or {})
    surveillance = dict(surveillance_restricted or {})
    turnover_history = dict(turnover_history_by_instrument or {})
    delivery_history = dict(delivery_history_by_instrument or {})
    turnover_scores = []
    for instrument_id, amount in turnover.items():
        history = turnover_history.get(instrument_id, ())
        if instrument_id not in clean or amount is None or Decimal(amount) <= 0 or not history:
            continue
        current_log = log(1.0 + float(amount))
        past_logs = [log(1.0 + float(value)) for value in history if Decimal(value) > 0]
        if len(past_logs) >= _MIN_REFERENCE_OBSERVATIONS:
            rank = _percentile_rank(current_log, past_logs)
            if rank is not None:
                turnover_scores.append(rank)

    delivery_scores = []
    for instrument_id, value in delivery.items():
        history = delivery_history.get(instrument_id, ())
        if instrument_id not in clean or value is None or not history:
            continue
        current_delivery = float(value)
        if not 0.0 <= current_delivery <= 100.0:
            continue
        past_delivery = [float(item) for item in history if Decimal("0") <= Decimal(item) <= Decimal("100")]
        if len(past_delivery) >= _MIN_REFERENCE_OBSERVATIONS:
            rank = _percentile_rank(current_delivery, past_delivery)
            if rank is not None:
                delivery_scores.append(rank)

    restriction_universe = set(clean) & set(surveillance.keys())
    restriction_coverage = len(restriction_universe) / max(len(clean), 1)
    if (
        len(turnover_scores) >= minimum_cross_section
        and len(delivery_scores) >= minimum_cross_section
        and len(restriction_universe) >= minimum_cross_section
        and surveillance_coverage_complete
        and restriction_coverage >= 0.8
    ):
        turnover_score = median(turnover_scores)
        delivery_score = median(delivery_scores)
        restriction_density = sum(
            1 for instrument_id in restriction_universe if surveillance[instrument_id]
        ) / len(restriction_universe)
        score = (
            0.4 * turnover_score
            + 0.3 * delivery_score
            + 0.3 * (1.0 - restriction_density)
        )
        evidence_count = min(len(turnover_scores), len(delivery_scores), len(restriction_universe))
        liquidity_surveillance = AxisEstimate(
            value=_d(score),
            uncertainty=_d(1.0 - min(1.0, evidence_count / max(minimum_cross_section * 4, 1))),
            sample_count=evidence_count,
            quality_flags=(),
            components=(
                ("median_instrument_turnover_history_percentile", _d(turnover_score)),
                ("median_instrument_delivery_history_percentile", _d(delivery_score)),
                ("unrestricted_instrument_share", _d(1.0 - restriction_density)),
            ),
        )
    else:
        missing = []
        if not turnover_scores:
            missing.append("turnover_history_missing")
        if not delivery_scores:
            missing.append("delivery_history_missing")
        if not surveillance_coverage_complete or restriction_coverage < 0.8:
            missing.append("surveillance_coverage_incomplete")
        liquidity_surveillance = AxisEstimate(
            value=None, uncertainty=Decimal("1"),
            sample_count=min(len(turnover_scores), len(delivery_scores), len(restriction_universe)),
            quality_flags=tuple(missing),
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


@dataclass(frozen=True)
class AxisTransition:
    axis_name: str
    previous_value: Optional[Decimal]
    current_value: Optional[Decimal]
    smoothed_value: Optional[Decimal]
    delta: Optional[Decimal]


@dataclass(frozen=True)
class HysteresisResult:
    active: Optional[bool]
    changed: bool
    reason: str


@dataclass(frozen=True)
class NoveltyDiagnostic:
    value: Optional[Decimal]
    sample_count: int
    quality_flag: str


def smooth_axis(
    previous_value: Optional[Decimal],
    current_value: Optional[Decimal],
    alpha: Decimal = Decimal("0.25"),
) -> Optional[Decimal]:
    """Causal exponential smoothing; missing current data remains missing."""
    if not isinstance(alpha, Decimal) or not alpha.is_finite() or not Decimal("0") < alpha <= Decimal("1"):
        raise ValueError("alpha must be a finite Decimal in (0, 1]")
    for name, item in (("previous_value", previous_value), ("current_value", current_value)):
        if item is not None and (
            not isinstance(item, Decimal) or not item.is_finite()
            or not Decimal("0") <= item <= Decimal("1")
        ):
            raise ValueError(f"{name} must be a finite Decimal in [0, 1] or None")
    if current_value is None:
        return None
    if previous_value is None:
        return current_value
    return (alpha * current_value) + ((Decimal("1") - alpha) * previous_value)


def transition_for_axis(
    axis_name: str,
    previous_value: Optional[Decimal],
    current_value: Optional[Decimal],
    alpha: Decimal = Decimal("0.25"),
) -> AxisTransition:
    if not isinstance(axis_name, str) or not axis_name.strip():
        raise ValueError("axis_name must be non-empty")
    smoothed = smooth_axis(previous_value, current_value, alpha)
    delta = (
        current_value - previous_value
        if current_value is not None and previous_value is not None
        else None
    )
    return AxisTransition(
        axis_name=axis_name,
        previous_value=previous_value,
        current_value=current_value,
        smoothed_value=smoothed,
        delta=delta,
    )


def apply_hysteresis(
    previous_active: Optional[bool],
    value: Optional[Decimal],
    enter_above: Decimal,
    exit_below: Decimal,
) -> HysteresisResult:
    """Apply explicit two-threshold hysteresis without changing the continuous axis.

    The function returns a diagnostic state only. It must not be used to
    automatically set portfolio weights or cash reserves.
    """
    if previous_active is not None and not isinstance(previous_active, bool):
        raise TypeError("previous_active must be a boolean or None")
    if (
        not isinstance(exit_below, Decimal) or not exit_below.is_finite()
        or not isinstance(enter_above, Decimal) or not enter_above.is_finite()
        or not Decimal("0") <= exit_below < enter_above <= Decimal("1")
    ):
        raise ValueError("thresholds must be finite Decimals satisfying 0 <= exit_below < enter_above <= 1")
    if value is None:
        return HysteresisResult(
            active=previous_active,
            changed=False,
            reason="axis unavailable; retained prior diagnostic state",
        )
    if not isinstance(value, Decimal) or not value.is_finite() or not Decimal("0") <= value <= Decimal("1"):
        raise ValueError("hysteresis input must be a finite Decimal in [0, 1]")
    if previous_active is None:
        active = value >= enter_above
        return HysteresisResult(active, active, "initialized from enter threshold")
    if not previous_active and value >= enter_above:
        return HysteresisResult(True, True, "crossed enter threshold")
    if previous_active and value <= exit_below:
        return HysteresisResult(False, True, "crossed exit threshold")
    return HysteresisResult(previous_active, False, "inside hysteresis band")


def compute_novelty_diagnostic(
    value: Optional[Decimal],
    reference_values: Sequence[Decimal],
    minimum_samples: int = 30,
) -> NoveltyDiagnostic:
    """Robust empirical out-of-distribution diagnostic using prior observations.

    A value near the expanding historical median maps toward zero; values
    outside the historical 5th/95th percentile range move toward one. The
    diagnostic is descriptive and requires a caller-supplied prior-only
    reference window; it is not a calibrated probability.
    """
    if (
        isinstance(minimum_samples, bool)
        or not isinstance(minimum_samples, int)
        or minimum_samples < 5
    ):
        raise ValueError("minimum_samples must be an integer of at least 5")
    if not isinstance(reference_values, Sequence) or isinstance(reference_values, (str, bytes)):
        raise TypeError("reference_values must be a sequence of Decimal observations")
    clean_values = []
    for item in reference_values:
        if not isinstance(item, Decimal) or not item.is_finite():
            raise ValueError("reference values must be finite Decimals")
        clean_values.append(item)
    if value is not None and (
        not isinstance(value, Decimal) or not value.is_finite()
    ):
        raise ValueError("current novelty value must be a finite Decimal or None")
    if value is None:
        return NoveltyDiagnostic(None, len(clean_values), "current_axis_missing")
    clean = sorted(clean_values)
    if len(clean) < minimum_samples:
        return NoveltyDiagnostic(None, len(clean), "insufficient_reference_history")
    q05 = clean[max(0, int(0.05 * (len(clean) - 1)))]
    q50 = clean[len(clean) // 2]
    q95 = clean[min(len(clean) - 1, int(0.95 * (len(clean) - 1)))]
    scale = max(q50 - q05, q95 - q50)
    if scale <= 0:
        novelty = Decimal("0") if value == q50 else Decimal("1")
    elif value < q05:
        novelty = min(Decimal("1"), (q05 - value) / scale)
    elif value > q95:
        novelty = min(Decimal("1"), (value - q95) / scale)
    else:
        novelty = Decimal("0")
    return NoveltyDiagnostic(novelty, len(clean), "prior_reference_window")
