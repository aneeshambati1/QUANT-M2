"""Unit tests for order manager."""

import pytest
from datetime import datetime, timezone, timedelta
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
    
    def test_order_limit_price_is_recovered_from_event_history(self):
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal("25"),
            price=Decimal("123.45"),
        )
        self.manager.submit_order(order_id)

        # Rebuild the manager over the same event store as happens after
        # restarting a service with recovered durable execution events.
        recovered_manager = OrderManager(self.store)

        assert recovered_manager.get_order_limit_price(order_id) == Decimal("123.45")

    def test_order_limit_price_survives_sqlite_event_journal_restart(self, tmp_path):
        journal_path = tmp_path / "execution-events.sqlite"
        first_store = EventStore(journal_path=str(journal_path))
        first_manager = OrderManager(first_store)
        order_id = first_manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal("600"),
            price=Decimal("150"),
        )
        first_manager.submit_order(order_id)
        first_store.close()

        recovered_store = EventStore(journal_path=str(journal_path))
        try:
            recovered_manager = OrderManager(recovered_store)
            assert recovered_manager.get_order_limit_price(order_id) == Decimal("150")
            assert recovered_manager.get_order(order_id).status == OrderStatus.SUBMITTED
        finally:
            recovered_store.close()

    def test_market_order_has_no_limit_price(self):
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("25"),
        )

        assert self.manager.get_order_limit_price(order_id) is None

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
    
    def test_fill_event_preserves_fee_schedule_metadata(self):
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal("10"),
            price=Decimal("100"),
        )
        self.manager.submit_order(order_id)
        metadata = {
            "fee_model": "effective_dated_schedule",
            "fee_breakdown": {
                "schedule_id": "broker-reconciled-v1",
                "schedule_grade": "broker_reconciled",
                "exchange": "NSE",
                "trade_date": "2024-06-01",
                "total": "5.00",
                "lines": [
                    {
                        "code": "brokerage",
                        "amount": "2.00",
                        "source_ref": "broker-tariff-v1",
                        "basis": "per_order",
                        "effective_from": "2024-01-01",
                    },
                    {
                        "code": "stt",
                        "amount": "3.00",
                        "source_ref": "tax-source-v1",
                        "basis": "notional_percent",
                        "effective_from": "2020-01-01",
                    },
                ],
            },
        }
        self.manager.record_fill(
            order_id=order_id,
            fill_quantity=Decimal("10"),
            fill_price=Decimal("100"),
            fees=Decimal("5.00"),
            metadata=metadata,
        )
        fill_events = [
            event for event in self.store.get_all_events()
            if event.event_type.value == "fill_received"
        ]
        assert len(fill_events) == 1
        assert fill_events[0].metadata == metadata

    def test_fill_event_uses_explicit_timezone_aware_timestamp(self):
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("10"),
            created_at=datetime(2024, 6, 4, 9, 0, tzinfo=timezone.utc),
        )
        self.manager.submit_order(
            order_id,
            submitted_at=datetime(2024, 6, 4, 9, 1, tzinfo=timezone.utc),
        )
        fill_time = datetime(2024, 6, 4, 15, 30, tzinfo=timezone.utc)
        self.manager.record_fill(
            order_id,
            Decimal("10"),
            Decimal("100"),
            fill_timestamp=fill_time,
        )
        event = next(
            item for item in self.store.get_all_events()
            if item.event_type.value == "fill_received"
        )
        assert event.timestamp == fill_time
        assert event.timestamp.tzinfo is not None

    def test_fill_event_rejects_naive_explicit_timestamp(self):
        order_id = self.manager.create_order(
            security_id=self.security_id,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("10"),
        )
        self.manager.submit_order(order_id)
        with pytest.raises(ExecutionError, match="timezone-aware"):
            self.manager.record_fill(
                order_id,
                Decimal("10"),
                Decimal("100"),
                fill_timestamp=datetime(2024, 6, 4, 15, 30),
            )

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

@pytest.mark.parametrize(
    "fill_quantity,fill_price,fees",
    [
        (Decimal("NaN"), Decimal("10"), Decimal("0")),
        (Decimal("1"), Decimal("Infinity"), Decimal("0")),
        (Decimal("1"), Decimal("10"), Decimal("-1")),
        (1.0, Decimal("10"), Decimal("0")),
        (Decimal("1"), 10.0, Decimal("0")),
        (Decimal("1"), Decimal("10"), Decimal("NaN")),
    ],
)
def test_order_manager_rejects_malformed_fill_facts(fill_quantity, fill_price, fees):
    manager = OrderManager(EventStore())
    order_id = manager.create_order(
        security_id=uuid4(),
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Decimal("10"),
        price=Decimal("10"),
    )
    manager.submit_order(order_id)
    event_count = len(manager.event_store.get_all_events())

    with pytest.raises(ExecutionError):
        manager.record_fill(
            order_id=order_id,
            fill_quantity=fill_quantity,
            fill_price=fill_price,
            fees=fees,
        )

    assert len(manager.event_store.get_all_events()) == event_count
    assert manager.get_order(order_id).filled_quantity == Decimal("0")

