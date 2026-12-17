"""Build allocation-safe distributional forecasts from stored PIT feature revisions.

This bridge deliberately accepts OOD, transaction-cost and duration assumptions
from the caller. It never manufactures quote, benchmark, tax or restriction data.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, replace
from datetime import date, datetime, time
from decimal import Decimal
from typing import Mapping
from uuid import UUID, uuid5
from zoneinfo import ZoneInfo

from quant_next.discovery.forecast import DistributionalForecast, DurationDistribution, ForecastDataGrade
from quant_next.evaluation.pit_distributional_forecaster import (
    PITCalibrationApproval,
    PITDistributionalForecaster,
)
from quant_next.truth.pit_feature_store import PITFeatureStore, PITFeatureValue, MissingPITFeature
from quant_next.truth.pit_model import TemporalMode

_IST = ZoneInfo("Asia/Kolkata")
_FORECAST_NAMESPACE = UUID("7c1ab8a6-5d79-50de-94c2-61a0ca7c57fa")
_REQUIRED_FEATURES = (
    "momentum_12_1",
    "short_term_reversal_1m",
    "realized_volatility_63",
    "average_daily_turnover_20",
    "price_vs_sma_50",
)


@dataclass(frozen=True)
class PITFeatureForecastRequest:
    instrument_id: UUID
    feature_as_of: date
    cutoff_at: datetime
    data_grade: ForecastDataGrade
    out_of_distribution_score: Decimal
    estimated_round_trip_cost: Decimal
    duration: DurationDistribution

    def __post_init__(self) -> None:
        if not isinstance(self.instrument_id, UUID):
            raise TypeError("instrument_id must be a UUID")
        if type(self.feature_as_of) is not date:
            raise TypeError("feature_as_of must be a datetime.date")
        if (
            not isinstance(self.cutoff_at, datetime)
            or self.cutoff_at.tzinfo is None
            or self.cutoff_at.utcoffset() is None
        ):
            raise ValueError("cutoff_at must be timezone-aware")
        if self.feature_as_of > self.cutoff_at.astimezone(_IST).date():
            raise ValueError("feature_as_of cannot be after the forecast cutoff")
        if not isinstance(self.data_grade, ForecastDataGrade):
            raise TypeError("data_grade must be a ForecastDataGrade")
        if (
            not isinstance(self.out_of_distribution_score, Decimal)
            or not self.out_of_distribution_score.is_finite()
            or not Decimal("0") <= self.out_of_distribution_score <= Decimal("1")
        ):
            raise ValueError("out_of_distribution_score must be a finite Decimal in [0, 1]")
        if (
            not isinstance(self.estimated_round_trip_cost, Decimal)
            or not self.estimated_round_trip_cost.is_finite()
            or self.estimated_round_trip_cost < 0
        ):
            raise ValueError("estimated_round_trip_cost must be a finite non-negative Decimal")
        if not isinstance(self.duration, DurationDistribution):
            raise TypeError("duration must be a DurationDistribution")


@dataclass(frozen=True)
class PITFeatureForecastResult:
    forecast: DistributionalForecast
    input_snapshot_id: str
    feature_revision_ids: tuple[str, ...]
    source_ids: tuple[str, ...]
    source_hashes: tuple[str, ...]


class PITFeatureForecastBuilder:
    """Query a single effective PIT feature vector and apply a frozen model."""

    def __init__(
        self,
        feature_store: PITFeatureStore,
        forecaster: PITDistributionalForecaster,
    ) -> None:
        if not isinstance(feature_store, PITFeatureStore):
            raise TypeError("feature_store must be a PITFeatureStore")
        if not isinstance(forecaster, PITDistributionalForecaster):
            raise TypeError("forecaster must be a PITDistributionalForecaster")
        if tuple(forecaster.point_model.feature_names) != tuple(sorted(_REQUIRED_FEATURES)):
            raise ValueError(
                "forecast builder requires the canonical five-feature schema "
                f"{tuple(sorted(_REQUIRED_FEATURES))}; model has {forecaster.point_model.feature_names}"
            )
        self.feature_store = feature_store
        self.forecaster = forecaster

    def build(
        self,
        request: PITFeatureForecastRequest,
        *,
        mode: TemporalMode,
        approval: PITCalibrationApproval | None = None,
    ) -> PITFeatureForecastResult:
        if not isinstance(request, PITFeatureForecastRequest):
            raise TypeError("request must be a PITFeatureForecastRequest")
        if not isinstance(mode, TemporalMode):
            raise TypeError("mode must be an explicit TemporalMode")
        if request.feature_as_of <= self.forecaster.evaluation_end:
            raise ValueError(
                "feature_as_of must follow the frozen evaluation window; "
                "retrospective forecasts are not permitted"
            )
        # Feature engineering records the vector at the exchange close. Querying
        # that exact effective instant prevents a later session from leaking in.
        effective_at = datetime.combine(request.feature_as_of, time(15, 30), _IST)
        values = self.feature_store.query_required(
            request.instrument_id,
            self.forecaster.point_model.feature_names,
            knowledge_cutoff=request.cutoff_at,
            effective_at=effective_at,
            mode=mode,
        )
        if set(values) != set(_REQUIRED_FEATURES):
            raise ValueError("stored PIT feature schema does not match the canonical forecast schema")
        if any(value.feature_version != self.forecaster.point_model.feature_version for value in values.values()):
            raise ValueError("stored PIT feature version does not match the frozen forecast model")
        if any(value.effective_at.astimezone(_IST).date() != request.feature_as_of for value in values.values()):
            raise ValueError("stored PIT features do not belong to the requested feature_as_of session")
        if any(value.availability_uncertain for value in values.values()):
            raise ValueError("uncertain PIT feature availability is not eligible for forecast construction")
        if mode is TemporalMode.HISTORICAL_PUBLIC and any(
            value.public_available_at is None or value.public_available_at > request.cutoff_at
            for value in values.values()
        ):
            raise ValueError("historical-public feature availability is not proven by the forecast cutoff")
        input_ids = {value.input_snapshot_id for value in values.values()}
        if len(input_ids) != 1:
            raise ValueError("forecast feature vector combines different input snapshots")
        input_snapshot_id = next(iter(input_ids))
        if len(input_snapshot_id) != 64 or any(char not in "0123456789abcdef" for char in input_snapshot_id):
            raise ValueError("feature input_snapshot_id must be a lowercase SHA-256 digest")
        features = {name: value.value for name, value in values.items()}
        provenance = {
            "model_id": self.forecaster.model_id,
            "instrument_id": str(request.instrument_id),
            "feature_as_of": request.feature_as_of.isoformat(),
            "cutoff_at": request.cutoff_at.isoformat(),
            "input_snapshot_id": input_snapshot_id,
            "feature_revision_ids": sorted(value.revision_id for value in values.values()),
            "data_grade": request.data_grade.value,
            "out_of_distribution_score": str(request.out_of_distribution_score),
            "estimated_round_trip_cost": str(request.estimated_round_trip_cost),
            "duration": {
                "expected_sessions": str(request.duration.expected_sessions),
                "q10_sessions": str(request.duration.q10_sessions),
                "q50_sessions": str(request.duration.q50_sessions),
                "q90_sessions": str(request.duration.q90_sessions),
                "probability_thesis_invalidated_before_horizon": (
                    str(request.duration.probability_thesis_invalidated_before_horizon)
                    if request.duration.probability_thesis_invalidated_before_horizon is not None else None
                ),
            },
        }
        digest = hashlib.sha256(
            json.dumps(provenance, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
        ).hexdigest()
        snapshot_id = uuid5(_FORECAST_NAMESPACE, digest)
        forecast = self.forecaster.predict(
            request.instrument_id,
            features,
            feature_as_of=request.feature_as_of,
            cutoff_at=request.cutoff_at,
            snapshot_id=snapshot_id,
            data_grade=request.data_grade,
            out_of_distribution_score=request.out_of_distribution_score,
            estimated_round_trip_cost=request.estimated_round_trip_cost,
            duration=request.duration,
            approval=approval,
        )
        forecast_id = uuid5(_FORECAST_NAMESPACE, "forecast:" + digest)
        forecast = replace(forecast, forecast_id=forecast_id)
        return PITFeatureForecastResult(
            forecast=forecast,
            input_snapshot_id=input_snapshot_id,
            feature_revision_ids=tuple(sorted(value.revision_id for value in values.values())),
            source_ids=tuple(sorted({value.source_id for value in values.values()})),
            source_hashes=tuple(sorted({value.source_hash for value in values.values()})),
        )


def forecast_to_paper_bundle_dict(forecast: DistributionalForecast) -> dict:
    """Serialize a forecast using the strict paper-cycle bundle schema."""
    if not isinstance(forecast, DistributionalForecast):
        raise TypeError("forecast must be a DistributionalForecast")
    horizons = []
    for item in forecast.horizons:
        calibration = item.calibration
        horizons.append({
            "horizon_sessions": item.horizon_sessions,
            "expected_return": str(item.expected_return),
            "median_return": str(item.median_return),
            "quantiles": [
                {"level": str(point.level), "value": str(point.value)}
                for point in item.quantiles
            ],
            "expected_shortfall_05": str(item.expected_shortfall_05),
            "probability_positive": str(item.probability_positive),
            "duration": {
                "expected_sessions": str(item.duration.expected_sessions),
                "q10_sessions": str(item.duration.q10_sessions),
                "q50_sessions": str(item.duration.q50_sessions),
                "q90_sessions": str(item.duration.q90_sessions),
                "probability_thesis_invalidated_before_horizon": (
                    str(item.duration.probability_thesis_invalidated_before_horizon)
                    if item.duration.probability_thesis_invalidated_before_horizon is not None else None
                ),
            },
            "calibration": None if calibration is None else {
                "sample_count": calibration.sample_count,
                "calibrated": calibration.calibrated,
                "method": calibration.method,
                "training_cutoff": calibration.training_cutoff.isoformat(),
                "evaluation_start": calibration.evaluation_start.isoformat(),
                "evaluation_end": calibration.evaluation_end.isoformat(),
                "brier_score": str(calibration.brier_score) if calibration.brier_score is not None else None,
                "conformal_interval_coverage": (
                    str(calibration.conformal_interval_coverage)
                    if calibration.conformal_interval_coverage is not None else None
                ),
                "nominal_interval_coverage": (
                    str(calibration.nominal_interval_coverage)
                    if calibration.nominal_interval_coverage is not None else None
                ),
                "mean_absolute_calibration_error": (
                    str(calibration.mean_absolute_calibration_error)
                    if calibration.mean_absolute_calibration_error is not None else None
                ),
                "horizon_sessions": calibration.horizon_sessions,
                "model_version": calibration.model_version,
            },
            "probability_right_tail": (
                str(item.probability_right_tail) if item.probability_right_tail is not None else None
            ),
            "right_tail_threshold": (
                str(item.right_tail_threshold) if item.right_tail_threshold is not None else None
            ),
        })
    return {
        "instrument_id": str(forecast.instrument_id),
        "forecast_id": str(forecast.forecast_id),
        "cutoff_at": forecast.cutoff_at.isoformat(),
        "model_version": forecast.model_version,
        "feature_version": forecast.feature_version,
        "snapshot_id": str(forecast.snapshot_id),
        "data_grade": forecast.data_grade.value,
        "out_of_distribution_score": str(forecast.out_of_distribution_score),
        "estimated_round_trip_cost": str(forecast.estimated_round_trip_cost),
        "horizons": horizons,
        "invalidation_triggers": list(forecast.invalidation_triggers),
    }
