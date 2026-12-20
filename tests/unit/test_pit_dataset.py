"""Tests for point-in-time, fully matured training dataset assembly."""
from datetime import date, datetime, time, timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import UUID
from zoneinfo import ZoneInfo

import pytest

from quant_next.evaluation.pit_dataset import PITTrainingDatasetBuilder
from quant_next.truth.feature_engineering import PITAdjustedBar
from quant_next.truth.pit_feature_store import PITFeatureSnapshot
from quant_next.truth.pit_model import TemporalMode


IST = ZoneInfo("Asia/Kolkata")
INSTRUMENT = UUID(int=42)
FEATURE_NAMES = ("momentum_12_1", "price_vs_sma_50")




def _session_cutoffs(sessions, *, close_time=time(15, 45)):
    return {
        day: datetime.combine(day, close_time, tzinfo=IST)
        for day in sessions
    }


def _training_knowledge_cutoff(day):
    return datetime.combine(day, time(23, 0), tzinfo=IST)


def _build(*args, session_cutoffs=None, training_knowledge_cutoff=None, **kwargs):
    sessions = kwargs["expected_sessions"]
    cutoff = kwargs["training_cutoff"]
    return PITTrainingDatasetBuilder().build(
        *args,
        session_cutoffs=session_cutoffs or _session_cutoffs(sessions),
        training_knowledge_cutoff=(
            training_knowledge_cutoff or _training_knowledge_cutoff(cutoff)
        ),
        **kwargs,
    )


def _sessions(count=55):
    return tuple(date(2025, 1, 1) + timedelta(days=i) for i in range(count))


def _bars(sessions, *, missing=None, basis_change=None, delayed_days=1):
    missing = set(missing or ())
    rows = []
    for index, day in enumerate(sessions):
        if index in missing:
            continue
        close = Decimal("100") + Decimal(index)
        session_at = datetime.combine(day, time(15, 30), tzinfo=IST)
        available_at = session_at + timedelta(days=delayed_days)
        rows.append(PITAdjustedBar(
            instrument_id=INSTRUMENT,
            session_date=session_at,
            adjusted_close=close,
            traded_price=close,
            volume=100_000 + index,
            currency="INR",
            effective_at=session_at,
            public_available_at=available_at,
            system_ingested_at=available_at,
            source_id="fixture:adjusted-bars",
            source_hash=sha256(f"bar:{index}".encode()).hexdigest(),
            adjustment_basis_id=(
                "adjustment-v1" if basis_change is None or index < basis_change
                else "adjustment-v2"
            ),
        ))
    return tuple(rows)


def _features(sessions, indexes=(0, 10, 21)):
    rows = []
    for index in indexes:
        day = sessions[index]
        effective = datetime.combine(day, time(15, 30), tzinfo=IST)
        available = effective
        for name, value in (
            ("momentum_12_1", Decimal(index) / Decimal("100")),
            ("price_vs_sma_50", Decimal(index + 1) / Decimal("100")),
        ):
            rows.append(PITFeatureSnapshot(
                instrument_id=INSTRUMENT,
                feature_name=name,
                value=value,
                unit="decimal_return",
                feature_version="pit-feature-v1",
                input_snapshot_id=sha256(f"input:{index}".encode()).hexdigest(),
                effective_at=effective,
                public_available_at=available,
                system_ingested_at=available,
                source_id="fixture:feature-engine",
            ))
    return tuple(rows)


