"""Tests for a three-period point-in-time distributional forecast pipeline."""
from dataclasses import replace
import json
import stat
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from uuid import UUID, uuid4

import pytest

from quant_next.discovery.forecast import (
    DurationDistribution,
    ForecastDataGrade,
)
from quant_next.evaluation.pit_distributional_forecaster import (
    PITCalibrationApproval,
    PITDistributionalConfig,
    PITDistributionalForecaster,
)
from quant_next.evaluation.pit_linear_baseline import (
    PITLinearRidgeConfig,
    PITTrainingExample,
)


def _examples(count=50):
    rows = []
    base = date(2020, 1, 1)
    for sample in range(count):
        feature_day = base + timedelta(days=sample * 45)
        momentum = Decimal(sample % 13 - 6) / Decimal("100")
        for security in range(6):
            instrument_id = UUID(int=security + 1)
            volatility = Decimal((sample * 3 + security) % 11 + 1) / Decimal("100")
            trend = Decimal((sample * 7 + security * 2) % 17 - 8) / Decimal("100")
            noise = Decimal((sample * 5 + security * 3) % 9 - 4) / Decimal("10000")
            target = (
                Decimal("0.08") * momentum
                - Decimal("0.05") * volatility
                + Decimal("0.03") * trend
                + noise
            )
            rows.append(PITTrainingExample(
                instrument_id=instrument_id,
                feature_as_of=feature_day,
                target_start=feature_day + timedelta(days=1),
                target_end=feature_day + timedelta(days=30),
                target_horizon_sessions=21,
                feature_snapshot_id=sha256(
                    f"{security}:{sample}".encode()
                ).hexdigest(),
                feature_version="pit-feature-v1",
                features={
                    "momentum_12_1": momentum,
                    "realized_volatility_63": volatility,
                    "price_vs_sma_50": trend,
                },
                target_return=target,
            ))
    return tuple(rows)


def _fit():
    return PITDistributionalForecaster.fit(
        _examples(),
        training_cutoff=date(2022, 1, 1),
        evaluation_start=date(2023, 7, 1),
        evaluation_cutoff=date(2026, 1, 1),
        config=PITDistributionalConfig(
            ridge=PITLinearRidgeConfig(
                ridge_alpha=Decimal("0.01"),
                minimum_samples=30,
            ),
            minimum_residual_samples=40,
            minimum_evaluation_samples=40,
        ),
    )


def _duration():
    return DurationDistribution(
        expected_sessions=Decimal("63"),
        q10_sessions=Decimal("21"),
        q50_sessions=Decimal("63"),
        q90_sessions=Decimal("126"),
    )


def _predict(model, approval=None):
    return model.predict(
        UUID(int=101),
        {
            "momentum_12_1": Decimal("0.08"),
            "realized_volatility_63": Decimal("0.04"),
            "price_vs_sma_50": Decimal("0.03"),
        },
        feature_as_of=date(2026, 5, 1),
        cutoff_at=datetime(2026, 5, 1, 15, 30, tzinfo=timezone.utc),
        snapshot_id=uuid4(),
        data_grade=ForecastDataGrade.VERIFIED_PIT,
        out_of_distribution_score=Decimal("0.05"),
        estimated_round_trip_cost=Decimal("0.002"),
        duration=_duration(),
        approval=approval,
    )


def test_distributional_model_uses_disjoint_chronological_training_calibration_and_evaluation():
    model = _fit()
    report = model.training_report

    assert report.training_cutoff == date(2022, 1, 1)
    assert report.residual_pool_end < date(2023, 7, 1)
    assert report.evaluation_end < date(2026, 1, 1)
    assert report.training_sample_count >= 30
    assert report.residual_sample_count >= 40
    assert report.evaluation_sample_count >= 40
    assert report.calibration.metrics.calibrated is False
    assert report.calibration.metrics.training_cutoff == report.training_cutoff
    assert report.calibration.metrics.model_version == report.model_version
    assert len(report.evaluation_report_sha256) == 64
    assert model.allocation_eligible is False


def test_forecast_is_distributional_but_remains_ineligible_without_reviewer_attestation():
    model = _fit()
    forecast = _predict(model)

    horizon = forecast.horizon(21)
    assert len(horizon.quantiles) == 5
    assert tuple(point.level for point in horizon.quantiles) == (
        Decimal("0.05"), Decimal("0.25"), Decimal("0.50"),
        Decimal("0.75"), Decimal("0.95"),
    )
    assert all(
        left.value <= right.value
        for left, right in zip(horizon.quantiles, horizon.quantiles[1:])
    )
    assert horizon.calibration.calibrated is False
    eligible, reason = forecast.allocation_eligibility(21)
    assert not eligible
    assert "not approved" in reason


