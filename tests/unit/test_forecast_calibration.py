"""Tests for chronological forecast calibration diagnostics."""
from datetime import date, timedelta
from decimal import Decimal

import pytest

from quant_next.evaluation.forecast_calibration import (
    ForecastCalibrationObservation,
    evaluate_forecast_calibration,
)


def _observation(day, realized, expected=None, *, horizon_sessions=21, model_version="calibration-fixture-v1"):
    start = date(2025, 1, day)
    return ForecastCalibrationObservation(
        forecast_date=start,
        realization_date=start + timedelta(days=21),
        expected_return=Decimal(expected if expected is not None else realized),
        probability_positive=Decimal("0.8"),
        quantile_values=(
            Decimal("-0.10"), Decimal("-0.05"), Decimal("0"),
            Decimal("0.05"), Decimal("0.10"),
        ),
        realized_return=Decimal(realized),
        horizon_sessions=horizon_sessions,
        model_version=model_version,
    )


def test_forecast_calibration_reports_oof_metrics_without_auto_approval():
    rows = (
        _observation(1, "0.02", "0.01"),
        _observation(2, "-0.01", "0.00"),
        _observation(3, "0.08", "0.05"),
        _observation(4, "-0.04", "-0.02"),
    )
    report = evaluate_forecast_calibration(
        rows, training_cutoff=date(2024, 12, 31)
    )

    assert report.metrics.sample_count == 4
    assert report.metrics.calibrated is False
    assert report.metrics.brier_score is not None
    assert report.metrics.conformal_interval_coverage == Decimal("1")
    assert report.metrics.nominal_interval_coverage == Decimal("0.90")
    assert len(report.quantile_hit_rates) == 5
    assert report.mean_pinball_loss >= 0
    assert report.expected_return_mae == Decimal("0.0175")
    assert report.observed_positive_rate == Decimal("0.5")


def test_forecast_calibration_rejects_future_training_cutoff_and_unordered_rows():
    rows = (_observation(2, "0.01"), _observation(3, "0.02"))
    with pytest.raises(ValueError, match="training_cutoff"):
        evaluate_forecast_calibration(rows, training_cutoff=date(2025, 1, 2))
    with pytest.raises(ValueError, match="ordered"):
        evaluate_forecast_calibration(tuple(reversed(rows)), training_cutoff=date(2024, 12, 31))


def test_forecast_calibration_rejects_invalid_quantiles_and_outcomes():
    with pytest.raises(ValueError, match="non-decreasing"):
        ForecastCalibrationObservation(
            date(2025, 1, 1), date(2025, 1, 22), Decimal("0"), Decimal("0.5"),
            (Decimal("-0.1"), Decimal("0"), Decimal("-0.01"), Decimal("0.1"), Decimal("0.2")),
            Decimal("0"), 21, "calibration-fixture-v1",
        )
    with pytest.raises(ValueError, match="must follow"):
        ForecastCalibrationObservation(
            date(2025, 1, 2), date(2025, 1, 2), Decimal("0"), Decimal("0.5"),
            (Decimal("-0.1"), Decimal("-0.05"), Decimal("0"), Decimal("0.05"), Decimal("0.1")),
            Decimal("0"), 21, "calibration-fixture-v1",
        )


def test_forecast_calibration_requires_nonempty_data_and_separate_approval():
    with pytest.raises(ValueError, match="at least one"):
        evaluate_forecast_calibration([], training_cutoff=date(2024, 12, 31))

def test_forecast_calibration_rejects_mixed_horizons_or_model_versions():
    rows = (
        _observation(1, "0.02"),
        _observation(2, "-0.01", horizon_sessions=63),
    )
    with pytest.raises(ValueError, match="single horizon and model version"):
        evaluate_forecast_calibration(
            rows, training_cutoff=date(2024, 12, 31)
        )

    rows = (
        _observation(1, "0.02"),
        _observation(2, "-0.01", model_version="other-model"),
    )
    with pytest.raises(ValueError, match="single horizon and model version"):
        evaluate_forecast_calibration(
            rows, training_cutoff=date(2024, 12, 31)
        )
