"""Validation tests for distributional forecast contracts and fail-closed gates."""
from datetime import date, datetime, timezone
from decimal import Decimal
from dataclasses import replace
from uuid import uuid4

import pytest

from quant_next.discovery.forecast import (
    CalibrationMetrics,
    DistributionalForecast,
    DurationDistribution,
    ForecastDataGrade,
    HorizonForecast,
    QuantileEstimate,
)


def calibration(*, calibrated=True, sample_count=250):
    return CalibrationMetrics(
        sample_count=sample_count,
        calibrated=calibrated,
        method="chronological_oof_isotonic_plus_conformal",
        training_cutoff=date(2023, 12, 31),
        evaluation_start=date(2024, 1, 1),
        evaluation_end=date(2024, 12, 31),
        horizon_sessions=63,
        model_version="ridge-quantile-v1",
        brier_score=Decimal("0.18"),
        conformal_interval_coverage=Decimal("0.91"),
        nominal_interval_coverage=Decimal("0.90"),
        mean_absolute_calibration_error=Decimal("0.02"),
    )


def horizon(*, calibration_record=None):
    return HorizonForecast(
        horizon_sessions=63,
        expected_return=Decimal("0.07"),
        median_return=Decimal("0.08"),
        quantiles=(
            QuantileEstimate(Decimal("0.05"), Decimal("-0.15")),
            QuantileEstimate(Decimal("0.25"), Decimal("-0.05")),
            QuantileEstimate(Decimal("0.50"), Decimal("0.08")),
            QuantileEstimate(Decimal("0.75"), Decimal("0.15")),
            QuantileEstimate(Decimal("0.95"), Decimal("0.30")),
        ),
        expected_shortfall_05=Decimal("-0.21"),
        probability_positive=Decimal("0.61"),
        duration=DurationDistribution(
            expected_sessions=Decimal("70"),
            q10_sessions=Decimal("10"),
            q50_sessions=Decimal("55"),
            q90_sessions=Decimal("150"),
            probability_thesis_invalidated_before_horizon=Decimal("0.12"),
        ),
        calibration=calibration_record,
        probability_right_tail=Decimal("0.08"),
        right_tail_threshold=Decimal("0.30"),
    )


def forecast(record=None, *, grade=ForecastDataGrade.VERIFIED_PIT, ood=Decimal("0.05")):
    return DistributionalForecast(
        instrument_id=uuid4(),
        cutoff_at=datetime(2025, 1, 2, 10, tzinfo=timezone.utc),
        model_version="ridge-quantile-v1",
        feature_version="pit-features-v3",
        snapshot_id=uuid4(),
        data_grade=grade,
        out_of_distribution_score=ood,
        estimated_round_trip_cost=Decimal("0.003"),
        horizons=(horizon(calibration_record=record),),
        invalidation_triggers=("earnings thesis invalidated", "PIT data correction"),
    )


def test_valid_distributional_forecast_is_not_automatically_an_attractive_trade():
    result = forecast(calibration())
    assert result.horizon(63).probability_positive == Decimal("0.61")
    assert result.allocation_eligibility(63) == (
        True,
        "calibration and data gates passed; portfolio/risk gates still apply",
    )


def test_missing_calibration_is_not_allocation_eligible():
    result = forecast(None)
    eligible, reason = result.allocation_eligibility(63)
    assert not eligible
    assert "calibration is absent" in reason


def test_uncalibrated_or_under_sampled_forecast_is_not_eligible():
    uncalibrated = forecast(calibration(calibrated=False))
    small_sample = forecast(calibration(sample_count=25))
    assert not uncalibrated.allocation_eligibility(63)[0]
    assert not small_sample.allocation_eligibility(63)[0]


def test_unverified_data_and_ood_forecasts_are_blocked():
    unverified = forecast(calibration(), grade=ForecastDataGrade.UNVERIFIED)
    ood = forecast(calibration(), ood=Decimal("0.35"))
    assert not unverified.allocation_eligibility(63)[0]
    assert not ood.allocation_eligibility(63)[0]

def test_non_verified_data_grades_are_not_allocation_eligible():
    reconstructed = forecast(calibration(), grade=ForecastDataGrade.RECONSTRUCTED)
    conservative_lag = forecast(calibration(), grade=ForecastDataGrade.CONSERVATIVE_LAG)
    assert not reconstructed.allocation_eligibility(63)[0]
    assert not conservative_lag.allocation_eligibility(63)[0]


def test_forecast_contract_rejects_invalid_ids_and_mutable_or_malformed_collections():
    valid = forecast(calibration())
    with pytest.raises(TypeError, match="IDs must be UUIDs"):
        replace(valid, forecast_id="not-a-uuid")
    with pytest.raises(ValueError, match="non-empty tuple"):
        replace(valid, horizons=list(valid.horizons))
    with pytest.raises(ValueError, match="non-empty strings"):
        replace(valid, invalidation_triggers=("valid", 7))


