"""Unit tests for PIT universe construction."""

import pytest
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

from quant_next.truth.providers.base import (
    RawObservation, ListingEvent, ExchangeCode, DataProvenance,
)
from quant_next.truth.providers.universe_builder import UniverseBuilder


def _weekday_series(start: date, n_weekdays: int):
    """Generate exactly n_weekdays consecutive Mon-Fri dates."""
    out = []
    d = start
    while len(out) < n_weekdays:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _obs(sym, td, turnover="10000000"):
    return RawObservation(
        exchange=ExchangeCode.NSE, symbol=sym, isin=None, trade_date=td,
        open=Decimal("100"), high=Decimal("100"), low=Decimal("100"),
        close=Decimal("100"), last=None, prev_close=None,
        volume=1000, turnover=Decimal(turnover), trades=None, series="EQ",
        provenance=None,
    )


def _listing(sym, etype, edate):
    return ListingEvent(
        exchange=ExchangeCode.NSE, symbol=sym, isin=None,
        event_type=etype, event_date=edate, reason="", provenance=None,
    )


class TestUniverseEligibility:
    def setup_method(self):
        self.ub = UniverseBuilder(
            min_avg_turnover=Decimal("5000000"),
            min_seasoning_days=60,
            suspension_grace_days=5,
        )

    def test_listed_traded_liquid_eligible(self):
        self.ub.add_listing_event(_listing("GOOD", "LISTING", date(2020, 1, 1)))
        dates = _weekday_series(date(2024, 1, 1), 70)
        for td in dates:
            self.ub.add_observation(_obs("GOOD", td))
        elig = self.ub.build_eligible_universe(dates[-1])
        assert "GOOD" in elig

    def test_delisted_excluded(self):
        self.ub.add_listing_event(_listing("GONE", "LISTING", date(2020, 1, 1)))
        self.ub.add_listing_event(_listing("GONE", "DELISTING", date(2023, 6, 1)))
        dates = _weekday_series(date(2023, 1, 1), 70)
        for td in dates:
            self.ub.add_observation(_obs("GONE", td))
        elig = self.ub.build_eligible_universe(date(2024, 1, 1))
        assert "GONE" not in elig

    def test_insufficient_seasoning_excluded(self):
        self.ub.add_listing_event(_listing("NEWCO", "LISTING", date(2024, 1, 1)))
        dates = _weekday_series(date(2024, 1, 1), 30)
        for td in dates:
            self.ub.add_observation(_obs("NEWCO", td))
        elig = self.ub.build_eligible_universe(dates[-1])
        assert "NEWCO" not in elig

    def test_low_liquidity_excluded(self):
        self.ub.add_listing_event(_listing("THIN", "LISTING", date(2020, 1, 1)))
        dates = _weekday_series(date(2024, 1, 1), 70)
        for td in dates:
            self.ub.add_observation(_obs("THIN", td, turnover="100"))
        elig = self.ub.build_eligible_universe(dates[-1])
        assert "THIN" not in elig

    def test_suspended_within_grace_included(self):
        self.ub.add_listing_event(_listing("SUSPD", "LISTING", date(2020, 1, 1)))
        dates = _weekday_series(date(2024, 1, 1), 70)
        for td in dates[:-1]:  # last weekday missing = suspended
            self.ub.add_observation(_obs("SUSPD", td))
        # Query on the day AFTER last trade (within 5-day grace)
        last_trade = dates[-2]
        query = last_trade + timedelta(days=2)
        elig = self.ub.build_eligible_universe(query)
        assert "SUSPD" in elig

    def test_suspended_beyond_grace_excluded(self):
        self.ub.add_listing_event(_listing("LONG_SUSP", "LISTING", date(2020, 1, 1)))
        dates = _weekday_series(date(2024, 1, 1), 70)
        for td in dates[:60]:  # stops trading early
            self.ub.add_observation(_obs("LONG_SUSP", td))
        last_trade = dates[59]
        query = last_trade + timedelta(days=10)  # > grace
        elig = self.ub.build_eligible_universe(query)
        assert "LONG_SUSP" not in elig

    def test_no_listing_event_excluded(self):
        dates = _weekday_series(date(2024, 1, 1), 70)
        for td in dates:
            self.ub.add_observation(_obs("ORPHAN", td))
        elig = self.ub.build_eligible_universe(dates[-1])
        assert "ORPHAN" not in elig

    def test_future_listing_not_yet_eligible(self):
        self.ub.add_listing_event(_listing("FUTURE", "LISTING", date(2025, 1, 1)))
        dates = _weekday_series(date(2025, 1, 1), 70)
        for td in dates:
            self.ub.add_observation(_obs("FUTURE", td))
        elig = self.ub.build_eligible_universe(date(2024, 6, 1))
        assert "FUTURE" not in elig


