"""Event store with idempotency and deterministic replay."""

from datetime import datetime
from decimal import Decimal
from dataclasses import replace
import hashlib
import json
from enum import Enum
from typing import List, Optional, Dict, Set, Callable, Tuple
from uuid import UUID
import logging
import threading

from quant_next.execution.events import (
    ExecutionEvent, EventType, OrderState, OrderStatus,
    OrderCreatedEvent, OrderSubmittedEvent, FillReceivedEvent,
    OrderCancelledEvent, OrderRejectedEvent, OrderSide, OrderType
)
from quant_next.core.exceptions import DuplicateEventError, ExecutionError
from quant_next.execution.event_journal import (
    SQLiteExecutionEventJournal, deserialize_execution_event,
    serialize_execution_event,
)

logger = logging.getLogger(__name__)


class DeliveryState(Enum):
    """Per event-handler delivery status (in-memory; NOT durable)."""
    PENDING = "pending"
    DELIVERED = "delivered"
    FAILED = "failed"


class EventStore:
    """Append-only event store with idempotency guarantees.
    
    Key invariants:
    - Events are never modified or deleted
    - Duplicate events are rejected (by event_id or content hash)
    - Events are ordered by sequence number
    - Complete history enables deterministic replay
    """
    
    def __init__(self, journal_path: Optional[str] = None):
        self._lock = threading.RLock()
        self._closed = False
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
        self._journal = SQLiteExecutionEventJournal(journal_path) if journal_path else None
        if self._journal is not None:
            try:
                journal_rows = self._journal.load()
                for expected_sequence, row in enumerate(journal_rows, 1):
                    sequence_number, event_id, content_hash, payload_json, hash_version = row
                    if sequence_number != expected_sequence:
                        raise ExecutionError(
                            f"Execution journal sequence {sequence_number} is not {expected_sequence}"
                        )
                    try:
                        event = deserialize_execution_event(payload_json)
                    except Exception as exc:
                        raise ExecutionError(
                            f"Execution journal event {sequence_number} cannot be decoded: {exc}"
                        ) from exc
                    if event.event_id != UUID(event_id) or event.sequence_number != sequence_number:
                        raise ExecutionError("Execution journal row does not match its event payload")
                    if event.event_id in self._event_ids:
                        raise ExecutionError("Execution journal contains duplicate event IDs")
                    if content_hash in self._content_hashes:
                        raise ExecutionError("Execution journal contains duplicate content hashes")
    
                    if hash_version == 2:
                        expected_hash = event.compute_hash()
                    elif hash_version == 1:
                        # Legacy digest covered only base event fields. Keep this
                        # compatibility path strictly limited to rows explicitly
                        # marked with the old hash version.
                        legacy_payloads = []
                        for legacy_sequence in {0, event.sequence_number}:
                            legacy_payloads.append({
                                "event_id": str(event.event_id),
                                "event_type": event.event_type.value,
                                "timestamp": event.timestamp.isoformat(),
                                "order_id": str(event.order_id),
                                "security_id": str(event.security_id),
                                "sequence_number": legacy_sequence,
                                "metadata": event.metadata,
                            })
                        legacy_hashes = {
                            hashlib.sha256(
                                json.dumps(item, sort_keys=True).encode()
                            ).hexdigest()
                            for item in legacy_payloads
                        }
                        if content_hash not in legacy_hashes:
                            raise ExecutionError(
                                f"Legacy execution journal content hash mismatch at sequence {sequence_number}"
                            )
                        expected_hash = content_hash
                    else:
                        raise ExecutionError(f"Unsupported execution hash version {hash_version}")
    
                    if expected_hash != content_hash:
                        raise ExecutionError(
                            f"Execution journal content hash mismatch at sequence {sequence_number}"
                        )
    
                    self._validate_event(event)
                    self._events.append(event)
                    self._event_ids.add(event.event_id)
                    self._content_hashes.add(content_hash)
                    self._sequence_counter = sequence_number
                    self._update_order_state(event)
        
            except Exception as exc:
                # Failed recovery must release the SQLite connection opened by
                # the journal constructor, including validation failures below load().
                try:
                    self._journal.close()
                except Exception:
                    logger.exception("Failed to close execution journal after recovery error")
                self._closed = True
                if isinstance(exc, ExecutionError):
                    raise
                raise ExecutionError(
                    f"Execution journal integrity/recovery validation failed: {exc}"
                ) from exc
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
            True if appended, False if duplicate
            
        Raises:
            DuplicateEventError: If event_id already exists
            ExecutionError: If event is invalid
        """
        with self._lock:
            return self._append_locked(event)
    
    def _append_locked(self, event: ExecutionEvent) -> bool:
        if self._closed:
            raise ExecutionError("Execution event store is closed")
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
        
        # All persisted events use a contiguous monotonic sequence. A caller
        # may leave it at zero for automatic assignment, or provide exactly
        # the next expected value; gaps and stale sequence numbers are invalid.
        expected_sequence = self._sequence_counter + 1
        if event.sequence_number == 0:
            event = self._assign_sequence(event, expected_sequence)
        elif event.sequence_number != expected_sequence:
            raise ExecutionError(
                f"Event sequence {event.sequence_number} is not the expected {expected_sequence}"
            )
        if self._journal is not None:
            self._journal.append(
                event.sequence_number, str(event.event_id), content_hash,
                serialize_execution_event(event),
            )
        self._events.append(event)
        self._sequence_counter = max(self._sequence_counter, event.sequence_number)
        self._event_ids.add(event.event_id)
        self._content_hashes.add(content_hash)
        
        # Update order state
        self._update_order_state(event)
        
        # Notify handlers
        self._notify_handlers(event)
        
        logger.debug(f"Appended event {event.event_type.value} for order {event.order_id}")
        return True
    
    def _validate_event(self, event: ExecutionEvent) -> None:
        """Validate event identity and financial fields before persistence/replay."""
        if not isinstance(event, ExecutionEvent):
            raise ExecutionError("Event must be an ExecutionEvent")
        if not isinstance(event.event_id, UUID):
            raise ExecutionError("Event ID must be a UUID")
        if not isinstance(event.order_id, UUID) or not isinstance(event.security_id, UUID):
            raise ExecutionError("Order and security IDs must be UUIDs")
        if not isinstance(event.event_type, EventType):
            raise ExecutionError("Event type must be an EventType")
        if not isinstance(event.timestamp, datetime):
            raise ExecutionError("Event timestamp must be a datetime")
        if (
            isinstance(event.sequence_number, bool)
            or not isinstance(event.sequence_number, int)
            or event.sequence_number < 0
        ):
            raise ExecutionError("Event sequence number must be a non-negative integer")
        if not isinstance(event.metadata, dict):
            raise ExecutionError("Event metadata must be a dictionary")
        try:
            event.compute_hash()
        except (TypeError, ValueError) as exc:
            raise ExecutionError(f"Event contains invalid or non-finite data: {exc}") from exc

        if event.event_type == EventType.ORDER_CREATED:
            if not isinstance(event, OrderCreatedEvent):
                raise ExecutionError("ORDER_CREATED must use OrderCreatedEvent")
            if event.order_id in self._order_states:
                raise ExecutionError(f"Order {event.order_id} already exists")
            if not isinstance(event.side, OrderSide) or not isinstance(event.order_type, OrderType):
                raise ExecutionError("Order side and type must be valid execution enums")
            if (
                not isinstance(event.quantity, Decimal)
                or not event.quantity.is_finite()
                or event.quantity <= 0
            ):
                raise ExecutionError("Order quantity must be a positive finite Decimal")
            if event.price is not None and (
                not isinstance(event.price, Decimal)
                or not event.price.is_finite()
                or event.price <= 0
            ):
                raise ExecutionError("Order price must be a positive finite Decimal when supplied")
        elif event.event_type == EventType.FILL_RECEIVED:
            if not isinstance(event, FillReceivedEvent):
                raise ExecutionError("FILL_RECEIVED must use FillReceivedEvent")
            if (
                not isinstance(event.fill_id, UUID)
                or not isinstance(event.fill_quantity, Decimal)
                or not event.fill_quantity.is_finite()
                or event.fill_quantity <= 0
                or not isinstance(event.fill_price, Decimal)
                or not event.fill_price.is_finite()
                or event.fill_price <= 0
                or not isinstance(event.fees, Decimal)
                or not event.fees.is_finite()
                or event.fees < 0
                or not isinstance(event.is_partial, bool)
            ):
                raise ExecutionError("Fill requires valid UUID and positive finite quantity/price and non-negative fees")
        if event.event_type != EventType.ORDER_CREATED:
            if event.order_id not in self._order_states:
                raise ExecutionError(
                    f"Order {event.order_id} not found for event {event.event_type.value}"
                )
            
            order_state = self._order_states[event.order_id]

            if event.event_type == EventType.ORDER_SUBMITTED:
                if not isinstance(event, OrderSubmittedEvent):
                    raise ExecutionError("ORDER_SUBMITTED must use OrderSubmittedEvent")
                if order_state.status != OrderStatus.CREATED:
                    raise ExecutionError(
                        f"Cannot submit order in status {order_state.status.value}"
                    )
                created_timestamp = order_state.created_at
                created_aware = (
                    created_timestamp.tzinfo is not None
                    and created_timestamp.utcoffset() is not None
                )
                submitted_aware = (
                    event.timestamp.tzinfo is not None
                    and event.timestamp.utcoffset() is not None
                )
                if created_aware != submitted_aware:
                    raise ExecutionError(
                        "Submission timestamp timezone awareness must match order creation"
                    )
                if event.timestamp < created_timestamp:
                    raise ExecutionError(
                        "Submission timestamp cannot precede order creation"
                    )

            elif event.event_type == EventType.FILL_RECEIVED:
                if order_state.status not in {
                    OrderStatus.SUBMITTED, OrderStatus.PARTIALLY_FILLED
                }:
                    raise ExecutionError(
                        f"Cannot fill order before submission or in terminal status "
                        f"{order_state.status.value}"
                    )
                state_timestamp = order_state.updated_at
                state_aware = (
                    state_timestamp.tzinfo is not None
                    and state_timestamp.utcoffset() is not None
                )
                event_aware = (
                    event.timestamp.tzinfo is not None
                    and event.timestamp.utcoffset() is not None
                )
                if state_aware != event_aware:
                    raise ExecutionError(
                        "Fill timestamp timezone awareness must match the order lifecycle"
                    )
                if event.timestamp < state_timestamp:
                    raise ExecutionError(
                        "Fill timestamp cannot precede the order's latest lifecycle event"
                    )
            
            elif event.event_type == EventType.ORDER_CANCELLED:
                if not isinstance(event, OrderCancelledEvent):
                    raise ExecutionError("ORDER_CANCELLED must use OrderCancelledEvent")
                if not order_state.can_transition_to(OrderStatus.CANCELLED):
                    raise ExecutionError(
                        f"Cannot cancel order in status {order_state.status.value}"
                    )
                previous = order_state.updated_at
                event_aware = (
                    event.timestamp.tzinfo is not None
                    and event.timestamp.utcoffset() is not None
                )
                previous_aware = (
                    previous.tzinfo is not None
                    and previous.utcoffset() is not None
                )
                if event_aware != previous_aware or event.timestamp < previous:
                    raise ExecutionError(
                        "Cancellation timestamp cannot precede the latest order event"
                    )

            elif event.event_type == EventType.ORDER_REJECTED:
                if not isinstance(event, OrderRejectedEvent):
                    raise ExecutionError("ORDER_REJECTED must use OrderRejectedEvent")
                if order_state.status not in {
                    OrderStatus.CREATED, OrderStatus.SUBMITTED
                }:
                    raise ExecutionError(
                        f"Cannot reject order in status {order_state.status.value}"
                    )
                previous = order_state.updated_at
                event_aware = (
                    event.timestamp.tzinfo is not None
                    and event.timestamp.utcoffset() is not None
                )
                previous_aware = (
                    previous.tzinfo is not None
                    and previous.utcoffset() is not None
                )
                if event_aware != previous_aware or event.timestamp < previous:
                    raise ExecutionError(
                        "Rejection timestamp "
                        f"{event.timestamp.isoformat()} cannot precede latest order event "
                        f"{previous.isoformat()}"
                    )
    
    def _assign_sequence(self, event: ExecutionEvent, seq: int) -> ExecutionEvent:
        """Create a copy of event with assigned sequence number."""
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
        elif isinstance(event, OrderSubmittedEvent):
            return OrderSubmittedEvent(
                event_id=event.event_id,
                event_type=event.event_type,
                timestamp=event.timestamp,
                order_id=event.order_id,
                security_id=event.security_id,
                sequence_number=seq,
                metadata=event.metadata,
                broker_order_id=event.broker_order_id
            )
        elif isinstance(event, OrderCancelledEvent):
            return OrderCancelledEvent(
                event_id=event.event_id,
                event_type=event.event_type,
                timestamp=event.timestamp,
                order_id=event.order_id,
                security_id=event.security_id,
                sequence_number=seq,
                metadata=event.metadata,
                cancelled_quantity=event.cancelled_quantity,
                reason=event.reason
            )
        elif isinstance(event, OrderRejectedEvent):
            return OrderRejectedEvent(
                event_id=event.event_id,
                event_type=event.event_type,
                timestamp=event.timestamp,
                order_id=event.order_id,
                security_id=event.security_id,
                sequence_number=seq,
                metadata=event.metadata,
                rejection_reason=event.rejection_reason
            )
        else:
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
    
    def latest_market_snapshot(self):
        """Read and verify the newest immutable market-mark snapshot, if journaled."""
        if self._journal is None:
            return None
        return self._journal.latest_market_snapshot()

    def close(self) -> None:
        """Close the optional durable journal connection."""
        if self._journal is not None:
            self._journal.close()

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
    
    def get_pending_buy_exposure(self, security_id: Optional[UUID] = None,
                                 exclude_order_id: Optional[UUID] = None) -> Dict[UUID, Decimal]:
        """Get pending buy exposure by security.
        
        Critical for risk: pending buys count toward exposure at all
        reachable fill vertices.
        """
        exposure: Dict[UUID, Decimal] = {}
        
        for state in self._order_states.values():
            if exclude_order_id is not None and state.order_id == exclude_order_id:
                continue
            if state.side == OrderSide.BUY and state.is_active:
                if security_id is None or state.security_id == security_id:
                    if state.security_id not in exposure:
                        exposure[state.security_id] = Decimal('0')
                    exposure[state.security_id] += state.remaining_quantity
        
        return exposure
    
    def replay(self, from_sequence: int = 0, 
               to_sequence: Optional[int] = None) -> List[ExecutionEvent]:
        """Replay events from store."""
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
    def save_market_snapshot(self, session_date, snapshot_id: str, provenance_ref: str, prices: Dict) -> str:
        """Persist verified market marks in the optional durable journal."""
        if self._closed:
            raise ExecutionError("Execution event store is closed")
        if self._journal is None:
            raise ExecutionError("Market snapshot persistence requires a durable execution journal")
        return self._journal.save_market_snapshot(session_date, snapshot_id, provenance_ref, prices)

    def get_market_snapshot(self, session_date):
        """Read one checksummed market-mark snapshot from the durable journal."""
        if self._journal is None:
            raise ExecutionError("Market snapshot recovery requires a durable execution journal")
        return self._journal.get_market_snapshot(session_date)

    def close(self) -> None:
        """Flush and close the durable journal."""
        with self._lock:
            if self._closed:
                return
            if self._journal is not None:
                self._journal.close()
            self._closed = True