def test_horizon_contract_rejects_float_session_counts():
    with pytest.raises(ValueError, match="unsupported forecast horizon"):
        replace(horizon(calibration_record=calibration()), horizon_sessions=63.0)


def test_naive_cutoff_is_rejected():
    result = forecast(calibration())
    with pytest.raises(ValueError, match="timezone-aware"):
        DistributionalForecast(
            instrument_id=result.instrument_id,
            cutoff_at=datetime(2025, 1, 2, 10),
            model_version=result.model_version,
            feature_version=result.feature_version,
            snapshot_id=result.snapshot_id,
            data_grade=result.data_grade,
            out_of_distribution_score=result.out_of_distribution_score,
            estimated_round_trip_cost=result.estimated_round_trip_cost,
            horizons=result.horizons,
        )


def test_quantiles_must_be_ordered_and_median_consistent():
    valid = horizon(calibration_record=calibration())
    reversed_quantiles = tuple(reversed(valid.quantiles))
    with pytest.raises(ValueError, match="quantile levels"):
        HorizonForecast(
            horizon_sessions=63,
            expected_return=valid.expected_return,
            median_return=valid.median_return,
            quantiles=reversed_quantiles,
            expected_shortfall_05=valid.expected_shortfall_05,
            probability_positive=valid.probability_positive,
            duration=valid.duration,
            calibration=valid.calibration,
        )


def test_quantile_values_must_be_monotonic():
    valid = horizon(calibration_record=calibration())
    invalid = (
        valid.quantiles[0],
        valid.quantiles[1],
        valid.quantiles[2],
        QuantileEstimate(Decimal("0.75"), Decimal("-0.1")),
        valid.quantiles[4],
    )
    with pytest.raises(ValueError, match="non-decreasing"):
        HorizonForecast(
            horizon_sessions=63,
            expected_return=valid.expected_return,
            median_return=valid.median_return,
            quantiles=invalid,
            expected_shortfall_05=valid.expected_shortfall_05,
            probability_positive=valid.probability_positive,
            duration=valid.duration,
            calibration=valid.calibration,
        )


def test_calibration_evaluation_must_precede_forecast_cutoff():
    result = forecast(calibration())
    late_calibration = CalibrationMetrics(
        sample_count=250,
        calibrated=True,
        method="chronological_oof_isotonic_plus_conformal",
        training_cutoff=date(2024, 12, 1),
        evaluation_start=date(2025, 1, 1),
        evaluation_end=date(2025, 1, 2),
        horizon_sessions=63,
        model_version="ridge-quantile-v1",
        conformal_interval_coverage=Decimal("0.9"),
        nominal_interval_coverage=Decimal("0.9"),
    )
    late_horizon = horizon(calibration_record=late_calibration)
    with pytest.raises(ValueError, match="before the forecast cutoff"):
        DistributionalForecast(
            instrument_id=result.instrument_id,
            cutoff_at=result.cutoff_at,
            model_version=result.model_version,
            feature_version=result.feature_version,
            snapshot_id=result.snapshot_id,
            data_grade=result.data_grade,
            out_of_distribution_score=result.out_of_distribution_score,
            estimated_round_trip_cost=result.estimated_round_trip_cost,
            horizons=(late_horizon,),
        )


def test_calibration_must_be_chronological():
    with pytest.raises(ValueError, match="must precede"):
        CalibrationMetrics(
            sample_count=100,
            calibrated=True,
            method="invalid",
            training_cutoff=date(2024, 1, 1),
            evaluation_start=date(2024, 1, 1),
            evaluation_end=date(2024, 3, 1),
            horizon_sessions=63,
            model_version="ridge-quantile-v1",
        )


def test_supported_horizons_are_enforced_and_duplicates_rejected():
    valid = horizon(calibration_record=calibration())
    with pytest.raises(ValueError, match="unsupported"):
        HorizonForecast(
            horizon_sessions=30,
            expected_return=valid.expected_return,
            median_return=valid.median_return,
            quantiles=valid.quantiles,
            expected_shortfall_05=valid.expected_shortfall_05,
            probability_positive=valid.probability_positive,
            duration=valid.duration,
            calibration=valid.calibration,
        )
    with pytest.raises(ValueError, match="duplicate"):
        DistributionalForecast(
            instrument_id=uuid4(),
            cutoff_at=datetime(2025, 1, 2, 10, tzinfo=timezone.utc),
            model_version="v1",
            feature_version="f1",
            snapshot_id=uuid4(),
            data_grade=ForecastDataGrade.VERIFIED_PIT,
            out_of_distribution_score=Decimal("0.1"),
            estimated_round_trip_cost=Decimal("0.003"),
            horizons=(valid, valid),
        )


