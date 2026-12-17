"""Research-grade PIT distributional forecasts from a frozen ridge model.

The forecaster uses three strictly chronological partitions:
1. matured training labels fit the point model;
2. a later, fully matured residual pool shapes the predictive distribution;
3. a still later evaluation window measures quantile/interval calibration.

This is a pooled residual-quantile baseline, not a neural or per-security
heteroskedastic model. It never approves itself: forecasts remain
allocation-ineligible unless a separate reviewer attestation matches the exact
model and frozen evaluation report.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from math import ceil
from typing import Mapping, Sequence
from uuid import UUID

from quant_next.discovery.forecast import (
    CalibrationMetrics,
    DistributionalForecast,
    DurationDistribution,
    ForecastDataGrade,
    HorizonForecast,
    QuantileEstimate,
    REQUIRED_QUANTILE_LEVELS,
)
from quant_next.evaluation.forecast_calibration import (
    ForecastCalibrationObservation,
    ForecastCalibrationReport,
    evaluate_forecast_calibration,
)
from quant_next.evaluation.pit_linear_baseline import (
    PITLinearRidgeBaseline,
    PITLinearRidgeConfig,
    PITTrainingExample,
)

_ZERO = Decimal("0")
_ONE = Decimal("1")
_METHOD = "frozen-ridge-plus-disjoint-matured-residual-pool-v1"
_NAMESPACE = "quant-next-pit-distributional-ridge-residual-v1"


def _sha256(payload: object) -> str:
    encoded = json.dumps(
        payload, sort_keys=True, separators=(",", ":"),
        ensure_ascii=True, allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _example_payload(row: PITTrainingExample) -> dict:
    return {
        "instrument_id": str(row.instrument_id),
        "feature_as_of": row.feature_as_of.isoformat(),
        "target_start": row.target_start.isoformat(),
        "target_end": row.target_end.isoformat(),
        "horizon_sessions": row.target_horizon_sessions,
        "snapshot": row.feature_snapshot_id,
        "feature_version": row.feature_version,
        "features": {key: str(value) for key, value in sorted(row.features.items())},
        "target_return": str(row.target_return),
    }


def _linear_quantile(values: tuple[Decimal, ...], probability: Decimal) -> Decimal:
    if not values:
        raise ValueError("residual pool cannot be empty")
    ordered = tuple(sorted(values))
    if probability <= _ZERO:
        return ordered[0]
    if probability >= _ONE:
        return ordered[-1]
    position = Decimal(len(ordered) - 1) * probability
    lower_index = int(position)
    upper_index = min(lower_index + 1, len(ordered) - 1)
    fraction = position - Decimal(lower_index)
    return ordered[lower_index] + (
        ordered[upper_index] - ordered[lower_index]
    ) * fraction


@dataclass(frozen=True)
class PITDistributionalConfig:
    ridge: PITLinearRidgeConfig = PITLinearRidgeConfig()
    minimum_residual_samples: int = 100
    minimum_evaluation_samples: int = 100
    nominal_interval_coverage: Decimal = Decimal("0.90")

    def __post_init__(self) -> None:
        if not isinstance(self.ridge, PITLinearRidgeConfig):
            raise TypeError("ridge must be PITLinearRidgeConfig")
        for name, value in (
            ("minimum_residual_samples", self.minimum_residual_samples),
            ("minimum_evaluation_samples", self.minimum_evaluation_samples),
        ):
            if isinstance(value, bool) or not isinstance(value, int) or value < 5:
                raise ValueError(f"{name} must be an integer of at least 5")
        if (
            not isinstance(self.nominal_interval_coverage, Decimal)
            or not self.nominal_interval_coverage.is_finite()
            or not Decimal("0") < self.nominal_interval_coverage < _ONE
        ):
            raise ValueError("nominal_interval_coverage must be a finite Decimal in (0, 1)")


@dataclass(frozen=True)
class PITCalibrationApproval:
    """Human-review attestation for one exact immutable calibration report."""

    model_id: str
    evaluation_report_sha256: str
    reviewer_ref: str
    approved_at: datetime
    rationale: str

    def __post_init__(self) -> None:
        for name, value in (
            ("model_id", self.model_id),
            ("reviewer_ref", self.reviewer_ref),
            ("rationale", self.rationale),
        ):
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} must be non-empty")
        if (
            not isinstance(self.evaluation_report_sha256, str)
            or len(self.evaluation_report_sha256) != 64
            or any(char not in "0123456789abcdef" for char in self.evaluation_report_sha256)
        ):
            raise ValueError("evaluation_report_sha256 must be lowercase SHA-256")
        if (
            not isinstance(self.approved_at, datetime)
            or self.approved_at.tzinfo is None
            or self.approved_at.utcoffset() is None
        ):
            raise ValueError("approved_at must be timezone-aware")


@dataclass(frozen=True)
class PITDistributionalTrainingReport:
    model_id: str
    model_version: str
    training_cutoff: date
    residual_pool_end: date
    evaluation_end: date
    horizon_sessions: int
    training_sample_count: int
    residual_sample_count: int
    evaluation_sample_count: int
    residual_pool_sha256: str
    evaluation_report_sha256: str
    calibration: ForecastCalibrationReport
    approval_required: bool = True


@dataclass(frozen=True)
class PITDistributionalForecaster:
    """Frozen point model plus disjoint residual pool and OOS diagnostics."""

    point_model: PITLinearRidgeBaseline
    model_id: str
    model_version: str
    training_cutoff: date
    residual_pool_end: date
    evaluation_end: date
    residuals: tuple[Decimal, ...]
    training_report: PITDistributionalTrainingReport
    allocation_eligible: bool = False

    @classmethod
    def fit(
        cls,
        examples: Sequence[PITTrainingExample],
        *,
        training_cutoff: date,
        evaluation_start: date,
        evaluation_cutoff: date,
        config: PITDistributionalConfig | None = None,
    ) -> "PITDistributionalForecaster":
        """Fit and evaluate using separate chronological training/calibration/test windows.

        Training labels must mature strictly before training_cutoff. Residual
        calibration labels must mature strictly before evaluation_start.
        Evaluation labels must mature strictly before evaluation_cutoff.
        """
        if any(type(value) is not date for value in (
            training_cutoff, evaluation_start, evaluation_cutoff
        )):
            raise TypeError("all split boundaries must be datetime.date values")
        if not training_cutoff < evaluation_start < evaluation_cutoff:
            raise ValueError("required split order is training_cutoff < evaluation_start < evaluation_cutoff")
        settings = config or PITDistributionalConfig()
        rows = tuple(examples)
        if not rows or any(not isinstance(row, PITTrainingExample) for row in rows):
            raise TypeError("examples must be a non-empty sequence of PITTrainingExample values")

        train_rows = tuple(
            row for row in rows
            if row.feature_as_of < training_cutoff and row.target_end < training_cutoff
        )
        residual_rows = tuple(
            row for row in rows
            if row.feature_as_of >= training_cutoff
            and row.feature_as_of < evaluation_start
            and row.target_end < evaluation_start
        )
        evaluation_rows = tuple(
            row for row in rows
            if row.feature_as_of >= evaluation_start
            and row.feature_as_of < evaluation_cutoff
            and row.target_end < evaluation_cutoff
        )
        if len(residual_rows) < settings.minimum_residual_samples:
            raise ValueError(
                f"residual pool has {len(residual_rows)} matured rows; "
                f"{settings.minimum_residual_samples} required"
            )
        if len(evaluation_rows) < settings.minimum_evaluation_samples:
            raise ValueError(
                f"evaluation window has {len(evaluation_rows)} matured rows; "
                f"{settings.minimum_evaluation_samples} required"
            )

        point_model = PITLinearRidgeBaseline.fit(
            train_rows, training_cutoff=training_cutoff, config=settings.ridge
        )
        horizon = point_model.horizon_sessions
        feature_version = point_model.feature_version
        expected_schema = set(point_model.feature_names)

        for label, subset in (
            ("residual", residual_rows),
            ("evaluation", evaluation_rows),
        ):
            for row in subset:
                if row.target_horizon_sessions != horizon:
                    raise ValueError(f"{label} rows contain a different label horizon")
                if row.feature_version != feature_version:
                    raise ValueError(f"{label} rows contain a different feature version")
                if set(row.features) != expected_schema:
                    raise ValueError(f"{label} rows contain a different feature schema")

        residual_rows = tuple(sorted(
            residual_rows,
            key=lambda row: (row.feature_as_of, row.instrument_id.hex, row.feature_snapshot_id),
        ))
        evaluation_rows = tuple(sorted(
            evaluation_rows,
            key=lambda row: (row.feature_as_of, row.instrument_id.hex, row.feature_snapshot_id),
        ))

        # The label windows are required to be non-overlapping per security in
        # each chronological partition. Partition boundaries make cross-split
        # overlap impossible because the prior split's labels must have matured.
        residuals = []
        residual_end_by_security: dict[UUID, date] = {}
        for row in residual_rows:
            previous_end = residual_end_by_security.get(row.instrument_id)
            if previous_end is not None and row.target_start <= previous_end:
                raise ValueError("residual calibration labels overlap; purge/embargo the rows")
            residual_end_by_security[row.instrument_id] = row.target_end
            prediction = point_model.predict(
                row.instrument_id,
                row.features,
                feature_as_of=row.feature_as_of,
                feature_version=row.feature_version,
            )
            residuals.append(row.target_return - prediction.expected_return)
        residual_tuple = tuple(residuals)

        residual_pool_sha = _sha256([
            {
                "example": _example_payload(row),
                "residual": str(residual),
            }
            for row, residual in zip(residual_rows, residual_tuple)
        ])
        model_id = _sha256({
            "namespace": _NAMESPACE,
            "point_model_id": point_model.model_id,
            "horizon_sessions": horizon,
            "feature_version": feature_version,
            "residual_pool_sha256": residual_pool_sha,
            "residual_method": _METHOD,
        })
        model_version = f"pit-dist-ridge-residual-v1:{model_id[:24]}"

        observations = []
        evaluation_end_by_security: dict[UUID, date] = {}
        for row in evaluation_rows:
            previous_end = evaluation_end_by_security.get(row.instrument_id)
            if previous_end is not None and row.target_start <= previous_end:
                raise ValueError("evaluation labels overlap; purge/embargo the rows")
            evaluation_end_by_security[row.instrument_id] = row.target_end
            prediction = point_model.predict(
                row.instrument_id,
                row.features,
                feature_as_of=row.feature_as_of,
                feature_version=row.feature_version,
            )
            forecast_values = tuple(
                prediction.expected_return + _linear_quantile(
                    residual_tuple, level
                )
                for level in REQUIRED_QUANTILE_LEVELS
            )
            observations.append(ForecastCalibrationObservation(
                forecast_date=row.feature_as_of,
                realization_date=row.target_end,
                expected_return=prediction.expected_return,
                probability_positive=Decimal(sum(
                    prediction.expected_return + residual > _ZERO
                    for residual in residual_tuple
                )) / Decimal(len(residual_tuple)),
                quantile_values=forecast_values,
                realized_return=row.target_return,
                horizon_sessions=horizon,
                model_version=model_version,
            ))
        observations.sort(key=lambda item: (item.forecast_date, item.realization_date))
        report = evaluate_forecast_calibration(
            tuple(observations),
            training_cutoff=training_cutoff,
            nominal_interval_coverage=settings.nominal_interval_coverage,
            method=_METHOD,
        )
        evaluation_report_sha = _sha256({
            "model_id": model_id,
            "training_cutoff": training_cutoff.isoformat(),
            "evaluation_metrics": {
                "sample_count": report.metrics.sample_count,
                "evaluation_start": report.metrics.evaluation_start.isoformat(),
                "evaluation_end": report.metrics.evaluation_end.isoformat(),
                "brier_score": str(report.metrics.brier_score),
                "conformal_interval_coverage": str(report.metrics.conformal_interval_coverage),
                "nominal_interval_coverage": str(report.metrics.nominal_interval_coverage),
                "mean_absolute_calibration_error": str(report.metrics.mean_absolute_calibration_error),
                "mean_pinball_loss": str(report.mean_pinball_loss),
                "expected_return_mae": str(report.expected_return_mae),
                "quantile_hit_rates": [
                    [str(level), str(rate)] for level, rate in report.quantile_hit_rates
                ],
            },
            "evaluation_examples": [_example_payload(row) for row in evaluation_rows],
        })
        training_report = PITDistributionalTrainingReport(
            model_id=model_id,
            model_version=model_version,
            training_cutoff=training_cutoff,
            residual_pool_end=max(row.target_end for row in residual_rows),
            evaluation_end=report.metrics.evaluation_end,
            horizon_sessions=horizon,
            training_sample_count=point_model.training_sample_count,
            residual_sample_count=len(residual_tuple),
            evaluation_sample_count=len(evaluation_rows),
            residual_pool_sha256=residual_pool_sha,
            evaluation_report_sha256=evaluation_report_sha,
            calibration=report,
        )
        return cls(
            point_model=point_model,
            model_id=model_id,
            model_version=model_version,
            training_cutoff=training_cutoff,
            residual_pool_end=training_report.residual_pool_end,
            evaluation_end=training_report.evaluation_end,
            residuals=residual_tuple,
            training_report=training_report,
        )

    def predict(
        self,
        instrument_id: UUID,
        features: Mapping[str, Decimal],
        *,
        feature_as_of: date,
        cutoff_at: datetime,
        snapshot_id: UUID,
        data_grade: ForecastDataGrade,
        out_of_distribution_score: Decimal,
        estimated_round_trip_cost: Decimal,
        duration: DurationDistribution,
        approval: PITCalibrationApproval | None = None,
    ) -> DistributionalForecast:
        """Create a calibrated-distribution forecast; approval is never implicit."""
        if not isinstance(cutoff_at, datetime) or cutoff_at.tzinfo is None or cutoff_at.utcoffset() is None:
            raise ValueError("cutoff_at must be timezone-aware")
        if type(feature_as_of) is not date or feature_as_of > cutoff_at.date():
            raise ValueError("feature_as_of must be a date no later than forecast cutoff")
        if cutoff_at.date() <= self.evaluation_end:
            raise ValueError("forecast cutoff must follow the frozen evaluation window")
        if not isinstance(snapshot_id, UUID):
            raise TypeError("snapshot_id must be a UUID")
        if not isinstance(data_grade, ForecastDataGrade):
            raise TypeError("data_grade must be a ForecastDataGrade")
        if not self.residuals:
            raise ValueError("residual calibration pool is empty")
        point = self.point_model.predict(
            instrument_id,
            features,
            feature_as_of=feature_as_of,
            feature_version=self.point_model.feature_version,
        ).expected_return
        quantiles = tuple(
            QuantileEstimate(
                level,
                point + _linear_quantile(self.residuals, level),
            )
            for level in REQUIRED_QUANTILE_LEVELS
        )
        tail_count = max(1, ceil(len(self.residuals) * 0.05))
        tail_mean = sum(sorted(self.residuals)[:tail_count], _ZERO) / Decimal(tail_count)
        expected_shortfall = point + tail_mean
        probability_positive = Decimal(sum(
            point + residual > _ZERO for residual in self.residuals
        )) / Decimal(len(self.residuals))

        metrics = self.training_report.calibration.metrics
        if approval is not None:
            if not isinstance(approval, PITCalibrationApproval):
                raise TypeError("approval must be PITCalibrationApproval or None")
            if approval.model_id != self.model_id:
                raise ValueError("calibration approval model_id does not match this forecaster")
            if approval.evaluation_report_sha256 != self.training_report.evaluation_report_sha256:
                raise ValueError("calibration approval does not match the frozen evaluation report")
            if approval.approved_at.date() <= self.evaluation_end:
                raise ValueError("calibration approval must post-date the evaluation window")
            if approval.approved_at > cutoff_at:
                raise ValueError("calibration approval cannot be later than the forecast cutoff")
            approval_digest = hashlib.sha256(
                approval.rationale.encode("utf-8")
            ).hexdigest()[:16]
            metrics = CalibrationMetrics(
                sample_count=metrics.sample_count,
                calibrated=True,
                method=(
                    f"{metrics.method};reviewed:{approval.reviewer_ref};"
                    f"approved_at:{approval.approved_at.isoformat()};"
                    f"rationale_sha256:{approval_digest}"
                ),
                evaluation_start=metrics.evaluation_start,
                evaluation_end=metrics.evaluation_end,
                training_cutoff=metrics.training_cutoff,
                brier_score=metrics.brier_score,
                conformal_interval_coverage=metrics.conformal_interval_coverage,
                nominal_interval_coverage=metrics.nominal_interval_coverage,
                mean_absolute_calibration_error=metrics.mean_absolute_calibration_error,
                horizon_sessions=metrics.horizon_sessions,
                model_version=metrics.model_version,
            )

        horizon_forecast = HorizonForecast(
            horizon_sessions=self.point_model.horizon_sessions,
            expected_return=point,
            median_return=quantiles[2].value,
            quantiles=quantiles,
            expected_shortfall_05=expected_shortfall,
            probability_positive=probability_positive,
            duration=duration,
            calibration=metrics,
        )
        return DistributionalForecast(
            instrument_id=instrument_id,
            cutoff_at=cutoff_at,
            model_version=self.model_version,
            feature_version=self.point_model.feature_version,
            snapshot_id=snapshot_id,
            data_grade=data_grade,
            out_of_distribution_score=out_of_distribution_score,
            estimated_round_trip_cost=estimated_round_trip_cost,
            horizons=(horizon_forecast,),
        )


__all__ = [
    "PITDistributionalConfig",
    "PITCalibrationApproval",
    "PITDistributionalTrainingReport",
    "PITDistributionalForecaster",
]
