"""Unit tests for order manager."""

import pytest
from decimal import Decimal
from uuid import uuid4

from quant_next.execution.order_manager import OrderManager
from quant_next.execution.event_store import EventStore
from quant_next.execution.events import OrderSide, OrderType, OrderStatus
from quant_next.core.exceptions import OrderError, ExecutionError


class TestOrderManager:
    """Test suite for OrderManager."""
    
    def setup_method(self):
        """Set up test fixtures."""
        self.store = EventStore()
        self.manager = OrderManager(self.store)
        self.security_id = uuid4()
    
    def test_create_buy_order(self):
        """Test creating a buy order."""
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            price=Decimal('50')
        )
        
        order = self.manager.get_order(order_id)
        assert order is not None
        assert order.side == OrderSide.BUY
        assert order.original_quantity == Decimal('100')
        assert order.status == OrderStatus.CREATED
    
    def test_create_sell_order(self):
        """Test creating a sell order."""
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.SELL,
            order_type=OrderType.MARKET,
            quantity=Decimal('50')
        )
        
        order = self.manager.get_order(order_id)
        assert order.side == OrderSide.SELL
        assert order.order_type == OrderType.MARKET
    
    def test_invalid_quantity_rejected(self):
        """Test that invalid quantity is rejected."""
        with pytest.raises(OrderError):
            self.manager.create_order(
                security_id=self.security_id,
                side=OrderSide.BUY,
                order_type=OrderType.LIMIT,
                quantity=Decimal('-100'),
                price=Decimal('50')
            )
    
    def test_limit_order_requires_price(self):
        """Test that limit order requires price."""
        with pytest.raises(OrderError):
            self.manager.create_order(
                security_id=self.security_id,
                side=OrderSide.BUY,
                order_type=OrderType.LIMIT,
                quantity=Decimal('100'),
                price=None
            )
    
    def test_submit_order(self):
        """Test submitting an order."""
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            price=Decimal('50')
        )
        
        self.manager.submit_order(order_id, broker_order_id="BROKER-001")
        
        order = self.manager.get_order(order_id)
        assert order.status == OrderStatus.SUBMITTED
        assert order.broker_order_id == "BROKER-001"
    
    def test_record_fill(self):
        """Test recording a fill."""
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            price=Decimal('50')
        )
        self.manager.submit_order(order_id)
        
        self.manager.record_fill(
            order_id=order_id,
            fill_quantity=Decimal('100'),
            fill_price=Decimal('50'),
            fees=Decimal('5')
        )
        
        order = self.manager.get_order(order_id)
        assert order.status == OrderStatus.FILLED
        assert order.filled_quantity == Decimal('100')
        assert order.total_fees == Decimal('5')
    
    def test_partial_fill(self):
        """Test partial fill handling."""
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            price=Decimal('50')
        )
        self.manager.submit_order(order_id)
        
        # First partial fill
        self.manager.record_fill(order_id, Decimal('60'), Decimal('50'))
        order = self.manager.get_order(order_id)
        assert order.status == OrderStatus.PARTIALLY_FILLED
        assert order.remaining_quantity == Decimal('40')
        
        # Second fill completes order
        self.manager.record_fill(order_id, Decimal('40'), Decimal('50'))
        order = self.manager.get_order(order_id)
        assert order.status == OrderStatus.FILLED
        assert order.remaining_quantity == Decimal('0')
    
    def test_cancel_order(self):
        """Test cancelling an order."""
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            price=Decimal('50')
        )
        
        self.manager.cancel_order(order_id, reason="Test cancellation")
        
        order = self.manager.get_order(order_id)
        assert order.status == OrderStatus.CANCELLED
        assert order.is_terminal
    
    def test_cannot_cancel_terminal_order(self):
        """Test that terminal orders cannot be cancelled."""
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal('100')
        )
        self.manager.cancel_order(order_id)
        
        with pytest.raises(OrderError):
            self.manager.cancel_order(order_id)
    
    def test_pending_buy_quantity(self):
        """Test pending buy quantity tracking."""
        # Create multiple buy orders
        for _ in range(3):
            self.manager.create_order(
                security_id=self.security_id,
                side=OrderSide.BUY,
                order_type=OrderType.LIMIT,
                quantity=Decimal('100'),
                price=Decimal('50')
            )
        
        pending = self.manager.get_pending_buy_quantity(self.security_id)
        assert pending == Decimal('300')
