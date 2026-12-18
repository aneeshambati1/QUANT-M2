"""Point-in-time feature engineering tests."""
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from uuid import uuid4
import hashlib

import pytest

from quant_next.truth.feature_engineering import (
    InsufficientPITHistory,
    PITAdjustedBar,
    PITFeatureEngineeringConfig,
    PITFeatureEngineeringPipeline,
)
from quant_next.truth.pit_model import TemporalMode


def _bars(instrument, *, n=260, public_delay_days=1, ingested_delay_days=2, basis="split-adjusted-v1"):
    origin = datetime(2024, 1, 1, 15, 30, tzinfo=timezone.utc)
    rows = []
    for index in range(n):
        session = origin + timedelta(days=index)
        rows.append(PITAdjustedBar(
            instrument_id=instrument,
            session_date=session,
            adjusted_close=Decimal("100") + Decimal(index) / Decimal("10"),
            traded_price=Decimal("100") + Decimal(index) / Decimal("10"),
            volume=10000 + index,
            currency="INR",
            turnover=Decimal("5000000") + Decimal(index),
            effective_at=session,
            public_available_at=session + timedelta(days=public_delay_days),
            system_ingested_at=session + timedelta(days=ingested_delay_days),
            source_id="test-vendor",
            source_hash=hashlib.sha256(f"{instrument}:{index}".encode()).hexdigest(),
            adjustment_basis_id=basis,
        ))
    return rows


def test_feature_pipeline_builds_versioned_momentum_reversal_vol_turnover_and_trend():
    instrument = uuid4()
    rows = _bars(instrument)
    pipeline = PITFeatureEngineeringPipeline()
    result = pipeline.compute(
        rows,
        knowledge_cutoff=rows[-1].public_available_at,
        effective_cutoff=rows[-1].effective_at,
        mode=TemporalMode.HISTORICAL_PUBLIC,
    )
    features = {item.feature_name: item for item in result}
    assert set(features) == {
        "momentum_12_1", "momentum_6_2", "momentum_12_7",
        "short_term_reversal_1m", "realized_volatility_63",
        "realized_volatility_252", "average_daily_turnover_20", "price_vs_sma_50",
    }
    assert all(item.feature_version == "pit-feature-engineering-v3" for item in result)
    assert all(item.input_snapshot_id == features["momentum_12_1"].input_snapshot_id for item in result)
    assert features["average_daily_turnover_20"].value == sum(
        (Decimal("5000000") + Decimal(index) for index in range(240, 260)),
        Decimal("0"),
    ) / Decimal("20")
    assert features["average_daily_turnover_20"].value > 0
    assert features["realized_volatility_63"].value >= 0


def test_feature_pipeline_respects_public_and_system_replay_cutoffs():
    instrument = uuid4()
    rows = _bars(instrument, n=260, public_delay_days=5, ingested_delay_days=1)
    pipeline = PITFeatureEngineeringPipeline()
    too_early_public = rows[-1].effective_at - timedelta(days=14)
    with pytest.raises(InsufficientPITHistory):
        pipeline.compute(
            rows,
            knowledge_cutoff=too_early_public,
            effective_cutoff=rows[-1].effective_at,
            mode=TemporalMode.HISTORICAL_PUBLIC,
        )
    replay = pipeline.compute(
        rows,
        knowledge_cutoff=rows[-1].system_ingested_at,
        effective_cutoff=rows[-1].effective_at,
        mode=TemporalMode.SYSTEM_REPLAY,
    )
    assert replay
    assert all(item.public_available_at is not None and item.public_available_at > too_early_public for item in replay)


