"""Unit tests for T4 Volatility Timing discovery family."""
import pytest, math
from datetime import date, timedelta
from decimal import Decimal
from quant_next.discovery.volatility_timing_family import VolatilityTimingFamily
from quant_next.discovery.base import SignalStrength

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
        sigs = VolatilityTimingFamily().scan(md, {}, AS_OF)
        assert len(sigs) >= 1
        assert sigs[0].raw_features["signal_type"] == "compression"
        assert sigs[0].raw_features["vol_ratio"] < 0.6

    def test_expansion_detected(self):
        prices = {"EXPAND": _vol_series(AS_OF, 150, short_vol=0.06, long_vol=0.02)}
        md = {"adjusted_prices": prices, "universe": {"EXPAND"}}
        sigs = VolatilityTimingFamily().scan(md, {}, AS_OF)
        assert len(sigs) >= 1
        assert sigs[0].raw_features["signal_type"] == "expansion"

    def test_normal_vol_no_signal(self):
        prices = {"NORMAL": _vol_series(AS_OF, 150, short_vol=0.02, long_vol=0.02)}
        md = {"adjusted_prices": prices, "universe": {"NORMAL"}}
        sigs = VolatilityTimingFamily().scan(md, {}, AS_OF)
        assert len(sigs) == 0

    def test_insufficient_history(self):
        prices = {"SHORT": _vol_series(AS_OF, 30)}
        md = {"adjusted_prices": prices, "universe": {"SHORT"}}
        assert VolatilityTimingFamily().scan(md, {}, AS_OF) == []

class TestVolSpec:
    def test_spec_valid(self):
        spec = VolatilityTimingFamily().get_mechanism_spec()
        assert spec.family == "volatility_timing"
        assert len(spec.failure_conditions) >= 2
    def test_family_name(self):
        assert VolatilityTimingFamily().family_name == "volatility_timing"
