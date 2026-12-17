"""Point-in-time source-permission registry tests."""
from datetime import datetime, timedelta, timezone
from hashlib import sha256

import pytest

from quant_next.truth.pit_model import TemporalMode
from quant_next.truth.pit_store import PersistentPITStore
from quant_next.truth.source_registry import (
    SourcePermissionStatus,
    SourceRegistration,
    SourceRegistry,
    SourceRegistryError,
    SourceUse,
)


UTC = timezone.utc
SOURCE_HASH = sha256(b"signed licence and permitted-use agreement").hexdigest()


def _registration(**overrides):
    values = dict(
        source_id="vendor:market-data",
        provider_name="Example Market Data Ltd",
        source_type="licensed_market_data",
        data_types=("eod_ohlcv", "adjusted_prices"),
        permission_status=SourcePermissionStatus.RESEARCH_ONLY,
        allowed_uses=(SourceUse.RESEARCH, SourceUse.BACKTEST),
        effective_from=datetime(2026, 1, 1, tzinfo=UTC),
        public_available_at=datetime(2026, 12, 17, 8, 0, tzinfo=UTC),
        system_ingested_at=datetime(2026, 12, 17, 8, 5, tzinfo=UTC),
        revision_recorded_at=datetime(2026, 12, 17, 8, 6, tzinfo=UTC),
        source_timezone="Asia/Kolkata",
        timestamp_semantics="exchange_event_time",
        terms_reference="vendor-contract:agreement-2026-01",
        licence_document_sha256=SOURCE_HASH,
        review_reference="legal-review:2026-12-17-01",
        reviewed_by="reviewer:compliance",
        reviewed_at=datetime(2026, 12, 17, 8, 4, tzinfo=UTC),
    )
    values.update(overrides)
    return SourceRegistration(**values)


@pytest.fixture
def registry(tmp_path):
    store = PersistentPITStore(tmp_path / "pit")
    try:
        yield SourceRegistry(store)
    finally:
        store.con.close()


def test_research_permission_is_point_in_time_and_use_specific(registry):
    revision_id = registry.register(_registration())
    cutoff = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
    effective = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)

    grant = registry.authorize(
        "vendor:market-data",
        "adjusted_prices",
        SourceUse.RESEARCH,
        knowledge_cutoff=cutoff,
        effective_at=effective,
    )

    assert grant.revision_id == revision_id
    assert grant.permission_status is SourcePermissionStatus.RESEARCH_ONLY
    assert grant.source_document_sha256 == SOURCE_HASH
    assert grant.reviewer == "reviewer:compliance"
    with pytest.raises(SourceRegistryError, match="not permitted for use 'paper'"):
        registry.authorize(
            "vendor:market-data", "adjusted_prices", SourceUse.PAPER,
            knowledge_cutoff=cutoff, effective_at=effective,
        )


def test_future_public_or_system_ingested_permission_is_not_visible_at_cutoff(registry):
    registration = _registration(
        public_available_at=datetime(2026, 12, 17, 10, 0, tzinfo=UTC),
        system_ingested_at=datetime(2026, 12, 17, 10, 5, tzinfo=UTC),
        revision_recorded_at=datetime(2026, 12, 17, 10, 6, tzinfo=UTC),
        reviewed_at=datetime(2026, 12, 17, 10, 4, tzinfo=UTC),
    )
    registry.register(registration)
    cutoff = datetime(2026, 12, 17, 9, 30, tzinfo=UTC)
    with pytest.raises(SourceRegistryError, match="no source permission revision"):
        registry.authorize(
            "vendor:market-data", "adjusted_prices", SourceUse.RESEARCH,
            knowledge_cutoff=cutoff,
            effective_at=datetime(2026, 12, 17, 9, 30, tzinfo=UTC),
        )


