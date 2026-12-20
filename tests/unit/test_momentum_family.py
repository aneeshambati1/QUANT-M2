"""Unit tests for T2 Momentum discovery family."""

import pytest
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID, uuid5

from quant_next.discovery.momentum_family import MomentumFamily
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

def _synth_prices_dense(end_date: date, trend_up=True, seed_offset=0):
    """Generate dense synthetic observations for session-window algorithm tests.

    Each row stands for one eligible exchange session; the strategy derives its
    horizon from observation count, not from these synthetic calendar dates.
    """
    total_days_needed = 300
    approx_start = end_date - timedelta(days=int(total_days_needed * 1.2))
    
    all_dates = []
    d = approx_start
    while d <= end_date:
        all_dates.append(d)
        d += timedelta(days=1)
        
    final_dates = all_dates[-total_days_needed:]
    
    base = 100 + seed_offset
    series = []
    for i, dt in enumerate(final_dates):
        drift = 0.5 if trend_up else -0.3
        noise = ((i * 7 + seed_offset * 13) % 20) / 100.0
        price = base + drift * i + noise * base
        series.append((dt, Decimal(str(round(price, 2)))))
    return series


class TestMomentumSignalGeneration:
    def test_candidate_without_canonical_instrument_id_is_skipped(self):
        market_data = {
            "adjusted_prices": {
                "WINNER": _synth_prices_dense(self.as_of, trend_up=True),
                "LOSER": _synth_prices_dense(self.as_of, trend_up=False, seed_offset=50),
            },
            "universe": {"WINNER", "LOSER"},
        }
        assert self.family.scan(market_data, {}, self.as_of) == []


    def setup_method(self):
        self.family = MomentumFamily()
        self.as_of = AS_OF_DATE

    def test_strong_signal_high_rank_uptrend(self):
        winners = _synth_prices_dense(self.as_of, trend_up=True, seed_offset=0)
        losers = _synth_prices_dense(self.as_of, trend_up=False, seed_offset=50)
        
        market_data = {
            "adjusted_prices": {"WINNER": winners, "LOSER": losers},
            "universe": {"WINNER", "LOSER"},
        }
        signals = self.family.scan(_with_test_instrument_ids(market_data), {}, self.as_of)
        
        assert len(signals) >= 1, (
            f"Expected >=1 signal, got {len(signals)}. "
            f"Winner series length={len(winners)}, first={winners[0][0]}, last={winners[-1][0]}"
        )
        winner_sig = next(s for s in signals if s.causal_entity_id == "WINNER")
        assert winner_sig.signal_strength in (SignalStrength.STRONG, SignalStrength.MODERATE)
        assert winner_sig.family_name == "momentum_cross_sectional"

    def test_weak_or_absent_for_flat_market(self):
        flat_raw = _synth_prices_dense(self.as_of, trend_up=True, seed_offset=999)
        flat_const = [(d, Decimal("100")) for d, _ in flat_raw]
        
        market_data = {"adjusted_prices": {"FLAT": flat_const}, "universe": {"FLAT"}}
        signals = self.family.scan(_with_test_instrument_ids(market_data), {}, self.as_of)
        
        for sig in signals:
            assert abs(sig.raw_features["momentum_score"]) < 0.01

    def test_requires_full_12_1_session_history_and_skip_window(self):
        full = _synth_prices_dense(self.as_of, trend_up=True)[-253:]
        exactly_short = full[1:]  # 252 observations cannot establish t-252.
        md_short = _with_test_instrument_ids({
            "adjusted_prices": {"X": exactly_short}, "universe": {"X"},
        })
        assert self.family.scan(md_short, {}, self.as_of) == []

        md_full = _with_test_instrument_ids({
            "adjusted_prices": {"X": full}, "universe": {"X"},
        })
        assert self.family.scan(md_full, {}, self.as_of)

    def test_insufficient_history_filtered(self):
        short = _synth_prices_dense(self.as_of, trend_up=True)[:50]
        market_data = {"adjusted_prices": {"SHORT": short}, "universe": {"SHORT"}}
        signals = self.family.scan(_with_test_instrument_ids(market_data), {}, self.as_of)
        assert len(signals) == 0

    def test_skip_period_respected(self):
        rising = _synth_prices_dense(self.as_of - timedelta(days=21), trend_up=True)
        crash_dates = []
        d = rising[-1][0] + timedelta(days=1)
        while len(crash_dates) < 21 and d <= self.as_of:
            crash_dates.append(d)
            d += timedelta(days=1)
            
        full_series = rising + [(dt, Decimal("50")) for dt in crash_dates]
        
        market_data = {"adjusted_prices": {"CRASHER": full_series}, "universe": {"CRASHER"}}
        signals = self.family.scan(_with_test_instrument_ids(market_data), {}, self.as_of)
        
        if signals:
            assert signals[0].raw_features["momentum_score"] > 0


    def test_unsorted_series_and_future_prices_do_not_change_asof_signal(self):
        prices = _synth_prices_dense(self.as_of, trend_up=True)
        base = _with_test_instrument_ids({"adjusted_prices": {"X": prices}, "universe": {"X"}})
        unsorted_future = list(reversed(prices)) + [(self.as_of + timedelta(days=1), Decimal("999999"))]
        changed = _with_test_instrument_ids({"adjusted_prices": {"X": unsorted_future}, "universe": {"X"}})
        first = self.family.scan(base, {}, self.as_of)
        second = self.family.scan(changed, {}, self.as_of)
        assert [item.signal_id for item in first] == [item.signal_id for item in second]
        assert first[0].raw_features == second[0].raw_features

    def test_all_negative_cross_section_emits_no_long_momentum_buys(self):
        prices = {
            "A": _synth_prices_dense(self.as_of, trend_up=False, seed_offset=5),
            "B": _synth_prices_dense(self.as_of, trend_up=False, seed_offset=55),
        }
        md = _with_test_instrument_ids({"adjusted_prices": prices, "universe": set(prices)})
        assert self.family.scan(md, {}, self.as_of) == []


