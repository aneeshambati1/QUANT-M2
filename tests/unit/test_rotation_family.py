"""Unit tests for T1 Sector Rotation discovery family."""

import pytest
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID, uuid5

from quant_next.discovery.rotation_family import RotationFamily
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

def _series(end_date, n_days=90, trend="up"):
    start = end_date - timedelta(days=n_days-1)
    out = []
    base = 100.0
    for i in range(n_days):
        dt = start + timedelta(days=i)
        p = base * (1 + 0.004*i) if trend=="up" else (base*(1-0.004*i) if trend=="down" else base)
        out.append((dt, Decimal(str(round(max(p,1),2)))))
    return out

class TestRotationSignals:
    def test_strong_sector_generates_signals(self):
        prices = {f"S{i}": _series(AS_OF, 90, "up" if i<5 else "down") for i in range(10)}
        sectors = {f"S{i}": "TECH" if i<5 else "ENERGY" for i in range(10)}
        md = {"adjusted_prices": prices, "universe": set(prices.keys()), "sector_map": sectors}
        sigs = RotationFamily().scan(_with_test_instrument_ids(md), {}, AS_OF)
        assert len(sigs) >= 1
        assert all(s.raw_features["sector"] == "TECH" for s in sigs)

    def test_single_name_sector_is_excluded_from_rotation(self):
        prices = {f"S{i}": _series(AS_OF, 90, "up" if i == 0 else "down") for i in range(4)}
        sectors = {"S0": "SINGLE", "S1": "ENERGY", "S2": "ENERGY", "S3": "ENERGY"}
        md = {"adjusted_prices": prices, "universe": set(prices), "sector_map": sectors}
        sigs = RotationFamily().scan(_with_test_instrument_ids(md), {}, AS_OF)
        assert all(signal.raw_features["sector"] != "SINGLE" for signal in sigs)


    def test_no_sector_map_returns_empty(self):
        prices = {"A": _series(AS_OF)}
        md = {"adjusted_prices": prices, "universe": {"A"}, "sector_map": {}}
        assert RotationFamily().scan(_with_test_instrument_ids(md), {}, AS_OF) == []

    def test_sector_rotation_requires_60_exchange_sessions(self):
        prices_short = {
            **{f"T{i}": _series(AS_OF, 60, "up") for i in range(3)},
            **{f"E{i}": _series(AS_OF, 60, "down") for i in range(3)},
        }
        prices_full = {
            **{f"T{i}": _series(AS_OF, 61, "up") for i in range(3)},
            **{f"E{i}": _series(AS_OF, 61, "down") for i in range(3)},
        }
        sector_map = {
            **{f"T{i}": "TECH" for i in range(3)},
            **{f"E{i}": "ENERGY" for i in range(3)},
        }
        short = {
            "adjusted_prices": prices_short, "universe": set(prices_short),
            "sector_map": sector_map,
        }
        full = {
            "adjusted_prices": prices_full, "universe": set(prices_full),
            "sector_map": sector_map,
        }
        assert RotationFamily().scan(_with_test_instrument_ids(short), {}, AS_OF) == []
        assert RotationFamily().scan(_with_test_instrument_ids(full), {}, AS_OF)

    def test_rotation_does_not_buy_sectors_when_all_absolute_returns_are_negative(self):
        prices = {
            **{f"A{i}": _series(AS_OF, 90, "down") for i in range(3)},
            **{f"B{i}": _series(AS_OF, 90, "down") for i in range(3)},
        }
        sectors = {
            **{f"A{i}": "SECTOR_A" for i in range(3)},
            **{f"B{i}": "SECTOR_B" for i in range(3)},
        }
        market = {
            "adjusted_prices": prices, "universe": set(prices),
            "sector_map": sectors,
        }
        assert RotationFamily().scan(_with_test_instrument_ids(market), {}, AS_OF) == []

    def test_insufficient_history_filtered(self):
        prices = {"A": _series(AS_OF, 10)}
        sectors = {"A": "TECH"}
        md = {"adjusted_prices": prices, "universe": {"A"}, "sector_map": sectors}
        assert RotationFamily().scan(_with_test_instrument_ids(md), {}, AS_OF) == []

class TestRotationSpec:
    def test_spec_valid(self):
        spec = RotationFamily().get_mechanism_spec()
        assert spec.family == "rotation"
        assert len(spec.failure_conditions) >= 2
    def test_family_name(self):
        assert RotationFamily().family_name == "sector_rotation"
