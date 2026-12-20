"""Unit tests for FeedbackIntelligence outcome attribution."""
import pytest
from datetime import date, timedelta, datetime, timezone
from decimal import Decimal
from uuid import uuid4
from quant_next.research.feedback_intelligence import (
    FeedbackIntelligence, RecommendationType, FamilyScorecard,
)
from quant_next.research.opportunity_registry import (
    OpportunityRegistry, OpportunityRecord, OpportunityOutcome,
)
from quant_next.research.mechanism_spec import MechanismHorizon

AS_OF = date(2024, 12, 31)

def _make_record(family="momentum", outcome=OpportunityOutcome.TRADED, ret="0.05"):
    return OpportunityRecord(
        opportunity_id=uuid4(), security_id=uuid4(), mechanism_spec_id=uuid4(),
        family=family, discovered_at=datetime(2024, 12, 1, 12, tzinfo=timezone.utc),
        discovery_date=AS_OF - timedelta(days=30), thesis="test",
        supporting_evidence=[], contradicting_evidence=[], bear_case="risk",
        expected_horizon=MechanismHorizon.SHORT_TERM, estimated_capacity=Decimal("100000"),
        outcome=outcome, outcome_date=AS_OF,
        actual_return=Decimal(ret), actual_hold_days=20,
    )

class TestFeedbackBasics:
    def test_empty_registry_report(self):
        reg = OpportunityRegistry()
        fb = FeedbackIntelligence(reg)
        report = fb.generate_report(AS_OF)
        assert report.total_opportunities == 0
        assert report.scorecards == []

    def test_single_family_scorecard(self):
        reg = OpportunityRegistry()
        for i in range(40):
            ret = "0.03" if i < 25 else "-0.02"
            reg.register(_make_record("momentum", OpportunityOutcome.TRADED, ret))
        fb = FeedbackIntelligence(reg)
        report = fb.generate_report(AS_OF)
        assert len(report.scorecards) == 1
        sc = report.scorecards[0]
        assert sc.family_name == "momentum"
        assert sc.n_resolved == 40
        assert sc.hit_rate > 0.6
        assert sc.recommendation == RecommendationType.PROMOTE

    def test_insufficient_evidence_flagged(self):
        reg = OpportunityRegistry()
        for i in range(5):
            reg.register(_make_record("new_family"))
        fb = FeedbackIntelligence(reg)
        report = fb.generate_report(AS_OF)
        assert report.scorecards[0].recommendation == RecommendationType.INSUFFICIENT_EVIDENCE

    def test_suspend_recommendation_for_low_hit_rate(self):
        reg = OpportunityRegistry()
        for i in range(40):
            ret = "0.03" if i < 10 else "-0.02"
            reg.register(_make_record("bad_family", OpportunityOutcome.TRADED, ret))
        fb = FeedbackIntelligence(reg)
        report = fb.generate_report(AS_OF)
        assert report.scorecards[0].recommendation == RecommendationType.SUSPEND

class TestCrossFamilyAnalysis:
    def test_multi_family_report(self):
        reg = OpportunityRegistry()
        for fam in ["momentum", "reversal"]:
            for i in range(35):
                reg.register(_make_record(fam))
        fb = FeedbackIntelligence(reg)
        report = fb.generate_report(AS_OF)
        assert len(report.scorecards) == 2
        assert isinstance(report.cross_family_correlation, dict)

class TestReportStructure:
    def test_frozen_dataclass(self):
        reg = OpportunityRegistry()
        reg.register(_make_record())
        fb = FeedbackIntelligence(reg)
        report = fb.generate_report(AS_OF)
        with pytest.raises(AttributeError):
            report.overall_hit_rate = 0.99