def test_system_replay_respects_ingestion_clock_separately_from_public_clock(registry):
    registration = _registration(
        public_available_at=datetime(2026, 12, 17, 8, 0, tzinfo=UTC),
        system_ingested_at=datetime(2026, 12, 17, 10, 5, tzinfo=UTC),
        revision_recorded_at=datetime(2026, 12, 17, 10, 6, tzinfo=UTC),
        reviewed_at=datetime(2026, 12, 17, 8, 4, tzinfo=UTC),
    )
    registry.register(registration)
    cutoff = datetime(2026, 12, 17, 9, 0, tzinfo=UTC)
    # Historical-public replay can see the permission after it was published.
    grant = registry.authorize(
        "vendor:market-data", "adjusted_prices", SourceUse.RESEARCH,
        knowledge_cutoff=cutoff,
        effective_at=cutoff,
        mode=TemporalMode.HISTORICAL_PUBLIC,
    )
    assert grant.permission_status is SourcePermissionStatus.RESEARCH_ONLY
    # System replay cannot use a permission record not yet ingested.
    with pytest.raises(SourceRegistryError, match="no source permission revision"):
        registry.authorize(
            "vendor:market-data", "adjusted_prices", SourceUse.RESEARCH,
            knowledge_cutoff=cutoff,
            effective_at=cutoff,
            mode=TemporalMode.SYSTEM_REPLAY,
        )


def test_permission_revision_must_explicitly_supersede_latest_known_revision(registry):
    first = _registration()
    first_id = registry.register(first)
    second = _registration(
        permission_status=SourcePermissionStatus.PAPER_ALLOWED,
        allowed_uses=(SourceUse.RESEARCH, SourceUse.BACKTEST, SourceUse.PAPER),
        public_available_at=datetime(2026, 12, 18, 8, 0, tzinfo=UTC),
        system_ingested_at=datetime(2026, 12, 18, 8, 5, tzinfo=UTC),
        revision_recorded_at=datetime(2026, 12, 18, 8, 6, tzinfo=UTC),
        reviewed_at=datetime(2026, 12, 18, 8, 4, tzinfo=UTC),
        review_reference="legal-review:2026-12-18-02",
        supersedes_revision_id=first_id,
        revision_reason="paper use separately approved",
    )
    second_id = registry.register(second)
    assert second_id != first_id
    with pytest.raises(SourceRegistryError, match="supersede"):
        registry.register(_registration(
            revision_recorded_at=datetime(2026, 12, 19, tzinfo=UTC),
            system_ingested_at=datetime(2026, 12, 19, tzinfo=UTC),
            public_available_at=datetime(2026, 12, 19, tzinfo=UTC),
            reviewed_at=datetime(2026, 12, 19, tzinfo=UTC),
        ))


def test_unverified_and_suspended_sources_never_receive_use_permissions(registry):
    unverified = _registration(
        permission_status=SourcePermissionStatus.UNVERIFIED,
        allowed_uses=(),
        terms_reference=None,
        licence_document_sha256=None,
        review_reference=None,
        reviewed_by=None,
        reviewed_at=None,
    )
    registry.register(unverified)
    with pytest.raises(SourceRegistryError, match="not permitted"):
        registry.authorize(
            "vendor:market-data", "adjusted_prices", SourceUse.RESEARCH,
            knowledge_cutoff=datetime(2026, 12, 17, 9, 0, tzinfo=UTC),
            effective_at=datetime(2026, 12, 17, 9, 0, tzinfo=UTC),
        )


def test_reviewed_permission_requires_document_hash_reviewer_and_allowed_use():
    with pytest.raises(ValueError, match="reviewed source permissions"):
        _registration(licence_document_sha256=None)
    with pytest.raises(ValueError, match="allowed_uses exceed"):
        _registration(
            permission_status=SourcePermissionStatus.RESEARCH_ONLY,
            allowed_uses=(SourceUse.RESEARCH, SourceUse.PAPER),
        )


