"""Canonical raw EOD history availability and correction-selection tests."""
from datetime import date, datetime, timezone, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
duckdb = pytest.importorskip("duckdb")

from quant_next.truth.canonical_pipeline import CanonicalHistoricalPipeline
from quant_next.truth.exchange_calendar import ExchangeCalendar
from quant_next.truth.pit_security_master import PITSecurityMaster
from quant_next.truth.pit_store import PersistentPITStore
from quant_next.truth.providers.nse_ingestion import NSEIngestionEngine
from quant_next.truth.providers.raw_archive import RawArchive
from quant_next.truth.identity_resolver import PITIdentityResolver
from quant_next.truth.source_registry import (
    SourcePermissionStatus, SourceRegistration, SourceRegistry, SourceRegistryError, SourceUse,
)
from hashlib import sha256
from quant_next.truth.universe_instrument import PITInstrumentUniverseBuilder


IST = timezone(timedelta(hours=5, minutes=30))
PERMISSION_CUTOFF = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)
SOURCE_ID = "fixture:licensed"


@pytest.fixture
def pipeline(tmp_path):
    store = PersistentPITStore(tmp_path / "pit")
    master = PITSecurityMaster(store)
    ingestion = NSEIngestionEngine(
        archive=RawArchive(tmp_path / "raw"),
        pit_store=store,
        identity_resolver=PITIdentityResolver(store=store),
    )
    universe = PITInstrumentUniverseBuilder(master, ExchangeCalendar("NSE"))
    source_registry = SourceRegistry(store)
    source_registry.register(SourceRegistration(
        source_id=SOURCE_ID,
        provider_name="Fixture Licensed Provider",
        source_type="licensed_market_data",
        data_types=("eod_ohlcv",),
        permission_status=SourcePermissionStatus.RESEARCH_ONLY,
        allowed_uses=(SourceUse.RESEARCH, SourceUse.BACKTEST),
        effective_from=datetime(2020, 1, 1, tzinfo=timezone.utc),
        public_available_at=datetime(2026, 12, 16, 8, 0, tzinfo=timezone.utc),
        system_ingested_at=datetime(2026, 12, 16, 8, 5, tzinfo=timezone.utc),
        revision_recorded_at=datetime(2026, 12, 16, 8, 6, tzinfo=timezone.utc),
        source_timezone="Asia/Kolkata",
        timestamp_semantics="exchange_event_time",
        terms_reference="fixture:terms",
        licence_document_sha256=sha256(b"fixture licence").hexdigest(),
        review_reference="fixture:legal-review",
        reviewed_by="fixture:reviewer",
        reviewed_at=datetime(2026, 12, 16, 8, 4, tzinfo=timezone.utc),
    ))
    instance = CanonicalHistoricalPipeline(store, ingestion, master, universe, source_registry)
    try:
        yield store, instance
    finally:
        store.close()


def insert_eod(store, instrument_id, trade_date, close, public_at, ingested_at, series="EQ"):
    store.insert_eod({
        "instrument_id": instrument_id.hex,
        "exchange": "NSE",
        "symbol": "FIXTURE",
        "isin": "INE002A01018",
        "trade_date": trade_date,
        "series": series,
        "open": Decimal(str(close)),
        "high": Decimal(str(close)),
        "low": Decimal(str(close)),
        "close": Decimal(str(close)),
        "volume": 1000,
        "turnover": Decimal(str(close * 1000)),
        "identity_resolved": True,
        "source_file_hash": uuid4().hex,
        "source_id": SOURCE_ID,
        "parser_version": "fixture-1",
        "public_available_at": public_at,
        "system_ingested_at": ingested_at,
    })


