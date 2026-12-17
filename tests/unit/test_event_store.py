"""Unit tests for event store."""

import pytest
from datetime import datetime, timezone, timedelta
from decimal import Decimal
from uuid import uuid4

from quant_next.execution.event_store import EventStore
from quant_next.execution.events import (
    OrderCreatedEvent, OrderSubmittedEvent, FillReceivedEvent,
    OrderCancelledEvent, OrderRejectedEvent,
    EventType, OrderSide, OrderType, OrderStatus
)
from quant_next.core.exceptions import DuplicateEventError, ExecutionError


class TestEventStore:
    """Test suite for EventStore."""
    
    def test_append_order_created(self):
        """Test appending order creation event."""
        store = EventStore()
        order_id = uuid4()
        security_id = uuid4()
        
        event = OrderCreatedEvent(
            event_id=uuid4(),
            event_type=EventType.ORDER_CREATED,
            timestamp=datetime.utcnow(),
            order_id=order_id,
            security_id=security_id,
            sequence_number=0,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            price=Decimal('50')
        )
        
        store.append(event)
        
        state = store.get_order_state(order_id)
        assert state is not None
        assert state.status == OrderStatus.CREATED
        assert state.original_quantity == Decimal('100')
    
    def test_duplicate_event_rejected(self):
        """Test that duplicate events are rejected."""
        store = EventStore()
        event_id = uuid4()
        
        event = OrderCreatedEvent(
            event_id=event_id,
            event_type=EventType.ORDER_CREATED,
            timestamp=datetime.utcnow(),
            order_id=uuid4(),
            security_id=uuid4(),
            sequence_number=0,
            side=OrderSide.BUY,
            order_type=OrderType.MARKET,
            quantity=Decimal('100')
        )
        
        store.append(event)
        
        with pytest.raises(DuplicateEventError):
            store.append(event)
    
    def test_fill_updates_state(self):
        """Test that fill events update order state."""
        store = EventStore()
        order_id = uuid4()
        security_id = uuid4()
        
        # Create order
        create_event = OrderCreatedEvent(
            event_id=uuid4(),
            event_type=EventType.ORDER_CREATED,
            timestamp=datetime.utcnow(),
            order_id=order_id,
            security_id=security_id,
            sequence_number=0,
            side=OrderSide.BUY,
            order_type=OrderType.LIMIT,
            quantity=Decimal('100'),
            price=Decimal('50')
        )
        store.append(create_event)
        
        # Submit order
        from quant_next.execution.events import OrderSubmittedEvent
        submit_event = OrderSubmittedEvent(
            event_id=uuid4(),
            event_type=EventType.ORDER_SUBMITTED,
            timestamp=datetime.utcnow(),
            order_id=order_id,
            security_id=security_id,
            sequence_number=0
        )
        store.append(submit_event)
        
        # Partial fill
        fill_event = FillReceivedEvent(
            event_id=uuid4(),
            event_type=EventType.FILL_RECEIVED,
            timestamp=datetime.utcnow(),
            order_id=order_id,
            security_id=security_id,
            sequence_number=0,
            fill_quantity=Decimal('60'),
            fill_price=Decimal('50'),
            fees=Decimal('3')
        )
        store.append(fill_event)
        
        state = store.get_order_state(order_id)
        assert state.status == OrderStatus.PARTIALLY_FILLED
        assert state.filled_quantity == Decimal('60')
        assert state.remaining_quantity == Decimal('40')
        assert state.total_fees == Decimal('3')
    
    def test_complete_fill_transitions_to_filled(self):
        """Test that complete fill transitions order to FILLED."""
        store = EventStore()
        order_id = uuid4()
        security_id = uuid4()
        
        # Create and submit
        store.append(OrderCreatedEvent(
            event_id=uuid4(), event_type=EventType.ORDER_CREATED,
            timestamp=datetime.utcnow(), order_id=order_id,
            security_id=security_id, sequence_number=0,
            side=OrderSide.BUY, order_type=OrderType.MARKET,
            quantity=Decimal('100')
        ))
        
        from quant_next.execution.events import OrderSubmittedEvent
        store.append(OrderSubmittedEvent(
            event_id=uuid4(), event_type=EventType.ORDER_SUBMITTED,
            timestamp=datetime.utcnow(), order_id=order_id,
            security_id=security_id, sequence_number=0
        ))
        
        # Complete fill
        store.append(FillReceivedEvent(
            event_id=uuid4(), event_type=EventType.FILL_RECEIVED,
            timestamp=datetime.utcnow(), order_id=order_id,
            security_id=security_id, sequence_number=0,
            fill_quantity=Decimal('100'), fill_price=Decimal('50'),
            fees=Decimal('5')
        ))
        
        state = store.get_order_state(order_id)
        assert state.status == OrderStatus.FILLED
        assert state.is_terminal
    
    def test_pending_buy_exposure(self):
        """Test pending buy exposure calculation."""
        store = EventStore()
        security_id = uuid4()
        
        # Create two buy orders
        for i in range(2):
            order_id = uuid4()
            store.append(OrderCreatedEvent(
                event_id=uuid4(), event_type=EventType.ORDER_CREATED,
                timestamp=datetime.utcnow(), order_id=order_id,
                security_id=security_id, sequence_number=0,
                side=OrderSide.BUY, order_type=OrderType.LIMIT,
                quantity=Decimal('100'), price=Decimal('50')
            ))
        
        exposure = store.get_pending_buy_exposure(security_id)
        assert exposure[security_id] == Decimal('200')
    
    def test_invalid_state_transition_rejected(self):
        """Direct fill events cannot bypass the submitted-order gate."""
        store = EventStore()
        order_id = uuid4()
        security_id = uuid4()

        store.append(OrderCreatedEvent(
            event_id=uuid4(), event_type=EventType.ORDER_CREATED,
            timestamp=datetime.now(timezone.utc), order_id=order_id,
            security_id=security_id, sequence_number=0,
            side=OrderSide.BUY, order_type=OrderType.MARKET,
            quantity=Decimal("100"),
        ))

        fill_event = FillReceivedEvent(
            event_id=uuid4(), event_type=EventType.FILL_RECEIVED,
            timestamp=datetime.now(timezone.utc), order_id=order_id,
            security_id=security_id, sequence_number=0,
            fill_quantity=Decimal("100"), fill_price=Decimal("50"),
        )
        with pytest.raises(ExecutionError, match="before submission"):
            store.append(fill_event)

        assert len(store.get_all_events()) == 1
        assert store.get_order_state(order_id).status == OrderStatus.CREATED

    def test_event_replay(self):
        """Test event replay functionality."""
        store = EventStore()
        
        # Add multiple events
        for i in range(5):
            store.append(OrderCreatedEvent(
                event_id=uuid4(), event_type=EventType.ORDER_CREATED,
                timestamp=datetime.utcnow(), order_id=uuid4(),
                security_id=uuid4(), sequence_number=0,
                side=OrderSide.BUY, order_type=OrderType.MARKET,
                quantity=Decimal('100')
            ))
        
        # Replay all
        events = store.replay()
        assert len(events) == 5
        
        # Verify sequence ordering
        for i in range(len(events) - 1):
            assert events[i].sequence_number < events[i+1].sequence_number