def test_exact_reviewer_attestation_can_approve_only_the_frozen_model_report():
    model = _fit()
    approval = PITCalibrationApproval(
        model_id=model.model_id,
        evaluation_report_sha256=model.training_report.evaluation_report_sha256,
        reviewer_ref="review:investment-risk-committee-2026-05",
        approved_at=datetime(2026, 4, 30, 10, tzinfo=timezone.utc),
        rationale="Independent review of the frozen holdout report.",
    )
    forecast = _predict(model, approval)
    assert forecast.horizon(21).calibration.calibrated is True
    assert f"reviewed:{approval.reviewer_ref}" in forecast.horizon(21).calibration.method
    eligible, reason = forecast.allocation_eligibility(
        21, minimum_calibration_samples=40
    )
    # Reviewer attestation does not bypass independent numerical quality gates.
    assert eligible is False
    assert reason != "forecast calibration is not approved"


def test_future_dated_calibration_approval_cannot_be_used():
    model = _fit()
    approval = PITCalibrationApproval(
        model_id=model.model_id,
        evaluation_report_sha256=model.training_report.evaluation_report_sha256,
        reviewer_ref="review:future",
        approved_at=datetime(2026, 5, 2, 10, tzinfo=timezone.utc),
        rationale="This approval is later than the forecast timestamp.",
    )
    with pytest.raises(ValueError, match="cannot be later than the forecast cutoff"):
        _predict(model, approval)


def test_approval_for_another_model_or_report_is_rejected():
    model = _fit()
    approval = PITCalibrationApproval(
        model_id="another-model",
        evaluation_report_sha256=model.training_report.evaluation_report_sha256,
        reviewer_ref="reviewer:1",
        approved_at=datetime(2026, 5, 2, 10, tzinfo=timezone.utc),
        rationale="test",
    )
    with pytest.raises(ValueError, match="model_id does not match"):
        _predict(model, approval)

    wrong_report = replace(
        approval,
        model_id=model.model_id,
        evaluation_report_sha256="0" * 64,
    )
    with pytest.raises(ValueError, match="frozen evaluation report"):
        _predict(model, wrong_report)


def test_forecast_cutoff_must_follow_holdout_and_feature_snapshot_cannot_be_future():
    model = _fit()
    args = dict(
        instrument_id=UUID(int=101),
        features={
            "momentum_12_1": Decimal("0.08"),
            "realized_volatility_63": Decimal("0.04"),
            "price_vs_sma_50": Decimal("0.03"),
        },
        feature_as_of=date(2026, 5, 1),
        snapshot_id=uuid4(),
        data_grade=ForecastDataGrade.VERIFIED_PIT,
        out_of_distribution_score=Decimal("0.05"),
        estimated_round_trip_cost=Decimal("0.002"),
        duration=_duration(),
    )
    with pytest.raises(ValueError, match="must follow the frozen evaluation window"):
        model.predict(
            **{**args, "feature_as_of": model.evaluation_end},
            cutoff_at=datetime.combine(model.evaluation_end, datetime.min.time(), tzinfo=timezone.utc),
        )
    with pytest.raises(ValueError, match="no later than forecast cutoff"):
        model.predict(
            **{**args, "feature_as_of": date(2026, 5, 2)},
            cutoff_at=datetime(2026, 5, 1, 15, 30, tzinfo=timezone.utc),
        )


def test_model_and_calibration_hashes_are_deterministic_under_input_reordering():
    examples = _examples()
    kwargs = dict(
        training_cutoff=date(2022, 1, 1),
        evaluation_start=date(2023, 7, 1),
        evaluation_cutoff=date(2026, 1, 1),
        config=PITDistributionalConfig(
            ridge=PITLinearRidgeConfig(
                ridge_alpha=Decimal("0.01"),
                minimum_samples=30,
            ),
            minimum_residual_samples=40,
            minimum_evaluation_samples=40,
        ),
    )
    first = PITDistributionalForecaster.fit(examples, **kwargs)
    second = PITDistributionalForecaster.fit(tuple(reversed(examples)), **kwargs)
    assert first.model_id == second.model_id
    assert first.training_report.evaluation_report_sha256 == (
        second.training_report.evaluation_report_sha256
    )


