"""Tests for InstrumentUniverseBuilder (Stage 1C)."""
import pytest
from datetime import date, datetime
from decimal import Decimal
from quant_next.truth.universe_instrument import InstrumentUniverseBuilder, InstrumentListing
from quant_next.truth.providers.base import RawObservation, ExchangeCode, DataProvenance


def _obs(sym, trade_date, turnover=20_000_000, series="EQ"):
    prov = DataProvenance(provider_name="test", source_file="test",
                          licence_tag="TEST", ingested_at=datetime.utcnow(),
                          available_at=datetime.combine(trade_date, datetime.min.time()))
    return RawObservation(
        exchange=ExchangeCode.NSE, symbol=sym, isin="INE000A01018",
        trade_date=trade_date, open=Decimal("100"), high=Decimal("105"),
        low=Decimal("95"), close=Decimal("102"),
        last=Decimal("102"), prev_close=Decimal("100"), trades=500,
        volume=100000, turnover=Decimal(str(turnover)),
        series=series, provenance=prov)


def _listing(iid, sym, listed, delisted=None, series="EQ"):
    return InstrumentListing(instrument_id=iid, exchange="NSE", symbol=sym,
                              series=series, listing_date=listed, delisting_date=delisted)


class TestInstrumentUniverse:
    def test_eligible_stock(self):
        ub = InstrumentUniverseBuilder(min_seasoning_days=10, min_avg_turnover_20d=Decimal("1000000"))
        ub.add_listing(_listing("INST1", "AAA", date(2024,1,1)))
        for d in range(1, 25):
            ub.add_observation(_obs("AAA", date(2024,1,d)), "INST1")
        universe = ub.build_eligible_universe(date(2024,1,25))
        assert "INST1" in universe

    def test_insufficient_seasoning_excluded(self):
        ub = InstrumentUniverseBuilder(min_seasoning_days=60, min_avg_turnover_20d=Decimal("1000000"))
        ub.add_listing(_listing("INST1", "AAA", date(2024,1,1)))
        for d in range(1, 25):
            ub.add_observation(_obs("AAA", date(2024,1,d)), "INST1")
        universe = ub.build_eligible_universe(date(2024,1,25))
        assert "INST1" not in universe

    def test_delisted_excluded(self):
        ub = InstrumentUniverseBuilder(min_seasoning_days=5, min_avg_turnover_20d=Decimal("1000000"))
        ub.add_listing(_listing("INST1", "AAA", date(2024,1,1), delisted=date(2024,1,20)))
        for d in range(1, 25):
            ub.add_observation(_obs("AAA", date(2024,1,d)), "INST1")
        universe = ub.build_eligible_universe(date(2024,1,25))
        assert "INST1" not in universe

    def test_non_eq_series_excluded(self):
        ub = InstrumentUniverseBuilder(min_seasoning_days=5, min_avg_turnover_20d=Decimal("1000000"))
        ub.add_listing(_listing("INST1", "AAA", date(2024,1,1), series="BE"))
        for d in range(1, 25):
            ub.add_observation(_obs("AAA", date(2024,1,d), series="BE"), "INST1")
        universe = ub.build_eligible_universe(date(2024,1,25))
        assert "INST1" not in universe

    def test_low_turnover_excluded(self):
        ub = InstrumentUniverseBuilder(min_seasoning_days=5, min_avg_turnover_20d=Decimal("50000000"))
        ub.add_listing(_listing("INST1", "AAA", date(2024,1,1)))
        for d in range(1, 25):
            ub.add_observation(_obs("AAA", date(2024,1,d), turnover=1_000_000), "INST1")
        universe = ub.build_eligible_universe(date(2024,1,25))
        assert "INST1" not in universe

    def test_symbol_lookup(self):
        ub = InstrumentUniverseBuilder()
        ub.add_listing(_listing("INST1", "OLDSYM", date(2020,1,1), delisted=date(2023,6,1)))
        ub.add_listing(_listing("INST1", "NEWSYM", date(2023,6,1)))
        assert ub.get_symbol_for_instrument("INST1", date(2022,1,1)) == "OLDSYM"
        assert ub.get_symbol_for_instrument("INST1", date(2024,1,1)) == "NEWSYM"
        assert ub.get_symbol_for_instrument("NONEXIST", date(2024,1,1)) is None

    def test_empty_universe(self):
        ub = InstrumentUniverseBuilder()
        assert ub.build_eligible_universe(date(2024,1,1)) == set()
