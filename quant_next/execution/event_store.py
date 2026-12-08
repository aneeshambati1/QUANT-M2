"""Event store with idempotency and deterministic replay."""

from datetime import datetime
from decimal import Decimal
from typing import List, Optional, Dict, Set, Callable
from uuid import UUID
import logging

from quant_next.execution.events import (
    ExecutionEvent, EventType, OrderState, OrderStatus,
    OrderCreatedEvent, OrderSubmittedEvent, FillReceivedEvent,
    OrderCancelledEvent, OrderRejectedEvent, OrderSide, OrderType
)
from quant_next.core.exceptions import DuplicateEventError, ExecutionError

logger = logging.getLogger(__name__)


class EventStore:
    """Append-only event store with idempotency guarantees.
    
    Key invariants:
    - Events are never modified or deleted
    - Duplicate events are rejected (by event_id or content hash)
    - Events are ordered by sequence number
    - Complete history enables deterministic replay
    """
    
    def __init__(self):
        self._events: List[ExecutionEvent] = []
        self._event_ids: Set[UUID] = set()
        self._content_hashes: Set[str] = set()
        self._order_states: Dict[UUID, OrderState] = {}
        self._sequence_counter: int = 0
        self._event_handlers: Dict[EventType, List[Callable]] = {}
    
    def register_handler(self, event_type: EventType, 
                        handler: Callable[[ExecutionEvent], None]) -> None:
        """Register a handler for an event type.
        
        Handlers are called after successful event append.
        """
        if event_type not in self._event_handlers:
            self._event_handlers[event_type] = []
        self._event_handlers[event_type].append(handler)
    
    def append(self, event: ExecutionEvent) -> bool:
        """Append an event to the store.
        
        Args:
            event: Event to append
            
        Returns:
            True if appended, False if duplicate
            
        Raises:
            DuplicateEventError: If event_id already exists
            ExecutionError: If event is invalid
        """
        # Check for duplicate by event_id
        if event.event_id in self._event_ids:
            logger.warning(f"Duplicate event rejected: {event.event_id}")
            raise DuplicateEventError(
                f"Event {event.event_id} already exists in store"
            )
        
        # Check for duplicate by content hash
        content_hash = event.compute_hash()
        if content_hash in self._content_hashes:
            logger.warning(f"Duplicate content rejected: {content_hash[:16]}...")
            raise DuplicateEventError(
                f"Event with identical content already exists"
            )
        
        # Validate event
        self._validate_event(event)
        
        # Assign sequence number if not set
        if event.sequence_number == 0:
            self._sequence_counter += 1
            # Create new event with sequence number (frozen, so recreate)
            event = self._assign_sequence(event, self._sequence_counter)
        
        # Append to store
        self._events.append(event)
        self._event_ids.add(event.event_id)
        self._content_hashes.add(content_hash)
        
        # Update order state
        self._update_order_state(event)
        
        # Notify handlers
        self._notify_handlers(event)
        
        logger.debug(f"Appended event {event.event_type.value} for order {event.order_id}")
        return True
    
    def _validate_event(self, event: ExecutionEvent) -> None:
        """Validate event before appending."""
        # Order must exist for non-creation events
        if event.event_type != EventType.ORDER_CREATED:
            if event.order_id not in self._order_states:
                raise ExecutionError(
                    f"Order {event.order_id} not found for event {event.event_type.value}"
                )
            
            # Validate state transition
            order_state = self._order_states[event.order_id]
            
            if event.event_type == EventType.FILL_RECEIVED:
                if not order_state.is_active:
                    raise ExecutionError(
                        f"Cannot fill terminal order {event.order_id} "
                        f"(status: {order_state.status.value})"
                    )
            
            elif event.event_type == EventType.ORDER_CANCELLED:
                if order_state.is_terminal:
                    raise ExecutionError(
                        f"Cannot cancel terminal order {event.order_id}"
                    )
    
    def _assign_sequence(self, event: ExecutionEvent, seq: int) -> ExecutionEvent:
        """Create a copy of event with assigned sequence number."""
        # Since events are frozen, we need to recreate with new sequence
        event_dict = event.to_dict()
        event_dict['sequence_number'] = seq
        
        # Reconstruct based on event type
        if isinstance(event, OrderCreatedEvent):
            return OrderCreatedEvent(
                event_id=event.event_id,
                event_type=event.event_type,
                timestamp=event.timestamp,
                order_id=event.order_id,
                security_id=event.security_id,
                sequence_number=seq,
                metadata=event.metadata,
                side=event.side,
                order_type=event.order_type,
                quantity=event.quantity,
                price=event.price,
                time_in_force=event.time_in_force,
                client_order_id=event.client_order_id
            )
        elif isinstance(event, FillReceivedEvent):
            return FillReceivedEvent(
                event_id=event.event_id,
                event_type=event.event_type,
                timestamp=event.timestamp,
                order_id=event.order_id,
                security_id=event.security_id,
                sequence_number=seq,
                metadata=event.metadata,
                fill_id=event.fill_id,
                fill_quantity=event.fill_quantity,
                fill_price=event.fill_price,
                fees=event.fees,
                broker_fill_id=event.broker_fill_id,
                is_partial=event.is_partial
            )
        # ... handle other event types similarly
        else:
            # Generic reconstruction
            return ExecutionEvent(
                event_id=event.event_id,
                event_type=event.event_type,
                timestamp=event.timestamp,
                order_id=event.order_id,
                security_id=event.security_id,
                sequence_number=seq,
                metadata=event.metadata
            )
    
    def _update_order_state(self, event: ExecutionEvent) -> None:
        """Update order state based on event."""
        if event.event_type == EventType.ORDER_CREATED:
            if not isinstance(event, OrderCreatedEvent):
                raise ExecutionError("ORDER_CREATED event must be OrderCreatedEvent")
            
            state = OrderState(
                order_id=event.order_id,
                security_id=event.security_id,
                side=event.side,
                order_type=event.order_type,
                original_quantity=event.quantity,
                remaining_quantity=event.quantity,
                status=OrderStatus.CREATED,
                last_event_sequence=event.sequence_number,
                created_at=event.timestamp,
                updated_at=event.timestamp,
                client_order_id=event.client_order_id
            )
            self._order_states[event.order_id] = state
        
        elif event.event_type == EventType.ORDER_SUBMITTED:
            state = self._order_states[event.order_id]
            state.status = OrderStatus.SUBMITTED
            state.last_event_sequence = event.sequence_number
            state.updated_at = event.timestamp
            if isinstance(event, OrderSubmittedEvent):
                state.broker_order_id = event.broker_order_id
        
        elif event.event_type == EventType.FILL_RECEIVED:
            if not isinstance(event, FillReceivedEvent):
                raise ExecutionError("FILL_RECEIVED event must be FillReceivedEvent")
            
            state = self._order_states[event.order_id]
            state.apply_fill(event.fill_quantity, event.fill_price, event.fees)
            state.last_event_sequence = event.sequence_number
            state.updated_at = event.timestamp
        
        elif event.event_type == EventType.ORDER_CANCELLED:
            state = self._order_states[event.order_id]
            state.status = OrderStatus.CANCELLED
            state.last_event_sequence = event.sequence_number
            state.updated_at = event.timestamp
        
        elif event.event_type == EventType.ORDER_REJECTED:
            state = self._order_states[event.order_id]
            state.status = OrderStatus.REJECTED
            state.last_event_sequence = event.sequence_number
            state.updated_at = event.timestamp
    
    def _notify_handlers(self, event: ExecutionEvent) -> None:
        """Notify registered handlers of event."""
        handlers = self._event_handlers.get(event.event_type, [])
        for handler in handlers:
            try:
                handler(event)
            except Exception as e:
                logger.error(f"Handler error for {event.event_type.value}: {e}")
    
    def get_order_state(self, order_id: UUID) -> Optional[OrderState]:
        """Get current state of an order."""
        return self._order_states.get(order_id)
    
    def get_events_for_order(self, order_id: UUID) -> List[ExecutionEvent]:
        """Get all events for an order in sequence order."""
        events = [e for e in self._events if e.order_id == order_id]
        events.sort(key=lambda e: e.sequence_number)
        return events
    
    def get_all_events(self) -> List[ExecutionEvent]:
        """Get all events in sequence order."""
        return sorted(self._events, key=lambda e: e.sequence_number)
    
    def get_active_orders(self) -> List[OrderState]:
        """Get all active (non-terminal) orders."""
        return [s for s in self._order_states.values() if s.is_active]
    
    def get_pending_buy_exposure(self, security_id: Optional[UUID] = None) -> Dict[UUID, Decimal]:
        """Get pending buy exposure by security.
        
        Critical for risk: pending buys count toward exposure at all
        reachable fill vertices.
        """
        exposure: Dict[UUID, Decimal] = {}
        
        for state in self._order_states.values():
            if state.side == OrderSide.BUY and state.is_active:
                if security_id is None or state.security_id == security_id:
                    if state.security_id not in exposure:
                        exposure[state.security_id] = Decimal('0')
                    exposure[state.security_id] += state.remaining_quantity
        
        return exposure
    
    def replay(self, from_sequence: int = 0, 
               to_sequence: Optional[int] = None) -> List[ExecutionEvent]:
        """Replay events from store.
        
        Args:
            from_sequence: Start sequence (inclusive)
            to_sequence: End sequence (inclusive), None for all
            
        Returns:
            List of events in sequence order
        """
        events = [
            e for e in self._events
            if e.sequence_number >= from_sequence
            and (to_sequence is None or e.sequence_number <= to_sequence)
        ]
        return sorted(events, key=lambda e: e.sequence_number)
    
    def get_statistics(self) -> Dict[str, int]:
        """Get event store statistics."""
        return {
            'total_events': len(self._events),
            'unique_orders': len(self._order_states),
            'active_orders': len(self.get_active_orders()),
            'event_types': {
                et.value: sum(1 for e in self._events if e.event_type == et)
                for et in EventType
            }
        }
