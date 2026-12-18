from datetime import datetime, timezone
from uuid import uuid4

from quant_next.truth.pit_model import TemporalMode
from quant_next.truth.pit_security_master import PITSecurityMaster
from quant_next.truth.pit_store import PersistentPITStore


def _register_pair(store, *, issuer_source_hash="b" * 64, issuer_public=None, issuer_ingested=None):
    master = PITSecurityMaster(store)
    instrument_id = str(uuid4())
    effective_at = datetime(2024, 1, 2, 9, 0, tzinfo=timezone.utc)
    security_public = datetime(2024, 1, 2, 9, 5, tzinfo=timezone.utc)
    security_ingested = datetime(2024, 1, 2, 9, 10, tzinfo=timezone.utc)

    master.register_issuer(
        issuer_id="issuer-1",
        legal_name="Example Industries Limited",
        effective_from=effective_at,
        public_available_at=issuer_public or security_public,
        source_id="fixture:issuer-master",
        sector="Industrials",
        system_ingested_at=issuer_ingested or security_ingested,
        source_hash=issuer_source_hash,
    )
    master.register_security(
        exchange="NSE",
        symbol="EXAMPLE",
        effective_from=effective_at,
        public_available_at=security_public,
        source_id="fixture:security-master",
        instrument_id=instrument_id,
        issuer_id="issuer-1",
        series="EQ",
        system_ingested_at=security_ingested,
        source_hash="a" * 64,
    )
    return master, instrument_id, effective_at


def test_sector_classification_binds_historical_security_and_issuer_revisions(tmp_path):
    store = PersistentPITStore(tmp_path / "pit")
    try:
        master, instrument_id, effective_at = _register_pair(store)
        cutoff = datetime(2024, 1, 2, 10, 0, tzinfo=timezone.utc)

        result = master.get_sector_classification(
            instrument_id,
            knowledge_cutoff=cutoff,
            effective_at=cutoff,
            mode=TemporalMode.HISTORICAL_PUBLIC,
        )

        assert result is not None
        assert result.sector == "Industrials"
        assert result.effective_at == effective_at
        assert result.public_available_at == datetime(2024, 1, 2, 9, 5, tzinfo=timezone.utc)
        assert result.source_id.startswith("pit-security-master:")
        assert len(result.source_hash) == 64
        assert len(result.revision_id) == 32
        assert result.availability_uncertain is False
    finally:
        store.close()


def test_sector_classification_fails_closed_without_upstream_source_hash(tmp_path):
    store = PersistentPITStore(tmp_path / "pit")
    try:
        master, instrument_id, _ = _register_pair(store, issuer_source_hash=None)
        cutoff = datetime(2024, 1, 2, 10, 0, tzinfo=timezone.utc)

        assert master.get_sector_classification(
            instrument_id,
            knowledge_cutoff=cutoff,
            effective_at=cutoff,
            mode=TemporalMode.HISTORICAL_PUBLIC,
        ) is None
    finally:
        store.close()


def test_sector_classification_requires_both_revisions_to_be_public_by_cutoff(tmp_path):
    store = PersistentPITStore(tmp_path / "pit")
    try:
        master, instrument_id, _ = _register_pair(
            store,
            issuer_public=datetime(2024, 1, 2, 10, 1, tzinfo=timezone.utc),
        )
        cutoff = datetime(2024, 1, 2, 10, 0, tzinfo=timezone.utc)

        assert master.get_sector_classification(
            instrument_id,
            knowledge_cutoff=cutoff,
            effective_at=cutoff,
            mode=TemporalMode.HISTORICAL_PUBLIC,
        ) is None
    finally:
        store.close()


def test_sector_classification_requires_both_revisions_in_system_replay(tmp_path):
    store = PersistentPITStore(tmp_path / "pit")
    try:
        master, instrument_id, _ = _register_pair(
            store,
            issuer_ingested=datetime(2024, 1, 2, 10, 1, tzinfo=timezone.utc),
        )
        cutoff = datetime(2024, 1, 2, 10, 0, tzinfo=timezone.utc)

        assert master.get_sector_classification(
            instrument_id,
            knowledge_cutoff=cutoff,
            effective_at=cutoff,
            mode=TemporalMode.SYSTEM_REPLAY,
        ) is None
    finally:
        store.close()
