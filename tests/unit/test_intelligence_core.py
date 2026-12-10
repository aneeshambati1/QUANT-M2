"""Tests for the intelligence core (Batch 17). Structural validation only."""
import pytest
import math
import random
from datetime import date, datetime, timedelta
from decimal import Decimal

from quant_next.intelligence.news_engine import NewsEngine, NewsEvent, lexicon_sentiment
from quant_next.intelligence.predictive_engine import (
    PredictiveEngine, Prediction, build_features, N_FEATURES,
)
from quant_next.intelligence.conviction_allocator import ConvictionAllocator
from quant_next.intelligence.contrarian import ContrarianDetector
from quant_next.intelligence.intraday_scheduler import IntradayScheduler, CHECKPOINTS
from quant_next.intelligence.night_system import NightSystem

AS_OF = date(2024, 12, 31)
AS_OF_DT = datetime(2024, 12, 31, 16, 0)


def _news(eid, headline, sym="REL", cat="earnings", cred=0.8, mins_ago=10, sent=None):
    return NewsEvent(
        event_id=eid, headline=headline, source="test",
        published_at=AS_OF_DT - timedelta(minutes=mins_ago),
        entities=(sym,), category=cat, credibility=cred, sentiment=sent)


def _series(n=300, drift=0.001, vol=0.01, seed=1, start=100.0):
    rng = random.Random(seed)
    dates = [AS_OF - timedelta(days=n - 1 - i) for i in range(n)]
    p = start
    out = []
    for d in dates:
        p *= (1 + rng.gauss(drift, vol))
        out.append((d, p))
    return out


def _volumes(series, base=1000000, spike_last=None):
    out = [(d, base) for d, _ in series]
    if spike_last:
        out[-1] = (out[-1][0], spike_last)
    return out


class TestNewsEngine:
    def test_lexicon_positive_negative(self):
        assert lexicon_sentiment("company beats profit record growth") > 0.5
        assert lexicon_sentiment("fraud probe crash plunge loss") < -0.5
        assert lexicon_sentiment("the company held a meeting") == 0.0

    def test_impact_decays_with_age(self):
        ne = NewsEngine(half_life_hours=12)
        fresh = _news("e1", "record profit beats guidance surge", mins_ago=5)
        old = _news("e2", "strong growth win contract approval", mins_ago=24*60)
        ne.ingest(fresh); ne.ingest(old)
        assert abs(ne.impact_score(fresh, AS_OF_DT)) > abs(ne.impact_score(old, AS_OF_DT))

    def test_future_event_zero_impact_pit(self):
        ne = NewsEngine()
        future = NewsEvent("f", "beat record", "test", AS_OF_DT + timedelta(hours=1),
                           ("REL",), "earnings", credibility=0.9)
        ne.ingest(future)
        assert ne.impact_score(future, AS_OF_DT) == 0.0

    def test_duplicate_story_novelty_drops(self):
        ne = NewsEngine()
        e1 = _news("a", "reliance beats profit estimates record", mins_ago=60)
        e2 = _news("b", "reliance beats profit estimates record", mins_ago=5)
        ne.ingest(e1)
        assert ne.ingest(e2) < 0.5

    def test_aggregate_sentiment_sign(self):
        ne = NewsEngine()
        ne.ingest(_news("p", "record profit surge win approval", mins_ago=30))
        assert ne.aggregate_sentiment("REL", AS_OF_DT) > 0
        ne2 = NewsEngine()
        ne2.ingest(_news("n", "fraud probe penalty crash", cat="scandal", mins_ago=30))
        assert ne2.aggregate_sentiment("REL", AS_OF_DT) < 0

    def test_breaking_detection_and_structural(self):
        ne = NewsEngine()
        ne.ingest(_news("b", "record profit surge win approval", mins_ago=5, cred=0.95))
        assert len(ne.detect_breaking(AS_OF_DT)) >= 1
        ne.ingest(_news("s", "fraud investigation penalty", cat="fraud", mins_ago=60))
        assert ne.has_structural_negative("REL", AS_OF_DT)


