"""Unit tests for mechanism registry."""

import pytest
from decimal import Decimal

from quant_next.research.mechanism_registry import MechanismRegistry
from quant_next.research.mechanism_spec import (
    MechanismSpec, MechanismStatus, MechanismHorizon,
    DataRequirement, FailureCondition
)


def _make_spec(name="Test", family="test_family"):
    return MechanismSpec(
        name=name,
        family=family,
        hypothesis="Test hypothesis",
        counterparty="Test counterparty",
        horizon=MechanismHorizon.MEDIUM_TERM,
        data_requirements=[DataRequirement(
            data_type="daily_ohlcv", frequency="daily",
            min_history_days=252, pit_required=True,
            latency_tolerance="eod"
        )],
        failure_conditions=[FailureCondition(
            condition_id="fc1", description="Test failure",
            detection_method="Test detection", severity="fatal",
            recovery_possible=False
        )],
        entry_logic_description="Test entry",
        exit_logic_description="Test exit",
        validation_plan="Test validation",
        baseline_comparison="Test baseline"
    )


class TestMechanismRegistry:
    
    def test_register_valid_spec(self):
        registry = MechanismRegistry()
        spec = _make_spec()
        spec_id = registry.register(spec)
        
        assert spec_id is not None
        retrieved = registry.get(spec_id)
        assert retrieved is not None
        assert retrieved.name == "Test"
    
    def test_register_incomplete_spec_rejected(self):
        registry = MechanismRegistry()
        spec = MechanismSpec(name="Incomplete")  # Missing required fields
        
        with pytest.raises(ValueError, match="Incomplete"):
            registry.register(spec)
    
    def test_duplicate_detection(self):
        registry = MechanismRegistry()
        spec1 = _make_spec()
        registry.register(spec1)
        
        spec2 = _make_spec()  # Same content
        with pytest.raises(ValueError, match="Duplicate"):
            registry.register(spec2)
    
    def test_valid_status_transition(self):
        registry = MechanismRegistry()
        spec = _make_spec()
        spec_id = registry.register(spec)
        
        registry.update_status(spec_id, MechanismStatus.BACKTESTING, "Starting tests")
        
        updated = registry.get(spec_id)
        assert updated.status == MechanismStatus.BACKTESTING
        assert updated.version == 2
    
    def test_invalid_status_transition_rejected(self):
        registry = MechanismRegistry()
        spec = _make_spec()
        spec_id = registry.register(spec)
        
        # Cannot go directly from PROPOSED to VALIDATED
        with pytest.raises(ValueError, match="Invalid transition"):
            registry.update_status(spec_id, MechanismStatus.VALIDATED)
    
    def test_terminal_states_are_terminal(self):
        registry = MechanismRegistry()
        spec = _make_spec()
        spec_id = registry.register(spec)
        
        registry.update_status(spec_id, MechanismStatus.REJECTED, "Failed")
        
        with pytest.raises(ValueError):
            registry.update_status(spec_id, MechanismStatus.BACKTESTING)
    
    def test_get_by_family(self):
        registry = MechanismRegistry()
        registry.register(_make_spec("A", "family_x"))
        registry.register(_make_spec("B", "family_x"))
        registry.register(_make_spec("C", "family_y"))
        
        family_x = registry.get_by_family("family_x")
        assert len(family_x) == 2
    
    def test_get_active_excludes_terminal(self):
        registry = MechanismRegistry()
        id1 = registry.register(_make_spec("Active"))
        id2 = registry.register(_make_spec("Retired"))
        registry.update_status(id2, MechanismStatus.REJECTED, "Done")
        
        active = registry.get_active()
        assert len(active) == 1
        assert active[0].spec_id == id1
    
    def test_statistics(self):
        registry = MechanismRegistry()
        registry.register(_make_spec("A", "f1"))
        registry.register(_make_spec("B", "f2"))
        
        stats = registry.get_statistics()
        assert stats['total_mechanisms'] == 2
        assert 'by_status' in stats
        assert 'by_family' in stats
