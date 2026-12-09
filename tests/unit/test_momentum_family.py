"""Unit tests for T2 Momentum discovery family."""

import pytest
from datetime import date, timedelta
from decimal import Decimal
from uuid import UUID

from quant_next.discovery.momentum_family import MomentumFamily
from quant_next.discovery.base import SignalStrength
from quant_next.research.mechanism_spec import MechanismHorizon


def _weekday_series(start: date, n_weekdays: int):
    out = []
    d = start
    while len(out) < n_weekdays:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def _synth_prices_aligned(end_date: date, n_weekdays=300, trend_up=True, seed_offset=0):
    """Generate adjusted price series covering FULL lookback window ending at end_date.
    
    Key fix: Generate EXTRA weekdays beyond what's needed so that even after
    filtering to [end_date - LOOKBACK_DAYS, end_date], we have >= MIN_VALID_OBS
    data points inside the scan window.
    """
    # Lookback window needs: LOOKBACK_DAYS + SKIP_DAYS = 252 + 21 = 273 trading days
    # Plus buffer for safety: generate 400 weekdays total
    total_needed = max(n_weekdays, 400)
    
    # Start far enough back to guarantee coverage
    approx_start = end_date - timedelta(days=int(total_needed * 1.5))
    all_dates = _weekday_series(approx_start, total_needed + 100)
    
    # Take ONLY dates <= end_date, then keep LAST n_weekdays
    valid_dates = [d for d in all_dates if d <= end_date]
    final_dates = valid_dates[-n_weekdays:]
    
    base = 100 + seed_offset
    series = []
    for i, dt in enumerate(final_dates):
        drift = 0.5 if trend_up else -0.3
        noise = ((i * 7 + seed_offset * 13) % 20) / 100.0
        price = base + drift * i + noise * base
        series.append((dt, Decimal(str(round(price, 2)))))
    return series


# Shared constant used across multiple test classes
AS_OF_DATE = date(2024, 12, 31)


class TestMomentumSignalGeneration:
    def setup_method(self):
        self.family = MomentumFamily()
        self.as_of = AS_OF_DATE

    def test_strong_signal_high_rank_uptrend(self):
        winners = _synth_prices_aligned(self.as_of, 300, trend_up=True, seed_offset=0)
        losers = _synth_prices_aligned(self.as_of, 300, trend_up=False, seed_offset=50)
        
        market_data = {
            "adjusted_prices": {"WINNER": winners, "LOSER": losers},
            "universe": {"WINNER", "LOSER"},
        }
        signals = self.family.scan(market_data, {}, self.as_of)
        
        assert len(signals) >= 1, (
            f"Expected >=1 signal, got {len(signals)}. "
            f"Winner series length={len(winners)}, first={winners[0][0]}, last={winners[-1][0]}"
        )
        winner_sig = next(s for s in signals if s.causal_entity_id == "WINNER")
        assert winner_sig.signal_strength in (SignalStrength.STRONG, SignalStrength.MODERATE)
        assert winner_sig.family_name == "momentum_cross_sectional"

    def test_weak_or_absent_for_flat_market(self):
        flat_raw = _synth_prices_aligned(self.as_of, 300, trend_up=True, seed_offset=999)
        flat_const = [(d, Decimal("100")) for d, _ in flat_raw]
        
        market_data = {"adjusted_prices": {"FLAT": flat_const}, "universe": {"FLAT"}}
        signals = self.family.scan(market_data, {}, self.as_of)
        
        for sig in signals:
            assert abs(sig.raw_features["momentum_score"]) < 0.01

    def test_insufficient_history_filtered(self):
        short = _synth_prices_aligned(self.as_of, 50, trend_up=True)
        market_data = {"adjusted_prices": {"SHORT": short}, "universe": {"SHORT"}}
        signals = self.family.scan(market_data, {}, self.as_of)
        assert len(signals) == 0

    def test_skip_period_respected(self):
        rising = _synth_prices_aligned(self.as_of - timedelta(days=21), 280, trend_up=True)
        crash_dates = _weekday_series(rising[-1][0] + timedelta(days=1), 21)
        crash_dates = [d for d in crash_dates if d <= self.as_of][:21]
        
        full_series = rising + [(d, Decimal("50")) for d in crash_dates]
        
        market_data = {"adjusted_prices": {"CRASHER": full_series}, "universe": {"CRASHER"}}
        signals = self.family.scan(market_data, {}, self.as_of)
        
        if signals:
            assert signals[0].raw_features["momentum_score"] > 0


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
    # FIX: Define as_of locally since setup_method isn't inherited here
    AS_OF = AS_OF_DATE
    
    def test_signal_has_required_fields(self):
        family = MomentumFamily()
        prices = _synth_prices_aligned(self.AS_OF, 300, trend_up=True)
        md = {"adjusted_prices": {"X": prices}, "universe": {"X"}}
        sigs = family.scan(md, {}, self.AS_OF)
        
        assert len(sigs) >= 1, f"No signals generated. Series len={len(prices)}"
        s = sigs[0]
        assert isinstance(s.signal_id, UUID)
        assert s.thesis != ""
        assert s.bear_case != ""
        assert s.expected_horizon in (MechanismHorizon.SHORT_TERM, MechanismHorizon.MEDIUM_TERM)
        assert isinstance(s.confidence_score, float)
        assert 0.59 <= s.confidence_score <= 1.01

    def test_percentile_boundaries(self):
        n = 100
        spreads = {}
        
        for i in range(n):
            ret_pct = i / n
            base = 100
            raw = _synth_prices_aligned(self.AS_OF, 300, trend_up=True, seed_offset=i)
            scaled_series = []
            for idx, (dt, _) in enumerate(raw):
                val = base * (1 + ret_pct * idx / 300)
                scaled_series.append((dt, Decimal(str(round(val, 2)))))
            spreads[f"S{i:03d}"] = scaled_series
            
        md = {"adjusted_prices": spreads, "universe": set(spreads.keys())}
        sigs = MomentumFamily().scan(md, {}, self.AS_OF)
        
        strengths = [s.signal_strength for s in sigs]
        assert len(sigs) > 0, f"No signals at all! Spread count={len(spreads)}"
        assert SignalStrength.STRONG in strengths or SignalStrength.MODERATE in strengths
        assert all(0.59 <= s.confidence_score <= 1.01 for s in sigs)
