"""Stage 1 Test E: instrument identity / FinInstrmId-as-ISIN removal."""
from datetime import date
from decimal import Decimal
from quant_next.truth.providers.nse_bhav import NSEBhavcopyProvider, _valid_isin

PROV_HDR = ("TradDt,BizDt,Sgmt,Src,FinInstrmTp,FinInstrmId,ISIN,TckrSymb,SctySrs,"
            "OpnPric,HghPric,LwPric,ClsPric,LastPric,PrvsClsgPric,TtlTradgVol,TtlTrfVal,TtlNbOfTxsExctd\n")


def _row(isin, finid="15254", sym="CEATLTD"):
    return (f"2024-10-31,2024-10-31,CM,NSE,STK,{finid},{isin},{sym},EQ,"
            f"2836.20,2844.30,2776.20,2805.90,2802.00,2830.15,62626,175648791.75,13173\n")


class TestISINValidation:
    def test_valid_isin_accepted(self):
        assert _valid_isin("INE002A01018") == "INE002A01018"
        assert _valid_isin(" ine002a01018 ") == "INE002A01018"

    def test_fininstrmid_is_not_isin(self):
        assert _valid_isin("15254") is None
        assert _valid_isin("2885") is None

    def test_invalid_isin_rejected(self):
        assert _valid_isin("") is None
        assert _valid_isin(None) is None
        assert _valid_isin("SHORT") is None
        assert _valid_isin("123456789012") is None


class TestUDiFFIdentity:
    def test_valid_isin_mapped(self):
        content = PROV_HDR + _row("INE482A01020")
        obs = NSEBhavcopyProvider().load_from_bytes(content, date(2024,10,31))
        assert len(obs) == 1
        assert obs[0].isin == "INE482A01020"

    def test_missing_isin_unresolved_not_fabricated(self):
        content = PROV_HDR + _row("", finid="15254")
        obs = NSEBhavcopyProvider().load_from_bytes(content, date(2024,10,31))
        assert len(obs) == 1
        assert obs[0].isin is None
        assert obs[0].symbol == "CEATLTD"

    def test_numeric_isin_field_rejected(self):
        content = PROV_HDR + _row("15254")
        obs = NSEBhavcopyProvider().load_from_bytes(content, date(2024,10,31))
        assert obs[0].isin is None