def test_public_and_system_availability_both_gate_corrections(pipeline):
    store, service = pipeline
    instrument_id = uuid4()
    trade_day = date(2024, 1, 2)
    insert_eod(
        store, instrument_id, trade_day, 100,
        datetime(2024, 1, 2, 19, 0, tzinfo=IST),
        datetime(2024, 1, 2, 20, 0, tzinfo=IST),
    )
    # Public on Jan 3 but not ingested into the system until Jan 4.
    insert_eod(
        store, instrument_id, trade_day, 105,
        datetime(2024, 1, 3, 19, 0, tzinfo=IST),
        datetime(2024, 1, 4, 10, 0, tzinfo=IST),
    )

    before_correction = service.raw_eod_history(
        instrument_id, trade_day, trade_day, datetime(2024, 1, 3, 20, 0, tzinfo=IST),
        permission_cutoff=PERMISSION_CUTOFF, use=SourceUse.BACKTEST
    )
    after_correction = service.raw_eod_history(
        instrument_id, trade_day, trade_day, datetime(2024, 1, 4, 12, 0, tzinfo=IST),
        permission_cutoff=PERMISSION_CUTOFF, use=SourceUse.BACKTEST
    )

    assert len(before_correction) == 1
    assert before_correction[0].close == Decimal("100")
    assert len(after_correction) == 1
    assert after_correction[0].close == Decimal("105")
    assert after_correction[0].system_ingested_at.date() == date(2024, 1, 4)


def test_future_public_revision_does_not_change_historical_query(pipeline):
    store, service = pipeline
    instrument_id = uuid4()
    trade_day = date(2024, 1, 2)
    cutoff = datetime(2024, 1, 3, 20, 0, tzinfo=IST)
    insert_eod(
        store, instrument_id, trade_day, 100,
        datetime(2024, 1, 2, 19, 0, tzinfo=IST),
        datetime(2024, 1, 2, 20, 0, tzinfo=IST),
    )
    before = service.raw_close_series(instrument_id, trade_day, trade_day, cutoff, permission_cutoff=PERMISSION_CUTOFF, use=SourceUse.BACKTEST)
    insert_eod(
        store, instrument_id, trade_day, 999,
        datetime(2024, 1, 10, 19, 0, tzinfo=IST),
        datetime(2024, 1, 10, 20, 0, tzinfo=IST),
    )
    after = service.raw_close_series(instrument_id, trade_day, trade_day, cutoff, permission_cutoff=PERMISSION_CUTOFF, use=SourceUse.BACKTEST)
    assert before == after == [(trade_day, Decimal("100"))]


def test_series_filter_is_explicit_and_unknown_cutoffs_fail(pipeline):
    store, service = pipeline
    instrument_id = uuid4()
    trade_day = date(2024, 1, 2)
    public = datetime(2024, 1, 2, 19, 0, tzinfo=IST)
    ingested = datetime(2024, 1, 2, 20, 0, tzinfo=IST)
    insert_eod(store, instrument_id, trade_day, 100, public, ingested, series="EQ")
    insert_eod(store, instrument_id, trade_day, 200, public, ingested, series="BE")
    cutoff = datetime(2024, 1, 3, 10, 0, tzinfo=IST)

    assert len(service.raw_eod_history(
        instrument_id, trade_day, trade_day, cutoff, series=("EQ",), permission_cutoff=PERMISSION_CUTOFF, use=SourceUse.BACKTEST
    )) == 1
    assert len(service.raw_eod_history(
        instrument_id, trade_day, trade_day, cutoff, permission_cutoff=PERMISSION_CUTOFF, use=SourceUse.BACKTEST
    )) == 2

    with pytest.raises(ValueError, match="timezone-aware"):
        service.raw_eod_history(
            instrument_id, trade_day, trade_day, datetime(2024, 1, 3),
            permission_cutoff=PERMISSION_CUTOFF, use=SourceUse.BACKTEST
        )


def test_raw_eod_query_requires_explicit_permission_for_the_requested_use(pipeline):
    store, service = pipeline
    instrument_id = uuid4()
    trade_day = date(2024, 1, 2)
    insert_eod(
        store, instrument_id, trade_day, 100,
        datetime(2024, 1, 2, 19, 0, tzinfo=IST),
        datetime(2024, 1, 2, 20, 0, tzinfo=IST),
    )
    with pytest.raises(SourceRegistryError, match="not permitted for use 'paper'"):
        service.raw_eod_history(
            instrument_id, trade_day, trade_day,
            datetime(2024, 1, 3, 20, 0, tzinfo=IST),
            permission_cutoff=PERMISSION_CUTOFF,
            use=SourceUse.PAPER,
        )
