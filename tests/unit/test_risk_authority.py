"""Unit tests for risk authority."""

import pytest
from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from quant_next.risk.authority import RiskAuthority, RiskAuthorization
from quant_next.risk.limits import RiskLimit, LimitType, LimitSeverity, DefaultLimits
from quant_next.risk.events import RiskAction
from quant_next.execution.events import OrderState, OrderSide, OrderType, OrderStatus
from quant_next.accounting.tax_lots import TaxLotLedger
from quant_next.accounting.cash_ledger import CashLedger
from quant_next.accounting.nav import NAVCalculator


class TestRiskAuthority:
    """Test suite for RiskAuthority."""
    
    def setup_method(self):
        """Set up test fixtures."""
        self.tax_lots = TaxLotLedger()
        self.cash = CashLedger(initial_balance=Decimal('1000000'))
        self.nav_calc = NAVCalculator(self.cash, self.tax_lots)
        self.authority = RiskAuthority(
            self.tax_lots, self.cash, self.nav_calc
        )
        self.security_id = uuid4()
    
    def _create_order_state(self, side=OrderSide.BUY, 
                           quantity=Decimal('100')) -> OrderState:
        """Helper to create order state."""
        return OrderState(
            order_id=uuid4(),
            security_id=self.security_id,
            side=side,
            order_type=OrderType.LIMIT,
            original_quantity=quantity,
            remaining_quantity=quantity,
            status=OrderStatus.SUBMITTED,
            last_event_sequence=1
        )
    
    def test_approve_small_buy_order(self):
        """Test approving a small buy order within limits."""
        order = self._create_order_state(quantity=Decimal('100'))
        
        auth = self.authority.authorize_order(
            order, current_price=Decimal('50')
        )
        
        assert auth.authorized
        assert auth.approved_quantity == Decimal('100')
    
    def test_reject_oversized_order(self):
        """Test rejecting order that exceeds position limit."""
        # Set very tight position limit
        from quant_next.risk.limits import RiskLimit
        tight_limit = RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.POSITION_SIZE,
            threshold=Decimal('0.001'),  # 0.1% - very tight
            severity=LimitSeverity.HARD,
            scope='security'
        )
        self.authority._limits[tight_limit.limit_id] = tight_limit
        
        # Try to buy large position
        order = self._create_order_state(quantity=Decimal('10000'))
        
        auth = self.authority.authorize_order(
            order, current_price=Decimal('100')
        )
        
        assert not auth.authorized
        assert "HARD LIMIT" in auth.reason
    
    def test_sell_always_approved(self):
        """Test that sell orders are generally approved."""
        # First create a position
        self.tax_lots.acquire(
            security_id=self.security_id,
            acquisition_date=datetime.utcnow().date(),
            price=Decimal('50'),
            quantity=Decimal('100')
        )
        
        # Now try to sell
        order = self._create_order_state(
            side=OrderSide.SELL, quantity=Decimal('100')
        )
        
        auth = self.authority.authorize_order(
            order, current_price=Decimal('55')
        )
        
        assert auth.authorized
    
    def test_emergency_halt_blocks_all(self):
        """Test that emergency halt blocks all orders."""
        self.authority.emergency_halt("Test emergency")
        
        assert self.authority.is_halted
        
        order = self._create_order_state(quantity=Decimal('10'))
        auth = self.authority.authorize_order(
            order, current_price=Decimal('50')
        )
        
        assert not auth.authorized
        assert "halted" in auth.reason.lower()
    
    def test_resume_after_halt(self):
        """Test resuming after halt."""
        self.authority.emergency_halt("Test")
        assert self.authority.is_halted
        
        success = self.authority.resume_after_drawdown(
            reason="Test resolved",
            approved_by="admin"
        )
        
        assert success
        assert not self.authority.is_halted
    
    def test_drawdown_tracking(self):
        """Test drawdown monitoring."""
        # Set initial peak
        self.authority.update_drawdown(Decimal('1000000'))
        assert self.authority.current_drawdown == Decimal('0')
        
        # NAV drops
        self.authority.update_drawdown(Decimal('900000'))
        assert self.authority.current_drawdown == Decimal('0.10')  # 10%
        
        # NAV recovers partially
        self.authority.update_drawdown(Decimal('950000'))
        assert self.authority.current_drawdown == Decimal('0.05')  # 5% from peak
        
        # New peak
        self.authority.update_drawdown(Decimal('1100000'))
        assert self.authority.current_drawdown == Decimal('0')
    
    def test_risk_events_logged(self):
        """Test that risk events are properly logged."""
        order = self._create_order_state(quantity=Decimal('100'))
        
        self.authority.authorize_order(
            order, current_price=Decimal('50')
        )
        
        stats = self.authority.get_event_statistics()
        assert stats['total_events'] > 0
    
    def test_insufficient_cash_rejected(self):
        """Test rejection when insufficient cash."""
        # Drain cash
        self.cash.record_purchase(
            amount=Decimal('999000'),
            transaction_date=datetime.utcnow().date(),
            settlement_date=datetime.utcnow().date()
        )
        
        # Try to buy more than available
        order = self._create_order_state(quantity=Decimal('1000'))
        
        auth = self.authority.authorize_order(
            order, current_price=Decimal('100')  # Needs 100,000
        )
        
        # Should fail buying power check
        assert not auth.authorized or auth.approved_quantity < Decimal('1000')
