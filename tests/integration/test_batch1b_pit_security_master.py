"""PIT security master tests for issuer separation, history, and lineage."""
from datetime import date, datetime, timezone

import pytest
duckdb = pytest.importorskip("duckdb")

from quant_next.truth.pit_model import TemporalMode
from quant_next.truth.pit_security_master import PITSecurityMaster
from quant_next.truth.pit_store import PersistentPITStore


def utc(y, m, d):
    return datetime(y, m, d, 12, tzinfo=timezone.utc)


@pytest.fixture
def setup_store(tmp_path):
    store = PersistentPITStore(tmp_path / "pit")
    master = PITSecurityMaster(store)
    try:
        yield store, master
    finally:
        store.close()


def test_instrument_identity_is_distinct_from_issuer_identity(setup_store):
    _, master = setup_store
    instrument_id = master.register_security(
        exchange="NSE",
        symbol="RELIANCE",
        isin="INE002A01018",
        effective_from=date(2020, 1, 1),
        listing_date=date(1995, 1, 1),
        public_available_at=utc(2020, 1, 1),
        system_ingested_at=utc(2020, 1, 2),
        source_id="verified-security-master",
    )
    record = master.get_security(
        instrument_id, knowledge_cutoff=utc(2021, 1, 1),
        effective_at=date(2021, 1, 1),
    )
    assert record is not None
    assert record.instrument_id == instrument_id
    assert record.issuer_id is None  # never guessed from the ISIN


def test_symbol_change_is_point_in_time(setup_store):
    _, master = setup_store
    instrument_id = master.register_security(
        exchange="NSE",
        symbol="OLDCO",
        isin="INE002A01018",
        effective_from=date(2020, 1, 1),
        listing_date=date(2020, 1, 1),
        public_available_at=utc(2020, 1, 1),
        system_ingested_at=utc(2020, 1, 1),
        source_id="exchange-security-master",
    )
    master.record_symbol_change(
        instrument_id=instrument_id,
        new_symbol="NEWCO",
        effective_from=date(2024, 3, 1),
        public_available_at=utc(2024, 2, 1),
        system_ingested_at=utc(2024, 2, 2),
        source_id="exchange-symbol-change-circular",
    )

    before_announcement = master.get_security(
        instrument_id, knowledge_cutoff=utc(2024, 1, 15),
        effective_at=date(2024, 3, 5),
    )
    after_announcement_before_effective = master.get_security(
        instrument_id, knowledge_cutoff=utc(2024, 2, 15),
        effective_at=date(2024, 2, 20),
    )
    after_effective = master.get_security(
        instrument_id, knowledge_cutoff=utc(2024, 3, 5),
        effective_at=date(2024, 3, 5),
    )
    assert before_announcement is not None and before_announcement.symbol == "OLDCO"
    assert after_announcement_before_effective is not None and after_announcement_before_effective.symbol == "OLDCO"
    assert after_effective is not None and after_effective.symbol == "NEWCO"


def test_symbol_lookup_resolves_the_effective_symbol(setup_store):
    _, master = setup_store
    master.register_security(
        exchange="NSE",
        symbol="ALPHA",
        isin="INE002A01018",
        effective_from=date(2020, 1, 1),
        listing_date=date(2020, 1, 1),
        public_available_at=utc(2020, 1, 1),
        system_ingested_at=utc(2020, 1, 1),
        source_id="fixture",
    )
    assert master.lookup_by_symbol(
        "NSE", "ALPHA", utc(2021, 1, 1), date(2021, 1, 1)
    ) is not None
    assert master.lookup_by_symbol(
        "NSE", "ALPHA", utc(2021, 1, 1), date(2021, 1, 1)
    ).isin == "INE002A01018"


def test_delisting_stops_active_symbol_resolution(setup_store):
    _, master = setup_store
    instrument_id = master.register_security(
        exchange="BSE",
        symbol="DELME",
        isin="INE002A01018",
        effective_from=date(2020, 1, 1),
        listing_date=date(2020, 1, 1),
        public_available_at=utc(2020, 1, 1),
        system_ingested_at=utc(2020, 1, 1),
        source_id="fixture",
    )
    master.record_delisting(
        instrument_id,
        delisting_date=date(2024, 4, 1),
        reason="delisted",
        public_available_at=utc(2024, 3, 1),
        system_ingested_at=utc(2024, 3, 2),
        source_id="exchange-delisting-circular",
    )
    before = master.lookup_by_symbol("BSE", "DELME", utc(2024, 4, 2), date(2024, 3, 29))
    after = master.lookup_by_symbol("BSE", "DELME", utc(2024, 4, 2), date(2024, 4, 2))
    assert before is not None
    assert after is None


def test_lineage_is_explicit_and_point_in_time(setup_store):
    _, master = setup_store
    predecessor = "instrument-before-merger"
    successor = "instrument-after-merger"
    master.register_lineage(
        predecessor, successor, relationship="merger_successor",
        effective_date=date(2024, 7, 1),
        public_available_at=utc(2024, 5, 1),
        system_ingested_at=utc(2024, 5, 2),
        source_id="exchange-merger-circular",
        ratio="1:2",
    )
    hidden = master.get_lineage(
        predecessor, successor, knowledge_cutoff=utc(2024, 4, 1),
        effective_at=date(2024, 7, 2),
    )
    visible = master.get_lineage(
        predecessor, successor, knowledge_cutoff=utc(2024, 6, 1),
        effective_at=date(2024, 7, 2),
    )
    assert hidden is None
    assert visible is not None
    assert visible.ratio == "1:2"


def test_conflicting_instrument_id_and_isin_are_rejected(setup_store):
    _, master = setup_store
    with pytest.raises(
        ValueError,
        match=r"does not match the canonical exchange\+ISIN identity",
    ):
        master.register_security(
            exchange="NSE",
            symbol="RELIANCE",
            isin="INE002A01018",
            instrument_id="00000000-0000-0000-0000-000000000001",
            effective_from=date(2020, 1, 1),
            public_available_at=utc(2020, 1, 1),
            source_id="fixture",
        )


def test_invalid_isin_and_blank_issuer_are_rejected(setup_store):
    _, master = setup_store
    with pytest.raises(ValueError):
        master.register_security(
            exchange="NSE", symbol="BAD", isin="NOTANISIN00",
            effective_from=date(2024, 1, 1), public_available_at=utc(2024, 1, 1),
            source_id="fixture",
        )
    with pytest.raises(ValueError):
        master.register_security(
            exchange="NSE", symbol="BAD", isin="INE002A01018",
            issuer_id="   ", effective_from=date(2024, 1, 1),
            public_available_at=utc(2024, 1, 1), source_id="fixture",
        )


def test_explicit_issuer_mapping_is_retrievable(setup_store):
    _, master = setup_store
    master.register_issuer(
        issuer_id="verified-issuer-1",
        legal_name="Verified Issuer Ltd",
        sector="Energy",
        effective_from=date(2020, 1, 1),
        public_available_at=utc(2020, 1, 1),
        system_ingested_at=utc(2020, 1, 1),
        source_id="official-issuer-map",
    )
    issuer = master.get_issuer(
        "verified-issuer-1", knowledge_cutoff=utc(2021, 1, 1),
        effective_at=date(2021, 1, 1),
    )
    assert issuer is not None
    assert issuer.legal_name == "Verified Issuer Ltd"