def test_feature_pipeline_requires_full_history_and_constant_adjustment_basis():
    instrument = uuid4()
    pipeline = PITFeatureEngineeringPipeline(PITFeatureEngineeringConfig(
        momentum_lookback_sessions=8, momentum_skip_sessions=2,
        momentum_6_2_lookback_sessions=8, momentum_6_2_skip_sessions=2,
        momentum_12_7_lookback_sessions=8, momentum_12_7_skip_sessions=4,
        reversal_lookback_sessions=3, volatility_lookback_sessions=4,
        long_volatility_lookback_sessions=4,
        turnover_lookback_sessions=3, trend_lookback_sessions=3,
    ))
    short = _bars(instrument, n=5)
    with pytest.raises(InsufficientPITHistory):
        pipeline.compute(
            short, knowledge_cutoff=datetime.max.replace(tzinfo=timezone.utc),
            effective_cutoff=datetime.max.replace(tzinfo=timezone.utc),
            mode=TemporalMode.SYSTEM_REPLAY,
        )
    mixed = _bars(instrument, n=12)
    mixed[-1] = PITAdjustedBar(
        instrument, mixed[-1].session_date, mixed[-1].adjusted_close,
        mixed[-1].traded_price, mixed[-1].volume, mixed[-1].currency,
        mixed[-1].effective_at, mixed[-1].public_available_at,
        mixed[-1].system_ingested_at, mixed[-1].source_id, mixed[-1].source_hash,
        "new-basis",
    )
    with pytest.raises(ValueError, match="adjustment basis changes"):
        pipeline.compute(
            mixed, knowledge_cutoff=datetime.max.replace(tzinfo=timezone.utc),
            effective_cutoff=datetime.max.replace(tzinfo=timezone.utc),
            mode=TemporalMode.SYSTEM_REPLAY,
        )


def test_feature_pipeline_rejects_duplicate_and_invalid_source_hash():
    instrument = uuid4()
    rows = _bars(instrument, n=260)
    with pytest.raises(ValueError, match="duplicate PIT bar"):
        PITFeatureEngineeringPipeline().compute(
            rows + [rows[-1]], knowledge_cutoff=datetime.max.replace(tzinfo=timezone.utc),
            effective_cutoff=datetime.max.replace(tzinfo=timezone.utc),
            mode=TemporalMode.SYSTEM_REPLAY,
        )
    row = rows[-1]
    with pytest.raises(ValueError, match="SHA-256"):
        PITAdjustedBar(
            row.instrument_id, row.session_date, row.adjusted_close, row.traded_price,
            row.volume, row.currency, row.effective_at, row.public_available_at, row.system_ingested_at,
            row.source_id, "not-a-hash", row.adjustment_basis_id,
        )


def test_computed_features_persist_and_query_through_canonical_pit_store(tmp_path):
    from quant_next.truth.pit_feature_store import PITFeatureStore
    from quant_next.truth.pit_store import PersistentPITStore

    instrument = uuid4()
    rows = _bars(instrument, n=260)
    pipeline = PITFeatureEngineeringPipeline()
    snapshots = pipeline.compute(
        rows,
        knowledge_cutoff=rows[-1].system_ingested_at,
        effective_cutoff=rows[-1].effective_at,
        mode=TemporalMode.SYSTEM_REPLAY,
    )
    persistent = PersistentPITStore(tmp_path / "feature-pit")
    try:
        feature_store = PITFeatureStore(persistent)
        revision_ids = pipeline.persist(feature_store, snapshots)
        assert len(revision_ids) == 8
        queried = feature_store.query_required(
            instrument,
            [
                "momentum_12_1", "momentum_6_2", "momentum_12_7",
                "short_term_reversal_1m", "realized_volatility_63",
                "realized_volatility_252", "average_daily_turnover_20",
                "price_vs_sma_50",
            ],
            knowledge_cutoff=rows[-1].system_ingested_at,
            effective_at=rows[-1].effective_at,
            mode=TemporalMode.SYSTEM_REPLAY,
        )
        assert queried["momentum_12_1"].input_snapshot_id == snapshots[0].input_snapshot_id
        assert queried["average_daily_turnover_20"].unit == "INR_per_session"
        assert all(value.feature_version == pipeline.config.feature_version for value in queried.values())
    finally:
        persistent.close()


