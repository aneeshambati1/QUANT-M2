"""Legacy diagnostic charge estimates — NOT a source-verified legal schedule.

Separates trading charges from capital-gains tax, but its fixed/partial rate
tables are historical estimates only. They are not a complete current,
exchange-group-aware, effective-dated or contract-note-reconciled schedule.

Do not use this module to attest statutory correctness or production costs.
Use the provenance-bearing FeeSchedule and TaxPolicyRegistry only after the
exact primary source documents are archived, hashed, reviewed and effective-
dated. In particular, the legacy flat BSE charge cannot represent the
group-specific BSE equity-segment notice effective 2027-01-01.
"""
from datetime import date
from decimal import Decimal
from typing import NamedTuple, List


class ChargeRate(NamedTuple):
    effective_from: date
    rate: Decimal
    is_percentage: bool
    source: str
    notes: str = ""


STT_DELIVERY_RATES: List[ChargeRate] = [
    ChargeRate(date(2004, 10, 1), Decimal("0.00125"), True, "Finance Act 2004", "Original"),
    ChargeRate(date(2008, 6, 1), Decimal("0.001"), True, "Finance Act 2008", "Reduced to 0.1%"),
]

NSE_EXCHANGE_CHARGE_RATES: List[ChargeRate] = [
    ChargeRate(date(2020, 1, 1), Decimal("0.0000322"), True, "NSE Circular NSE/CM/43765", "₹3.22/lakh"),
]

BSE_EXCHANGE_CHARGE_RATES: List[ChargeRate] = [
    ChargeRate(date(2020, 1, 1), Decimal("0.0000375"), True, "BSE Notice 20200101-15", "₹3.75/lakh"),
]

SEBI_CHARGE_RATES: List[ChargeRate] = [
    ChargeRate(date(2020, 4, 1), Decimal("0.000001"), True, "SEBI Master Circular", "₹10/crore"),
]

STAMP_DUTY_RATES: List[ChargeRate] = [
    ChargeRate(date(2020, 7, 1), Decimal("0.00015"), True, "Finance Act 2020", "0.015% buy side"),
]

GST_RATE = Decimal("0.18")
DEFAULT_BROKERAGE_RATE = Decimal("0.0003")
DEFAULT_BROKERAGE_FLAT_CAP = Decimal("20")
DP_CHARGE_PER_SELL = Decimal("13.5")
DP_CHARGE_GST = DP_CHARGE_PER_SELL * GST_RATE


def _rate_for(rates: List[ChargeRate], trade_date: date) -> ChargeRate:
    applicable = [r for r in rates if r.effective_from <= trade_date]
    if not applicable:
        raise ValueError(f"No charge rate effective on {trade_date}")
    return max(applicable, key=lambda r: r.effective_from)


def compute_stt(notional: Decimal, trade_date: date) -> Decimal:
    rate = _rate_for(STT_DELIVERY_RATES, trade_date)
    return (notional * rate.rate).quantize(Decimal("0.01"))


def compute_exchange_charge(notional: Decimal, trade_date: date, exchange: str = "NSE") -> Decimal:
    rates = NSE_EXCHANGE_CHARGE_RATES if exchange == "NSE" else BSE_EXCHANGE_CHARGE_RATES
    rate = _rate_for(rates, trade_date)
    return (notional * rate.rate).quantize(Decimal("0.01"))


def compute_sebi_charge(notional: Decimal, trade_date: date) -> Decimal:
    rate = _rate_for(SEBI_CHARGE_RATES, trade_date)
    return (notional * rate.rate).quantize(Decimal("0.01"))


def compute_stamp_duty(notional: Decimal, trade_date: date) -> Decimal:
    rate = _rate_for(STAMP_DUTY_RATES, trade_date)
    return (notional * rate.rate).quantize(Decimal("0.01"))


def compute_brokerage(notional: Decimal, rate: Decimal = DEFAULT_BROKERAGE_RATE,
                       flat_cap: Decimal = DEFAULT_BROKERAGE_FLAT_CAP) -> Decimal:
    return min(notional * rate, flat_cap).quantize(Decimal("0.01"))


def compute_gst(brokerage: Decimal, exchange_charge: Decimal) -> Decimal:
    return ((brokerage + exchange_charge) * GST_RATE).quantize(Decimal("0.01"))


def compute_dp_charge() -> Decimal:
    return (DP_CHARGE_PER_SELL + DP_CHARGE_GST).quantize(Decimal("0.01"))


def compute_total_buy_charges(notional: Decimal, trade_date: date,
                                brokerage_rate: Decimal = DEFAULT_BROKERAGE_RATE,
                                exchange: str = "NSE") -> dict:
    stt = compute_stt(notional, trade_date)
    exch = compute_exchange_charge(notional, trade_date, exchange)
    sebi = compute_sebi_charge(notional, trade_date)
    stamp = compute_stamp_duty(notional, trade_date)
    brok = compute_brokerage(notional, brokerage_rate)
    gst = compute_gst(brok, exch)
    return {"stt": stt, "exchange": exch, "sebi": sebi, "stamp_duty": stamp,
            "brokerage": brok, "gst": gst, "dp_charge": Decimal("0"),
            "total": stt + exch + sebi + stamp + brok + gst}


def compute_total_sell_charges(notional: Decimal, trade_date: date,
                                 brokerage_rate: Decimal = DEFAULT_BROKERAGE_RATE,
                                 exchange: str = "NSE") -> dict:
    stt = compute_stt(notional, trade_date)
    exch = compute_exchange_charge(notional, trade_date, exchange)
    sebi = compute_sebi_charge(notional, trade_date)
    brok = compute_brokerage(notional, brokerage_rate)
    gst = compute_gst(brok, exch)
    dp = compute_dp_charge()
    return {"stt": stt, "exchange": exch, "sebi": sebi, "stamp_duty": Decimal("0"),
            "brokerage": brok, "gst": gst, "dp_charge": dp,
            "total": stt + exch + sebi + brok + gst + dp}
