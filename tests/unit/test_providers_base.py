"""Unit tests for provider base interfaces and immutable records."""

import pytest
from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from quant_next.truth.providers.base import (
    RawObservation, CorporateActionEvent, ListingEvent,
    ProviderMetadata, DataProvenance, ExchangeCode, MarketDataProvider,
)


class TestRawObservationImmutability:
    def test_frozen_dataclass(self):
        obs = RawObservation(
            exchange=ExchangeCode.NSE, symbol="RELIANCE", isin="INE002A01018",
            trade_date=date(2024, 1, 1), open=Decimal("2500"), high=Decimal("2550"),
            low=Decimal("2480"), close=Decimal("2540"), last=None, prev_close=None,
            volume=1000000, turnover=Decimal("2500000000"), trades=5000, series="EQ",
            provenance=None,
        )
        with pytest.raises(AttributeError):
            obs.close = Decimal("9999")

    def test_all_fields_present(self):
        prov = DataProvenance(
            provider_name="test", source_file="x.csv", licence_tag="TEST",
            ingested_at=datetime.utcnow(), available_at=datetime.utcnow(),
        )
        obs = RawObservation(
            exchange=ExchangeCode.BSE, symbol="TCS", isin="INE467B01029",
            trade_date=date(2023, 6, 15), open=Decimal("3500"), high=Decimal("3600"),
            low=Decimal("3450"), close=Decimal("3580"), last=Decimal("3575"),
            prev_close=Decimal("3490"), volume=500000, turnover=Decimal("1750000000"),
            trades=3000, series="A", provenance=prov,
        )
        assert obs.exchange == ExchangeCode.BSE
        assert obs.provenance.provider_name == "test"
        assert obs.trades == 3000


class TestCorporateActionFactor:
    def test_split_factor(self):
        ca = CorporateActionEvent(
            exchange=ExchangeCode.NSE, symbol="INFY", isin="INE009A01021",
            action_type="SPLIT", ex_date=date(2024, 3, 1), record_date=date(2024, 2, 28),
            announcement_date=date(2024, 1, 15), ratio_numerator=1, ratio_denominator=2,
        )
        assert ca.price_adjustment_factor == Decimal("0.5")

    def test_bonus_factor_matches_production_convention(self):
        """Production uses num/den for both SPLIT and BONUS.
        
        KNOWN LIMITATION: For a 1:1 bonus, economically the factor should be 2
        (shares double, price halves). Current implementation returns 1. This is
        documented in PriceAdjuster docstring and flagged for Batch 2C refinement.
        The test asserts ACTUAL production behaviour, not ideal economics.
        """
        ca = CorporateActionEvent(
            exchange=ExchangeCode.NSE, symbol="HDFCBANK", isin="INE040A01034",
            action_type="BONUS", ex_date=date(2023, 11, 1), record_date=date(2023, 10, 31),
            announcement_date=date(2023, 9, 1), ratio_numerator=1, ratio_denominator=1,
        )
        # Matches production: num/den = 1/1 = 1
        assert ca.price_adjustment_factor == Decimal("1")

    def test_dividend_no_price_factor(self):
        ca = CorporateActionEvent(
            exchange=ExchangeCode.NSE, symbol="ITC", isin="INE154A01025",
            action_type="DIVIDEND", ex_date=date(2024, 6, 1), record_date=None,
            announcement_date=date(2024, 5, 1), cash_amount_per_share=Decimal("12.5"),
        )
        assert ca.price_adjustment_factor == Decimal("1")


class TestListingEvent:
    def test_event_types(self):
        for etype in ("LISTING", "DELISTING", "SUSPENSION", "RESUMPTION"):
            ev = ListingEvent(
                exchange=ExchangeCode.NSE, symbol="XYZ", isin=None,
                event_type=etype, event_date=date(2020, 1, 1), reason="",
            )
            assert ev.event_type == etype


class TestProviderMetadata:
    def test_defaults(self):
        meta = ProviderMetadata(
            provider_name="test_provider", exchange=ExchangeCode.NSE,
            licence_tag="INTERNAL_USE_ONLY",
        )
        assert meta.redistribution_allowed is False
        assert meta.supports_corporate_actions is False
        assert meta.notes == ""


class TestMarketDataProviderABC:
    def test_cannot_instantiate_abstract(self):
        with pytest.raises(TypeError):
            MarketDataProvider()

    def test_subclass_must_implement_metadata_and_fetch(self):
        class Bad(MarketDataProvider):
            pass
        with pytest.raises(TypeError):
            Bad()

        class Good(MarketDataProvider):
            def metadata(self): return None
            def fetch_daily_observations(self, td): return []
        g = Good()
        assert g.fetch_corporate_actions(date.today()) == []
        assert g.fetch_listing_events(date.today()) == []
