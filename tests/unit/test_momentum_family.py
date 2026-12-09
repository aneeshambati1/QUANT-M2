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


def _synth_prices(end_date: date, n_weekdays=300, trend_up=True, seed_offset=0):
    """Generate adjusted price series ending exactly at end_date."""
    dates = _weekday_series(end_date - timedelta(days=int(n_weekdays*1.5)), n_weekdays)
    # Ensure last date <= end_date
    dates = [d for d in dates if d <= end_date][-n_weekdays:]
    base = 100 + seed_offset
    series = []
    for i, dt in enumerate(dates):
        drift = 0.5 if trend_up else -0.3
        noise = ((i * 7 + seed_offset * 13) % 20) / 100.0
        price = base + drift * i + noise * base
        series.append((dt, Decimal(str(round(price, 2)))))
    return series


class TestMomentumSignalGeneration:
    def setup_method(self):
        self.family = MomentumFamily()
        self.as_of = date(2024, 12, 31)

    def test_strong_signal_high_rank_uptrend(self):
        winners = _synth_prices(self.as_of, 300, trend_up=True, seed_offset=0)
        losers = _synth_prices(self.as_of, 300, trend_up=False, seed_offset=50)
        market_data = {
            "adjusted_prices": {"WINNER": winners, "LOSER": losers},
            "universe": {"WINNER", "LOSER"},
        }
        signals = self.family.scan(market_data, {}, self.as_of)
        assert len(signals) >= 1
        winner_sig = next(s for s in signals if s.causal_entity_id == "WINNER")
        assert winner_sig.signal_strength in (SignalStrength.STRONG, SignalStrength.MODERATE)
        assert winner_sig.family_name == "momentum_cross_sectional"

    def test_weak_or_absent_for_flat_market(self):
        flat = [(d, Decimal("100")) for d in _weekday_series(date(2024, 1, 1), 300)]
        market_data = {"adjusted_prices": {"FLAT": flat}, "universe": {"FLAT"}}
        signals = self.family.scan(market_data, {}, date(2024, 12, 31))
        for sig in signals:
            assert abs(sig.raw_features["momentum_score"]) < 0.01

    def test_insufficient_history_filtered(self):
        short = _synth_prices(self.as_of, 50, trend_up=True)
        market_data = {"adjusted_prices": {"SHORT": short}, "universe": {"SHORT"}}
        signals = self.family.scan(market_data, {}, self.as_of)
        assert len(signals) == 0

    def test_skip_period_respected(self):
        rising_then_crash = _synth_prices(self.as_of, 280, trend_up=True)
        crash_dates = _weekday_series(rising_then_crash[-1][0] + timedelta(days=1), 21)
        for dt in crash_dates:
            rising_then_crash.append((dt, Decimal("50")))
        market_data = {"adjusted_prices": {"CRASHER": rising_then_crash}, "universe": {"CRASHER"}}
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
    def test_signal_has_required_fields(self):
        family = MomentumFamily()
        prices = _synth_prices(date(2024, 12, 31), 300, trend_up=True)
        md = {"adjusted_prices": {"X": prices}, "universe": {"X"}}
        sigs = family.scan(md, {}, date(2024, 12, 31))
        if sigs:
            s = sigs[0]
            assert isinstance(s.signal_id, UUID)
            assert s.thesis != ""
            assert s.bear_case != ""
            assert s.expected_horizon in (MechanismHorizon.SHORT_TERM, MechanismHorizon.MEDIUM_TERM)
            assert isinstance(s.confidence_score, float)
            assert 0.6 <= s.confidence_score <= 1.0

    def test_percentile_boundaries(self):
        n = 100
        spreads = {}
        end_date = date(2024, 12, 31)
        for i in range(n):
            ret_pct = i / n
            base = 100
            dates = _weekday_series(end_date - timedelta(days=int(300*1.5)), 300)
            dates = [d for d in dates if d <= end_date][-300:]
            series = [(dt, Decimal(str(base * (1 + ret_pct * idx / 300))))
                      for idx, dt in enumerate(dates)]
            spreads[f"S{i:03d}"] = series
        md = {"adjusted_prices": spreads, "universe": set(spreads.keys())}
        sigs = MomentumFamily().scan(md, {}, end_date)
        strengths = [s.signal_strength for s in sigs]
        assert SignalStrength.STRONG in strengths or SignalStrength.MODERATE in strengths
        assert all(s.confidence_score >= 0.6 for s in sigs)
