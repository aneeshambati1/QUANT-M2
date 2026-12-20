"""Unit tests for T4 Volatility Timing discovery family."""

import pytest
import math
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID, uuid5

from quant_next.discovery.volatility_timing_family import VolatilityTimingFamily
from quant_next.discovery.base import SignalStrength


TEST_INSTRUMENT_NAMESPACE = UUID("6f1c2a4e-9b7d-4e3a-8c5f-2d9a1b0c7e42")


def _with_test_instrument_ids(market_data):
    """Attach explicitly synthetic IDs to isolated algorithm fixtures."""
    market_data["instrument_ids"] = {
        symbol: uuid5(TEST_INSTRUMENT_NAMESPACE, f"synthetic:{symbol}")
        for symbol in market_data.get("universe", set())
    }
    return market_data


AS_OF = date(2024, 12, 31)

def _vol_series(end_date, n_days=150, short_vol=0.01, long_vol=0.03):
    import random
    rng = random.Random(42)
    start = end_date - timedelta(days=n_days-1)
    out = []
    p = 100.0
    for i in range(n_days):
        dt = start + timedelta(days=i)
        v = short_vol if i >= n_days - 20 else long_vol
        r = rng.gauss(0, v)
        p *= (1+r)
        out.append((dt, Decimal(str(round(max(p,1),2)))))
    return out

class TestVolCompression:
    def test_compression_detected(self):
        prices = {"COMPRESS": _vol_series(AS_OF, 150, short_vol=0.005, long_vol=0.03)}
        md = {"adjusted_prices": prices, "universe": {"COMPRESS"}}
        sigs = VolatilityTimingFamily().scan(_with_test_instrument_ids(md), {}, AS_OF)
        assert len(sigs) >= 1
        assert sigs[0].raw_features["signal_type"] == "compression"
        assert sigs[0].raw_features["vol_ratio"] < 0.6

    def test_expansion_detected(self):
        prices = {"EXPAND": _vol_series(AS_OF, 150, short_vol=0.06, long_vol=0.02)}
        md = {"adjusted_prices": prices, "universe": {"EXPAND"}}
        sigs = VolatilityTimingFamily().scan(_with_test_instrument_ids(md), {}, AS_OF)
        assert len(sigs) >= 1
        assert sigs[0].raw_features["signal_type"] == "expansion"

    def test_normal_vol_no_signal(self):
        prices = {"NORMAL": _vol_series(AS_OF, 150, short_vol=0.02, long_vol=0.02)}
        md = {"adjusted_prices": prices, "universe": {"NORMAL"}}
        sigs = VolatilityTimingFamily().scan(_with_test_instrument_ids(md), {}, AS_OF)
        assert len(sigs) == 0

    def test_insufficient_history(self):
        prices = {"SHORT": _vol_series(AS_OF, 30)}
        md = {"adjusted_prices": prices, "universe": {"SHORT"}}
        assert VolatilityTimingFamily().scan(_with_test_instrument_ids(md), {}, AS_OF) == []

    def test_unsorted_prices_match_sorted_prices_and_future_rows_are_ignored(self):
        from datetime import timedelta
        import uuid

        prices = _vol_series(AS_OF, 150, short_vol=0.005, long_vol=0.03)
        instrument = uuid.uuid4()
        base = {"adjusted_prices": {"X": prices}, "universe": {"X"}, "instrument_ids": {"X": instrument}}
        later = list(reversed(prices)) + [(AS_OF + timedelta(days=1), Decimal("1"))]
        changed = {"adjusted_prices": {"X": later}, "universe": {"X"}, "instrument_ids": {"X": instrument}}
        expected = VolatilityTimingFamily().scan(base, {}, AS_OF)
        actual = VolatilityTimingFamily().scan(changed, {}, AS_OF)
        assert [item.signal_id for item in expected] == [item.signal_id for item in actual]
        assert expected[0].raw_features == actual[0].raw_features


class TestVolSpec:
    def test_spec_valid(self):
        spec = VolatilityTimingFamily().get_mechanism_spec()
        assert spec.family == "volatility_timing"
        assert len(spec.failure_conditions) >= 2
    def test_family_name(self):
        assert VolatilityTimingFamily().family_name == "volatility_timing"
