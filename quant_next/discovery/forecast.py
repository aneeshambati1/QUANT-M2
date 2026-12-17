"""Versioned point-in-time distributional forecast contracts.

This module defines the evidence-bearing boundary between discovery and
portfolio allocation. It does not train models or manufacture probabilities.
A forecast without chronological out-of-fold calibration is not allocation
eligible, even when its fields are otherwise syntactically valid.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal
from enum import Enum
from typing import Optional, Tuple
from uuid import UUID, uuid4


SUPPORTED_HORIZONS: Tuple[int, ...] = (21, 63, 126, 189, 252, 378)
REQUIRED_QUANTILE_LEVELS: Tuple[Decimal, ...] = tuple(
    Decimal(value) for value in ("0.05", "0.25", "0.50", "0.75", "0.95")
)

def _require_finite_decimal(name: str, value: Decimal) -> None:
    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError(f"{name} must be a finite Decimal")




class ForecastDataGrade(str, Enum):
    VERIFIED_PIT = "verified_pit"
    RECONSTRUCTED = "reconstructed"
    CONSERVATIVE_LAG = "conservative_lag"
    UNVERIFIED = "unverified"


@dataclass(frozen=True, order=True)
class QuantileEstimate:
    """Return quantile; level is a probability in [0, 1], value is a decimal return."""

    level: Decimal
    value: Decimal

    def __post_init__(self) -> None:
        _require_finite_decimal("quantile level", self.level)
        _require_finite_decimal("quantile value", self.value)
        if not Decimal("0") < self.level < Decimal("1"):
            raise ValueError("quantile level must be strictly between 0 and 1")


@dataclass(frozen=True)
class CalibrationMetrics:
    """Chronological out-of-fold calibration evidence for one horizon."""

    sample_count: int
    calibrated: bool
    method: str
    evaluation_start: date
    evaluation_end: date
    training_cutoff: date
    brier_score: Optional[Decimal] = None
    conformal_interval_coverage: Optional[Decimal] = None
    nominal_interval_coverage: Optional[Decimal] = None
    mean_absolute_calibration_error: Optional[Decimal] = None
    horizon_sessions: Optional[int] = None
    model_version: Optional[str] = None

    def __post_init__(self) -> None:
        for name, value in (
            ("training_cutoff", self.training_cutoff),
            ("evaluation_start", self.evaluation_start),
            ("evaluation_end", self.evaluation_end),
        ):
            if type(value) is not date:
                raise TypeError(f"{name} must be a datetime.date")
        if isinstance(self.sample_count, bool) or not isinstance(self.sample_count, int) or self.sample_count < 0:
            raise ValueError("sample_count must be a non-negative integer")
        if not isinstance(self.calibrated, bool):
            raise ValueError("calibrated must be a boolean")
        if not isinstance(self.method, str) or not self.method.strip():
            raise ValueError("calibration method must be named")
        if self.horizon_sessions is not None and (
            isinstance(self.horizon_sessions, bool)
            or not isinstance(self.horizon_sessions, int)
            or self.horizon_sessions not in SUPPORTED_HORIZONS
        ):
            raise ValueError("calibration horizon_sessions must be a supported integer horizon")
        if self.model_version is not None and (
            not isinstance(self.model_version, str) or not self.model_version.strip()
        ):
            raise ValueError("calibration model_version must be non-empty")
        for name, value in (
            ("brier_score", self.brier_score),
            ("conformal_interval_coverage", self.conformal_interval_coverage),
            ("nominal_interval_coverage", self.nominal_interval_coverage),
            ("mean_absolute_calibration_error", self.mean_absolute_calibration_error),
        ):
            if value is not None:
                _require_finite_decimal(name, value)
        if self.evaluation_end < self.evaluation_start:
            raise ValueError("calibration evaluation interval is reversed")
        if self.training_cutoff >= self.evaluation_start:
            raise ValueError("calibration training cutoff must precede evaluation data")
        if self.brier_score is not None and not Decimal("0") <= self.brier_score <= Decimal("1"):
            raise ValueError("Brier score must be in [0, 1]")
        for name, value in (
            ("conformal_interval_coverage", self.conformal_interval_coverage),
            ("nominal_interval_coverage", self.nominal_interval_coverage),
        ):
            if value is not None and not Decimal("0") <= value <= Decimal("1"):
                raise ValueError(f"{name} must be in [0, 1]")
        if self.mean_absolute_calibration_error is not None and self.mean_absolute_calibration_error < 0:
            raise ValueError("calibration error cannot be negative")
        if self.calibrated and self.sample_count == 0:
            raise ValueError("calibrated evidence requires a non-zero sample count")


@dataclass(frozen=True)
class DurationDistribution:
    """Expected holding duration in trading sessions, including uncertainty."""

    expected_sessions: Decimal
    q10_sessions: Decimal
    q50_sessions: Decimal
    q90_sessions: Decimal
    probability_thesis_invalidated_before_horizon: Optional[Decimal] = None

    def __post_init__(self) -> None:
        for name, value in (
            ("expected_sessions", self.expected_sessions),
            ("q10_sessions", self.q10_sessions),
            ("q50_sessions", self.q50_sessions),
            ("q90_sessions", self.q90_sessions),
        ):
            _require_finite_decimal(name, value)
        if self.q10_sessions <= 0:
            raise ValueError("duration quantiles must be positive")
        if not self.q10_sessions <= self.q50_sessions <= self.q90_sessions:
            raise ValueError("duration quantiles must be ordered")
        if self.expected_sessions <= 0:
            raise ValueError("expected duration must be positive")
        p = self.probability_thesis_invalidated_before_horizon
        if p is not None:
            _require_finite_decimal("invalidation probability", p)
            if not Decimal("0") <= p <= Decimal("1"):
                raise ValueError("invalidation probability must be in [0, 1]")


@dataclass(frozen=True)
class HorizonForecast:
    """One horizon's predictive distribution and its calibration evidence."""

    horizon_sessions: int
    expected_return: Decimal
    median_return: Decimal
    quantiles: Tuple[QuantileEstimate, ...]
    expected_shortfall_05: Decimal
    probability_positive: Decimal
    duration: DurationDistribution
    calibration: Optional[CalibrationMetrics]
    probability_right_tail: Optional[Decimal] = None
    right_tail_threshold: Optional[Decimal] = None

    def __post_init__(self) -> None:
        if (
            isinstance(self.horizon_sessions, bool)
            or not isinstance(self.horizon_sessions, int)
            or self.horizon_sessions not in SUPPORTED_HORIZONS
        ):
            raise ValueError(f"unsupported forecast horizon: {self.horizon_sessions}")
        if not isinstance(self.quantiles, tuple) or any(
            not isinstance(point, QuantileEstimate) for point in self.quantiles
        ):
            raise TypeError("quantiles must be a tuple of QuantileEstimate values")
        if not isinstance(self.duration, DurationDistribution):
            raise TypeError("duration must be a DurationDistribution")
        if self.calibration is not None and not isinstance(self.calibration, CalibrationMetrics):
            raise TypeError("calibration must be CalibrationMetrics or None")
        for name, value in (
            ("expected_return", self.expected_return),
            ("median_return", self.median_return),
            ("expected_shortfall_05", self.expected_shortfall_05),
            ("probability_positive", self.probability_positive),
        ):
            _require_finite_decimal(name, value)
        if self.probability_right_tail is not None:
            _require_finite_decimal("probability_right_tail", self.probability_right_tail)
        if self.right_tail_threshold is not None:
            _require_finite_decimal("right_tail_threshold", self.right_tail_threshold)
        if not Decimal("0") <= self.probability_positive <= Decimal("1"):
            raise ValueError("probability_positive must be in [0, 1]")
        if len(self.quantiles) != len(REQUIRED_QUANTILE_LEVELS):
            raise ValueError("exactly five quantiles (05/25/50/75/95) are required")
        levels = tuple(point.level for point in self.quantiles)
        if levels != REQUIRED_QUANTILE_LEVELS:
            raise ValueError("quantile levels must be ordered at 05/25/50/75/95")
        values = tuple(point.value for point in self.quantiles)
        if any(left > right for left, right in zip(values, values[1:])):
            raise ValueError("return quantile values must be non-decreasing")
        if self.median_return != self.quantiles[2].value:
            raise ValueError("median_return must equal the 50th percentile")
        if self.expected_shortfall_05 > self.quantiles[0].value:
            raise ValueError("lower-tail expected shortfall cannot exceed the 5th percentile")
        if (self.probability_right_tail is None) != (self.right_tail_threshold is None):
            raise ValueError("right-tail probability and threshold must be supplied together")
        if self.probability_right_tail is not None and not Decimal("0") <= self.probability_right_tail <= Decimal("1"):
            raise ValueError("probability_right_tail must be in [0, 1]")