def test_builder_joins_features_to_only_matured_non_overlapping_labels():
    sessions = _sessions()
    cutoff = sessions[45] + timedelta(days=1)
    examples, report = _build(
        _features(sessions),
        _bars(sessions, delayed_days=1),
        expected_sessions=sessions,
        training_cutoff=cutoff,
        horizon_sessions=21,
        required_features=FEATURE_NAMES,
    )

    assert len(examples) == 2
    assert examples[0].feature_as_of == sessions[0]
    assert examples[0].target_start == sessions[1]
    assert examples[0].target_end == sessions[21]
    assert examples[0].target_return == (
        Decimal("121") / Decimal("100") - Decimal("1")
    )
    assert examples[1].feature_as_of == sessions[21]
    assert examples[1].target_end == sessions[42]
    assert report.accepted_examples == 2
    assert report.skipped_overlapping_windows == 1
    assert all(row.label_snapshot_id and len(row.label_snapshot_id) == 64 for row in examples)
    assert len(report.dataset_sha256) == 64


def test_builder_rejects_features_not_available_at_their_historical_cutoff():
    sessions = _sessions()
    rows = list(_features(sessions, indexes=(0,)))
    late = datetime.combine(sessions[0], time(15, 30), tzinfo=IST) + timedelta(days=1)
    rows = [
        PITFeatureSnapshot(
            instrument_id=row.instrument_id,
            feature_name=row.feature_name,
            value=row.value,
            unit=row.unit,
            feature_version=row.feature_version,
            input_snapshot_id=row.input_snapshot_id,
            effective_at=row.effective_at,
            public_available_at=late,
            system_ingested_at=row.system_ingested_at,
            source_id=row.source_id,
            availability_uncertain=True,
        )
        for row in rows
    ]
    _, report = _build(
        rows, _bars(sessions), expected_sessions=sessions,
        training_cutoff=sessions[45] + timedelta(days=1),
        horizon_sessions=21, required_features=FEATURE_NAMES,
    )
    assert report.accepted_examples == 0
    assert report.rejected_unavailable_features == 1


def test_feature_effective_date_is_not_used_before_public_availability():
    sessions = _sessions()
    rows = list(_features(sessions, indexes=(0,)))
    available_at = datetime.combine(sessions[1], time(9, 0), tzinfo=IST)
    delayed = [
        PITFeatureSnapshot(
            instrument_id=row.instrument_id,
            feature_name=row.feature_name,
            value=row.value,
            unit=row.unit,
            feature_version=row.feature_version,
            input_snapshot_id=row.input_snapshot_id,
            effective_at=row.effective_at,
            public_available_at=available_at,
            system_ingested_at=available_at,
            source_id=row.source_id,
        )
        for row in rows
    ]
    examples, report = _build(
        delayed,
        _bars(sessions),
        expected_sessions=sessions,
        training_cutoff=sessions[45] + timedelta(days=1),
        horizon_sessions=21,
        required_features=FEATURE_NAMES,
    )

    assert len(examples) == 1
    assert examples[0].feature_as_of == sessions[1]
    assert examples[0].target_start == sessions[2]
    assert examples[0].target_end == sessions[22]
    assert report.accepted_examples == 1


def test_builder_does_not_use_labels_that_have_not_matured_by_training_cutoff():
    sessions = _sessions()
    examples, report = _build(
        _features(sessions, indexes=(0,)),
        _bars(sessions),
        expected_sessions=sessions,
        training_cutoff=sessions[15],
        horizon_sessions=21,
        required_features=FEATURE_NAMES,
    )
    assert examples == ()
    assert report.rejected_unmatured_labels == 1


def test_builder_requires_complete_label_window_and_stable_adjustment_basis():
    sessions = _sessions()
    _, missing_report = _build(
        _features(sessions, indexes=(0,)),
        _bars(sessions, missing={8}),
        expected_sessions=sessions,
        training_cutoff=sessions[45] + timedelta(days=1),
        horizon_sessions=21,
        required_features=FEATURE_NAMES,
    )
    assert missing_report.rejected_missing_label_bars == 1

    _, basis_report = _build(
        _features(sessions, indexes=(0,)),
        _bars(sessions, basis_change=8),
        expected_sessions=sessions,
        training_cutoff=sessions[45] + timedelta(days=1),
        horizon_sessions=21,
        required_features=FEATURE_NAMES,
    )
    assert basis_report.rejected_adjustment_basis_changes == 1


