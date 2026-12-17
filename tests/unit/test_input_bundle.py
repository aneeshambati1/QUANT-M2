"""Tests for strict paper input-bundle calibration provenance."""
import pytest

from quant_next.bot.input_bundle import PaperBundleError, _parse_calibration


def _calibration():
    return {
        "sample_count": 250,
        "calibrated": True,
        "method": "chronological_oof",
        "training_cutoff": "2024-01-01",
        "evaluation_start": "2024-01-02",
        "evaluation_end": "2024-12-31",
        "conformal_interval_coverage": "0.90",
        "nominal_interval_coverage": "0.90",
        "mean_absolute_calibration_error": "0.02",
        "horizon_sessions": 63,
        "model_version": "forecast-v1",
    }


def test_paper_bundle_calibration_requires_horizon_and_model_provenance():
    parsed = _parse_calibration(_calibration(), "forecast.calibration")
    assert parsed.horizon_sessions == 63
    assert parsed.model_version == "forecast-v1"

    missing_horizon = _calibration()
    del missing_horizon["horizon_sessions"]
    with pytest.raises(PaperBundleError, match="horizon_sessions is required"):
        _parse_calibration(missing_horizon, "forecast.calibration")

    missing_model = _calibration()
    del missing_model["model_version"]
    with pytest.raises(PaperBundleError, match="model_version is required"):
        _parse_calibration(missing_model, "forecast.calibration")
