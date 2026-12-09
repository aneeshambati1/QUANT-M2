"""Unit tests for PIT universe construction."""

import pytest
from datetime import date
from decimal import Decimal

from quant_next.truth.providers.base import RawObservation, ListingEvent, ExchangeCode
from quant_next.truth.providers.universe_builder import UniverseBuilder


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
        for i in range(70):
            self.ub.add_observation(_obs("GOOD", date(2024, 1, 1).toordinal() and date.fromordinal(date(2024,1,1).toordinal()+i)))
        elig = self.ub.build_eligible_universe(date(2024, 3, 10))
        assert "GOOD" in elig

    def test_delisted_excluded(self):
        self.ub.add_listing_event(_listing("GONE", "LISTING", date(2020, 1, 1)))
        self.ub.add_listing_event(_listing("GONE", "DELISTING", date(2023, 6, 1)))
        for i in range(70):
            self.ub.add_observation(_obs("GONE", date.fromordinal(date(2023,1,1).toordinal()+i)))
        elig = self.ub.build_eligible_universe(date(2024, 1, 1))
        assert "GONE" not in elig

    def test_insufficient_seasoning_excluded(self):
        self.ub.add_listing_event(_listing("NEWCO", "LISTING", date(2024, 1, 1)))
        for i in range(30):
            self.ub.add_observation(_obs("NEWCO", date.fromordinal(date(2024,1,1).toordinal()+i)))
        elig = self.ub.build_eligible_universe(date(2024, 1, 31))
        assert "NEWCO" not in elig

    def test_low_liquidity_excluded(self):
        self.ub.add_listing_event(_listing("THIN", "LISTING", date(2020, 1, 1)))
        for i in range(70):
            self.ub.add_observation(_obs("THIN", date.fromordinal(date(2024,1,1).toordinal()+i), turnover="100"))
        elig = self.ub.build_eligible_universe(date(2024, 3, 10))
        assert "THIN" not in elig

    def test_suspended_within_grace_included(self):
        self.ub.add_listing_event(_listing("SUSPD", "LISTING", date(2020, 1, 1)))
        # Trades until Jan 10, then stops
        for i in range(70):
            self.ub.add_observation(_obs("SUSPD", date.fromordinal(date(2024,1,1).toordinal()+i)))
        # Query on Jan 12 (within 5-day grace of last trade Jan 10)
        elig = self.ub.build_eligible_universe(date(2024, 1, 12))
        assert "SUSPD" in elig

    def test_suspended_beyond_grace_excluded(self):
        self.ub.add_listing_event(_listing("LONG_SUSP", "LISTING", date(2020, 1, 1)))
        for i in range(70):
            self.ub.add_observation(_obs("LONG_SUSP", date.fromordinal(date(2024,1,1).toordinal()+i)))
        # Last trade ~Mar 10; query Mar 20 (>5 days gap)
        elig = self.ub.build_eligible_universe(date(2024, 3, 20))
        assert "LONG_SUSP" not in elig

    def test_no_listing_event_excluded(self):
        for i in range(70):
            self.ub.add_observation(_obs("ORPHAN", date.fromordinal(date(2024,1,1).toordinal()+i)))
        elig = self.ub.build_eligible_universe(date(2024, 3, 10))
        assert "ORPHAN" not in elig

    def test_future_listing_not_yet_eligible(self):
        self.ub.add_listing_event(_listing("FUTURE", "LISTING", date(2025, 1, 1)))
        for i in range(70):
            self.ub.add_observation(_obs("FUTURE", date.fromordinal(date(2025,1,1).toordinal()+i)))
        elig = self.ub.build_eligible_universe(date(2024, 6, 1))
        assert "FUTURE" not in elig