class TestPredictiveEngine:
    def test_learns_direction_from_synthetic_signal(self):
        eng = PredictiveEngine()
        rng = random.Random(7)
        for i in range(600):
            x = [rng.gauss(0, 1) for _ in range(N_FEATURES)]
            ret = 0.01 * x[0] + rng.gauss(0, 0.005)
            fd = AS_OF - timedelta(days=100 + i)
            eng.update(x, fd, ret, 5, fd + timedelta(days=5))
        pos = [0.0]*N_FEATURES; pos[0] = 2.0
        neg = [0.0]*N_FEATURES; neg[0] = -2.0
        p_pos = eng.predict("X", pos, AS_OF, 5).prob_up
        p_neg = eng.predict("X", neg, AS_OF, 5).prob_up
        assert p_pos > p_neg and p_pos > 0.5

    def test_leakage_guards(self):
        eng = PredictiveEngine()
        x = [0.0]*N_FEATURES
        with pytest.raises(ValueError):
            eng.update(x, AS_OF, 0.01, 5, AS_OF)
        with pytest.raises(ValueError):
            eng.update(x, AS_OF, 0.01, 5, AS_OF + timedelta(days=2))

    def test_prediction_structure_and_intervals(self):
        eng = PredictiveEngine()
        pred = eng.predict("X", [0.0]*N_FEATURES, AS_OF, 5)
        assert isinstance(pred, Prediction)
        assert pred.interval_low <= pred.interval_high
        assert 0.0 <= pred.prob_up <= 1.0
        assert pred.n_train == 0

    def test_calibration_tracking(self):
        eng = PredictiveEngine()
        rng = random.Random(3)
        for i in range(100):
            x = [rng.gauss(0,1) for _ in range(N_FEATURES)]
            fd = AS_OF - timedelta(days=200+i)
            ret = 0.01*x[0] + rng.gauss(0,0.01)
            eng.update(x, fd, ret, 5, fd + timedelta(days=5))
            eng.predict(f"S{i}", x, fd, 5)
            eng.resolve(f"S{i}", 5, fd, ret)
        rep = eng.calibration_report()
        assert rep["n_resolved"] >= 20 and rep["brier_score"] >= 0.0

    def test_build_features_pit_and_length(self):
        s = _series(300)
        assert len(build_features(s, AS_OF)) == N_FEATURES
        assert len(build_features(s, AS_OF - timedelta(days=100))) == N_FEATURES


class TestConvictionAllocator:
    def _pred(self, sym, p, edge, n, conf, lo=-0.03, hi=0.06):
        return Prediction(symbol=sym, as_of=AS_OF, horizon_days=5,
                          prob_up=p, expected_return=edge,
                          interval_low=lo, interval_high=hi,
                          n_train=n, confidence=conf)

    def test_no_edge_rejected(self):
        alloc = ConvictionAllocator(nav=1.0)
        d = alloc.allocate([self._pred("X", 0.55, 0.0001, 500, 0.8)], {}, {"X": 0.02}, AS_OF)
        assert d[0].gate_tier == "rejected"

    def test_base_tier_capped_15(self):
        alloc = ConvictionAllocator(nav=1.0)
        d = alloc.allocate([self._pred("X", 0.56, 0.01, 100, 0.5)], {}, {"X": 0.02}, AS_OF)
        assert d[0].gate_tier == "base" and d[0].target_weight <= 0.15

    def test_extreme_tier_can_reach_70(self):
        alloc = ConvictionAllocator(nav=1.0, kelly_scale=1.0)
        preds = [self._pred("NVDA_LIKE", 0.80, 0.08, 600, 0.9, lo=-0.02, hi=0.10)]
        d = alloc.allocate(preds, {"NVDA_LIKE": 0.5}, {"NVDA_LIKE": 0.02}, AS_OF)
        assert d[0].gate_tier == "extreme" and d[0].target_weight >= 0.60

    def test_survival_floor_binds_high_vol(self):
        alloc = ConvictionAllocator(nav=1.0, kelly_scale=1.0, max_portfolio_dd=0.25)
        preds = [self._pred("HV", 0.80, 0.10, 600, 0.9, lo=-0.05, hi=0.15)]
        d = alloc.allocate(preds, {"HV": 0.5}, {"HV": 0.10}, AS_OF)
        assert d[0].target_weight <= 0.625 + 1e-6

    def test_extreme_requires_news_confirmation(self):
        alloc = ConvictionAllocator(nav=1.0, kelly_scale=1.0)
        d = alloc.allocate([self._pred("X", 0.80, 0.08, 600, 0.9)], {}, {"X": 0.02}, AS_OF)
        assert d[0].gate_tier != "extreme"

    def test_portfolio_budget_respected(self):
        alloc = ConvictionAllocator(nav=1.0)
        preds = [self._pred(f"S{i}", 0.65, 0.03, 300, 0.7) for i in range(15)]
        d = alloc.allocate(preds, {}, {f"S{i}": 0.02 for i in range(15)}, AS_OF)
        assert sum(x.target_weight for x in d) <= 0.98 + 1e-6


