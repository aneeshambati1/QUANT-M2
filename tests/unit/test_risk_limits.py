"""Unit tests for risk limits."""

import pytest
from datetime import datetime, timedelta
from decimal import Decimal

from quant_next.risk.limits import (
    RiskLimit, LimitType, LimitSeverity, DefaultLimits
)


class TestRiskLimit:
    """Test suite for RiskLimit."""
    
    def test_create_limit(self):
        """Test creating a risk limit."""
        from uuid import uuid4
        
        limit = RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.POSITION_SIZE,
            threshold=Decimal('0.05'),
            severity=LimitSeverity.HARD,
            scope='security',
            description="Max 5% per position"
        )
        
        assert limit.limit_type == LimitType.POSITION_SIZE
        assert limit.threshold == Decimal('0.05')
        assert limit.severity == LimitSeverity.HARD
    
    def test_limit_active_check(self):
        """Test limit active time checking."""
        from uuid import uuid4
        
        now = datetime.utcnow()
        limit = RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.POSITION_SIZE,
            threshold=Decimal('0.05'),
            severity=LimitSeverity.HARD,
            scope='security',
            effective_from=now,
            effective_to=now + timedelta(days=30)
        )
        
        # Should be active now
        assert limit.is_active_at(now + timedelta(days=15))
        
        # Should not be active before effective_from
        assert not limit.is_active_at(now - timedelta(days=1))
        
        # Should not be active after effective_to
        assert not limit.is_active_at(now + timedelta(days=31))
    
    def test_limit_serialization(self):
        """Test limit serialization/deserialization."""
        from uuid import uuid4
        
        original = RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.SECTOR_CONCENTRATION,
            threshold=Decimal('0.25'),
            severity=LimitSeverity.SOFT,
            scope='sector',
            scope_identifier='Technology',
            description="Max 25% in tech sector"
        )
        
        # Serialize
        data = original.to_dict()
        
        # Deserialize
        restored = RiskLimit.from_dict(data)
        
        assert restored.limit_id == original.limit_id
        assert restored.limit_type == original.limit_type
        assert restored.threshold == original.threshold
        assert restored.severity == original.severity
        assert restored.scope_identifier == original.scope_identifier


class TestDefaultLimits:
    """Test suite for DefaultLimits."""
    
    def test_default_values(self):
        """Test default limit values are reasonable."""
        defaults = DefaultLimits()
        
        assert defaults.max_position_pct == Decimal('0.05')
        assert defaults.max_sector_pct == Decimal('0.25')
        assert defaults.max_drawdown_pct == Decimal('0.15')
        assert defaults.min_cash_reserve_pct == Decimal('0.05')
    
    def test_to_risk_limits(self):
        """Test conversion to RiskLimit objects."""
        defaults = DefaultLimits()
        limits = defaults.to_risk_limits(approved_by="test")
        
        assert len(limits) > 0
        
        # Check that all limits have required fields
        for limit in limits:
            assert limit.limit_id is not None
            assert limit.limit_type is not None
            assert limit.threshold > 0
            assert limit.severity is not None
            assert limit.approved_by == "test"
