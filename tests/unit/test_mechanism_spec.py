"""Unit tests for mechanism specification."""

import pytest
from decimal import Decimal

from quant_next.research.mechanism_spec import (
    MechanismSpec, MechanismStatus, MechanismHorizon,
    DataRequirement, FailureCondition
)


def _make_complete_spec(**overrides) -> MechanismSpec:
    """Helper to create a complete valid spec."""
    defaults = dict(
        name="Test Mechanism",
        family="test_family",
        hypothesis="Prices underreact to earnings surprises in mid-caps",
        counterparty="Slow institutional committees and retail anchoring",
        horizon=MechanismHorizon.MEDIUM_TERM,
        data_requirements=[
            DataRequirement(
                data_type="quarterly_earnings",
                frequency="quarterly",
                min_history_days=730,
                pit_required=True,
                latency_tolerance="eod"
            )
        ],
        failure_conditions=[
            FailureCondition(
                condition_id="fc_001",
                description="Pre-announcement leakage eliminates drift",
                detection_method="Regress post-event return on pre-event run-up",
                severity="fatal",
                recovery_possible=False
            )
        ],
        entry_logic_description="Buy on next-day open if surprise > 2σ",
        exit_logic_description="Hold 20 days or until thesis invalidated",
        sizing_approach="Vol-scaled to target 1% portfolio contribution",
        execution_requirements="Limit at touch, max 2% ADV participation",
        capacity_estimate=Decimal('5000000'),
        expected_decay="Half-life ~15 trading days",
        validation_plan="Purged WF vs buy-and-hold, DSR > 0.95",
        baseline_comparison="Must beat equal-weight mid-cap index after costs"
    )
    defaults.update(overrides)
    return MechanismSpec(**defaults)


class TestMechanismSpec:
    
    def test_complete_spec_passes_validation(self):
        spec = _make_complete_spec()
        issues = spec.validate_completeness()
        assert len(issues) == 0
    
    def test_missing_hypothesis_fails(self):
        spec = _make_complete_spec(hypothesis="")
        issues = spec.validate_completeness()
        assert any("hypothesis" in i for i in issues)
    
    def test_missing_counterparty_fails(self):
        spec = _make_complete_spec(counterparty="")
        issues = spec.validate_completeness()
        assert any("counterparty" in i for i in issues)
    
    def test_missing_failure_conditions_fails(self):
        spec = _make_complete_spec(failure_conditions=[])
        issues = spec.validate_completeness()
        assert any("failure" in i for i in issues)
    
    def test_content_hash_deterministic(self):
        spec1 = _make_complete_spec()
        spec2 = _make_complete_spec()
        assert spec1.compute_hash() == spec2.compute_hash()
    
    def test_content_hash_changes_with_content(self):
        spec1 = _make_complete_spec()
        spec2 = _make_complete_spec(hypothesis="Different hypothesis")
        assert spec1.compute_hash() != spec2.compute_hash()
    
    def test_serialization_roundtrip(self):
        original = _make_complete_spec()
        data = original.to_dict()
        restored = MechanismSpec.from_dict(data)
        
        assert restored.name == original.name
        assert restored.hypothesis == original.hypothesis
        assert restored.counterparty == original.counterparty
        assert len(restored.data_requirements) == len(original.data_requirements)
        assert len(restored.failure_conditions) == len(original.failure_conditions)
