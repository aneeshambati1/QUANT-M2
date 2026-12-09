"""Unit tests for AdaptiveExitEngine."""

import pytest
from datetime import date, timedelta
from decimal import Decimal
from uuid import uuid4, UUID

from quant_next.portfolio.adaptive_exit import AdaptiveExitEngine, ExitSignal, ExitReason
from quant_next.discovery.base import DiscoverySignal, SignalStrength
from quant_next.market_state.instrument import InstrumentState, InstrumentRegime


AS_OF = date(2024, 12, 31)


def _make_position(sym="TEST", qty="100"):
    sec_id = UUID(int=hash(sym) % (2**128))
    return sec_id, {"symbol": sym, "quantity": Decimal(qty)}


def _make_signal(sym="TEST", conf=0.8):
    return DiscoverySignal(
        signal_id=uuid4(), security_id=UUID(int=hash(sym) % (2**128)),
        family_name="momentum_cross_sectional", signal_date=AS_OF,
        signal_strength=SignalStrength.MODERATE, thesis="test",
        supporting_evidence=[], contradicting_evidence=[], bear_case="risk",
        confidence_score=conf, causal_entity_id=sym,
    )


def _make_inst_state(sym="TEST", regime=InstrumentRegime.CALM):
    return InstrumentState(
        symbol=sym, as_of=AS_OF, regime=regime,
        realized_vol_20d=0.2, trend_strength_60d=0.5,
        autocorrelation_5d=0.0, distance_from_50dma=0.03,
        n_observations=300, data_quality_flag="ok",
    )


class TestHoldingPeriodExpiry:
    def test_momentum_expires_after_60_days(self):
        sec_id, pos = _make_position("MOM")
        engine = AdaptiveExitEngine(
            entry_dates={sec_id: AS_OF - timedelta(days=61)},
            entry_theses={sec_id: "momentum"},
            entry_families={sec_id: "momentum_cross_sectional"},
        )
        exits = engine.evaluate_exits({sec_id: pos}, {}, {}, AS_OF)
        assert len(exits) == 1
        assert exits[0].reason == ExitReason.HOLDING_PERIOD_EXPIRED
        assert exits[0].fraction_to_exit == Decimal("1.0")

    def test_reversal_expires_after_10_days(self):
        sec_id, pos = _make_position("REV")
        engine = AdaptiveExitEngine(
            entry_dates={sec_id: AS_OF - timedelta(days=11)},
            entry_theses={sec_id: "reversal"},
            entry_families={sec_id: "reversal_cross_sectional"},
        )
        exits = engine.evaluate_exits({sec_id: pos}, {}, {}, AS_OF)
        assert len(exits) == 1
        assert exits[0].reason == ExitReason.HOLDING_PERIOD_EXPIRED


class TestThesisDeterioration:
    def test_momentum_rank_collapse_triggers_exit(self):
        sec_id, pos = _make_position("MOM")
        engine = AdaptiveExitEngine(
            entry_dates={sec_id: AS_OF - timedelta(days=10)},
            entry_theses={sec_id: "momentum"},
            entry_families={sec_id: "momentum_cross_sectional"},
        )
        weak_sig = _make_signal("MOM", conf=0.30)
        exits = engine.evaluate_exits({sec_id: pos}, {"MOM": weak_sig}, {}, AS_OF)
        assert len(exits) == 1
        assert exits[0].reason == ExitReason.THESIS_DETERIORATION

    def test_healthy_momentum_no_exit(self):
        sec_id, pos = _make_position("MOM")
        engine = AdaptiveExitEngine(
            entry_dates={sec_id: AS_OF - timedelta(days=10)},
            entry_theses={sec_id: "momentum"},
            entry_families={sec_id: "momentum_cross_sectional"},
        )
        strong_sig = _make_signal("MOM", conf=0.85)
        exits = engine.evaluate_exits({sec_id: pos}, {"MOM": strong_sig}, {}, AS_OF)
        assert len(exits) == 0


class TestRegimeShift:
    def test_high_vol_triggers_partial_exit(self):
        sec_id, pos = _make_position("VOL")
        engine = AdaptiveExitEngine(
            entry_dates={sec_id: AS_OF - timedelta(days=5)},
            entry_theses={sec_id: "momentum"},
            entry_families={sec_id: "momentum_cross_sectional"},
        )
        hv_state = _make_inst_state("VOL", InstrumentRegime.HIGH_VOLATILITY)
        exits = engine.evaluate_exits({sec_id: pos}, {}, {"VOL": hv_state}, AS_OF)
        assert len(exits) == 1
        assert exits[0].reason == ExitReason.REGIME_SHIFT
        assert exits[0].fraction_to_exit == Decimal("0.50")
        assert exits[0].urgency == "immediate"


class TestOpportunityCost:
    def test_many_competitors_triggers_partial_exit(self):
        sec_id, pos = _make_position("OLD")
        engine = AdaptiveExitEngine(
            entry_dates={sec_id: AS_OF - timedelta(days=10)},
            entry_theses={sec_id: "momentum"},
            entry_families={sec_id: "momentum_cross_sectional"},
        )
        exits = engine.evaluate_exits({sec_id: pos}, {}, {}, AS_OF,
                                      competing_signal_count=6)
        assert len(exits) == 1
        assert exits[0].reason == ExitReason.OPPORTUNITY_COST
        assert exits[0].fraction_to_exit == Decimal("0.25")


class TestExitStructure:
    def test_exit_has_required_fields(self):
        sec_id, pos = _make_position("X")
        engine = AdaptiveExitEngine(
            entry_dates={sec_id: AS_OF - timedelta(days=61)},
            entry_theses={sec_id: "test"},
            entry_families={sec_id: "momentum"},
        )
        exits = engine.evaluate_exits({sec_id: pos}, {}, {}, AS_OF)
        e = exits[0]
        assert isinstance(e.security_id, UUID)
        assert isinstance(e.reason, ExitReason)
        assert e.urgency in ("immediate", "next_open", "end_of_day")
        assert Decimal("0") <= e.fraction_to_exit <= Decimal("1")
        assert e.explanation != ""

    def test_frozen_dataclass(self):
        sec_id, pos = _make_position("X")
        engine = AdaptiveExitEngine(
            entry_dates={sec_id: AS_OF - timedelta(days=61)},
            entry_theses={sec_id: "test"},
            entry_families={sec_id: "momentum"},
        )
        exits = engine.evaluate_exits({sec_id: pos}, {}, {}, AS_OF)
        with pytest.raises(AttributeError):
            exits[0].urgency = "immediate"