def test_builder_requires_verified_exchange_sessions_and_supported_horizon():
    sessions = _sessions()
    builder = PITTrainingDatasetBuilder()
    with pytest.raises(ValueError, match="strictly increasing"):
        _build(
            _features(sessions), _bars(sessions),
            expected_sessions=(sessions[0], sessions[0]),
            training_cutoff=sessions[45],
            horizon_sessions=21,
            required_features=FEATURE_NAMES,
        )
    with pytest.raises(ValueError, match="supported"):
        _build(
            _features(sessions), _bars(sessions),
            expected_sessions=sessions,
            training_cutoff=sessions[45],
            horizon_sessions=30,
            required_features=FEATURE_NAMES,
        )


def test_system_replay_uses_ingestion_clock_for_features_and_labels():
    sessions = _sessions()
    features = _features(sessions, indexes=(0,))
    bars = _bars(sessions, delayed_days=1)
    examples, report = _build(
        features, bars,
        expected_sessions=sessions,
        training_cutoff=sessions[45] + timedelta(days=2),
        horizon_sessions=21,
        required_features=FEATURE_NAMES,
        mode=TemporalMode.SYSTEM_REPLAY,
    )
    assert len(examples) == 1
    assert report.accepted_examples == 1


def test_builder_rejects_mixed_feature_snapshot_versions():
    sessions = _sessions()
    rows = list(_features(sessions, indexes=(0,)))
    first = rows[0]
    rows[1] = PITFeatureSnapshot(
        instrument_id=first.instrument_id,
        feature_name=rows[1].feature_name,
        value=rows[1].value,
        unit=rows[1].unit,
        feature_version="different",
        input_snapshot_id=first.input_snapshot_id,
        effective_at=first.effective_at,
        public_available_at=first.public_available_at,
        system_ingested_at=first.system_ingested_at,
        source_id=first.source_id,
    )
    with pytest.raises(ValueError, match="share snapshot, version"):
        _build(
            rows, _bars(sessions),
            expected_sessions=sessions,
            training_cutoff=sessions[45] + timedelta(days=1),
            horizon_sessions=21,
            required_features=FEATURE_NAMES,
        )


def test_after_close_feature_release_rolls_forward_to_next_session():
    sessions = _sessions()
    features = list(_features(sessions, indexes=(0,)))
    after_close = datetime.combine(sessions[0], time(18, 0), tzinfo=IST)
    features = [
        PITFeatureSnapshot(
            instrument_id=row.instrument_id,
            feature_name=row.feature_name,
            value=row.value,
            unit=row.unit,
            feature_version=row.feature_version,
            input_snapshot_id=row.input_snapshot_id,
            effective_at=row.effective_at,
            public_available_at=after_close,
            system_ingested_at=after_close,
            source_id=row.source_id,
        )
        for row in features
    ]
    cutoffs = _session_cutoffs(sessions)
    examples, report = _build(
        features,
        _bars(sessions),
        expected_sessions=sessions,
        session_cutoffs=cutoffs,
        training_cutoff=sessions[45] + timedelta(days=1),
        training_knowledge_cutoff=_training_knowledge_cutoff(sessions[45] + timedelta(days=1)),
        horizon_sessions=21,
        required_features=FEATURE_NAMES,
    )
    assert len(examples) == 1
    assert examples[0].feature_as_of == sessions[1]
    assert examples[0].target_start == sessions[2]
    assert examples[0].target_end == sessions[22]
    assert report.accepted_examples == 1