def test_event_store_rejects_submission_before_creation_and_duplicate_submission():
    from quant_next.execution.events import OrderSubmittedEvent

    store = EventStore()
    order_id, security_id = uuid4(), uuid4()
    created_at = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)
    store.append(OrderCreatedEvent(
        event_id=uuid4(),
        event_type=EventType.ORDER_CREATED,
        timestamp=created_at,
        order_id=order_id,
        security_id=security_id,
        sequence_number=0,
        side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        quantity=Decimal("1"),
        price=Decimal("10"),
    ))

    with pytest.raises(ExecutionError, match="cannot precede order creation"):
        store.append(OrderSubmittedEvent(
            event_id=uuid4(),
            event_type=EventType.ORDER_SUBMITTED,
            timestamp=datetime(2026, 12, 17, 8, 59, tzinfo=timezone.utc),
            order_id=order_id,
            security_id=security_id,
            sequence_number=0,
        ))
    assert store.get_order_state(order_id).status == OrderStatus.CREATED

    store.append(OrderSubmittedEvent(
        event_id=uuid4(),
        event_type=EventType.ORDER_SUBMITTED,
        timestamp=datetime(2026, 12, 17, 9, 1, tzinfo=timezone.utc),
        order_id=order_id,
        security_id=security_id,
        sequence_number=0,
    ))
    with pytest.raises(ExecutionError, match="Cannot submit order"):
        store.append(OrderSubmittedEvent(
            event_id=uuid4(),
            event_type=EventType.ORDER_SUBMITTED,
            timestamp=datetime(2026, 12, 17, 9, 2, tzinfo=timezone.utc),
            order_id=order_id,
            security_id=security_id,
            sequence_number=0,
        ))
    assert len(store.get_all_events()) == 2

def test_terminal_order_cannot_be_cancelled_or_rejected_by_direct_event_append():
    store = EventStore()
    order_id = uuid4()
    security_id = uuid4()
    created_at = datetime(2026, 12, 17, 9, 0, tzinfo=timezone.utc)

    store.append(OrderCreatedEvent(
        event_id=uuid4(), event_type=EventType.ORDER_CREATED,
        timestamp=created_at, order_id=order_id, security_id=security_id,
        sequence_number=0, side=OrderSide.BUY, order_type=OrderType.MARKET,
        quantity=Decimal("1"),
    ))
    store.append(OrderSubmittedEvent(
        event_id=uuid4(), event_type=EventType.ORDER_SUBMITTED,
        timestamp=created_at + timedelta(seconds=1), order_id=order_id,
        security_id=security_id, sequence_number=0,
    ))
    store.append(FillReceivedEvent(
        event_id=uuid4(), event_type=EventType.FILL_RECEIVED,
        timestamp=created_at + timedelta(seconds=2), order_id=order_id,
        security_id=security_id, sequence_number=0,
        fill_quantity=Decimal("1"), fill_price=Decimal("10"),
    ))

    for event in (
        OrderCancelledEvent(
            event_id=uuid4(), event_type=EventType.ORDER_CANCELLED,
            timestamp=created_at + timedelta(seconds=3), order_id=order_id,
            security_id=security_id, sequence_number=0,
        ),
        OrderRejectedEvent(
            event_id=uuid4(), event_type=EventType.ORDER_REJECTED,
            timestamp=created_at + timedelta(seconds=3), order_id=order_id,
            security_id=security_id, sequence_number=0,
        ),
    ):
        with pytest.raises(ExecutionError):
            store.append(event)

    assert len(store.get_all_events()) == 3
    assert store.get_order_state(order_id).status == OrderStatus.FILLED
