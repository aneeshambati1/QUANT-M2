"""Tests for the research-only matured-label PIT ridge baseline."""
from datetime import date, timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

import pytest

from quant_next.evaluation.pit_linear_baseline import (
    PITLinearRidgeBaseline,
    PITLinearRidgeConfig,
    PITTrainingExample,
)


def _examples(count=48):
    rows = []
    for index in range(count):
        instrument = UUID(int=(index % 6) + 1)
        sample = index // 6
        feature_date = date(2023, 1, 1) + timedelta(days=sample * 45)
        momentum = Decimal(index - 20) / Decimal("100")
        volatility = Decimal((index * 7) % 19) / Decimal("100")
        trend = Decimal((index * 11) % 17) / Decimal("100")
        noise = Decimal(index % 5 - 2) / Decimal("10000")
        target = (
            Decimal("0.08") * momentum
            - Decimal("0.05") * volatility
            + Decimal("0.03") * trend
            + noise
        )
        rows.append(PITTrainingExample(
            instrument_id=instrument,
            feature_as_of=feature_date,
            target_start=feature_date + timedelta(days=1),
            target_end=feature_date + timedelta(days=30),
            target_horizon_sessions=21,
            feature_snapshot_id=sha256(f"{instrument}:{sample}".encode()).hexdigest(),
            feature_version="pit-feature-engineering-v1",
            features={
                "momentum_12_1": momentum,
                "realized_volatility_63": volatility,
                "price_vs_sma_50": trend,
            },
            target_return=target,
        ))
    return tuple(rows)


def test_ridge_fit_uses_only_labels_matured_before_cutoff_and_predicts_future():
    rows = list(_examples())
    future_date = date(2025, 2, 1)
    future = PITTrainingExample(
        instrument_id=UUID(int=1),
        feature_as_of=future_date,
        target_start=future_date + timedelta(days=1),
        target_end=future_date + timedelta(days=30),
        target_horizon_sessions=21,
        feature_snapshot_id=sha256(b"not-matured").hexdigest(),
        feature_version="pit-feature-engineering-v1",
        features={
            "momentum_12_1": Decimal("0.99"),
            "realized_volatility_63": Decimal("0.01"),
            "price_vs_sma_50": Decimal("0.99"),
        },
        target_return=Decimal("0.90"),
    )
    rows.append(future)
    cutoff = date(2025, 1, 1)
    model = PITLinearRidgeBaseline.fit(
        rows,
        training_cutoff=cutoff,
        config=PITLinearRidgeConfig(
            ridge_alpha=Decimal("0.001"),
            minimum_samples=30,
        ),
    )

    assert model.training_sample_count == len(_examples())
    assert model.training_label_end < cutoff
    assert model.model_id == PITLinearRidgeBaseline.fit(
        tuple(reversed(rows)),
        training_cutoff=cutoff,
        config=PITLinearRidgeConfig(
            ridge_alpha=Decimal("0.001"),
            minimum_samples=30,
        ),
    ).model_id

    prediction = model.predict(
        UUID(int=99),
        {
            "momentum_12_1": Decimal("0.10"),
            "realized_volatility_63": Decimal("0.08"),
            "price_vs_sma_50": Decimal("0.12"),
        },
        feature_as_of=date(2025, 1, 2),
        feature_version="pit-feature-engineering-v1",
    )
    assert prediction.horizon_sessions == 21
    assert prediction.training_cutoff == cutoff
    assert prediction.training_sample_count == len(_examples())
    assert prediction.expected_return.is_finite()
    assert prediction.allocation_eligible is False
    assert model.allocation_eligible is False


def test_ridge_fit_rejects_insufficient_matured_labels():
    with pytest.raises(ValueError, match="labels matured"):
        PITLinearRidgeBaseline.fit(
            _examples(),
            training_cutoff=date(2023, 2, 1),
            config=PITLinearRidgeConfig(minimum_samples=30),
        )


def test_prediction_rejects_same_or_prior_day_features():
    model = PITLinearRidgeBaseline.fit(
        _examples(),
        training_cutoff=date(2025, 1, 1),
        config=PITLinearRidgeConfig(minimum_samples=30),
    )
    features = {
        "momentum_12_1": Decimal("0.1"),
        "realized_volatility_63": Decimal("0.08"),
        "price_vs_sma_50": Decimal("0.12"),
    }
    with pytest.raises(ValueError, match="strictly after"):
        model.predict(
            UUID(int=99), features,
            feature_as_of=date(2025, 1, 1),
            feature_version="pit-feature-engineering-v1",
        )


def test_prediction_rejects_feature_schema_or_version_drift():
    model = PITLinearRidgeBaseline.fit(
        _examples(),
        training_cutoff=date(2025, 1, 1),
        config=PITLinearRidgeConfig(minimum_samples=30),
    )
    with pytest.raises(ValueError, match="feature version"):
        model.predict(
            UUID(int=99),
            {
                "momentum_12_1": Decimal("0.1"),
                "realized_volatility_63": Decimal("0.08"),
                "price_vs_sma_50": Decimal("0.12"),
            },
            feature_as_of=date(2025, 1, 2),
            feature_version="different-features",
        )
    with pytest.raises(ValueError, match="exactly match"):
        model.predict(
            UUID(int=99),
            {"momentum_12_1": Decimal("0.1")},
            feature_as_of=date(2025, 1, 2),
            feature_version="pit-feature-engineering-v1",
        )


def test_ridge_fit_rejects_overlapping_forward_labels_for_same_instrument():
    rows = list(_examples())
    original = rows[0]
    overlapping_date = original.feature_as_of + timedelta(days=1)
    rows.append(PITTrainingExample(
        instrument_id=original.instrument_id,
        feature_as_of=overlapping_date,
        target_start=overlapping_date + timedelta(days=1),
        target_end=overlapping_date + timedelta(days=35),
        target_horizon_sessions=21,
        feature_snapshot_id=sha256(b"overlap").hexdigest(),
        feature_version="pit-feature-engineering-v1",
        features=dict(original.features),
        target_return=original.target_return,
    ))
    with pytest.raises(ValueError, match="overlapping forward-label"):
        PITLinearRidgeBaseline.fit(
            rows,
            training_cutoff=date(2025, 1, 1),
            config=PITLinearRidgeConfig(minimum_samples=30),
        )


def test_training_example_rejects_invalid_target_and_feature_snapshot():
    with pytest.raises(ValueError, match="SHA-256"):
        PITTrainingExample(
            instrument_id=UUID(int=1),
            feature_as_of=date(2024, 1, 1),
            target_start=date(2024, 1, 2),
            target_end=date(2024, 1, 30),
            target_horizon_sessions=21,
            feature_snapshot_id="not-a-hash",
            feature_version="v1",
            features={"momentum": Decimal("0.1")},
            target_return=Decimal("0.01"),
        )
    with pytest.raises(ValueError, match="greater than -100%"):
        PITTrainingExample(
            instrument_id=UUID(int=1),
            feature_as_of=date(2024, 1, 1),
            target_start=date(2024, 1, 2),
            target_end=date(2024, 1, 30),
            target_horizon_sessions=21,
            feature_snapshot_id=sha256(b"valid").hexdigest(),
            feature_version="v1",
            features={"momentum": Decimal("0.1")},
            target_return=Decimal("-1"),
        )
