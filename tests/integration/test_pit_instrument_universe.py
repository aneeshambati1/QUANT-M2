"""Point-in-time instrument universe tests."""
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
duckdb = pytest.importorskip("duckdb")

from quant_next.truth.exchange_calendar import CalendarGrade, ExchangeCalendar
from quant_next.truth.pit_security_master import PITSecurityMaster
from quant_next.truth.pit_store import PersistentPITStore
from quant_next.truth.universe_instrument import (
    PITInstrumentUniverseBuilder,
    PITUniverseDataGrade,
)


def utc(year, month, day, hour=12):
    return datetime(year, month, day, hour, tzinfo=timezone.utc)


@pytest.fixture
def master_and_store(tmp_path):
    store = PersistentPITStore(tmp_path / "pit")
    master = PITSecurityMaster(store)
    try:
        yield store, master
    finally:
        store.close()


def register(master, symbol, isin, listing, *, series="EQ", delisting=None, available=None):
    return master.register_security(
        exchange="NSE",
        symbol=symbol,
        isin=isin,
        series=series,
        listing_date=listing,
        delisting_date=delisting,
        effective_from=date(2020, 1, 1),
        public_available_at=available or utc(2020, 1, 1),
        system_ingested_at=available or utc(2020, 1, 1),
        source_id="fixture-security-master",
    )


def test_universe_is_instrument_keyed_and_uses_20_63_trading_sessions(master_and_store):
    _, master = master_and_store
    instrument_id = register(master, "ALPHA", "INE002A01018", date(2024, 1, 1))
    calendar = ExchangeCalendar("NSE")
    calendar.add_holidays(
        [date(2024, 12, 25)],
        source_id="fixture-holiday-file",
        grade=CalendarGrade.VERIFIED_OFFICIAL,
    )
    builder = PITInstrumentUniverseBuilder(
        master, calendar, data_grade=PITUniverseDataGrade.VERIFIED_EXCHANGE
    )
    snapshot = builder.build(
        exchange="NSE",
        as_of=date(2024, 12, 31),
        knowledge_cutoff=utc(2024, 12, 31, 16),
        allowed_series=frozenset({"EQ"}),
    )

    assert len(snapshot.members) == 1
    member = snapshot.members[0]
    assert str(member.instrument_id).replace("-", "") == instrument_id
    assert member.symbol == "ALPHA"
    assert len(snapshot.session_window_20) == 20
    assert len(snapshot.session_window_63) == 63
    assert len(member.history_window_20) == 20
    assert len(member.history_window_63) == 63
    assert snapshot.is_production_grade


def test_unknown_listing_date_is_not_reconstructed_from_first_price(master_and_store):
    _, master = master_and_store
    register(master, "UNKNOWN", "INE467B01029", None)
    builder = PITInstrumentUniverseBuilder(master, ExchangeCalendar("NSE"))
    snapshot = builder.build(
        "NSE", date(2024, 12, 31), utc(2024, 12, 31, 16), frozenset({"EQ"})
    )
    assert snapshot.members == ()
    assert snapshot.excluded_unknown_listing_date == 1
    assert not snapshot.is_production_grade


def test_series_delisting_and_knowledge_cutoff_are_respected(master_and_store):
    _, master = master_and_store
    register(master, "EQNAME", "INE002A01018", date(2020, 1, 1), series="EQ")
    register(master, "BENAME", "INE467B01029", date(2020, 1, 1), series="BE")
    register(
        master, "DEAD", "INE009A01021", date(2020, 1, 1),
        delisting=date(2024, 10, 1),
    )
    register(
        master, "FUTURE", "INE482A01020", date(2020, 1, 1),
        available=utc(2025, 1, 5),
    )
    builder = PITInstrumentUniverseBuilder(master, ExchangeCalendar("NSE"))
    snapshot = builder.build(
        "NSE", date(2024, 12, 31), utc(2024, 12, 31, 16), frozenset({"EQ"})
    )
    assert {member.symbol for member in snapshot.members} == {"EQNAME"}


def test_universe_rejects_naive_or_future_knowledge_cutoff(master_and_store):
    _, master = master_and_store
    builder = PITInstrumentUniverseBuilder(master, ExchangeCalendar("NSE"))
    with pytest.raises(ValueError, match="timezone-aware"):
        builder.build("NSE", date(2024, 12, 31), datetime(2024, 12, 31), frozenset({"EQ"}))
    with pytest.raises(ValueError, match="after as_of"):
        builder.build("NSE", date(2024, 12, 31), utc(2025, 1, 1), frozenset({"EQ"}))


def test_holiday_csv_loader_hashes_bytes_and_requires_explicit_grade(tmp_path):
    calendar = ExchangeCalendar("NSE")
    path = tmp_path / "nse_holidays.csv"
    path.write_text("date,description\n2024-01-26,Republic Day\n", encoding="utf-8")
    digest = calendar.load_holiday_csv(
        path,
        date_column="date",
        source_id="nse-holiday-list-2024",
        grade=CalendarGrade.VERIFIED_OFFICIAL,
    )
    assert len(digest) == 64
    assert not calendar.is_trading_day(date(2024, 1, 26))
    assert calendar.coverage.source_ids == ("nse-holiday-list-2024",)


def test_holiday_csv_rejects_missing_or_invalid_dates(tmp_path):
    calendar = ExchangeCalendar("NSE")
    path = tmp_path / "bad.csv"
    path.write_text("day,label\nnot-a-date,holiday\n", encoding="utf-8")
    with pytest.raises(ValueError, match="missing date column"):
        calendar.load_holiday_csv(
            path, "date", "fixture", CalendarGrade.RECONSTRUCTED
        )
    with pytest.raises(ValueError, match="invalid ISO holiday date"):
        calendar.load_holiday_csv(
            path, "day", "fixture", CalendarGrade.RECONSTRUCTED
        )


def test_seasoning_counts_full_listing_age_not_only_63_day_feature_window(master_and_store):
    _, master = master_and_store
    register(master, "LONG_LISTED", "INE002A01018", date(2020, 1, 1))
    builder = PITInstrumentUniverseBuilder(master, ExchangeCalendar("NSE"))
    snapshot = builder.build(
        "NSE",
        date(2024, 12, 31),
        utc(2024, 12, 31, 16),
        frozenset({"EQ"}),
        minimum_listing_sessions=100,
    )
    assert len(snapshot.members) == 1
    assert snapshot.members[0].sessions_since_listing > 100
    assert len(snapshot.members[0].history_window_63) == 63
