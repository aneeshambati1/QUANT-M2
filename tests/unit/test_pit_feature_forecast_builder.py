"""Tests for deterministic, availability-aware PIT feature forecast assembly."""
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from quant_next.discovery.forecast import DurationDistribution, ForecastDataGrade
from quant_next.evaluation.pit_distributional_forecaster import (
    PITDistributionalConfig,
    PITDistributionalForecaster,
)
from quant_next.evaluation.pit_feature_forecast_builder import (
    PITFeatureForecastBuilder,
    PITFeatureForecastRequest,
    forecast_to_paper_bundle_dict,
)
from quant_next.evaluation.pit_linear_baseline import (
    PITLinearRidgeConfig,
    PITTrainingExample,
)
from quant_next.truth.pit_feature_store import PITFeatureSnapshot, PITFeatureStore
from quant_next.truth.pit_model import TemporalMode
from quant_next.truth.pit_store import PersistentPITStore

IST = ZoneInfo("Asia/Kolkata")
FEATURES = (
    "average_daily_turnover_20",
    "momentum_12_1",
    "price_vs_sma_50",
    "realized_volatility_63",
    "short_term_reversal_1m",
)


def _fit():
    rows = []
    base = date(2020, 1, 1)
    for sample in range(50):
        feature_day = base + timedelta(days=sample * 45)
        for security in range(6):
            instrument = UUID(int=security + 1)
            momentum = Decimal(sample % 13 - 6) / Decimal("100")
            reversal = Decimal((sample * 2 + security) % 9 - 4) / Decimal("100")
            volatility = Decimal((sample * 3 + security) % 11 + 1) / Decimal("100")
            turnover = Decimal((sample * 5 + security) % 19 + 2) / Decimal("100")
            trend = Decimal((sample * 7 + security * 2) % 17 - 8) / Decimal("100")
            noise = Decimal((sample * 5 + security * 3) % 9 - 4) / Decimal("10000")
            target = (
                Decimal("0.08") * momentum
                - Decimal("0.05") * volatility
                + Decimal("0.03") * trend
                + Decimal("0.02") * reversal
                + Decimal("0.001") * turnover
                + noise
            )
            rows.append(PITTrainingExample(
                instrument_id=instrument,
                feature_as_of=feature_day,
                target_start=feature_day + timedelta(days=1),
                target_end=feature_day + timedelta(days=30),
                target_horizon_sessions=21,
                feature_snapshot_id=sha256(f"feature:{security}:{sample}".encode()).hexdigest(),
                feature_version="pit-feature-engineering-v1",
                features={
                    "average_daily_turnover_20": turnover,
                    "momentum_12_1": momentum,
                    "price_vs_sma_50": trend,
                    "realized_volatility_63": volatility,
                    "short_term_reversal_1m": reversal,
                },
                target_return=target,
            ))
    return PITDistributionalForecaster.fit(
        tuple(rows),
        training_cutoff=date(2022, 1, 1),
        evaluation_start=date(2023, 7, 1),
        evaluation_cutoff=date(2026, 1, 1),
        config=PITDistributionalConfig(
            ridge=PITLinearRidgeConfig(ridge_alpha=Decimal("0.01"), minimum_samples=30),
            minimum_residual_samples=40,
            minimum_evaluation_samples=40,
        ),
    )


def _request(model, day):
    return PITFeatureForecastRequest(
        instrument_id=UUID(int=101),
        feature_as_of=day,
        cutoff_at=datetime.combine(day, time(17, 0), IST),
        data_grade=ForecastDataGrade.UNVERIFIED,
        out_of_distribution_score=Decimal("0.05"),
        estimated_round_trip_cost=Decimal("0.002"),
        duration=DurationDistribution(
            expected_sessions=Decimal("63"),
            q10_sessions=Decimal("21"),
            q50_sessions=Decimal("63"),
            q90_sessions=Decimal("126"),
        ),
    )


