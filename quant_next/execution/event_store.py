"""Append-only event store with sequence validation."""

from datetime import datetime
from decimal import Decimal
from enum import Enum
from typing import List, Optional, Dict, Set, Callable, Tuple
from uuid import UUID
import logging
import threading

from quant_next.execution.events import (
    ExecutionEvent, EventType, OrderState, OrderStatus,
    OrderSide, OrderType, FillReceivedEvent
)
from quant_next.core.exceptions import (
    DuplicateEventError, InvalidSequenceError, ExecutionError
)

logger = logging.getLogger(__name__)


class DeliveryState(Enum):
    """Per event-handler delivery status (in-memory; NOT durable)."""
    PENDING = "pending"
    DELIVERED = "delivered"
    FAILED = "failed"


class EventStore:
    """Append-only event store for execution events.
    
    Key invariants:
    - Events are immutable once appended
    - Sequence numbers are strictly increasing per order
    - No duplicate events (by event_id or content hash)
    - Order state is derived from events, never mutated directly
    """
    
    def __init__(self):
        self._lock = threading.RLock()
        self._events: List[ExecutionEvent] = []
        self._event_ids: Set[UUID] = set()
        self._content_hashes: Set[str] = set()
        self._order_states: Dict[UUID, OrderState] = {}
        self._sequence_counter: int = 0
        self._event_handlers: Dict[EventType, List[Callable]] = {}
        # Per event-handler delivery ledger. In-memory only: process restart
        # loses it along with all events (durable persistence is Batch 2C).
        self._handler_critical: Dict[Tuple[EventType, int], bool] = {}
        self._delivery_status: Dict[Tuple[UUID, int], DeliveryState] = {}
        self._delivery_errors: Dict[Tuple[UUID, int], str] = {}
    
    def register_handler(self, event_type: EventType, 
                        handler: Callable[[ExecutionEvent], None],
                        critical: bool = False) -> None:
        """Register a handler for an event type.
        
        Args:
            event_type: Event type to subscribe to
            handler: Callback (called after successful append)
            critical: True for accounting handlers whose failure must be
                visible and block unsafe continuation; False for observers
                whose failure is recorded but never blocks valid accounting.
        """
        with self._lock:
            if event_type not in self._event_handlers:
                self._event_handlers[event_type] = []
            idx = len(self._event_handlers[event_type])
            self._event_handlers[event_type].append(handler)
            self._handler_critical[(event_type, idx)] = critical
    
    def append(self, event: ExecutionEvent) -> bool:
        """Append an event to the store.
        
        Args:
            event: Event to append
            
        Returns:
            True if appended successfully
            
        Raises:
            DuplicateEventError: If event already exists
            InvalidSequenceError: If sequence is invalid
        """
        with self._lock:
            return self._append_locked(event)
    
    def _append_locked(self, event: ExecutionEvent) -> bool:
        # Check for duplicate by event_id
        if event.event_id in self._event_ids:
            raise DuplicateEventError(
                f"Event {event.event_id} already exists in store"
            )
        
        # Check for duplicate by content hash
        content_hash = event.compute_content_hash()
        if content_hash in self._content_hashes:
            raise DuplicateEventError(
                f"Event with content hash {content_hash} already exists"
            )
        
        # Validate sequence for this order
        if event.order_id in self._order_states:
            current_state = self._order_states[event.order_id]
            expected_seq = current_state.last_event_sequence + 1
            if event.sequence_number != expected_seq:
                raise InvalidSequenceError(
                    f"Invalid sequence for order {event.order_id}: "
                    f"expected {expected_seq}, got {event.sequence_number}"
                )
        
        # Validate event against current state
        self._validate_event(event)
        
        # Assign global sequence if not set
        if event.sequence_number == 0:
            self._sequence_counter += 1
            # Create new event with assigned sequence
            event = self._with_sequence(event, self._sequence_counter)
        
        # Append to store
        self._events.append(event)
        self._event_ids.add(event.event_id)
        self._content_hashes.add(content_hash)
        
        # Update order state
        self._update_order_state(event)
        
        # Notify handlers
        self._notify_handlers(event)
        
        logger.debug(
            f"Appended event {event.event_id} "
            f"type={event.event_type.value} seq={event.sequence_number}"
        )
        return True
    
    def _with_sequence(self, event: ExecutionEvent, sequence: int) -> ExecutionEvent:
        """Create a copy of event with assigned sequence number."""
        # Since events are frozen dataclasses, we need to reconstruct
        # This is a simplified version - in production use dataclasses.replace
        from dataclasses import replace
        return replace(event, sequence_number=sequence)
    
    def _validate_event(self, event: ExecutionEvent) -> None:
        """Validate event against current order state."""
        if event.order_id not in self._order_states:
            # New order - only ORDER_CREATED allowed
            if event.event_type != EventType.ORDER_CREATED:
                raise ExecutionError(
                    f"First event for order {event.order_id} must be ORDER_CREATED, "
                    f"got {event.event_type.value}"
                )
            return
        
        current_state = self._order_states[event.order_id]
        
        # Terminal orders cannot receive further events except fills already in flight
        if current_state.status.is_terminal():
            if event.event_type not in [EventType.FILL_RECEIVED]:
                raise ExecutionError(
                    f"Cannot append {event.event_type.value} to terminal order "
                    f"{event.order_id} (status: {current_state.status.value})"
                )
    
    def _update_order_state(self, event: ExecutionEvent) -> None:
        """Update order state based on event."""
        if event.event_type == EventType.ORDER_CREATED:
            # Extract order details from event
            from quant_next.execution.events import OrderCreatedEvent
            if isinstance(event, OrderCreatedEvent):
                state = OrderState(
                    order_id=event.order_id,
                    security_id=event.security_id,
                    side=event.side,
                    order_type=event.order_type,
                    original_quantity=event.quantity,
                    remaining_quantity=event.quantity,
                    filled_quantity=Decimal('0'),
                    status=OrderStatus.CREATED,
                    last_event_sequence=event.sequence_number,
                    created_at=event.timestamp,
                    updated_at=event.timestamp
                )
                self._order_states[event.order_id] = state
        
        elif event.order_id in self._order_states:
            current = self._order_states[event.order_id]
            
            if event.event_type == EventType.ORDER_SUBMITTED:
                new_status = OrderStatus.SUBMITTED
                self._order_states[event.order_id] = self._replace_state(
                    current, status=new_status,
                    last_event_sequence=event.sequence_number,
                    updated_at=event.timestamp
                )
            
            elif event.event_type == EventType.ORDER_ACKNOWLEDGED:
                new_status = OrderStatus.ACKNOWLEDGED
                self._order_states[event.order_id] = self._replace_state(
                    current, status=new_status,
                    last_event_sequence=event.sequence_number,
                    updated_at=event.timestamp
                )
            
            elif event.event_type == EventType.FILL_RECEIVED:
                if isinstance(event, FillReceivedEvent):
                    new_filled = current.filled_quantity + event.fill_quantity
                    new_remaining = current.original_quantity - new_filled
                    
                    if new_remaining <= 0:
                        new_status = OrderStatus.FILLED
                    else:
                        new_status = OrderStatus.PARTIALLY_FILLED
                    
                    self._order_states[event.order_id] = self._replace_state(
                        current,
                        filled_quantity=new_filled,
                        remaining_quantity=max(Decimal('0'), new_remaining),
                        status=new_status,
                        last_event_sequence=event.sequence_number,
                        updated_at=event.timestamp
                    )
            
            elif event.event_type == EventType.ORDER_CANCELLED:
                self._order_states[event.order_id] = self._replace_state(
                    current, status=OrderStatus.CANCELLED,
                    last_event_sequence=event.sequence_number,
                    updated_at=event.timestamp
                )
            
            elif event.event_type == EventType.ORDER_REJECTED:
                self._order_states[event.order_id] = self._replace_state(
                    current, status=OrderStatus.REJECTED,
                    last_event_sequence=event.sequence_number,
                    updated_at=event.timestamp
                )
            
            elif event.event_type == EventType.ORDER_EXPIRED:
                self._order_states[event.order_id] = self._replace_state(
                    current, status=OrderStatus.EXPIRED,
                    last_event_sequence=event.sequence_number,
                    updated_at=event.timestamp
                )
    
    def _replace_state(self, state: OrderState, **kwargs) -> OrderState:
        """Create updated order state (immutable replacement)."""
        from dataclasses import replace
        return replace(state, **kwargs)
    
    def _notify_handlers(self, event: ExecutionEvent) -> None:
        """Notify handlers, recording per-handler delivery status.
        
        Critical (accounting) failures are recorded FAILED and surfaced via
        has_critical_failures()/get_failed_deliveries(); callers must check
        and fail-stop. Observer failures are recorded without blocking.
        """
        handlers = self._event_handlers.get(event.event_type, [])
        for idx, handler in enumerate(handlers):
            key = (event.event_id, idx)
            critical = self._handler_critical.get((event.event_type, idx), False)
            self._delivery_status[key] = DeliveryState.PENDING
            try:
                handler(event)
                self._delivery_status[key] = DeliveryState.DELIVERED
            except Exception as e:
                self._delivery_status[key] = DeliveryState.FAILED
                self._delivery_errors[key] = f"{type(e).__name__}: {e}"
                level = logging.ERROR if critical else logging.WARNING
                logger.log(level,
                    f"{'CRITICAL' if critical else 'Observer'} handler {idx} "
                    f"failed for {event.event_type.value} "
                    f"event {event.event_id}: {e}")
    
    def get_delivery_status(self, event_id: UUID) -> Dict[int, DeliveryState]:
        """Per-handler delivery status for one event."""
        return {idx: st for (eid, idx), st in self._delivery_status.items()
                if eid == event_id}
    
    def get_failed_deliveries(self) -> List[Dict]:
        """All failed deliveries (critical and observer), visible for audit."""
        out = []
        for (eid, idx), st in self._delivery_status.items():
            if st == DeliveryState.FAILED:
                ev = next((e for e in self._events if e.event_id == eid), None)
                critical = (self._handler_critical.get(
                    (ev.event_type, idx), False) if ev else False)
                out.append({
                    'event_id': eid, 'handler_index': idx,
                    'critical': critical,
                    'error': self._delivery_errors.get((eid, idx), ''),
                    'event_type': ev.event_type.value if ev else None,
                    'order_id': ev.order_id if ev else None,
                })
        return out
    
    def has_critical_failures(self) -> bool:
        """True if any critical accounting handler delivery has failed."""
        return any(f['critical'] for f in self.get_failed_deliveries())
    
    def retry_failed_deliveries(self, critical_only: bool = True) -> Dict[str, int]:
        """Retry failed deliveries after the cause is corrected.
        
        Accounting legs are idempotent at the ledger-reference boundary,
        so replay never duplicates completed accounting.
        """
        retried = 0
        succeeded = 0
        with self._lock:
            for (eid, idx), st in list(self._delivery_status.items()):
                if st != DeliveryState.FAILED:
                    continue
                ev = next((e for e in self._events if e.event_id == eid), None)
                if ev is None:
                    continue
                critical = self._handler_critical.get((ev.event_type, idx), False)
                if critical_only and not critical:
                    continue
                handler = self._event_handlers[ev.event_type][idx]
                retried += 1
                try:
                    handler(ev)
                    self._delivery_status[(eid, idx)] = DeliveryState.DELIVERED
                    self._delivery_errors.pop((eid, idx), None)
                    succeeded += 1
                except Exception as e:
                    self._delivery_errors[(eid, idx)] = f"{type(e).__name__}: {e}"
        return {'retried': retried, 'succeeded': succeeded}
    
    def get_order_state(self, order_id: UUID) -> Optional[OrderState]:
        """Get current state of an order."""
        return self._order_states.get(order_id)
    
    def get_events_for_order(self, order_id: UUID) -> List[ExecutionEvent]:
        """Get all events for an order in sequence order."""
        return [e for e in self._events if e.order_id == order_id]
    
    def get_all_events(self) -> List[ExecutionEvent]:
        """Get all events in append order."""
        return self._events.copy()
    
    def get_event_count(self) -> int:
        """Get total number of events."""
        return len(self._events)
