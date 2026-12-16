"""Unit tests for BSE bhavcopy parser."""

import pytest
from datetime import date
from decimal import Decimal

from quant_next.truth.providers.bse_bhav import BSEBhavcopyProvider


BSE_HEADER = (
    "SC_CODE,SC_NAME,SC_GROUP,SC_ID,DATE,OPEN,HIGH,LOW,CLOSE,LAST,"
    "PREVCLOSE,NO_SH_SHD,NET_TRDVAL,NO_TRADES,DELIV_QTY,DELIV_PER,ISIN_CODE\n"
)

BSE_ROWS = (
    "532540,RELIANCE,A,INE002A01018,01-Jan-2024,2500,2550,2480,2540,2538,2495,"
    "1000000,2500000000,5000,605000,60.5,INE002A01018\n"
    "532150,TCS,A,INE467B01029,01-Jan-2024,3500,3600,3450,3580,-,3490,"
    "500000,1750000000,3000,275000,55.2,INE467B01029\n"
    "532151,ITC,Z,INE154A01025,01-Jan-2024,400,410,395,405,403,398,"
    "2000000,800000000,8000,900000,45.0,INE154A01025\n"
    "999999,GROUP_X,XX,XXX,01-Jan-2024,100,110,90,105,-,95,"
    "1000,100000,10,500,50.0,XXX\n"
)


class TestBSEParser:
    def setup_method(self):
        self.provider = BSEBhavcopyProvider(licence_tag="BSE_TEST")
        self.trade_date = date(2024, 1, 1)

    def test_parses_valid_groups(self):
        text = BSE_HEADER + BSE_ROWS
        obs = self.provider.load_from_bytes(text, self.trade_date)
        symbols = {o.symbol for o in obs}
        assert "RELIANCE" in symbols
        assert "TCS" in symbols
        assert "ITC" in symbols
        assert "GROUP_X" in symbols  # non-standard groups remain raw facts

    def test_field_mapping(self):
        text = BSE_HEADER + BSE_ROWS
        obs = self.provider.load_from_bytes(text, self.trade_date)
        reliance = next(o for o in obs if o.symbol == "RELIANCE")
        assert reliance.exchange.value == "BSE"
        assert reliance.close == Decimal("2540")
        assert reliance.volume == 1000000
        assert reliance.turnover == Decimal("2500000000")
        assert reliance.isin == "INE002A01018"
        assert reliance.series == "A"
        assert reliance.delivery_qty == 605000
        assert reliance.delivery_pct == Decimal("60.5")

    def test_provenance_stamped(self):
        text = BSE_HEADER + BSE_ROWS
        obs = self.provider.load_from_bytes(text, self.trade_date)
        assert all(o.provenance.provider_name == "bse_bhavcopy" for o in obs)
        assert all(o.provenance.licence_tag == "BSE_TEST" for o in obs)
        assert all(o.provenance.available_at.tzinfo is not None for o in obs)
        assert all(o.provenance.available_at.utcoffset().total_seconds() == 19800 for o in obs)

    def test_metadata(self):
        m = self.provider.metadata()
        assert m.provider_name == "bse_bhavcopy"
        assert m.exchange.value == "BSE"
        assert m.licence_tag == "BSE_TEST"

    def test_fetch_daily_raises(self):
        with pytest.raises(NotImplementedError):
            self.provider.fetch_daily_observations(self.trade_date)

    def test_empty_input(self):
        text = BSE_HEADER
        obs = self.provider.load_from_bytes(text, self.trade_date)
        assert obs == []


    def test_all_series_are_retained_and_invalid_isin_stays_unresolved(self):
        result = self.provider.parse_with_errors(BSE_HEADER + BSE_ROWS, self.trade_date)
        row = next(o for o in result.observations if o.symbol == "GROUP_X")
        assert row.series == "XX"
        assert row.isin is None

    def test_missing_required_values_produce_structured_error_not_zero(self):
        bad = (
            "SC_CODE,SC_NAME,SC_GROUP,DATE,OPEN,HIGH,LOW,CLOSE,NO_SH_SHD,NET_TRDVAL\n"
            "123456,BAD,EQ,01-Jan-2024,10,11,9,,1000,50000\n"
        )
        result = self.provider.parse_with_errors(bad, self.trade_date)
        assert result.observations == []
        assert len(result.parse_errors) == 1
        assert result.parse_errors[0].category == "invalid_or_missing_required_value"
        assert "CLOSE" in result.parse_errors[0].detail

    def test_internal_date_is_exposed_for_quarantine(self):
        result = self.provider.parse_with_errors(BSE_HEADER + BSE_ROWS, self.trade_date)
        assert result.internal_date == self.trade_date
        assert result.format_used == "bse_bhavcopy_csv"
