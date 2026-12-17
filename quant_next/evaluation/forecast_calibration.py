"""Chronological out-of-fold forecast calibration diagnostics.

This module measures supplied forecasts against later realized outcomes. It
does not train or recalibrate a model, and it deliberately never approves a
forecast automatically.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import TYPE_CHECKING, Sequence

if TYPE_CHECKING:
    from quant_next.discovery.forecast import CalibrationMetrics


@dataclass(frozen=True)
class ForecastCalibrationObservation:
    """One frozen forecast and its later realized horizon return."""

    forecast_date: date
    realization_date: date
    expected_return: Decimal
    probability_positive: Decimal
    quantile_values: tuple[Decimal, Decimal, Decimal, Decimal, Decimal]
    realized_return: Decimal
    horizon_sessions: int
    model_version: str

    def __post_init__(self) -> None:
        if type(self.forecast_date) is not date or type(self.realization_date) is not date:
            raise TypeError("forecast_date and realization_date must be date values")
        if self.realization_date <= self.forecast_date:
            raise ValueError("realization_date must follow forecast_date")
        from quant_next.discovery.forecast import SUPPORTED_HORIZONS
        if (
            isinstance(self.horizon_sessions, bool)
            or not isinstance(self.horizon_sessions, int)
            or self.horizon_sessions not in SUPPORTED_HORIZONS
        ):
            raise ValueError("horizon_sessions must be a supported integer horizon")
        if not isinstance(self.model_version, str) or not self.model_version.strip():
            raise ValueError("model_version must be non-empty")
        for name, value in (
            ("expected_return", self.expected_return),
            ("probability_positive", self.probability_positive),
            ("realized_return", self.realized_return),
        ):
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError(f"{name} must be a finite Decimal")
        if not Decimal("0") <= self.probability_positive <= Decimal("1"):
            raise ValueError("probability_positive must be in [0, 1]")
        if not isinstance(self.quantile_values, tuple) or len(self.quantile_values) != 5:
            raise ValueError("exactly five ordered quantile values are required")
        for value in self.quantile_values:
            if not isinstance(value, Decimal) or not value.is_finite():
                raise ValueError("quantile values must be finite Decimals")
        if any(left > right for left, right in zip(self.quantile_values, self.quantile_values[1:])):
            raise ValueError("quantile values must be non-decreasing")


@dataclass(frozen=True)
class ForecastCalibrationReport:
    metrics: CalibrationMetrics
    quantile_hit_rates: tuple[tuple[Decimal, Decimal], ...]
    mean_pinball_loss: Decimal
    expected_return_mae: Decimal
    observed_positive_rate: Decimal
    approval_note: str


def evaluate_forecast_calibration(
    observations: Sequence[ForecastCalibrationObservation],
    *,
    training_cutoff: date,
    method: str = "chronological_out_of_fold",
    nominal_interval_coverage: Decimal = Decimal("0.90"),
) -> ForecastCalibrationReport:
    """Measure distribution calibration on outcomes strictly after a frozen cutoff.

    All supplied forecasts must come from a model trained no later than the
    single training_cutoff. Each realized outcome must occur after its
    forecast date. The evaluator returns calibrated=False even for excellent
    scores; promotion requires a separately governed approval decision.
    """
    if type(training_cutoff) is not date:
        raise TypeError("training_cutoff must be a date")
    if not isinstance(method, str) or not method.strip():
        raise ValueError("method must be a non-empty identifier")
    if (
        not isinstance(nominal_interval_coverage, Decimal)
        or not nominal_interval_coverage.is_finite()
        or not Decimal("0") < nominal_interval_coverage < Decimal("1")
    ):
        raise ValueError("nominal_interval_coverage must be a finite Decimal in (0, 1)")
    # Import lazily: discovery.__init__ imports research, which itself
    # imports the evaluation package. A top-level import would create a cycle.
    from quant_next.discovery.forecast import (
        CalibrationMetrics, REQUIRED_QUANTILE_LEVELS,
    )

    rows = tuple(observations)
    if not rows:
        raise ValueError("at least one forecast/outcome observation is required")
    if any(not isinstance(row, ForecastCalibrationObservation) for row in rows):
        raise TypeError("observations must contain ForecastCalibrationObservation values")
    horizon_versions = {(row.horizon_sessions, row.model_version) for row in rows}
    if len(horizon_versions) != 1:
        raise ValueError(
            "one calibration run must contain a single horizon and model version"
        )
    if tuple(sorted(rows, key=lambda row: (row.forecast_date, row.realization_date))) != rows:
        raise ValueError("observations must be ordered by forecast_date and realization_date")
    evaluation_start = min(row.forecast_date for row in rows)
    evaluation_end = max(row.realization_date for row in rows)
    if training_cutoff >= evaluation_start:
        raise ValueError("training_cutoff must precede the entire evaluation window")

    alpha_levels = REQUIRED_QUANTILE_LEVELS
    count = Decimal(len(rows))
    hit_rates: list[tuple[Decimal, Decimal]] = []
    calibration_error = Decimal("0")
    pinball_total = Decimal("0")
    absolute_error_total = Decimal("0")
    positive_count = 0

    for index, alpha in enumerate(alpha_levels):
        hits = sum(row.realized_return <= row.quantile_values[index] for row in rows)
        rate = Decimal(hits) / count
        hit_rates.append((alpha, rate))
        calibration_error += abs(rate - alpha)

    calibration_error /= Decimal(len(alpha_levels))
    for row in rows:
        positive_count += int(row.realized_return > 0)
        absolute_error_total += abs(row.expected_return - row.realized_return)
        for alpha, forecast_quantile in zip(alpha_levels, row.quantile_values):
            error = row.realized_return - forecast_quantile
            pinball_total += max(alpha * error, (alpha - Decimal("1")) * error)

    pinball_loss = pinball_total / (count * Decimal(len(alpha_levels)))
    expected_mae = absolute_error_total / count
    interval_coverage = hit_rates[-1][1] - hit_rates[0][1]
    # Direct empirical coverage for the central 90% interval (q05, q95).
    central_hits = sum(
        row.quantile_values[0] <= row.realized_return <= row.quantile_values[-1]
        for row in rows
    )
    interval_coverage = Decimal(central_hits) / count
    positive_rate = Decimal(positive_count) / count

    metrics = CalibrationMetrics(
        sample_count=len(rows),
        calibrated=False,
        method=method,
        evaluation_start=evaluation_start,
        evaluation_end=evaluation_end,
        training_cutoff=training_cutoff,
        brier_score=sum(
            (row.probability_positive - Decimal(int(row.realized_return > 0))) ** 2
            for row in rows
        ) / count,
        conformal_interval_coverage=interval_coverage,
        nominal_interval_coverage=nominal_interval_coverage,
        mean_absolute_calibration_error=calibration_error,
        horizon_sessions=rows[0].horizon_sessions,
        model_version=rows[0].model_version,
    )
    return ForecastCalibrationReport(
        metrics=metrics,
        quantile_hit_rates=tuple(hit_rates),
        mean_pinball_loss=pinball_loss,
        expected_return_mae=expected_mae,
        observed_positive_rate=positive_rate,
        approval_note=(
            "diagnostic only; a reviewer must assess sample adequacy, "
            "dependence, regime coverage, model stability and pre-registration"
        ),
    )