def test_non_finite_forecast_values_fail_closed():
    from quant_next.discovery.forecast import QuantileEstimate

    with pytest.raises(ValueError, match="finite Decimal"):
        QuantileEstimate(Decimal("0.05"), Decimal("NaN"))
    with pytest.raises(ValueError, match="finite Decimal"):
        forecast(calibration()).__class__(
            instrument_id=uuid4(),
            cutoff_at=datetime(2025, 1, 2, 10, tzinfo=timezone.utc),
            model_version="v1",
            feature_version="f1",
            snapshot_id=uuid4(),
            data_grade=ForecastDataGrade.VERIFIED_PIT,
            out_of_distribution_score=Decimal("Infinity"),
            estimated_round_trip_cost=Decimal("0.001"),
            horizons=(horizon(calibration_record=calibration()),),
        )


def test_non_finite_calibration_metrics_are_rejected():
    with pytest.raises(ValueError, match="finite Decimal"):
        CalibrationMetrics(
            sample_count=100,
            calibrated=True,
            method="chronological_oof",
            training_cutoff=date(2023, 12, 31),
            evaluation_start=date(2024, 1, 1),
            evaluation_end=date(2024, 6, 30),
            horizon_sessions=63,
            model_version="ridge-quantile-v1",
            brier_score=Decimal("NaN"),
        )


def test_bad_empirical_coverage_is_not_allocation_eligible():
    record = CalibrationMetrics(
        sample_count=250,
        calibrated=True,
        method="chronological_oof_plus_conformal",
        training_cutoff=date(2023, 12, 31),
        evaluation_start=date(2024, 1, 1),
        evaluation_end=date(2024, 12, 31),
        horizon_sessions=63,
        model_version="ridge-quantile-v1",
        conformal_interval_coverage=Decimal("0.70"),
        nominal_interval_coverage=Decimal("0.90"),
        mean_absolute_calibration_error=Decimal("0.03"),
    )
    eligible, reason = forecast(record).allocation_eligibility(63)
    assert not eligible
    assert "nominal-coverage tolerance" in reason


def test_missing_quantile_calibration_error_is_not_allocation_eligible():
    record = CalibrationMetrics(
        sample_count=250,
        calibrated=True,
        method="chronological_oof_plus_conformal",
        training_cutoff=date(2023, 12, 31),
        evaluation_start=date(2024, 1, 1),
        evaluation_end=date(2024, 12, 31),
        horizon_sessions=63,
        model_version="ridge-quantile-v1",
        conformal_interval_coverage=Decimal("0.90"),
        nominal_interval_coverage=Decimal("0.90"),
    )
    eligible, reason = forecast(record).allocation_eligibility(63)
    assert not eligible
    assert "mean absolute calibration error is not reported" in reason


def test_high_quantile_calibration_error_is_not_allocation_eligible():
    record = CalibrationMetrics(
        sample_count=250,
        calibrated=True,
        method="chronological_oof_plus_conformal",
        training_cutoff=date(2023, 12, 31),
        evaluation_start=date(2024, 1, 1),
        evaluation_end=date(2024, 12, 31),
        horizon_sessions=63,
        model_version="ridge-quantile-v1",
        conformal_interval_coverage=Decimal("0.90"),
        nominal_interval_coverage=Decimal("0.90"),
        mean_absolute_calibration_error=Decimal("0.20"),
    )
    eligible, reason = forecast(record).allocation_eligibility(63)
    assert not eligible
    assert "exceeds the configured tolerance" in reason

def test_allocation_requires_calibration_horizon_and_model_provenance():
    valid = forecast(calibration())
    original = valid.horizons[0]

    missing_horizon = replace(
        original,
        calibration=replace(original.calibration, horizon_sessions=None),
    )
    missing_model = replace(
        original,
        calibration=replace(original.calibration, model_version=None),
    )
    assert not replace(valid, horizons=(missing_horizon,)).allocation_eligibility(63)[0]
    assert not replace(valid, horizons=(missing_model,)).allocation_eligibility(63)[0]

    with pytest.raises(ValueError, match="calibration horizon does not match"):
        replace(
            valid,
            horizons=(replace(
                original,
                calibration=replace(original.calibration, horizon_sessions=21),
            ),),
        )
    with pytest.raises(ValueError, match="calibration model version does not match"):
        replace(
            valid,
            horizons=(replace(
                original,
                calibration=replace(original.calibration, model_version="different-model"),
            ),),
        )
