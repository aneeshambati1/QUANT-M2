"""Unit tests for opportunity registry."""

import pytest
from datetime import datetime, date
from decimal import Decimal
from uuid import uuid4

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
        discovered_at=datetime.utcnow(),
        discovery_date=date.today(),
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
    
    def test_update_outcome(self):
        registry = OpportunityRegistry()
        opp = _make_opportunity()
        registry.register(opp)
        
        registry.update_outcome(
            opp.opportunity_id,
            OpportunityOutcome.TRADED,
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
        
        registry.update_outcome(opp1.opportunity_id, OpportunityOutcome.TRADED)
        registry.update_outcome(opp2.opportunity_id, OpportunityOutcome.REJECTED_RISK)
        registry.update_outcome(opp3.opportunity_id, OpportunityOutcome.MISSED_DATA_GAP)
        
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
