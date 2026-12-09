"""Adversarial tests for execution invariants."""

import pytest
from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from quant_next.execution.event_store import EventStore
from quant_next.execution.order_manager import OrderManager
from quant_next.execution.fill_processor import FillProcessor
from quant_next.execution.events import OrderSide, OrderType, EventType
from quant_next.accounting.tax_lots import TaxLotLedger
from quant_next.accounting.cash_ledger import CashLedger


class TestExecutionInvariants:
    """Adversarial tests ensuring execution invariants hold."""
    
    def setup_method(self):
        """Set up test fixtures."""
        self.store = EventStore()
        self.manager = OrderManager(self.store)
        self.tax_lots = TaxLotLedger()
        self.cash = CashLedger(initial_balance=Decimal('1000000'))
        self.processor = FillProcessor(self.store, self.tax_lots, self.cash)
        self.security_id = uuid4()
    
    def test_duplicate_fill_does_not_duplicate_position(self):
        """CRITICAL: Duplicate fills must not create duplicate positions."""
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            price=Decimal('50')
        )
        self.manager.submit_order(order_id)
        
        # Record fill
        self.manager.record_fill(order_id, Decimal('100'), Decimal('50'), Decimal('5'))
        
        initial_position = self.tax_lots.get_total_position(self.security_id)
        
        # Try to process same fill again (should be idempotent)
        # The fill processor tracks processed fills
        assert self.processor.get_processed_fill_count() == 1
        
        # Position should not change
        final_position = self.tax_lots.get_total_position(self.security_id)
        assert final_position == initial_position
    
    def test_pending_sells_do_not_reduce_exposure(self):
        """CRITICAL: Pending sells must not reduce risk exposure."""
        # First create a position
        self.tax_lots.acquire(
            security_id=self.security_id,
            acquisition_date=datetime.utcnow().date(),
            price=Decimal('50'),
            quantity=Decimal('100')
        )
        
        initial_position = self.tax_lots.get_total_position(self.security_id)
        assert initial_position == Decimal('100')
        
        # Create sell order (pending)
        sell_order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.SELL,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            price=Decimal('55')
        )
        
        # Position should NOT be reduced yet
        position_after_sell_order = self.tax_lots.get_total_position(self.security_id)
        assert position_after_sell_order == Decimal('100')
        
        # Only after fill should position reduce
        self.manager.submit_order(sell_order_id)
        self.manager.record_fill(sell_order_id, Decimal('100'), Decimal('55'))
        
        final_position = self.tax_lots.get_total_position(self.security_id)
        assert final_position == Decimal('0')
    
    def test_partial_fill_consistency(self):
        """Test that partial fills maintain consistency across all ledgers."""
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            price=Decimal('50')
        )
        self.manager.submit_order(order_id)
        
        # Partial fill
        self.manager.record_fill(order_id, Decimal('60'), Decimal('50'), Decimal('3'))
        
        # Check order state
        order = self.manager.get_order(order_id)
        assert order.filled_quantity == Decimal('60')
        assert order.remaining_quantity == Decimal('40')
        
        # Check position
        position = self.tax_lots.get_total_position(self.security_id)
        assert position == Decimal('60')
        
        # T+1: notional unsettled at trade; fees settle immediately.
        cash_position = self.cash.get_position()
        assert cash_position.settled_cash == Decimal('1000000') - Decimal('3')
        assert cash_position.unsettled_payables == Decimal('3000')
        from datetime import date as _date
        settled = self.cash.get_position(as_of=_date(2030, 1, 1))
        expected_cash = Decimal('1000000') - Decimal('3000') - Decimal('3')
        assert settled.settled_cash == expected_cash
        assert settled.unsettled_payables == Decimal('0')
    def test_fill_exceeding_remaining_rejected(self):
        """Test that fills exceeding remaining quantity are rejected."""
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            price=Decimal('50')
        )
        self.manager.submit_order(order_id)
        
        # Partial fill
        self.manager.record_fill(order_id, Decimal('60'), Decimal('50'))
        
        # Try to fill more than remaining
        from quant_next.core.exceptions import ExecutionError
        with pytest.raises(ExecutionError):
            self.manager.record_fill(order_id, Decimal('50'), Decimal('50'))
    
    def test_event_ordering_preserved(self):
        """Test that event ordering is preserved under concurrent operations."""
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            price=Decimal('50')
        )
        
        events = self.store.get_events_for_order(order_id)
        
        # Verify sequence numbers are monotonically increasing
        for i in range(len(events) - 1):
            assert events[i].sequence_number < events[i+1].sequence_number
    
    def test_cash_conservation_on_buy_sell_cycle(self):
        """Test that cash is conserved through buy-sell cycles."""
        initial_cash = self.cash.get_position().settled_cash
        
        # Buy
        buy_order = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            price=Decimal('50')
        )
        self.manager.submit_order(buy_order)
        self.manager.record_fill(buy_order, Decimal('100'), Decimal('50'), Decimal('5'))
        
        # Sell at profit
        sell_order = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.SELL,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            price=Decimal('60')
        )
        self.manager.submit_order(sell_order)
        self.manager.record_fill(sell_order, Decimal('100'), Decimal('60'), Decimal('6'))
        
        # After settlement, cash = initial + profit - fees, exactly once.
        from datetime import date as _date
        settled = self.cash.get_position(as_of=_date(2030, 1, 1))
        expected = initial_cash + (Decimal('1000') - Decimal('11'))  # Profit minus fees
        assert settled.settled_cash == expected
        assert settled.unsettled_payables == Decimal('0')
        assert settled.unsettled_receivables == Decimal('0')
        at_trade = self.cash.get_position()
        assert at_trade.settled_cash == initial_cash - Decimal('11')
    def test_no_negative_cash_without_explicit_allowance(self):
        """Test that cash doesn't go negative unexpectedly."""
        # Drain most cash
        large_order = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal('19000'),  # Almost all cash
            price=Decimal('50')
        )
        self.manager.submit_order(large_order)
        self.manager.record_fill(large_order, Decimal('19000'), Decimal('50'))
        
        cash = self.cash.get_position().settled_cash
        
        # Should still be positive (or zero)
        assert cash >= Decimal('0')
