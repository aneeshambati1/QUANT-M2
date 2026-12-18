"""Unit tests for opportunity registry."""

import pytest
from datetime import datetime, date, timezone, timedelta
from decimal import Decimal
from uuid import uuid4
from dataclasses import replace

from quant_next.research.opportunity_registry import (
    OpportunityRegistry, OpportunityRecord, OpportunityOutcome
)
from quant_next.research.mechanism_spec import MechanismHorizon


def _make_opportunity(**overrides) -> OpportunityRecord:
    defaults = dict(
        opportunity_id=uuid4(),
        security_id=uuid4(),
        mechanism_spec_id=uuid4(),
        family="test_family",
        discovered_at=datetime(2024, 12, 31, 12, tzinfo=timezone.utc),
        discovery_date=date(2024, 12, 31),
        thesis="Test thesis",
        supporting_evidence=["Evidence A"],
        contradicting_evidence=[],
        bear_case="Could be noise",
        expected_horizon=MechanismHorizon.MEDIUM_TERM,
        estimated_capacity=Decimal('1000000')
    )
    defaults.update(overrides)
    return OpportunityRecord(**defaults)


class TestOpportunityRegistry:
    
    def test_register_and_retrieve(self):
        registry = OpportunityRegistry()
        opp = _make_opportunity()
        registry.register(opp)
        
        retrieved = registry.get(opp.opportunity_id)
        assert retrieved is not None
        assert retrieved.thesis == "Test thesis"

    def test_unknown_capacity_is_preserved_as_none(self):
        registry = OpportunityRegistry()
        opp = _make_opportunity(estimated_capacity=None)

        registry.register(opp)

        retrieved = registry.get(opp.opportunity_id)
        assert retrieved is not None
        assert retrieved.estimated_capacity is None
        assert retrieved.to_dict()["estimated_capacity"] is None
    
    def test_update_outcome(self):
        registry = OpportunityRegistry()
        opp = _make_opportunity()
        registry.register(opp)
        
        registry.update_outcome(
            opp.opportunity_id,
            OpportunityOutcome.TRADED,
            outcome_date=date(2025, 1, 15),
            reason="Passed all gates",
            actual_return=Decimal('0.05')
        )
        
        updated = registry.get(opp.opportunity_id)
        assert updated.outcome == OpportunityOutcome.TRADED
        assert updated.actual_return == Decimal('0.05')
    
    def test_get_missed_opportunities(self):
        registry = OpportunityRegistry()
        
        opp1 = _make_opportunity()
        opp2 = _make_opportunity()
        opp3 = _make_opportunity()
        
        registry.register(opp1)
        registry.register(opp2)
        registry.register(opp3)
        
        registry.update_outcome(opp1.opportunity_id, OpportunityOutcome.TRADED, date(2025, 1, 15))
        registry.update_outcome(opp2.opportunity_id, OpportunityOutcome.REJECTED_RISK, date(2025, 1, 15))
        registry.update_outcome(opp3.opportunity_id, OpportunityOutcome.MISSED_DATA_GAP, date(2025, 1, 15))
        
        missed = registry.get_missed_opportunities()
        assert len(missed) == 2
    
    def test_indexes_work(self):
        registry = OpportunityRegistry()
        sec_id = uuid4()
        
        for _ in range(3):
            registry.register(_make_opportunity(security_id=sec_id))
        
        by_sec = registry.get_by_security(sec_id)
        assert len(by_sec) == 3
    
    def test_statistics(self):
        registry = OpportunityRegistry()
        registry.register(_make_opportunity(family="f1"))
        registry.register(_make_opportunity(family="f2"))
        
        stats = registry.get_statistics()
        assert stats['total_opportunities'] == 2
        assert 'by_family' in stats
        assert 'independence_stats' in stats


    def test_register_is_idempotent_for_same_discovery_and_does_not_duplicate_indexes(self):
        registry = OpportunityRegistry()
        opp = _make_opportunity()
        registry.register(opp)
        replayed = replace(
            opp,
            discovered_at=datetime(2024, 12, 31, 13, tzinfo=timezone.utc),
        )
        assert registry.register(replayed) == opp.opportunity_id
        assert len(registry.get_by_security(opp.security_id)) == 1
        assert len(registry.get_by_family(opp.family)) == 1
        assert len(registry.get_by_date(opp.discovery_date)) == 1

    def test_register_rejects_conflicting_content_for_existing_opportunity_id(self):
        registry = OpportunityRegistry()
        opp = _make_opportunity()
        registry.register(opp)
        with pytest.raises(ValueError, match="conflicting discovery content"):
            registry.register(replace(opp, thesis="different thesis"))
        assert registry.get(opp.opportunity_id).thesis == "Test thesis"

    def test_outcome_update_requires_explicit_date_and_only_one_terminal_transition(self):
        registry = OpportunityRegistry()
        opp = _make_opportunity()
        registry.register(opp)
        with pytest.raises(TypeError):
            registry.update_outcome(opp.opportunity_id, OpportunityOutcome.TRADED)
        with pytest.raises(ValueError, match="cannot precede discovery_date"):
            registry.update_outcome(
                opp.opportunity_id, OpportunityOutcome.TRADED, date(2024, 12, 30)
            )
        registry.update_outcome(
            opp.opportunity_id, OpportunityOutcome.TRADED, date(2025, 1, 15),
            actual_return=Decimal("0"),
        )
        assert registry.get(opp.opportunity_id).outcome_date == date(2025, 1, 15)
        assert registry.get(opp.opportunity_id).to_dict()["actual_return"] == "0"
        with pytest.raises(ValueError, match="already has terminal outcome"):
            registry.update_outcome(
                opp.opportunity_id, OpportunityOutcome.REJECTED_RISK, date(2025, 1, 16)
            )

    def test_opportunity_rejects_non_finite_or_untyped_financial_metrics(self):
        with pytest.raises(ValueError, match="estimated_capacity"):
            _make_opportunity(estimated_capacity=Decimal("NaN"))
        with pytest.raises(ValueError, match="estimated_capacity"):
            _make_opportunity(estimated_capacity=Decimal("0"))
        with pytest.raises(ValueError, match="estimated_edge must be a finite Decimal"):
            _make_opportunity(estimated_edge=Decimal("Infinity"))
        with pytest.raises(ValueError, match="confidence_score must be finite"):
            _make_opportunity(confidence_score=float("nan"))