def test_source_registry_rejects_unknown_data_type_even_when_use_is_allowed(registry):
    registry.register(_registration())
    with pytest.raises(SourceRegistryError, match="not registered for data type"):
        registry.authorize(
            "vendor:market-data", "fundamentals", SourceUse.RESEARCH,
            knowledge_cutoff=datetime(2026, 12, 17, 9, 0, tzinfo=UTC),
            effective_at=datetime(2026, 12, 17, 9, 0, tzinfo=UTC),
        )


def test_source_registry_requires_review_and_ingestion_to_precede_revision_recording():
    with pytest.raises(ValueError, match="system_ingested_at cannot be later"):
        _registration(
            system_ingested_at=datetime(2026, 12, 17, 8, 7, tzinfo=UTC),
            revision_recorded_at=datetime(2026, 12, 17, 8, 6, tzinfo=UTC),
        )
    with pytest.raises(ValueError, match="reviewed_at cannot be later"):
        _registration(
            reviewed_at=datetime(2026, 12, 17, 8, 7, tzinfo=UTC),
            revision_recorded_at=datetime(2026, 12, 17, 8, 6, tzinfo=UTC),
        )


def test_paper_and_production_statuses_require_matching_explicit_use():
    with pytest.raises(ValueError, match="PAPER_ALLOWED status requires"):
        _registration(
            permission_status=SourcePermissionStatus.PAPER_ALLOWED,
            allowed_uses=(SourceUse.RESEARCH,),
        )
    with pytest.raises(ValueError, match="PRODUCTION_ALLOWED status requires"):
        _registration(
            permission_status=SourcePermissionStatus.PRODUCTION_ALLOWED,
            allowed_uses=(SourceUse.RESEARCH, SourceUse.BACKTEST, SourceUse.PAPER),
        )



def test_publication_before_review_does_not_grant_permission_before_review_cutoff(registry):
    registry.register(_registration())
    with pytest.raises(SourceRegistryError, match="review was not completed"):
        registry.authorize(
            "vendor:market-data", "adjusted_prices", SourceUse.RESEARCH,
            knowledge_cutoff=datetime(2026, 12, 17, 8, 2, tzinfo=UTC),
            effective_at=datetime(2026, 12, 17, 8, 2, tzinfo=UTC),
            mode=TemporalMode.HISTORICAL_PUBLIC,
        )
    allowed = registry.authorize(
        "vendor:market-data", "adjusted_prices", SourceUse.RESEARCH,
        knowledge_cutoff=datetime(2026, 12, 17, 8, 5, tzinfo=UTC),
        effective_at=datetime(2026, 12, 17, 8, 5, tzinfo=UTC),
        mode=TemporalMode.HISTORICAL_PUBLIC,
    )
    assert allowed.reviewed_at == datetime(2026, 12, 17, 8, 4, tzinfo=UTC)


def test_reviewed_permission_cannot_be_ingested_before_review_completion():
    with pytest.raises(ValueError, match="reviewed_at cannot be later than system_ingested_at"):
        _registration(
            reviewed_at=datetime(2026, 12, 17, 8, 6, tzinfo=UTC),
            system_ingested_at=datetime(2026, 12, 17, 8, 5, tzinfo=UTC),
            revision_recorded_at=datetime(2026, 12, 17, 8, 7, tzinfo=UTC),
        )


def test_source_permission_revision_timestamp_must_advance_monotonically(registry):
    first_id = registry.register(_registration())
    earlier = _registration(
        public_available_at=datetime(2026, 12, 16, 8, 0, tzinfo=UTC),
        system_ingested_at=datetime(2026, 12, 16, 8, 5, tzinfo=UTC),
        revision_recorded_at=datetime(2026, 12, 16, 8, 6, tzinfo=UTC),
        reviewed_at=datetime(2026, 12, 16, 8, 4, tzinfo=UTC),
        supersedes_revision_id=first_id,
        revision_reason="attempted out-of-order correction",
    )
    with pytest.raises(SourceRegistryError, match="must be later than the latest revision"):
        registry.register(earlier)