class TestMechanismSpecIntegration:
    def test_get_mechanism_spec_valid(self):
        family = MomentumFamily()
        spec = family.get_mechanism_spec()
        assert spec.name == "Cross-Sectional Momentum (12-1)"
        assert spec.family == "momentum"
        assert spec.horizon == MechanismHorizon.SHORT_TERM
        assert len(spec.data_requirements) >= 1
        assert len(spec.failure_conditions) >= 2

    def test_required_data_types(self):
        family = MomentumFamily()
        dtypes = family.get_required_data_types()
        assert "daily_ohlcv_adjusted" in dtypes
        assert "universe_pit" in dtypes

    def test_family_name_unique_identifier(self):
        family = MomentumFamily()
        assert family.family_name == "momentum_cross_sectional"


class TestSignalStructure:
    AS_OF = AS_OF_DATE
    
    def test_signal_has_required_fields(self):
        family = MomentumFamily()
        prices = _synth_prices_dense(self.AS_OF, trend_up=True)
        md = {"adjusted_prices": {"X": prices}, "universe": {"X"}}
        sigs = family.scan(_with_test_instrument_ids(md), {}, self.AS_OF)
        
        assert len(sigs) >= 1, f"No signals generated. Series len={len(prices)}"
        s = sigs[0]
        assert isinstance(s.signal_id, UUID)
        assert s.thesis != ""
        assert s.bear_case != ""
        assert s.expected_horizon in (MechanismHorizon.SHORT_TERM, MechanismHorizon.MEDIUM_TERM)
        assert s.confidence_score is None  # rank percentile is not a probability
        assert 0.0 <= s.raw_features["percentile"] <= 1.0

    def test_percentile_boundaries(self):
        n = 100
        spreads = {}
        
        for i in range(n):
            ret_pct = i / n
            base = 100
            raw = _synth_prices_dense(self.AS_OF, trend_up=True, seed_offset=i)
            scaled_series = []
            for idx, (dt, _) in enumerate(raw):
                val = base * (1 + ret_pct * idx / 300)
                scaled_series.append((dt, Decimal(str(round(val, 2)))))
            spreads[f"S{i:03d}"] = scaled_series
            
        md = {"adjusted_prices": spreads, "universe": set(spreads.keys())}
        sigs = MomentumFamily().scan(_with_test_instrument_ids(md), {}, self.AS_OF)
        
        strengths = [s.signal_strength for s in sigs]
        assert len(sigs) > 0, f"No signals at all! Spread count={len(spreads)}"
        assert SignalStrength.STRONG in strengths or SignalStrength.MODERATE in strengths
        assert all(0.0 <= s.raw_features["percentile"] <= 1.0 for s in sigs)


    def test_signal_identity_is_stable_across_repeated_scans(self):
        family = MomentumFamily()
        as_of = AS_OF_DATE
        prices = _synth_prices_dense(as_of, trend_up=True)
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
    family = MomentumFamily()
    prices = _synth_prices_dense(AS_OF_DATE, trend_up=True)
    instrument_data = _with_test_instrument_ids({
        "adjusted_prices": {"WINNER": prices},
        "universe": {"WINNER"},
        "average_daily_turnover_20": {"WINNER": Decimal("4999999")},
    })
    assert family.scan(instrument_data, {}, AS_OF_DATE) == []

    instrument_data["average_daily_turnover_20"] = {}
    assert family.scan(instrument_data, {}, AS_OF_DATE) == []


def test_pit_liquidity_gate_accepts_turnover_at_the_declared_floor():
    family = MomentumFamily()
    prices = _synth_prices_dense(AS_OF_DATE, trend_up=True)
    instrument_data = _with_test_instrument_ids({
        "adjusted_prices": {"WINNER": prices},
        "universe": {"WINNER"},
        "average_daily_turnover_20": {"WINNER": Decimal("5000000")},
    })
    assert family.scan(instrument_data, {}, AS_OF_DATE)
