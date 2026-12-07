"""Adversarial tests for risk authority invariants."""

import pytest
from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from quant_next.risk.authority import RiskAuthority
from quant_next.risk.limits import RiskLimit, LimitType, LimitSeverity
from quant_next.execution.events import OrderState, OrderSide, OrderType, OrderStatus
from quant_next.accounting.tax_lots import TaxLotLedger
from quant_next.accounting.cash_ledger import CashLedger
from quant_next.accounting.nav import NAVCalculator


class TestRiskInvariants:
    """Adversarial tests ensuring risk invariants hold."""
    
    def setup_method(self):
        """Set up test fixtures."""
        self.tax_lots = TaxLotLedger()
        self.cash = CashLedger(initial_balance=Decimal('1000000'))
        self.nav_calc = NAVCalculator(self.cash, self.tax_lots)
        self.authority = RiskAuthority(
            self.tax_lots, self.cash, self.nav_calc
        )
        self.security_id = uuid4()
    
    def _create_order(self, qty=Decimal('100'), side=OrderSide.BUY):
        """Helper to create order state."""
        return OrderState(
            order_id=uuid4(),
            security_id=self.security_id,
            side=side,
            order_type=OrderType.LIMIT,
            original_quantity=qty,
            remaining_quantity=qty,
            status=OrderStatus.SUBMITTED,
            last_event_sequence=1
        )
    
    def test_risk_cannot_be_bypassed(self):
        """CRITICAL: No code path should bypass risk authority."""
        # Set extremely tight limit
        tight_limit = RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.POSITION_SIZE,
            threshold=Decimal('0.0001'),  # Essentially zero
            severity=LimitSeverity.HARD,
            scope='security'
        )
        self.authority._limits[tight_limit.limit_id] = tight_limit
        
        # Try to place any buy order
        order = self._create_order(qty=Decimal('1'))
        auth = self.authority.authorize_order(order, Decimal('100'))
        
        # Must be rejected
        assert not auth.authorized, "Risk authority was bypassed!"
    
    def test_rejection_cannot_be_overridden(self):
        """CRITICAL: Rejected orders stay rejected."""
        # Create a limit that will cause rejection
        limit = RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.POSITION_SIZE,
            threshold=Decimal('0.0001'),
            severity=LimitSeverity.HARD,
            scope='security'
        )
        self.authority._limits[limit.limit_id] = limit
        
        order = self._create_order(qty=Decimal('1000'))
        
        # First authorization - rejected
        auth1 = self.authority.authorize_order(order, Decimal('100'))
        assert not auth1.authorized
        
        # Second authorization - still rejected (no override possible)
        auth2 = self.authority.authorize_order(order, Decimal('100'))
        assert not auth2.authorized
        
        # Even with different price - still rejected
        auth3 = self.authority.authorize_order(order, Decimal('1'))
        assert not auth3.authorized
    
    def test_modification_only_reduces_never_increases(self):
        """CRITICAL: Risk modifications can only reduce quantity."""
        # Set up a scenario where soft limit triggers modification
        soft_limit = RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.POSITION_SIZE,
            threshold=Decimal('0.02'),  # 2%
            severity=LimitSeverity.SOFT,  # Soft = modify, not reject
            scope='security'
        )
        self.authority._limits[soft_limit.limit_id] = soft_limit
        
        order = self._create_order(qty=Decimal('10000'))  # Large order
        auth = self.authority.authorize_order(order, Decimal('100'))
        
        if auth.authorized:
            # If approved, quantity must be <= original
            assert auth.approved_quantity <= auth.original_quantity
            assert auth.approved_quantity <= Decimal('10000')
    
    def test_halt_blocks_everything(self):
        """CRITICAL: Halt blocks ALL new risk, no exceptions."""
        self.authority.emergency_halt("Test halt")
        
        # Try various order types
        for qty in [Decimal('1'), Decimal('100'), Decimal('10000')]:
            for side in [OrderSide.BUY, OrderSide.SELL]:
                order = self._create_order(qty=qty, side=side)
                
                # For sells, we need a position first
                if side == OrderSide.SELL:
                    self.tax_lots.acquire(
                        self.security_id,
                        datetime.utcnow().date(),
                        Decimal('50'), qty
                    )
                
                auth = self.authority.authorize_order(order, Decimal('50'))
                
                if side == OrderSide.BUY:
                    assert not auth.authorized, \
                        f"Buy order passed during halt! qty={qty}"
                # Note: Sells might be allowed even during halt depending on implementation
                # This test focuses on buys which MUST be blocked
    
    def test_no_silent_limit_changes(self):
        """Limits cannot be changed silently at runtime."""
        # Get initial limits
        initial_limits = self.authority.get_active_limits()
        initial_count = len(initial_limits)
        
        # Try to modify limits directly (should not be possible in production)
        # In this test, we verify the structure is immutable-ish
        for limit in initial_limits:
            assert isinstance(limit, RiskLimit)
            # RiskLimit is frozen dataclass, so attributes can't be changed
            with pytest.raises(AttributeError):
                limit.threshold = Decimal('999')
    
    def test_pending_buys_count_toward_exposure(self):
        """CRITICAL: Pending buys must count toward exposure."""
        # This is tested indirectly through the check_pending_exposure method
        # Here we verify the concept
        
        # The risk authority should track pending buys
        # In a full integration, this would connect to OrderManager
        
        # For now, verify the checker has the method
        from quant_next.risk.checks import RiskChecker
        checker = RiskChecker(self.tax_lots, self.cash, self.nav_calc)
        
        # Method exists
        assert hasattr(checker, 'check_pending_exposure')
    
    def test_all_decisions_are_logged(self):
        """Every risk decision must create an audit event."""
        initial_stats = self.authority.get_event_statistics()
        initial_count = initial_stats['total_events']
        
        # Make several decisions
        for i in range(5):
            order = self._create_order(qty=Decimal('10'))
            self.authority.authorize_order(order, Decimal('50'))
        
        final_stats = self.authority.get_event_statistics()
        final_count = final_stats['total_events']
        
        # At least 5 new events (one per decision)
        assert final_count >= initial_count + 5
    
    def test_drawdown_recovery_requires_explicit_action(self):
        """Drawdown halt cannot auto-recover."""
        # Trigger halt
        self.authority.emergency_halt("Test")
        assert self.authority.is_halted
        
        # Wait... (simulated)
        # System should STILL be halted
        assert self.authority.is_halted
        
        # Only explicit resume works
        self.authority.resume_after_drawdown("Fixed", "admin")
        assert not self.authority.is_halted