def test_label_published_after_training_knowledge_cutoff_is_excluded():
    sessions = _sessions()
    training_cutoff = sessions[45] + timedelta(days=1)
    knowledge_cutoff = datetime.combine(training_cutoff, time(10, 0), tzinfo=IST)
    examples, report = _build(
        _features(sessions, indexes=(0,)),
        _bars(sessions, delayed_days=30),
        expected_sessions=sessions,
        training_cutoff=training_cutoff,
        training_knowledge_cutoff=knowledge_cutoff,
        horizon_sessions=21,
        required_features=FEATURE_NAMES,
    )
    assert examples == ()
    assert report.rejected_unmatured_labels == 1


def test_training_dataset_hash_includes_explicit_cutoff_schedule():
    sessions = _sessions()
    training_cutoff = sessions[45] + timedelta(days=1)
    features = _features(sessions, indexes=(0,))
    bars = _bars(sessions)
    baseline, baseline_report = _build(
        features, bars, expected_sessions=sessions,
        training_cutoff=training_cutoff,
        horizon_sessions=21, required_features=FEATURE_NAMES,
    )
    shifted_cutoffs = _session_cutoffs(sessions, close_time=time(15, 46))
    shifted, shifted_report = _build(
        features, bars, expected_sessions=sessions,
        session_cutoffs=shifted_cutoffs,
        training_cutoff=training_cutoff,
        horizon_sessions=21, required_features=FEATURE_NAMES,
    )
    assert baseline and shifted
    assert baseline[0].feature_snapshot_id == shifted[0].feature_snapshot_id
    assert baseline_report.dataset_sha256 != shifted_report.dataset_sha256


def test_future_label_session_timestamp_is_rejected_when_other_clocks_are_backdated():
    sessions = _sessions()
    bars = list(_bars(sessions, delayed_days=0))
    target_index = 21
    target = bars[target_index]
    knowledge_cutoff = datetime.combine(sessions[target_index], time(15, 45), tzinfo=IST)
    bars[target_index] = PITAdjustedBar(
        instrument_id=target.instrument_id,
        session_date=datetime.combine(sessions[target_index], time(16, 0), tzinfo=IST),
        adjusted_close=target.adjusted_close,
        traded_price=target.traded_price,
        volume=target.volume,
        currency=target.currency,
        effective_at=datetime.combine(sessions[target_index], time(15, 30), tzinfo=IST),
        public_available_at=datetime.combine(sessions[target_index], time(15, 35), tzinfo=IST),
        system_ingested_at=datetime.combine(sessions[target_index], time(15, 40), tzinfo=IST),
        source_id=target.source_id,
        source_hash=target.source_hash,
        adjustment_basis_id=target.adjustment_basis_id,
    )

    examples, report = _build(
        _features(sessions, indexes=(0,)),
        bars,
        expected_sessions=sessions,
        training_cutoff=sessions[45] + timedelta(days=1),
        training_knowledge_cutoff=knowledge_cutoff,
        horizon_sessions=21,
        required_features=FEATURE_NAMES,
    )

    assert examples == ()
    assert report.rejected_unmatured_labels == 1


def test_label_source_revision_changes_dataset_identity_even_if_return_is_unchanged():
    from dataclasses import replace

    sessions = _sessions()
    bars = list(_bars(sessions, delayed_days=1))
    first_examples, first_report = _build(
        _features(sessions, indexes=(0,)),
        bars,
        expected_sessions=sessions,
        training_cutoff=sessions[45] + timedelta(days=1),
        horizon_sessions=21,
        required_features=FEATURE_NAMES,
    )
    changed = list(bars)
    changed[10] = replace(changed[10], source_hash=sha256(b"corrected-source").hexdigest())
    second_examples, second_report = _build(
        _features(sessions, indexes=(0,)),
        changed,
        expected_sessions=sessions,
        training_cutoff=sessions[45] + timedelta(days=1),
        horizon_sessions=21,
        required_features=FEATURE_NAMES,
    )
    assert first_examples[0].target_return == second_examples[0].target_return
    assert first_examples[0].label_snapshot_id != second_examples[0].label_snapshot_id
    assert first_report.dataset_sha256 != second_report.dataset_sha256
