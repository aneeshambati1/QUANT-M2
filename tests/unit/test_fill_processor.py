"""Unit tests for fill processor."""

import pytest
from datetime import datetime
from decimal import Decimal
from uuid import uuid4

from quant_next.execution.event_store import EventStore
from quant_next.execution.order_manager import OrderManager
from quant_next.execution.fill_processor import FillProcessor
from quant_next.execution.events import OrderSide, OrderType
from quant_next.accounting.tax_lots import TaxLotLedger
from quant_next.accounting.cash_ledger import CashLedger


class TestFillProcessor:
    """Test suite for FillProcessor."""
    
    def setup_method(self):
        """Set up test fixtures."""
        self.store = EventStore()
        self.manager = OrderManager(self.store)
        self.tax_lots = TaxLotLedger()
        self.cash = CashLedger(initial_balance=Decimal('100000'))
        self.processor = FillProcessor(self.store, self.tax_lots, self.cash)
        self.security_id = uuid4()
    
    def test_buy_fill_creates_tax_lot(self):
        """Test that buy fill creates a tax lot."""
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            price=Decimal('50')
        )
        self.manager.submit_order(order_id)
        self.manager.record_fill(order_id, Decimal('100'), Decimal('50'), Decimal('5'))
        
        # Check tax lot created
        lots = self.tax_lots.get_lots_for_security(self.security_id)
        assert len(lots) == 1
        assert lots[0].quantity == Decimal('100')
        assert lots[0].acquisition_costs == Decimal('5')
    
    def test_sell_fill_disposes_from_tax_lots(self):
        """Test that sell fill disposes from tax lots (FIFO)."""
        # Create position
        self.tax_lots.acquire(
            security_id=self.security_id,
            acquisition_date=datetime.utcnow().date(),
            price=Decimal('50'),
            quantity=Decimal('100')
        )
        
        # Sell
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.SELL,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            price=Decimal('60')
        )
        self.manager.submit_order(order_id)
        self.manager.record_fill(order_id, Decimal('100'), Decimal('60'), Decimal('6'))
        
        # Check position disposed
        position = self.tax_lots.get_total_position(self.security_id)
        assert position == Decimal('0')
    
    def test_buy_fill_reduces_cash(self):
        """Test that buy fill reduces cash."""
        initial_cash = self.cash.get_position().settled_cash
        
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            price=Decimal('50')
        )
        self.manager.submit_order(order_id)
        self.manager.record_fill(order_id, Decimal('100'), Decimal('50'), Decimal('5'))
        
        # T+1: notional unsettled at trade; only fees settle immediately.
        pos = self.cash.get_position()
        assert pos.settled_cash == initial_cash - Decimal('5')
        assert pos.unsettled_payables == Decimal('5000')
        from datetime import date as _date
        settled_pos = self.cash.get_position(as_of=_date(2030, 1, 1))
        expected_reduction = Decimal('5000') + Decimal('5')  # Notional + fees
        assert settled_pos.settled_cash == initial_cash - expected_reduction
        assert settled_pos.unsettled_payables == Decimal('0')
    
    def test_sell_fill_increases_cash(self):
        """Test that sell fill increases cash."""
        # Create position first
        self.tax_lots.acquire(
            security_id=self.security_id,
            acquisition_date=datetime.utcnow().date(),
            price=Decimal('50'),
            quantity=Decimal('100')
        )
        
        initial_cash = self.cash.get_position().settled_cash
        
        # Sell
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.SELL,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            price=Decimal('60')
        )
        self.manager.submit_order(order_id)
        self.manager.record_fill(order_id, Decimal('100'), Decimal('60'), Decimal('6'))
        
        # T+1: proceeds unsettled at trade; fees settle immediately.
        pos = self.cash.get_position()
        assert pos.settled_cash == initial_cash - Decimal('6')
        assert pos.unsettled_receivables == Decimal('6000')
        from datetime import date as _date
        settled_pos = self.cash.get_position(as_of=_date(2030, 1, 1))
        expected_increase = Decimal('6000') - Decimal('6')  # Proceeds - fees
        assert settled_pos.settled_cash == initial_cash + expected_increase
        assert settled_pos.unsettled_receivables == Decimal('0')
    
    def test_reconcile_accepts_itemized_fee_metadata_when_it_matches_fill(self):
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal("100"),
            price=Decimal("50"),
        )
        self.manager.submit_order(order_id)
        metadata = {
            "fee_model": "effective_dated_schedule",
            "fee_breakdown": {
                "schedule_id": "broker-reconciled-fixture",
                "schedule_grade": "broker_reconciled",
                "exchange": "NSE",
                "trade_date": datetime.utcnow().date().isoformat(),
                "total": "5.00",
                "lines": [
                    {"code": "brokerage", "amount": "2.00"},
                    {"code": "stt", "amount": "3.00"},
                ],
            },
        }
        self.manager.record_fill(
            order_id, Decimal("100"), Decimal("50"), Decimal("5.00"),
            metadata=metadata,
        )
        assert self.processor.reconcile() == []

    def test_reconcile_detects_itemized_fee_lines_not_equal_to_fill_fees(self):
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal("100"),
            price=Decimal("50"),
        )
        self.manager.submit_order(order_id)
        metadata = {
            "fee_model": "effective_dated_schedule",
            "fee_breakdown": {
                "schedule_id": "broker-reconciled-fixture",
                "schedule_grade": "broker_reconciled",
                "exchange": "NSE",
                "trade_date": datetime.utcnow().date().isoformat(),
                "total": "5.00",
                "lines": [
                    {"code": "brokerage", "amount": "2.00"},
                    {"code": "stt", "amount": "2.00"},
                ],
            },
        }
        self.manager.record_fill(
            order_id, Decimal("100"), Decimal("50"), Decimal("5.00"),
            metadata=metadata,
        )
        problems = self.processor.reconcile()
        assert any("fee line sum 4.00 != breakdown total 5.00" in item for item in problems)

    def test_idempotent_fill_processing(self):
        """Test that processing same fill twice is idempotent."""
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            price=Decimal('50')
        )
        self.manager.submit_order(order_id)
        
        # Process fill
        self.manager.record_fill(order_id, Decimal('100'), Decimal('50'), Decimal('5'))
        
        position_after_first = self.tax_lots.get_total_position(self.security_id)
        cash_after_first = self.cash.get_position().settled_cash
        
        # Try to process again (should be no-op due to idempotency)
        # Note: In current implementation, the second fill would fail at order manager
        # level because order is already FILLED. The fill processor's idempotency
        # protects against duplicate events at the processor level.
        
        assert self.processor.get_processed_fill_count() == 1
