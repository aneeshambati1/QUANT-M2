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
from quant_next.truth.universe_instrument import PITInstrumentUniverseBuilder


IST = timezone(timedelta(hours=5, minutes=30))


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
    instance = CanonicalHistoricalPipeline(store, ingestion, master, universe)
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
        instrument_id, trade_day, trade_day, datetime(2024, 1, 3, 20, 0, tzinfo=IST)
    )
    after_correction = service.raw_eod_history(
        instrument_id, trade_day, trade_day, datetime(2024, 1, 4, 12, 0, tzinfo=IST)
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
    before = service.raw_close_series(instrument_id, trade_day, trade_day, cutoff)
    insert_eod(
        store, instrument_id, trade_day, 999,
        datetime(2024, 1, 10, 19, 0, tzinfo=IST),
        datetime(2024, 1, 10, 20, 0, tzinfo=IST),
    )
    after = service.raw_close_series(instrument_id, trade_day, trade_day, cutoff)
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
        instrument_id, trade_day, trade_day, cutoff, series=("EQ",)
    )) == 1
    assert len(service.raw_eod_history(
        instrument_id, trade_day, trade_day, cutoff
    )) == 2

    with pytest.raises(ValueError, match="timezone-aware"):
        service.raw_eod_history(
            instrument_id, trade_day, trade_day, datetime(2024, 1, 3)
        )