class TestContrarian:
    def _crash_series(self):
        s = _series(200, drift=0.0005, vol=0.008, seed=5)
        last_d = s[-1][0]
        p = s[-1][1]
        crash = []
        for i in range(1, 7):
            p *= 0.945
            crash.append((last_d + timedelta(days=i), p))
        return s + crash

    def test_panic_detected_with_sentiment(self):
        ne = NewsEngine()
        s = self._crash_series()
        as_of = s[-1][0]
        as_of_dt = datetime.combine(as_of, datetime.max.time())
        ne.ingest(NewsEvent("c", "plunge crash loss warns slump", "test",
                            as_of_dt - timedelta(hours=2), ("PANIC",),
                            "earnings", credibility=0.8))
        det = ContrarianDetector(ne)
        sig = det.detect("PANIC", s, _volumes(s, spike_last=4000000), as_of, as_of_dt)
        assert sig is not None and not sig.structural_risk and sig.overreaction_score > 0.3

    def test_structural_news_rejects(self):
        ne = NewsEngine()
        s = self._crash_series()
        as_of = s[-1][0]
        as_of_dt = datetime.combine(as_of, datetime.max.time())
        ne.ingest(NewsEvent("f", "fraud probe investigation penalty", "test",
                            as_of_dt - timedelta(hours=2), ("PANIC",),
                            "fraud", credibility=0.9))
        det = ContrarianDetector(ne)
        sig = det.detect("PANIC", s, _volumes(s, spike_last=4000000), as_of, as_of_dt)
        assert sig is not None and sig.structural_risk

    def test_no_signal_on_calm_series(self):
        s = _series(200, drift=0.0005, vol=0.008)
        det = ContrarianDetector(NewsEngine())
        assert det.detect("CALM", s, _volumes(s), AS_OF, AS_OF_DT) is None


class TestScheduler:
    def test_four_checkpoints(self):
        acts = IntradayScheduler().plan_day(AS_OF)
        assert len(acts) == 4
        assert [a.kind for a in acts] == ["open", "midday", "pre_close", "post_close"]

    def test_event_trigger_on_breaking(self):
        ne = NewsEngine()
        ne.ingest(_news("b", "record profit surge win approval", mins_ago=5, cred=0.95))
        sched = IntradayScheduler(ne)
        act = sched.check_event_trigger(AS_OF_DT)
        assert act is not None and act.kind == "event_triggered"
        assert sched.check_event_trigger(AS_OF_DT + timedelta(minutes=1)) is None

    def test_stop_breach_forces_exit(self):
        sched = IntradayScheduler()
        positions = {"X": {"entry_price": 100.0, "quantity": 10}}
        v = sched.verify_positions(positions, {}, {"X": 90.0}, AS_OF_DT)
        assert v[0].action == "exit" and v[0].urgency == "immediate"

    def test_thesis_decay_exit(self):
        sched = IntradayScheduler()
        positions = {"X": {"entry_price": 100.0, "quantity": 10}}
        weak = Prediction("X", AS_OF, 5, 0.30, 0.0, -0.02, 0.02, 300, 0.7)
        v = sched.verify_positions(positions, {"X": weak}, {"X": 101.0}, AS_OF_DT)
        assert v[0].action == "exit"

    def test_activation_report(self):
        sched = IntradayScheduler()
        act = sched.plan_day(AS_OF)[0]
        rep = sched.run_activation(act, {"X": {"entry_price": 100.0, "quantity": 5}},
                                   {}, {"X": 102.0})
        assert rep.n_positions_checked == 1 and rep.verdicts[0].action == "hold"


class TestNightSystem:
    def test_battle_plan_structure_and_pit(self):
        prices = {f"S{i}": _series(300, drift=0.001 if i < 4 else -0.001, seed=i)
                  for i in range(8)}
        vols = {s: _volumes(p) for s, p in prices.items()}
        plan = NightSystem().run(AS_OF, prices, set(prices.keys()), vols)
        assert plan.as_of == AS_OF
        assert plan.for_session == AS_OF + timedelta(days=1)
        assert len(plan.predictions) == 8
        assert plan.total_intended_weight <= 0.98 + 1e-6
        assert "no profit guarantee" in plan.disclaimer
        for p in plan.predictions:
            assert p.as_of == AS_OF

    def test_models_trained_leak_guarded(self):
        prices = {f"S{i}": _series(300, seed=i) for i in range(4)}
        ns = NightSystem()
        ns.run(AS_OF, prices, set(prices.keys()))
        assert ns.engine.calibration_report()["n_train_5d"] > 0
