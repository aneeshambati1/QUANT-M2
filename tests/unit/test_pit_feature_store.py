"""Tests for the PIT feature revision layer."""
from datetime import datetime, timezone
from decimal import Decimal
from uuid import uuid4

import pytest

from quant_next.truth.pit_feature_store import (
    MissingPITFeature,
    PITFeatureSnapshot,
    PITFeatureStore,
)
from quant_next.truth.pit_model import TemporalMode
from quant_next.truth.pit_store import PersistentPITStore


def dt(day, hour=0):
    return datetime(2025, 1, day, hour, tzinfo=timezone.utc)


@pytest.fixture
def pit(tmp_path):
    store = PersistentPITStore(tmp_path / "feature-pit")
    yield store, PITFeatureStore(store)
    store.close()


def snapshot(instrument, value, public, ingested, version="v1", input_id="prices-2025-01"):
    return PITFeatureSnapshot(
        instrument_id=instrument,
        feature_name="momentum_12_1",
        value=Decimal(value),
        unit="decimal_return",
        feature_version=version,
        input_snapshot_id=input_id,
        effective_at=dt(3),
        public_available_at=public,
        system_ingested_at=ingested,
        source_id="quant-feature-pipeline",
    )


def test_feature_store_enforces_public_and_system_knowledge_clocks(pit):
    store, features = pit
    instrument = uuid4()
    features.append(snapshot(instrument, "0.15", dt(3, 18), dt(4, 9)))
    features.append(snapshot(instrument, "0.22", dt(6, 18), dt(7, 9), "v2", "corrected-prices"))

    before_correction = features.query(
        instrument, "momentum_12_1", knowledge_cutoff=dt(5, 18),
        effective_at=dt(3, 23), mode=TemporalMode.HISTORICAL_PUBLIC,
    )
    after_correction = features.query(
        instrument, "momentum_12_1", knowledge_cutoff=dt(8, 18),
        effective_at=dt(3, 23), mode=TemporalMode.HISTORICAL_PUBLIC,
    )
    replay_before_ingest = features.query(
        instrument, "momentum_12_1", knowledge_cutoff=dt(4, 8),
        effective_at=dt(3, 23), mode=TemporalMode.SYSTEM_REPLAY,
    )

    assert before_correction.value == Decimal("0.15")
    assert after_correction.value == Decimal("0.22")
    assert replay_before_ingest is None


def test_required_feature_vector_fails_closed_on_missing_features(pit):
    _, features = pit
    instrument = uuid4()
    features.append(snapshot(instrument, "0.15", dt(3, 18), dt(4, 9)))
    values = features.query_required(
        instrument, ["momentum_12_1"], knowledge_cutoff=dt(5, 18),
        effective_at=dt(3, 23), mode=TemporalMode.HISTORICAL_PUBLIC,
    )
    assert list(values) == ["momentum_12_1"]
    with pytest.raises(MissingPITFeature, match="missing_feature"):
        features.query_required(
            instrument, ["momentum_12_1", "missing_feature"],
            knowledge_cutoff=dt(5, 18), effective_at=dt(3, 23),
            mode=TemporalMode.HISTORICAL_PUBLIC,
        )


def test_feature_store_requires_explicit_mode_and_timezone_aware_clocks():
    instrument = uuid4()
    with pytest.raises(ValueError, match="timezone-aware"):
        PITFeatureSnapshot(
            instrument, "momentum_12_1", Decimal("0.1"), "decimal_return",
            "v1", "input-1", datetime(2025, 1, 3), dt(3, 18), dt(4, 9),
            "pipeline",
        )


def test_feature_store_rejects_untrusted_feature_names_and_nonfinite_values():
    instrument = uuid4()
    with pytest.raises(ValueError, match="snake_case"):
        PITFeatureSnapshot(
            instrument, "Momentum-12-1", Decimal("0.1"), "return", "v1",
            "input", dt(3), dt(3, 18), dt(4, 9), "pipeline",
        )
    with pytest.raises(ValueError, match="finite"):
        PITFeatureSnapshot(
            instrument, "momentum_12_1", Decimal("NaN"), "return", "v1",
            "input", dt(3), dt(3, 18), dt(4, 9), "pipeline",
        )


def test_identical_feature_values_on_distinct_sessions_get_distinct_revisions(pit):
    from dataclasses import replace

    _, features = pit
    instrument = uuid4()
    first = snapshot(instrument, "0.15", dt(3, 18), dt(4, 9))
    second = replace(first, effective_at=dt(4))
    first_revision = features.append(first)
    second_revision = features.append(second)

    assert first_revision != second_revision
    at_first = features.query(
        instrument, "momentum_12_1", knowledge_cutoff=dt(5, 18),
        effective_at=dt(3, 23), mode=TemporalMode.HISTORICAL_PUBLIC,
    )
    at_second = features.query(
        instrument, "momentum_12_1", knowledge_cutoff=dt(5, 18),
        effective_at=dt(4, 23), mode=TemporalMode.HISTORICAL_PUBLIC,
    )
    assert at_first is not None and at_first.value == Decimal("0.15")
    assert at_second is not None and at_second.value == Decimal("0.15")
    assert at_first.revision_id != at_second.revision_id
