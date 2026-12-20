"""Unit tests for T3 Reversal discovery family."""

import pytest
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID, uuid5

from quant_next.discovery.reversal_family import ReversalFamily
from quant_next.discovery.base import SignalStrength
from quant_next.research.mechanism_spec import MechanismHorizon


TEST_INSTRUMENT_NAMESPACE = UUID("6f1c2a4e-9b7d-4e3a-8c5f-2d9a1b0c7e42")


def _with_test_instrument_ids(market_data):
    """Attach explicitly synthetic IDs to isolated algorithm fixtures."""
    market_data["instrument_ids"] = {
        symbol: uuid5(TEST_INSTRUMENT_NAMESPACE, f"synthetic:{symbol}")
        for symbol in market_data.get("universe", set())
    }
    return market_data


AS_OF_DATE = date(2024, 12, 31)

def _calendar_series(end_date: date, n_days: int, trend="down"):
    start = end_date - timedelta(days=n_days - 1)
    series = []
    base = 200.0 if trend == "down" else 100.0
    for i in range(n_days):
        dt = start + timedelta(days=i)
        if trend == "down":
            price = base * (1 - 0.005 * i)
        elif trend == "up":
            price = base * (1 + 0.005 * i)
        else:
            price = base
        series.append((dt, Decimal(str(round(max(price, 1.0), 2)))))
    return series


class TestReversalSignalGeneration:
    def setup_method(self):
        self.family = ReversalFamily()
        self.as_of = AS_OF_DATE

    def test_strong_signal_for_worst_performer(self):
        losers = _calendar_series(self.as_of, 30, trend="down")
        winners = _calendar_series(self.as_of, 30, trend="up")
        md = {
            "adjusted_prices": {"LOSER": losers, "WINNER": winners},
            "universe": {"LOSER", "WINNER"},
        }
        signals = self.family.scan(_with_test_instrument_ids(md), {}, self.as_of)
        assert len(signals) >= 1
        loser_sig = next(s for s in signals if s.causal_entity_id == "LOSER")
        assert loser_sig.signal_strength in (SignalStrength.STRONG, SignalStrength.MODERATE)
        assert loser_sig.raw_features["reversal_score"] < 0

    def test_no_signal_for_uptrend_only(self):
        winners = _calendar_series(self.as_of, 30, trend="up")
        md = {"adjusted_prices": {"UP": winners}, "universe": {"UP"}}
        signals = self.family.scan(_with_test_instrument_ids(md), {}, self.as_of)
        assert len(signals) <= 1

    def test_one_month_reversal_uses_21_exchange_session_returns(self):
        full = _calendar_series(self.as_of, 22, trend="down")
        instrument = UUID(int=42)
        enough = {
            "adjusted_prices": {"X": full}, "universe": {"X"},
            "instrument_ids": {"X": instrument},
        }
        too_short = {
            "adjusted_prices": {"X": full[1:]}, "universe": {"X"},
            "instrument_ids": {"X": instrument},
        }
        assert ReversalFamily().scan(enough, {}, self.as_of)
        assert ReversalFamily().scan(too_short, {}, self.as_of) == []

    def test_insufficient_history_filtered(self):
        short = _calendar_series(self.as_of, 5, trend="down")
        md = {"adjusted_prices": {"SHORT": short}, "universe": {"SHORT"}}
        signals = self.family.scan(_with_test_instrument_ids(md), {}, self.as_of)
        assert len(signals) == 0

    def test_multiple_stocks_bottom_ranked_selected(self):
        spreads = {}
        for i in range(20):
            trend = "down" if i < 5 else ("up" if i > 15 else "flat")
            spreads[f"S{i:02d}"] = _calendar_series(self.as_of, 30, trend=trend)
        md = {"adjusted_prices": spreads, "universe": set(spreads.keys())}
        sigs = self.family.scan(_with_test_instrument_ids(md), {}, self.as_of)
        assert len(sigs) >= 1
        assert all(s.raw_features["reversal_score"] < 0 for s in sigs)


    def test_unsorted_prices_match_sorted_prices_and_future_rows_are_ignored(self):
        from datetime import timedelta
        import uuid

        prices = _calendar_series(self.as_of, 30, trend="down")
        instrument = uuid.uuid4()
        base = {"adjusted_prices": {"X": prices}, "universe": {"X"}, "instrument_ids": {"X": instrument}}
        later = list(reversed(prices)) + [(self.as_of + timedelta(days=1), Decimal("1"))]
        changed = {"adjusted_prices": {"X": later}, "universe": {"X"}, "instrument_ids": {"X": instrument}}
        expected = self.family.scan(base, {}, self.as_of)
        actual = self.family.scan(changed, {}, self.as_of)
        assert [item.signal_id for item in expected] == [item.signal_id for item in actual]
        assert expected[0].raw_features == actual[0].raw_features


