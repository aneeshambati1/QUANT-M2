from datetime import datetime, timedelta, timezone
from decimal import Decimal
from hashlib import sha256
from uuid import UUID

import pytest

from quant_next.research.pit_factor_model import (
    FactorFeatureSpec, FactorGroupSpec, PITCrossSectionalFactorRanker,
    PITFactorConfig, PITFactorInputRejected, PITFactorObservation,
    PITSectorClassification,
)
from quant_next.truth.pit_feature_store import PITFeatureValue
from quant_next.truth.pit_model import TemporalMode

UTC = timezone.utc
EFFECTIVE = datetime(2026, 12, 18, 10, 0, tzinfo=UTC)
KNOWLEDGE = datetime(2026, 12, 18, 11, 0, tzinfo=UTC)


def _feature(instrument_id, name, value, *, snapshot="a" * 64, public_at=None,
             effective_at=EFFECTIVE, uncertain=False, revision_seed=None):
    source_hash = sha256(f"{instrument_id}:{name}:source".encode()).hexdigest()
    revision_id = sha256((revision_seed or f"{instrument_id}:{name}:revision").encode()).hexdigest()[:32]
    return PITFeatureValue(
        instrument_id=instrument_id, feature_name=name, value=Decimal(str(value)),
        unit="decimal", feature_version="fixture-v1", input_snapshot_id=snapshot,
        revision_id=revision_id, source_id="fixture-source", source_hash=source_hash,
        effective_at=effective_at,
        public_available_at=public_at or EFFECTIVE - timedelta(hours=2),
        system_ingested_at=EFFECTIVE - timedelta(hours=1),
        availability_uncertain=uncertain,
    )


def _sector(name, *, public_at=None, effective_at=EFFECTIVE, uncertain=False):
    digest = sha256(f"sector:{name}".encode()).hexdigest()
    return PITSectorClassification(
        sector=name, effective_at=effective_at,
        public_available_at=public_at or EFFECTIVE - timedelta(hours=2),
        system_ingested_at=EFFECTIVE - timedelta(hours=1),
        source_id="sector-fixture", source_hash=digest,
        revision_id=sha256(f"sector-revision:{name}".encode()).hexdigest()[:32],
        availability_uncertain=uncertain,
    )


def _observations(count=12, *, future=False):
    rows = []
    for index in range(count):
        instrument = UUID(int=index + 1)
        sector = "BANKS" if index < count // 2 else "TECH"
        offset = Decimal("100") if sector == "TECH" else Decimal("0")
        features = {
            "momentum_12_1": _feature(instrument, "momentum_12_1", offset + index % 6),
            "short_term_reversal_1m": _feature(instrument, "short_term_reversal_1m", index % 6),
            "realized_volatility_63": _feature(instrument, "realized_volatility_63", Decimal("0.5") - Decimal(index % 6) / 100),
        }
        if future:
            features["momentum_12_1"] = _feature(instrument, "momentum_12_1", index, public_at=KNOWLEDGE + timedelta(seconds=1))
        rows.append(PITFactorObservation(instrument, f"S{index:02d}", sector, features, _sector(sector)))
    return rows


def _config(neutralization="sector"):
    groups = (
        FactorGroupSpec("momentum", Decimal("1"), (FactorFeatureSpec("momentum_12_1"),)),
        FactorGroupSpec("reversal", Decimal("1"), (FactorFeatureSpec("short_term_reversal_1m"),)),
        FactorGroupSpec("low_vol", Decimal("1"), (FactorFeatureSpec("realized_volatility_63", -1),)),
    )
    return PITFactorConfig(
        groups=groups, neutralization=neutralization, minimum_cross_section=6,
        minimum_sector_members=3, minimum_active_groups=2,
        minimum_feature_coverage=Decimal("0.75"),
    )


def test_default_core_blend_does_not_mix_in_the_illiquidity_sensitive_reversal_sleeve():
    from quant_next.research.pit_factor_model import default_factor_groups

    names = tuple(group.name for group in default_factor_groups())
    assert names == ("momentum", "quality", "value", "low_volatility")