@pytest.mark.parametrize(
    "quantity,price",
    [
        (Decimal("NaN"), Decimal("10")),
        (Decimal("Infinity"), Decimal("10")),
        (Decimal("1"), Decimal("NaN")),
        (Decimal("1"), Decimal("Infinity")),
        (1.0, Decimal("10")),
        (Decimal("1"), 10.0),
    ],
)
def test_create_order_rejects_non_finite_or_non_decimal_values(quantity, price):
    manager = OrderManager(EventStore())
    with pytest.raises(OrderError):
        manager.create_order(
            security_id=uuid4(),
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=quantity,
            price=price,
        )
    assert manager.event_store.get_all_events() == []


def test_create_order_rejects_noncanonical_security_id():
    manager = OrderManager(EventStore())
    with pytest.raises(OrderError, match="canonical UUID"):
        manager.create_order(
            security_id="RELIANCE",
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("1"),
        )
    assert manager.event_store.get_all_events() == []

def test_market_order_rejects_limit_price_and_invalid_submit_metadata():
    manager = OrderManager(EventStore())
    with pytest.raises(OrderError, match="cannot carry a limit price"):
        manager.create_order(
            security_id=uuid4(),
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal("1"),
            price=Decimal("10"),
        )
    order_id = manager.create_order(
        security_id=uuid4(),
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Decimal("1"),
        price=Decimal("10"),
    )
    with pytest.raises(OrderError, match="submitted_at"):
        manager.submit_order(order_id, submitted_at="2026-12-17T10:00:00")
    with pytest.raises(OrderError, match="broker_order_id"):
        manager.submit_order(order_id, broker_order_id=" ")
    assert len(manager.event_store.get_all_events()) == 1

def test_fill_timestamp_cannot_precede_order_submission_event():
    manager = OrderManager(EventStore())
    order_id = manager.create_order(
        security_id=uuid4(),
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Decimal("1"),
        price=Decimal("10"),
        created_at=datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc),
    )
    manager.submit_order(
        order_id,
        submitted_at=datetime(2026, 12, 17, 9, 1, tzinfo=timezone.utc),
    )
    before_fill = len(manager.event_store.get_all_events())

    with pytest.raises(ExecutionError, match="cannot precede"):
        manager.record_fill(
            order_id,
            Decimal("1"),
            Decimal("10"),
            fill_timestamp=datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc),
        )

    assert len(manager.event_store.get_all_events()) == before_fill
    assert manager.get_order(order_id).filled_quantity == Decimal("0")

def test_fill_cannot_be_recorded_before_order_submission():
    manager = OrderManager(EventStore())
    order_id = manager.create_order(
        security_id=uuid4(),
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Decimal("1"),
        price=Decimal("10"),
    )
    event_count = len(manager.event_store.get_all_events())

    with pytest.raises(ExecutionError, match="before submission"):
        manager.record_fill(
            order_id,
            Decimal("1"),
            Decimal("10"),
            fill_timestamp=datetime.now(timezone.utc),
        )

    assert len(manager.event_store.get_all_events()) == event_count
    assert manager.get_order(order_id).filled_quantity == Decimal("0")

def test_order_submission_cannot_precede_creation_timestamp():
    from datetime import timedelta

    manager = OrderManager(EventStore())
    created_at = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)
    order_id = manager.create_order(
        security_id=uuid4(),
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Decimal("1"),
        price=Decimal("10"),
        created_at=created_at,
    )
    with pytest.raises(OrderError, match="cannot precede"):
        manager.submit_order(
            order_id,
            submitted_at=created_at - timedelta(seconds=1),
        )
    assert manager.get_order(order_id).status == OrderStatus.CREATED
    assert len(manager.event_store.get_all_events()) == 1

def test_cancel_and_reject_timestamps_do_not_move_behind_future_session_events():
    future = datetime(2027, 1, 5, 15, 30, tzinfo=timezone.utc)

    cancel_manager = OrderManager(EventStore())
    cancel_order = cancel_manager.create_order(
        security_id=uuid4(),
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Decimal("1"),
        price=Decimal("10"),
        created_at=future - timedelta(minutes=2),
    )
    cancel_manager.submit_order(
        cancel_order, submitted_at=future - timedelta(minutes=1)
    )
    cancel_manager.cancel_order(cancel_order, reason="future session test")
    cancel_event = cancel_manager.event_store.get_all_events()[-1]
    assert cancel_event.timestamp >= future - timedelta(minutes=1)

    reject_manager = OrderManager(EventStore())
    reject_order = reject_manager.create_order(
        security_id=uuid4(),
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Decimal("1"),
        price=Decimal("10"),
        created_at=future - timedelta(minutes=2),
    )
    reject_manager.submit_order(
        reject_order, submitted_at=future - timedelta(minutes=1)
    )
    assert reject_manager.get_order(reject_order).updated_at == future - timedelta(minutes=1)
    reject_manager.reject_order(reject_order, reason="future session test")
    reject_event = reject_manager.event_store.get_all_events()[-1]
    assert reject_event.timestamp >= future - timedelta(minutes=1)