class TestReversalMechanismSpec:
    def test_spec_valid(self):
        spec = ReversalFamily().get_mechanism_spec()
        assert spec.name == "Cross-Sectional Short-Term Reversal (20d)"
        assert spec.family == "reversal"
        assert spec.horizon == MechanismHorizon.SHORT_TERM
        assert len(spec.failure_conditions) >= 2

    def test_required_data_types(self):
        dtypes = ReversalFamily().get_required_data_types()
        assert "daily_ohlcv_adjusted" in dtypes

    def test_family_name(self):
        assert ReversalFamily().family_name == "reversal_cross_sectional"


class TestReversalSignalStructure:
    def test_signal_fields_complete(self):
        prices = _calendar_series(AS_OF_DATE, 30, trend="down")
        md = {"adjusted_prices": {"X": prices}, "universe": {"X"}}
        sigs = ReversalFamily().scan(_with_test_instrument_ids(md), {}, AS_OF_DATE)
        assert len(sigs) >= 1
        s = sigs[0]
        assert isinstance(s.signal_id, UUID)
        assert s.thesis != ""
        assert s.bear_case != ""
        assert s.expected_horizon == MechanismHorizon.SHORT_TERM
        assert s.confidence_score is None
        assert 0.0 <= s.raw_features["percentile"] <= 1.0

    def test_confidence_inversely_related_to_rank(self):
        spreads = {}
        for i in range(10):
            severity = i / 10.0
            series = []
            for j in range(30):
                dt = AS_OF_DATE - timedelta(days=29-j)
                price = 100 * (1 - severity * 0.01 * j)
                series.append((dt, Decimal(str(round(max(price, 1), 2)))))
            spreads[f"S{i}"] = series
        md = {"adjusted_prices": spreads, "universe": set(spreads.keys())}
        sigs = ReversalFamily().scan(_with_test_instrument_ids(md), {}, AS_OF_DATE)
        if len(sigs) >= 2:
            percentiles = [s.raw_features["percentile"] for s in sigs]
            scores = [s.raw_features["reversal_score"] for s in sigs]
            worst_idx = scores.index(min(scores))
            assert percentiles[worst_idx] == min(percentiles)
            assert all(s.confidence_score is None for s in sigs)


    def test_signal_identity_is_stable_across_repeated_scans(self):
        family = ReversalFamily()
        as_of = AS_OF_DATE
        prices = _calendar_series(as_of, 30, trend="down")
        md = _with_test_instrument_ids({
            "adjusted_prices": {"X": prices},
            "universe": {"X"},
        })
        first = family.scan(md, {}, as_of)
        second = family.scan(md, {}, as_of)
        assert first
        assert [signal.signal_id for signal in first] == [
            signal.signal_id for signal in second
        ]
        assert all(signal.estimated_edge is None for signal in first)
        assert all(signal.confidence_score is None for signal in first)



def test_pit_liquidity_gate_rejects_missing_or_sub_floor_turnover():
    prices = _calendar_series(AS_OF_DATE, 30, trend="down")
    family = ReversalFamily()
    instrument_data = _with_test_instrument_ids({
        "adjusted_prices": {"LOSER": prices},
        "universe": {"LOSER"},
        "average_daily_turnover_20": {"LOSER": Decimal("4999999")},
    })
    assert family.scan(instrument_data, {}, AS_OF_DATE) == []

    instrument_data["average_daily_turnover_20"] = {}
    assert family.scan(instrument_data, {}, AS_OF_DATE) == []


def test_pit_liquidity_gate_accepts_turnover_at_the_declared_floor():
    prices = _calendar_series(AS_OF_DATE, 30, trend="down")
    family = ReversalFamily()
    instrument_data = _with_test_instrument_ids({
        "adjusted_prices": {"LOSER": prices},
        "universe": {"LOSER"},
        "average_daily_turnover_20": {"LOSER": Decimal("5000000")},
    })
    assert family.scan(instrument_data, {}, AS_OF_DATE)