def test_sector_neutral_ranker_is_deterministic_and_reproducible():
    rows = _observations()
    ranker = PITCrossSectionalFactorRanker(_config())
    first = ranker.rank(rows, effective_cutoff=EFFECTIVE, knowledge_cutoff=KNOWLEDGE, mode=TemporalMode.HISTORICAL_PUBLIC)
    second = ranker.rank(list(reversed(rows)), effective_cutoff=EFFECTIVE, knowledge_cutoff=KNOWLEDGE, mode=TemporalMode.HISTORICAL_PUBLIC)
    assert first.report.input_snapshot_sha256 == second.report.input_snapshot_sha256
    assert [(r.instrument_id, r.rank, r.composite_score) for r in first.scores] == [(r.instrument_id, r.rank, r.composite_score) for r in second.scores]
    assert first.report.active_groups == ("momentum", "reversal", "low_vol")
    assert first.report.allocation_eligible is False
    assert first.report.profitability_validated is False
    assert all(row.allocation_eligible is False for row in first.scores)
    assert [row.rank for row in first.scores] == list(range(1, 13))


def test_tied_factor_scores_receive_identical_midrank_percentiles():
    rows = _observations()
    # Make every instrument identical across every active feature within its
    # sector so all robust composite scores tie at zero.
    tied = []
    for row in rows:
        features = {
            name: _feature(row.instrument_id, name, 1)
            for name in row.features
        }
        tied.append(PITFactorObservation(
            row.instrument_id, row.symbol, row.sector, features, row.sector_evidence
        ))
    result = PITCrossSectionalFactorRanker(_config()).rank(
        tied, effective_cutoff=EFFECTIVE, knowledge_cutoff=KNOWLEDGE,
        mode=TemporalMode.HISTORICAL_PUBLIC,
    )
    assert len({score.composite_score for score in result.scores}) == 1
    assert len({score.percentile for score in result.scores}) == 1
    assert result.scores[0].percentile == Decimal("0.5")


def test_publicly_unavailable_feature_is_rejected():
    with pytest.raises(PITFactorInputRejected, match="not public"):
        PITCrossSectionalFactorRanker(_config()).rank(_observations(future=True), effective_cutoff=EFFECTIVE, knowledge_cutoff=KNOWLEDGE, mode=TemporalMode.HISTORICAL_PUBLIC)


def test_feature_effective_after_decision_cutoff_is_rejected():
    rows = _observations()
    row = rows[0]
    features = dict(row.features)
    features["momentum_12_1"] = _feature(row.instrument_id, "momentum_12_1", 1, effective_at=EFFECTIVE + timedelta(seconds=1))
    rows[0] = PITFactorObservation(row.instrument_id, row.symbol, row.sector, features, row.sector_evidence)
    with pytest.raises(PITFactorInputRejected, match="effective after"):
        PITCrossSectionalFactorRanker(_config()).rank(rows, effective_cutoff=EFFECTIVE, knowledge_cutoff=KNOWLEDGE, mode=TemporalMode.HISTORICAL_PUBLIC)


def test_mixed_feature_snapshots_for_one_instrument_are_rejected():
    row = _observations()[0]
    features = dict(row.features)
    features["short_term_reversal_1m"] = _feature(row.instrument_id, "short_term_reversal_1m", 2, snapshot="b" * 64)
    with pytest.raises(ValueError, match="share one version and input snapshot"):
        PITFactorObservation(row.instrument_id, row.symbol, row.sector, features)


def test_small_sector_cohorts_do_not_fall_back_to_global_scores():
    rows = [PITFactorObservation(row.instrument_id, row.symbol, f"SECTOR_{i // 2}", row.features, _sector(f"SECTOR_{i // 2}")) for i, row in enumerate(_observations())]
    with pytest.raises(PITFactorInputRejected, match="not enough active factor groups"):
        PITCrossSectionalFactorRanker(_config()).rank(rows, effective_cutoff=EFFECTIVE, knowledge_cutoff=KNOWLEDGE, mode=TemporalMode.HISTORICAL_PUBLIC)


def test_uncertain_availability_is_rejected():
    rows = _observations()
    row = rows[0]
    features = dict(row.features)
    features["momentum_12_1"] = _feature(row.instrument_id, "momentum_12_1", 1, uncertain=True)
    rows[0] = PITFactorObservation(row.instrument_id, row.symbol, row.sector, features, row.sector_evidence)
    with pytest.raises(PITFactorInputRejected, match="uncertain availability"):
        PITCrossSectionalFactorRanker(_config()).rank(rows, effective_cutoff=EFFECTIVE, knowledge_cutoff=KNOWLEDGE, mode=TemporalMode.HISTORICAL_PUBLIC)


