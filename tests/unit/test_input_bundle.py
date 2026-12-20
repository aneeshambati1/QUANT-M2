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


from datetime import date, datetime, timezone

from quant_next.bot.input_bundle import _validate_market_restrictions_cutoff
from quant_next.paper.market_restrictions import MarketExecutionRestrictions


def _restriction_snapshot(**overrides):
    values = {
        "trade_date": date(2026, 12, 18),
        "market_status": "OPEN",
        "buy_allowed": True,
        "sell_allowed": True,
        "source_ref": "exchange-restrictions-fixture",
        "source_sha256": "a" * 64,
        "public_available_at": datetime(2026, 12, 18, 9, 0, tzinfo=timezone.utc),
        "system_ingested_at": datetime(2026, 12, 18, 9, 1, tzinfo=timezone.utc),
    }
    values.update(overrides)
    return MarketExecutionRestrictions(**values)


def test_market_restriction_evidence_must_be_available_by_decision_cutoff():
    cutoff = datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc)
    _validate_market_restrictions_cutoff(
        _restriction_snapshot(), cutoff, "quotes[0].market_restrictions"
    )

    with pytest.raises(PaperBundleError, match="public_available_at exceeds"):
        _validate_market_restrictions_cutoff(
            _restriction_snapshot(
                public_available_at=datetime(2026, 12, 18, 10, 1, tzinfo=timezone.utc),
                system_ingested_at=datetime(2026, 12, 18, 10, 2, tzinfo=timezone.utc),
            ),
            cutoff,
            "quotes[0].market_restrictions",
        )

    with pytest.raises(PaperBundleError, match="system_ingested_at exceeds"):
        _validate_market_restrictions_cutoff(
            _restriction_snapshot(
                system_ingested_at=datetime(2026, 12, 18, 10, 1, tzinfo=timezone.utc),
            ),
            cutoff,
            "quotes[0].market_restrictions",
        )


def test_market_restriction_evidence_must_match_decision_session():
    with pytest.raises(PaperBundleError, match="trade_date must match"):
        _validate_market_restrictions_cutoff(
            _restriction_snapshot(trade_date=date(2026, 12, 17)),
            datetime(2026, 12, 18, 10, 0, tzinfo=timezone.utc),
            "quotes[0].market_restrictions",
        )