@dataclass(frozen=True)
class DistributionalForecast:
    """Immutable forecast for one PIT instrument and one decision cutoff.

    All return and cost values are decimal fractions (0.10 means 10%). Cost is
    a generic round-trip trading-cost estimate only; holder-specific tax-lot
    consequences belong to accounting and must be computed downstream.
    """

    instrument_id: UUID
    cutoff_at: datetime
    model_version: str
    feature_version: str
    snapshot_id: UUID
    data_grade: ForecastDataGrade
    out_of_distribution_score: Decimal
    estimated_round_trip_cost: Decimal
    horizons: Tuple[HorizonForecast, ...]
    invalidation_triggers: Tuple[str, ...] = ()
    forecast_id: UUID = field(default_factory=uuid4)

    def __post_init__(self) -> None:
        if (
            not isinstance(self.instrument_id, UUID)
            or not isinstance(self.snapshot_id, UUID)
            or not isinstance(self.forecast_id, UUID)
        ):
            raise TypeError("forecast, instrument and snapshot IDs must be UUIDs")
        if (
            not isinstance(self.cutoff_at, datetime)
            or self.cutoff_at.tzinfo is None
            or self.cutoff_at.utcoffset() is None
        ):
            raise ValueError("forecast cutoff_at must be timezone-aware")
        if not isinstance(self.model_version, str) or not self.model_version.strip():
            raise ValueError("model_version must be non-empty")
        if not isinstance(self.feature_version, str) or not self.feature_version.strip():
            raise ValueError("feature_version must be non-empty")
        if not isinstance(self.data_grade, ForecastDataGrade):
            raise ValueError("data_grade must be a ForecastDataGrade")
        _require_finite_decimal("out_of_distribution_score", self.out_of_distribution_score)
        _require_finite_decimal("estimated_round_trip_cost", self.estimated_round_trip_cost)
        if not Decimal("0") <= self.out_of_distribution_score <= Decimal("1"):
            raise ValueError("out_of_distribution_score must be in [0, 1]")
        if self.estimated_round_trip_cost < 0:
            raise ValueError("estimated_round_trip_cost cannot be negative")
        if not isinstance(self.horizons, tuple) or not self.horizons:
            raise ValueError("horizons must be a non-empty tuple")
        if any(not isinstance(item, HorizonForecast) for item in self.horizons):
            raise TypeError("horizons must contain HorizonForecast values")
        ordered = tuple(sorted(self.horizons, key=lambda item: item.horizon_sessions))
        if ordered != self.horizons:
            raise ValueError("horizons must be sorted ascending")
        horizon_ids = [item.horizon_sessions for item in self.horizons]
        if len(set(horizon_ids)) != len(horizon_ids):
            raise ValueError("duplicate forecast horizons are not allowed")
        cutoff_day = self.cutoff_at.date()
        for item in self.horizons:
            calibration = item.calibration
            if calibration is not None:
                if calibration.evaluation_end >= cutoff_day:
                    raise ValueError(
                        "calibration evaluation window must end before the forecast cutoff date"
                    )
                if (
                    calibration.horizon_sessions is not None
                    and calibration.horizon_sessions != item.horizon_sessions
                ):
                    raise ValueError("calibration horizon does not match its forecast horizon")
                if (
                    calibration.model_version is not None
                    and calibration.model_version != self.model_version
                ):
                    raise ValueError("calibration model version does not match the forecast model")
        if not isinstance(self.invalidation_triggers, tuple):
            raise TypeError("invalidation_triggers must be a tuple")
        if any(
            not isinstance(trigger, str) or not trigger.strip()
            for trigger in self.invalidation_triggers
        ):
            raise ValueError("invalidation triggers must be non-empty strings")

    def horizon(self, sessions: int) -> HorizonForecast:
        if isinstance(sessions, bool) or not isinstance(sessions, int):
            raise TypeError("sessions must be an integer")
        for item in self.horizons:
            if item.horizon_sessions == sessions:
                return item
        raise KeyError(f"forecast does not contain horizon {sessions}")

    def allocation_eligibility(
        self,
        sessions: int,
        minimum_calibration_samples: int = 100,
        maximum_ood_score: Decimal = Decimal("0.20"),
        maximum_coverage_error: Decimal = Decimal("0.05"),
        maximum_mean_absolute_calibration_error: Decimal = Decimal("0.10"),
    ) -> Tuple[bool, str]:
        """Fail-closed calibration/data gate; it does not imply an attractive trade."""
        if (
            isinstance(minimum_calibration_samples, bool)
            or not isinstance(minimum_calibration_samples, int)
            or minimum_calibration_samples < 1
        ):
            raise ValueError("minimum_calibration_samples must be a positive integer")
        for name, value in (
            ("maximum_ood_score", maximum_ood_score),
            ("maximum_coverage_error", maximum_coverage_error),
            ("maximum_mean_absolute_calibration_error", maximum_mean_absolute_calibration_error),
        ):
            if not isinstance(value, Decimal) or not value.is_finite() or not Decimal("0") <= value <= Decimal("1"):
                raise ValueError(f"{name} must be a finite Decimal in [0, 1]")
        if self.data_grade is not ForecastDataGrade.VERIFIED_PIT:
            return False, "allocation requires verified point-in-time data"
        if self.out_of_distribution_score > maximum_ood_score:
            return False, "forecast is outside the configured training-distribution tolerance"
        item = self.horizon(sessions)
        calibration = item.calibration
        if calibration is None:
            return False, "chronological out-of-fold calibration is absent"
        if calibration.horizon_sessions != item.horizon_sessions:
            return False, "calibration horizon provenance is missing or mismatched"
        if calibration.model_version != self.model_version:
            return False, "calibration model-version provenance is missing or mismatched"
        if not calibration.calibrated:
            return False, "forecast calibration is not approved"
        if calibration.sample_count < minimum_calibration_samples:
            return False, "calibration sample count is below the required minimum"
        if calibration.conformal_interval_coverage is None:
            return False, "conformal interval coverage is not reported"
        if calibration.nominal_interval_coverage is None:
            return False, "nominal interval coverage is not reported"
        coverage_error = abs(
            calibration.conformal_interval_coverage
            - calibration.nominal_interval_coverage
        )
        if coverage_error > maximum_coverage_error:
            return False, "observed conformal coverage is outside the configured nominal-coverage tolerance"
        if calibration.mean_absolute_calibration_error is None:
            return False, "quantile mean absolute calibration error is not reported"
        if calibration.mean_absolute_calibration_error > maximum_mean_absolute_calibration_error:
            return False, "quantile mean absolute calibration error exceeds the configured tolerance"
        return True, "calibration and data gates passed; portfolio/risk gates still apply"