def _obs_with_provenance_d9(sym, td, turnover, *, available_at, ingested_at):
    provenance = DataProvenance(
        provider_name="fixture", source_file="fixture.csv", licence_tag="TEST",
        available_at=available_at, ingested_at=ingested_at,
    )
    return RawObservation(
        exchange=ExchangeCode.NSE, symbol=sym, isin=None, trade_date=td,
        open=Decimal("100"), high=Decimal("100"), low=Decimal("100"),
        close=Decimal("100"), last=None, prev_close=None,
        volume=1000, turnover=Decimal(turnover), trades=None, series="EQ",
        provenance=provenance,
    )


def _listing_with_provenance_d9(sym, event_type, event_date, *, available_at, ingested_at):
    provenance = DataProvenance(
        provider_name="fixture", source_file="listing-events.csv", licence_tag="TEST",
        available_at=available_at, ingested_at=ingested_at,
    )
    return ListingEvent(
        exchange=ExchangeCode.NSE, symbol=sym, isin=None,
        event_type=event_type, event_date=event_date, reason="", provenance=provenance,
    )


def test_future_observation_cannot_rescue_a_security_suspended_as_of_date():
    ub = UniverseBuilder(
        min_avg_turnover=Decimal("5000000"),
        min_seasoning_days=60,
        suspension_grace_days=5,
    )
    ub.add_listing_event(_listing("SUSPENDED", "LISTING", date(2020, 1, 1)))
    historical = _weekday_series(date(2024, 1, 1), 70)
    for trade_day in historical:
        ub.add_observation(_obs("SUSPENDED", trade_day, turnover="10000000"))

    as_of = historical[-1] + timedelta(days=10)
    ub.add_observation(_obs(
        "SUSPENDED", as_of + timedelta(days=1), turnover="1000000000"
    ))
    assert "SUSPENDED" not in ub.build_eligible_universe(as_of)


def test_latest_relisting_restarts_the_seasoning_period():
    ub = UniverseBuilder(
        min_avg_turnover=Decimal("100"),
        min_seasoning_days=60,
        suspension_grace_days=5,
    )
    ub.add_listing_event(_listing("RELISTED", "LISTING", date(2020, 1, 1)))
    ub.add_listing_event(_listing("RELISTED", "DELISTING", date(2023, 6, 1)))
    ub.add_listing_event(_listing("RELISTED", "LISTING", date(2024, 3, 1)))
    as_of = date(2024, 3, 20)
    for trade_day in _weekday_series(date(2024, 3, 1), 15):
        if trade_day <= as_of:
            ub.add_observation(_obs("RELISTED", trade_day, turnover="10000"))
    assert "RELISTED" not in ub.build_eligible_universe(as_of)


def test_knowledge_cutoff_excludes_not_yet_ingested_observations():
    utc = timezone.utc
    ub = UniverseBuilder(
        min_avg_turnover=Decimal("5000000"),
        min_seasoning_days=60,
        suspension_grace_days=5,
    )
    ub.add_listing_event(_listing_with_provenance_d9(
        "LATE-ROW", "LISTING", date(2020, 1, 1),
        available_at=datetime(2020, 1, 1, 10, tzinfo=utc),
        ingested_at=datetime(2020, 1, 1, 11, tzinfo=utc),
    ))
    as_of = date(2024, 4, 1)
    ub.add_observation(_obs_with_provenance_d9(
        "LATE-ROW", date(2024, 3, 28), "100",
        available_at=datetime(2024, 3, 28, 18, tzinfo=utc),
        ingested_at=datetime(2024, 3, 28, 19, tzinfo=utc),
    ))
    ub.add_observation(_obs_with_provenance_d9(
        "LATE-ROW", date(2024, 3, 29), "10000000",
        available_at=datetime(2024, 3, 29, 18, tzinfo=utc),
        ingested_at=datetime(2024, 4, 1, 19, tzinfo=utc),
    ))

    before_ingestion = datetime(2024, 4, 1, 17, tzinfo=utc)
    after_ingestion = datetime(2024, 4, 1, 20, tzinfo=utc)
    assert "LATE-ROW" not in ub.build_eligible_universe(
        as_of, knowledge_cutoff=before_ingestion
    )
    assert "LATE-ROW" in ub.build_eligible_universe(
        as_of, knowledge_cutoff=after_ingestion
    )


def test_knowledge_cutoff_must_be_timezone_aware():
    ub = UniverseBuilder()
    with pytest.raises(ValueError, match="timezone-aware"):
        ub.build_eligible_universe(
            date(2024, 1, 1), knowledge_cutoff=datetime(2024, 1, 1)
        )