def test_duplicate_securities_are_rejected():
    rows = _observations()
    duplicate_instrument = rows[0].instrument_id
    duplicate_features = {
        name: _feature(duplicate_instrument, name, feature.value)
        for name, feature in rows[-1].features.items()
    }
    rows[-1] = PITFactorObservation(
        duplicate_instrument, "DUPLICATE", rows[-1].sector, duplicate_features,
        _sector(rows[-1].sector),
    )
    with pytest.raises(PITFactorInputRejected, match="duplicate"):
        PITCrossSectionalFactorRanker(_config()).rank(rows, effective_cutoff=EFFECTIVE, knowledge_cutoff=KNOWLEDGE, mode=TemporalMode.HISTORICAL_PUBLIC)



def test_sector_assignment_not_public_by_cutoff_is_rejected():
    rows = _observations()
    row = rows[0]
    rows[0] = PITFactorObservation(
        row.instrument_id, row.symbol, row.sector, row.features,
        _sector(row.sector, public_at=KNOWLEDGE + timedelta(seconds=1)),
    )
    with pytest.raises(PITFactorInputRejected, match="sector classification was not public"):
        PITCrossSectionalFactorRanker(_config()).rank(
            rows, effective_cutoff=EFFECTIVE, knowledge_cutoff=KNOWLEDGE,
            mode=TemporalMode.HISTORICAL_PUBLIC,
        )


def test_factor_scores_persist_as_source_clocked_pit_features(tmp_path):
    from quant_next.research.pit_factor_model import PITCrossSectionalFactorRanker
    from quant_next.truth.pit_feature_store import PITFeatureStore
    from quant_next.truth.pit_store import PersistentPITStore

    rows = _observations()
    ranker = PITCrossSectionalFactorRanker(_config())
    result = ranker.rank(
        rows, effective_cutoff=EFFECTIVE, knowledge_cutoff=KNOWLEDGE,
        mode=TemporalMode.HISTORICAL_PUBLIC,
    )
    persistent = PersistentPITStore(tmp_path / "factor-pit")
    try:
        feature_store = PITFeatureStore(persistent)
        revision_ids = ranker.persist(result, rows, feature_store)
        assert len(revision_ids) == sum(1 + len(score.group_scores) for score in result.scores)
        score = result.scores[0]
        persisted = feature_store.query(
            score.instrument_id, "pit_factor_composite_score",
            knowledge_cutoff=KNOWLEDGE + timedelta(days=1),
            effective_at=EFFECTIVE + timedelta(days=1),
            mode=TemporalMode.HISTORICAL_PUBLIC,
        )
        assert persisted is not None
        assert persisted.value == score.composite_score
        assert persisted.input_snapshot_id == result.report.input_snapshot_sha256
        assert persisted.feature_version == "pit-factor-ranker-v1"
        assert persisted.public_available_at == EFFECTIVE - timedelta(hours=2)
        assert set(score.source_feature_names) == {
            "momentum_12_1", "short_term_reversal_1m", "realized_volatility_63",
        }
        assert len(score.source_revision_ids) == 4  # Three features plus PIT sector evidence.
        assert all(len(revision_id) == 32 for revision_id in score.source_revision_ids)
        assert all(len(revision_id) == 32 for revision_id in revision_ids)
    finally:
        persistent.close()


def test_factor_score_persistence_rejects_changed_input_observations(tmp_path):
    from dataclasses import replace
    from quant_next.research.pit_factor_model import PITCrossSectionalFactorRanker
    from quant_next.truth.pit_feature_store import PITFeatureStore
    from quant_next.truth.pit_store import PersistentPITStore

    rows = _observations()
    ranker = PITCrossSectionalFactorRanker(_config())
    result = ranker.rank(
        rows, effective_cutoff=EFFECTIVE, knowledge_cutoff=KNOWLEDGE,
        mode=TemporalMode.HISTORICAL_PUBLIC,
    )
    changed = list(rows)
    original = changed[0]
    features = dict(original.features)
    features["momentum_12_1"] = replace(
        features["momentum_12_1"], value=features["momentum_12_1"].value + Decimal("0.01")
    )
    changed[0] = PITFactorObservation(
        original.instrument_id, original.symbol, original.sector,
        features, original.sector_evidence,
    )

    persistent = PersistentPITStore(tmp_path / "factor-pit-mismatch")
    try:
        with pytest.raises(PITFactorInputRejected, match="does not match"):
            ranker.persist(result, changed, PITFeatureStore(persistent))
    finally:
        persistent.close()


def test_global_standardization_is_an_explicit_comparator():
    result = PITCrossSectionalFactorRanker(_config("global")).rank(_observations(), effective_cutoff=EFFECTIVE, knowledge_cutoff=KNOWLEDGE, mode=TemporalMode.HISTORICAL_PUBLIC)
    assert result.report.neutralization == "global"
    assert result.report.scored_observation_count == 12