def test_feature_pipeline_rejects_future_session_even_when_effective_clock_is_stale():
    instrument = uuid4()
    rows = _bars(instrument, n=260, public_delay_days=1, ingested_delay_days=1)
    pipeline = PITFeatureEngineeringPipeline()
    knowledge_cutoff = rows[-1].system_ingested_at
    effective_cutoff = rows[-1].effective_at

    baseline = pipeline.compute(
        rows,
        knowledge_cutoff=knowledge_cutoff,
        effective_cutoff=effective_cutoff,
        mode=TemporalMode.SYSTEM_REPLAY,
    )
    last = rows[-1]
    # Simulate a corrupt provider row whose exchange session is in the future
    # but whose effective timestamp has incorrectly been backdated.
    future = PITAdjustedBar(
        instrument_id=last.instrument_id,
        session_date=last.session_date + timedelta(days=1),
        adjusted_close=Decimal("999999"),
        traded_price=Decimal("999999"),
        volume=999999,
        currency=last.currency,
        effective_at=last.effective_at,
        public_available_at=last.public_available_at,
        system_ingested_at=last.system_ingested_at,
        source_id=last.source_id,
        source_hash=hashlib.sha256(b"future-session-fixture").hexdigest(),
        adjustment_basis_id=last.adjustment_basis_id,
    )
    with_future = pipeline.compute(
        [*rows, future],
        knowledge_cutoff=knowledge_cutoff,
        effective_cutoff=effective_cutoff,
        mode=TemporalMode.SYSTEM_REPLAY,
    )

    assert [item.value for item in with_future] == [item.value for item in baseline]
    assert {item.input_snapshot_id for item in with_future} == {
        item.input_snapshot_id for item in baseline
    }



def test_feature_pipeline_rejects_missing_source_reported_turnover():
    from dataclasses import replace

    instrument = uuid4()
    rows = _bars(instrument)
    rows[-5] = replace(rows[-5], turnover=None)
    with pytest.raises(ValueError, match="source-reported turnover is required"):
        PITFeatureEngineeringPipeline().compute(
            rows,
            knowledge_cutoff=rows[-1].public_available_at,
            effective_cutoff=rows[-1].effective_at,
            mode=TemporalMode.HISTORICAL_PUBLIC,
        )


def test_historical_public_feature_hash_ignores_later_internal_ingestion_clock():
    from dataclasses import replace

    instrument = uuid4()
    rows = _bars(instrument)
    pipeline = PITFeatureEngineeringPipeline()
    original = pipeline.compute(
        rows,
        knowledge_cutoff=rows[-1].public_available_at,
        effective_cutoff=rows[-1].effective_at,
        mode=TemporalMode.HISTORICAL_PUBLIC,
    )
    later_ingestion = [
        replace(row, system_ingested_at=row.system_ingested_at + timedelta(days=365))
        for row in rows
    ]
    revised = pipeline.compute(
        later_ingestion,
        knowledge_cutoff=rows[-1].public_available_at,
        effective_cutoff=rows[-1].effective_at,
        mode=TemporalMode.HISTORICAL_PUBLIC,
    )

    assert original[0].input_snapshot_id == revised[0].input_snapshot_id


def test_feature_hash_changes_when_source_reported_turnover_changes():
    from dataclasses import replace

    instrument = uuid4()
    rows = _bars(instrument)
    pipeline = PITFeatureEngineeringPipeline()
    original = pipeline.compute(
        rows,
        knowledge_cutoff=rows[-1].public_available_at,
        effective_cutoff=rows[-1].effective_at,
        mode=TemporalMode.HISTORICAL_PUBLIC,
    )
    revised_rows = [
        replace(row, turnover=row.turnover + Decimal("1000"))
        for row in rows
    ]
    revised = pipeline.compute(
        revised_rows,
        knowledge_cutoff=rows[-1].public_available_at,
        effective_cutoff=rows[-1].effective_at,
        mode=TemporalMode.HISTORICAL_PUBLIC,
    )

    assert original[0].input_snapshot_id != revised[0].input_snapshot_id