def _store_with_features(tmp_path, model, day, *, version=None, availability_uncertain=False, split_input_ids=False):
    store = PersistentPITStore(tmp_path / "pit")
    feature_store = PITFeatureStore(store)
    close = datetime.combine(day, time(15, 30), IST)
    public = close + timedelta(minutes=5)
    ingested = close + timedelta(minutes=10)
    values = {
        "average_daily_turnover_20": Decimal("1000000"),
        "momentum_12_1": Decimal("0.08"),
        "price_vs_sma_50": Decimal("0.03"),
        "realized_volatility_63": Decimal("0.04"),
        "short_term_reversal_1m": Decimal("-0.01"),
    }
    for index, name in enumerate(FEATURES):
        input_id = sha256((f"feature-input-{index}" if split_input_ids else "feature-input").encode()).hexdigest()
        feature_store.append(PITFeatureSnapshot(
            instrument_id=UUID(int=101),
            feature_name=name,
            value=values[name],
            unit="fixture_unit",
            feature_version=version or model.point_model.feature_version,
            input_snapshot_id=input_id,
            effective_at=close,
            public_available_at=public,
            system_ingested_at=ingested,
            source_id="reviewed-feature-pipeline",
            availability_uncertain=availability_uncertain,
        ))
    return store, feature_store


def test_builder_queries_cutoff_features_and_emits_deterministic_paper_forecast(tmp_path):
    model = _fit()
    day = model.evaluation_end + timedelta(days=10)
    store, feature_store = _store_with_features(tmp_path, model, day)
    try:
        builder = PITFeatureForecastBuilder(feature_store, model)
        request = _request(model, day)
        first = builder.build(request, mode=TemporalMode.HISTORICAL_PUBLIC)
        second = builder.build(request, mode=TemporalMode.HISTORICAL_PUBLIC)
        assert first.forecast.snapshot_id == second.forecast.snapshot_id
        assert first.forecast.forecast_id == second.forecast.forecast_id
        assert first.input_snapshot_id == sha256(b"feature-input").hexdigest()
        assert len(first.feature_revision_ids) == 5
        assert first.source_ids == ("reviewed-feature-pipeline",)
        paper = forecast_to_paper_bundle_dict(first.forecast)
        from quant_next.bot.input_bundle import _parse_forecast
        parsed = _parse_forecast(paper, 0)
        assert parsed.forecast_id == first.forecast.forecast_id
        assert parsed.horizon(21).expected_return == first.forecast.horizon(21).expected_return
    finally:
        store.close()


def test_builder_rejects_features_from_another_model_version(tmp_path):
    model = _fit()
    day = model.evaluation_end + timedelta(days=10)
    store, feature_store = _store_with_features(tmp_path, model, day, version="other-version")
    try:
        with pytest.raises(ValueError, match="feature version does not match"):
            PITFeatureForecastBuilder(feature_store, model).build(
                _request(model, day), mode=TemporalMode.HISTORICAL_PUBLIC
            )
    finally:
        store.close()


def test_builder_rejects_feature_vectors_mixed_across_input_snapshots(tmp_path):
    model = _fit()
    day = model.evaluation_end + timedelta(days=10)
    store, feature_store = _store_with_features(tmp_path, model, day, split_input_ids=True)
    try:
        with pytest.raises(ValueError, match="different input snapshots"):
            PITFeatureForecastBuilder(feature_store, model).build(
                _request(model, day), mode=TemporalMode.HISTORICAL_PUBLIC
            )
    finally:
        store.close()


def test_builder_rejects_uncertain_public_availability(tmp_path):
    model = _fit()
    day = model.evaluation_end + timedelta(days=10)
    store, feature_store = _store_with_features(
        tmp_path, model, day, availability_uncertain=True
    )
    try:
        with pytest.raises(ValueError, match="uncertain PIT feature availability"):
            PITFeatureForecastBuilder(feature_store, model).build(
                _request(model, day), mode=TemporalMode.HISTORICAL_PUBLIC
            )
    finally:
        store.close()


def test_builder_requires_one_canonical_five_feature_model():
    model = PITDistributionalForecaster.fit(
        (
            PITTrainingExample(
                instrument_id=UUID(int=1),
                feature_as_of=date(2020, 1, 1),
                target_start=date(2020, 1, 2),
                target_end=date(2020, 1, 22),
                target_horizon_sessions=21,
                feature_snapshot_id=sha256(b"x").hexdigest(),
                feature_version="pit-feature-engineering-v1",
                features={"momentum_12_1": Decimal("0.1")},
                target_return=Decimal("0.01"),
            ),
        ) * 40,
        training_cutoff=date(2020, 2, 1),
        evaluation_start=date(2020, 3, 1),
        evaluation_cutoff=date(2020, 4, 1),
        config=PITDistributionalConfig(
            ridge=PITLinearRidgeConfig(minimum_samples=30),
            minimum_residual_samples=1,
            minimum_evaluation_samples=1,
        ),
    )
    with pytest.raises(ValueError, match="canonical five-feature schema"):
        PITFeatureForecastBuilder(PITFeatureStore(PersistentPITStore(":memory:")), model)
