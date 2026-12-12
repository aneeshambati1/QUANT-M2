"""Batch 1A parser invariants (D17)."""
from datetime import date, timedelta
from decimal import Decimal
from quant_next.truth.providers.nse_bhav import NSEBhavcopyProvider, NSEBhavcopyFormat
LEG_HDR=("SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN\n")
def _legacy(rows): return LEG_HDR+rows
class TestSeriesRetention:
    def test_all_series_retained_as_raw(self):
        rows=("A,EQ,10,11,9,10,,,1000,10000,01-JAN-2024,5,INE002A01018\nB,BE,10,11,9,10,,,1000,10000,01-JAN-2024,5,\n"
              "C,BZ,10,11,9,10,,,1000,10000,01-JAN-2024,5,\nD,ST,10,11,9,10,,,1000,10000,01-JAN-2024,5,\n"
              "E,SM,10,11,9,10,,,1000,10000,01-JAN-2024,5,\nF,FUT,10,11,9,10,,,1000,10000,01-JAN-2024,5,\n")
        res=NSEBhavcopyProvider().parse_with_errors(_legacy(rows),date(2024,1,1))
        assert {o.series for o in res.observations}=={"EQ","BE","BZ","ST","SM","FUT"} and len(res.observations)==6
class TestNoFabricatedZeros:
    def test_udiff_missing_close_is_error_not_zero(self):
        hdr="TradDt,TckrSymb,SctySrs,ISIN,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol,TtlTrfVal\n"
        row="2024-01-01,XYZ,EQ,INE002A01018,10,11,9,,1000,10000\n"
        res=NSEBhavcopyProvider().parse_with_errors(hdr+row,date(2024,1,1),fmt=NSEBhavcopyFormat.UDIFF)
        assert len(res.observations)==0 and any(e.category=="invalid_numeric" for e in res.parse_errors)
    def test_legacy_missing_volume_is_error(self):
        row="XYZ,EQ,10,11,9,10,,,,10000,01-JAN-2024,5,\n"
        res=NSEBhavcopyProvider().parse_with_errors(_legacy(row),date(2024,1,1))
        assert len(res.observations)==0 and res.parse_errors and res.parse_errors[0].row_number==2
class TestNumericParsing:
    def test_thousands_commas(self):
        row='XYZ,EQ,10,11,9,10,,,"1,000,000","2,500,000,000",01-JAN-2024,5,\n'
        res=NSEBhavcopyProvider().parse_with_errors(_legacy(row),date(2024,1,1))
        assert len(res.observations)==1 and res.observations[0].volume==1000000 and res.observations[0].turnover==Decimal("2500000000")
    def test_null_markers_optional_none(self):
        row="XYZ,EQ,10,11,9,10,-,N/A,1000,10000,01-JAN-2024,--,\n"
        o=NSEBhavcopyProvider().parse_with_errors(_legacy(row),date(2024,1,1)).observations[0]
        assert o.last is None and o.prev_close is None and o.trades is None
class TestISINValidation:
    def test_valid_isin_kept(self):
        row="XYZ,EQ,10,11,9,10,,,1000,10000,01-JAN-2024,5,INE002A01018\n"
        assert NSEBhavcopyProvider().parse_with_errors(_legacy(row),date(2024,1,1)).observations[0].isin=="INE002A01018"
    def test_bad_checksum_row_retained_unresolved(self):
        row="XYZ,EQ,10,11,9,10,,,1000,10000,01-JAN-2024,5,INE002A01019\n"
        res=NSEBhavcopyProvider().parse_with_errors(_legacy(row),date(2024,1,1))
        assert len(res.observations)==1 and res.observations[0].isin is None and any(e.category=="invalid_isin" for e in res.parse_errors)
    def test_numeric_code_never_isin(self):
        row="XYZ,EQ,10,11,9,10,,,1000,10000,01-JAN-2024,5,123456\n"
        assert NSEBhavcopyProvider().parse_with_errors(_legacy(row),date(2024,1,1)).observations[0].isin is None
class TestAvailabilityAndDates:
    def test_available_at_tz_aware_ist(self):
        row="XYZ,EQ,10,11,9,10,,,1000,10000,01-JAN-2024,5,\n"
        av=NSEBhavcopyProvider().parse_with_errors(_legacy(row),date(2024,1,1)).observations[0].provenance.available_at
        assert av.tzinfo is not None and av.utcoffset()==timedelta(hours=5,minutes=30) and av.hour==19
    def test_internal_date_legacy(self):
        row="XYZ,EQ,10,11,9,10,,,1000,10000,15-JAN-2024,5,\n"
        res=NSEBhavcopyProvider().parse_with_errors(_legacy(row),date(2024,1,1))
        assert res.internal_date==date(2024,1,15) and res.observations[0].trade_date==date(2024,1,15)
    def test_internal_date_udiff(self):
        hdr="TradDt,TckrSymb,SctySrs,ISIN,OpnPric,HghPric,LwPric,ClsPric,TtlTradgVol,TtlTrfVal\n"
        row="2024-01-15,XYZ,EQ,,10,11,9,10,1000,10000\n"
        res=NSEBhavcopyProvider().parse_with_errors(hdr+row,date(2024,1,1),fmt=NSEBhavcopyFormat.UDIFF)
        assert res.internal_date==date(2024,1,15)
class TestDeliveryAndCompat:
    def test_delivery_parsed_when_present(self):
        hdr=("SYMBOL,SERIES,OPEN,HIGH,LOW,CLOSE,LAST,PREVCLOSE,TOTTRDQTY,TOTTRDVAL,TIMESTAMP,TOTALTRADES,ISIN,DELIV_QTY,DELIV_PER\n")
        row="XYZ,EQ,10,11,9,10,,,1000,10000,01-JAN-2024,5,INE002A01018,600,60.5\n"
        o=NSEBhavcopyProvider().parse_with_errors(hdr+row,date(2024,1,1)).observations[0]
        assert o.delivery_qty==600 and o.delivery_pct==Decimal("60.5")
    def test_delivery_none_when_absent(self):
        row="XYZ,EQ,10,11,9,10,,,1000,10000,01-JAN-2024,5,\n"
        o=NSEBhavcopyProvider().parse_with_errors(_legacy(row),date(2024,1,1)).observations[0]
        assert o.delivery_qty is None and o.delivery_pct is None
    def test_load_from_bytes_backward_compat(self):
        row="XYZ,EQ,10,11,9,10,,,1000,10000,01-JAN-2024,5,\n"
        obs=NSEBhavcopyProvider().load_from_bytes(_legacy(row),date(2024,1,1))
        assert isinstance(obs,list) and len(obs)==1