@pytest.mark.parametrize(
    ("training_cutoff", "evaluation_start", "evaluation_cutoff"),
    [
        (date(2023, 1, 1), date(2022, 1, 1), date(2026, 1, 1)),
        (date(2022, 1, 1), date(2023, 7, 1), date(2023, 7, 1)),
    ],
)
def test_split_boundaries_must_be_strictly_ordered(
    training_cutoff, evaluation_start, evaluation_cutoff
):
    with pytest.raises(ValueError, match="required split order"):
        PITDistributionalForecaster.fit(
            _examples(),
            training_cutoff=training_cutoff,
            evaluation_start=evaluation_start,
            evaluation_cutoff=evaluation_cutoff,
            config=PITDistributionalConfig(
                ridge=PITLinearRidgeConfig(minimum_samples=30),
                minimum_residual_samples=40,
                minimum_evaluation_samples=40,
            ),
        )



def test_forecaster_is_available_through_lazy_evaluation_package_export():
    from quant_next.evaluation import PITDistributionalForecaster as Exported

    assert Exported is PITDistributionalForecaster



def test_forecast_model_artifact_roundtrips_as_private_digest_checked_json(tmp_path):
    model = _fit()
    artifact_path = tmp_path / "models" / "pit-model.json"
    digest = model.save(artifact_path)

    assert len(digest) == 64
    assert stat.S_IMODE(artifact_path.stat().st_mode) == 0o600
    restored = PITDistributionalForecaster.load(artifact_path)
    assert restored.model_id == model.model_id
    assert restored.model_version == model.model_version
    assert restored.residuals == model.residuals
    assert restored.training_report.evaluation_report_sha256 == (
        model.training_report.evaluation_report_sha256
    )

    original_forecast = _predict(model)
    restored_forecast = _predict(restored)
    original_horizon = original_forecast.horizon(21)
    restored_horizon = restored_forecast.horizon(21)
    assert original_horizon.expected_return == restored_horizon.expected_return
    assert original_horizon.expected_shortfall_05 == restored_horizon.expected_shortfall_05
    assert tuple(point.value for point in original_horizon.quantiles) == tuple(
        point.value for point in restored_horizon.quantiles
    )
    assert restored_horizon.calibration.calibrated is False


def test_forecast_model_artifact_detects_payload_tampering(tmp_path):
    model = _fit()
    payload = model.to_dict()
    payload["residuals"][0] = str(Decimal(payload["residuals"][0]) + Decimal("0.01"))

    with pytest.raises(ValueError, match="integrity digest is invalid"):
        PITDistributionalForecaster.from_dict(payload)


def test_forecast_model_artifact_rejects_unsupported_schema(tmp_path):
    model = _fit()
    payload = model.to_dict()
    payload["schema_version"] = 99
    # Recompute the digest to exercise version rejection rather than integrity.
    payload.pop("artifact_sha256")
    from quant_next.evaluation.pit_distributional_forecaster import _sha256
    payload["artifact_sha256"] = _sha256(payload)

    with pytest.raises(ValueError, match="unsupported forecast artifact schema_version"):
        PITDistributionalForecaster.from_dict(payload)


def test_forecast_features_must_postdate_frozen_evaluation_window():
    model = _fit()
    with pytest.raises(ValueError, match="retrospective prediction"):
        model.predict(
            UUID(int=101),
            {
                "momentum_12_1": Decimal("0.08"),
                "realized_volatility_63": Decimal("0.04"),
                "price_vs_sma_50": Decimal("0.03"),
            },
            feature_as_of=model.evaluation_end,
            cutoff_at=datetime(2026, 5, 1, 15, 30, tzinfo=timezone.utc),
            snapshot_id=uuid4(),
            data_grade=ForecastDataGrade.VERIFIED_PIT,
            out_of_distribution_score=Decimal("0.05"),
            estimated_round_trip_cost=Decimal("0.002"),
            duration=_duration(),
        )


def test_forecast_features_cannot_be_from_inside_calibration_or_oos_period():
    model = _fit()
    with pytest.raises(ValueError, match="retrospective prediction"):
        _predict_with_feature_date(model, model.evaluation_end - timedelta(days=1))


def _predict_with_feature_date(model, feature_day):
    return model.predict(
        UUID(int=101),
        {
            "momentum_12_1": Decimal("0.08"),
            "realized_volatility_63": Decimal("0.04"),
            "price_vs_sma_50": Decimal("0.03"),
        },
        feature_as_of=feature_day,
        cutoff_at=datetime(2026, 5, 1, 15, 30, tzinfo=timezone.utc),
        snapshot_id=uuid4(),
        data_grade=ForecastDataGrade.VERIFIED_PIT,
        out_of_distribution_score=Decimal("0.05"),
        estimated_round_trip_cost=Decimal("0.002"),
        duration=_duration(),
    )
