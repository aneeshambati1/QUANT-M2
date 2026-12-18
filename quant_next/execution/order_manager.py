"""Order lifecycle management."""

from datetime import datetime, timezone
from decimal import Decimal
from typing import Optional, List, Dict, Any
from uuid import UUID, uuid4
import logging

from quant_next.execution.events import (
    OrderCreatedEvent, OrderSubmittedEvent, OrderCancelledEvent,
    OrderRejectedEvent, FillReceivedEvent,
    OrderSide, OrderType, OrderStatus, EventType
)
from quant_next.execution.event_store import EventStore
from quant_next.core.exceptions import OrderError, ExecutionError

logger = logging.getLogger(__name__)


def _next_lifecycle_timestamp(
    previous: datetime,
    proposed: Optional[datetime] = None,
) -> datetime:
    """Return a lifecycle timestamp that cannot move behind the prior event."""
    previous_aware = previous.tzinfo is not None and previous.utcoffset() is not None
    candidate = proposed or (
        datetime.now(timezone.utc) if previous_aware else datetime.utcnow()
    )
    candidate_aware = candidate.tzinfo is not None and candidate.utcoffset() is not None
    if previous_aware != candidate_aware:
        raise OrderError("Lifecycle timestamps must use consistent timezone awareness")
    return max(candidate, previous)


class OrderManager:
    """Manage order lifecycle through event sourcing.
    
    All order state changes go through the event store.
    Direct state mutation is forbidden.
    """
    
    def __init__(self, event_store: EventStore):
        self.event_store = event_store
        self._client_order_counter: Dict[str, int] = {}
    
    def create_order(self, security_id: UUID, side: OrderSide,
                    order_type: OrderType, quantity: Decimal,
                    price: Optional[Decimal] = None,
                    time_in_force: str = "DAY",
                    client_order_id: Optional[str] = None,
                    created_at: Optional[datetime] = None) -> UUID:
        """Create a new order.
        
        Args:
            security_id: Security to trade
            side: Buy or sell
            order_type: Market, limit, etc.
            quantity: Order quantity
            price: Limit price (required for limit orders)
            time_in_force: DAY, GTC, etc.
            client_order_id: Optional client reference
            
        Returns:
            Order ID
            
        Raises:
            OrderError: If order parameters are invalid
        """
        # Validate all event inputs before allocating identifiers or appending
        # an immutable order-created event.
        if not isinstance(security_id, UUID):
            raise OrderError("security_id must be a canonical UUID")
        if not isinstance(side, OrderSide):
            raise OrderError("side must be an OrderSide")
        if not isinstance(order_type, OrderType):
            raise OrderError("order_type must be an OrderType")
        if not isinstance(quantity, Decimal) or not quantity.is_finite() or quantity <= 0:
            raise OrderError("quantity must be a positive finite Decimal")
        if order_type == OrderType.LIMIT and price is None:
            raise OrderError("Limit order requires price")
        if order_type == OrderType.MARKET and price is not None:
            raise OrderError("Market orders cannot carry a limit price")
        if price is not None and (
            not isinstance(price, Decimal) or not price.is_finite() or price <= 0
        ):
            raise OrderError("price must be a positive finite Decimal or None")
        if not isinstance(time_in_force, str) or not time_in_force.strip():
            raise OrderError("time_in_force must be a non-empty string")
        if client_order_id is not None and (
            not isinstance(client_order_id, str) or not client_order_id.strip()
        ):
            raise OrderError("client_order_id must be a non-empty string or None")

        if created_at is not None and (
            not isinstance(created_at, datetime)
            or created_at.tzinfo is None
            or created_at.utcoffset() is None
        ):
            raise OrderError("created_at must be a timezone-aware datetime or None")

        # Generate client order ID if not provided
        if client_order_id is None:
            prefix = f"{side.value[0].upper()}{order_type.value[0].upper()}"
            counter = self._client_order_counter.get(prefix, 0) + 1
            self._client_order_counter[prefix] = counter
            client_order_id = f"{prefix}-{counter:06d}"
        
        order_id = uuid4()
        
        event = OrderCreatedEvent(
            event_id=uuid4(),
            event_type=EventType.ORDER_CREATED,
            timestamp=created_at or datetime.now(timezone.utc),
            order_id=order_id,
            security_id=security_id,
            sequence_number=0,  # Will be assigned by store
            side=side,
            order_type=order_type,
            quantity=quantity,
            price=price,
            time_in_force=time_in_force,
            client_order_id=client_order_id
        )
        
        self.event_store.append(event)
        logger.info(f"Created order {order_id}: {side.value} {quantity} @ {price}")
        
        return order_id
    
    def submit_order(
        self,
        order_id: UUID,
        broker_order_id: Optional[str] = None,
        submitted_at: Optional[datetime] = None,
    ) -> None:
        """Submit order to venue.
        
        Args:
            order_id: Order to submit
            broker_order_id: Broker-assigned ID
            submitted_at: Exchange-local or UTC-aware submission time. When
                omitted, the current UTC time is used.
            
        Raises:
            OrderError: If order cannot be submitted
        """
        if not isinstance(order_id, UUID):
            raise OrderError("order_id must be a UUID")
        if broker_order_id is not None and (
            not isinstance(broker_order_id, str) or not broker_order_id.strip()
        ):
            raise OrderError("broker_order_id must be a non-empty string or None")
        if submitted_at is not None and (
            not isinstance(submitted_at, datetime)
            or submitted_at.tzinfo is None
            or submitted_at.utcoffset() is None
        ):
            raise OrderError("submitted_at must be a timezone-aware datetime")

        state = self.event_store.get_order_state(order_id)
        if state is None:
            raise OrderError(f"Order {order_id} not found")
        
        if state.status != OrderStatus.CREATED:
            raise OrderError(
                f"Cannot submit order in status {state.status.value}"
            )
        
        if submitted_at is None:
            event_timestamp = datetime.now(timezone.utc)
        else:
            if submitted_at.tzinfo is None or submitted_at.utcoffset() is None:
                raise OrderError("submitted_at must be timezone-aware")
            event_timestamp = submitted_at
        if (
            state.created_at.tzinfo is None
            or state.created_at.utcoffset() is None
            or event_timestamp < state.created_at
        ):
            raise OrderError(
                "submitted_at cannot precede the order creation timestamp"
            )

        event = OrderSubmittedEvent(
            event_id=uuid4(),
            event_type=EventType.ORDER_SUBMITTED,
            timestamp=event_timestamp,
            order_id=order_id,
            security_id=state.security_id,
            sequence_number=0,
            broker_order_id=broker_order_id
        )
        
        self.event_store.append(event)
        logger.info(f"Submitted order {order_id}")
    
    def record_fill(self, order_id: UUID, fill_quantity: Decimal,
                   fill_price: Decimal, fees: Decimal = Decimal('0'),
                   broker_fill_id: Optional[str] = None,
                   metadata: Optional[Dict[str, Any]] = None,
                   fill_timestamp: Optional[datetime] = None) -> None:
        """Record a fill against an order.
        
        Handles partial fills correctly. Each fill is a separate event.
        
        Args:
            order_id: Order being filled
            fill_quantity: Quantity filled
            fill_price: Fill price
            fees: Fees for this fill
            broker_fill_id: Broker's fill reference
            metadata: Immutable execution/cost provenance copied into the fill event
            fill_timestamp: Timezone-aware execution timestamp; defaults to UTC now
            
        Raises:
            ExecutionError: If fill is invalid
        """
        if not isinstance(order_id, UUID):
            raise ExecutionError("order_id must be a UUID")
        if not isinstance(fill_quantity, Decimal) or not fill_quantity.is_finite() or fill_quantity <= 0:
            raise ExecutionError("fill_quantity must be a positive finite Decimal")
        if not isinstance(fill_price, Decimal) or not fill_price.is_finite() or fill_price <= 0:
            raise ExecutionError("fill_price must be a positive finite Decimal")
        if not isinstance(fees, Decimal) or not fees.is_finite() or fees < 0:
            raise ExecutionError("fees must be a non-negative finite Decimal")
        if fill_timestamp is not None and (
            not isinstance(fill_timestamp, datetime)
            or fill_timestamp.tzinfo is None
            or fill_timestamp.utcoffset() is None
        ):
            raise ExecutionError("fill_timestamp must be a timezone-aware datetime")
        if metadata is not None and not isinstance(metadata, dict):
            raise ExecutionError("fill metadata must be a mapping")
        if broker_fill_id is not None and (
            not isinstance(broker_fill_id, str) or not broker_fill_id.strip()
        ):
            raise ExecutionError("broker_fill_id must be a non-empty string or None")

        state = self.event_store.get_order_state(order_id)
        if state is None:
            raise ExecutionError(f"Order {order_id} not found")
        
        if state.status not in {
            OrderStatus.SUBMITTED, OrderStatus.PARTIALLY_FILLED
        }:
            raise ExecutionError(
                f"Cannot fill order before submission or in terminal status {state.status.value}"
            )
        
        if fill_quantity <= 0:
            raise ExecutionError(f"Fill quantity must be positive, got {fill_quantity}")
        
        if fill_quantity > state.remaining_quantity:
            raise ExecutionError(
                f"Fill quantity {fill_quantity} exceeds remaining {state.remaining_quantity}"
            )
        
        if fill_timestamp is not None:
            if fill_timestamp.tzinfo is None or fill_timestamp.utcoffset() is None:
                raise ExecutionError("fill_timestamp must be timezone-aware")
            event_timestamp = fill_timestamp
        else:
            event_timestamp = datetime.now(timezone.utc)
        if (
            state.updated_at.tzinfo is None
            or state.updated_at.utcoffset() is None
            or event_timestamp < state.updated_at
        ):
            raise ExecutionError(
                "fill_timestamp cannot precede the order's latest lifecycle event"
            )
        is_partial = fill_quantity < state.remaining_quantity

        event = FillReceivedEvent(
            event_id=uuid4(),
            event_type=EventType.FILL_RECEIVED,
            timestamp=event_timestamp,
            order_id=order_id,
            security_id=state.security_id,
            sequence_number=0,
            fill_quantity=fill_quantity,
            fill_price=fill_price,
            fees=fees,
            broker_fill_id=broker_fill_id,
            is_partial=is_partial,
            metadata=dict(metadata or {})
        )
        
        self.event_store.append(event)
        logger.info(
            f"Fill recorded for {order_id}: {fill_quantity} @ {fill_price} "
            f"({'partial' if is_partial else 'complete'})"
        )
    
    def cancel_order(self, order_id: UUID, reason: str = "") -> None:
        """Cancel an order.
        
        Args:
            order_id: Order to cancel
            reason: Cancellation reason
            
        Raises:
            OrderError: If order cannot be cancelled
        """
        state = self.event_store.get_order_state(order_id)
        if state is None:
            raise OrderError(f"Order {order_id} not found")
        
        if state.is_terminal:
            raise OrderError(
                f"Cannot cancel order in terminal status {state.status.value}"
            )
        
        event = OrderCancelledEvent(
            event_id=uuid4(),
            event_type=EventType.ORDER_CANCELLED,
            timestamp=_next_lifecycle_timestamp(state.updated_at),
            order_id=order_id,
            security_id=state.security_id,
            sequence_number=0,
            cancelled_quantity=state.remaining_quantity,
            reason=reason
        )
        
        self.event_store.append(event)
        logger.info(f"Cancelled order {order_id}: {reason}")
    
    def reject_order(
        self,
        order_id: UUID,
        reason: str,
        rejected_at: Optional[datetime] = None,
    ) -> None:
        """Reject an order.
        
        Args:
            order_id: Order to reject
            reason: Rejection reason
            
        Raises:
            OrderError: If order cannot be rejected
        """
        state = self.event_store.get_order_state(order_id)
        if state is None:
            raise OrderError(f"Order {order_id} not found")
        
        if state.status not in {OrderStatus.CREATED, OrderStatus.SUBMITTED}:
            raise OrderError(
                f"Cannot reject order in status {state.status.value}"
            )
        
        if rejected_at is not None and (
            not isinstance(rejected_at, datetime)
            or rejected_at.tzinfo is None
            or rejected_at.utcoffset() is None
        ):
            raise OrderError("rejected_at must be a timezone-aware datetime or None")
        event = OrderRejectedEvent(
            event_id=uuid4(),
            event_type=EventType.ORDER_REJECTED,
            timestamp=_next_lifecycle_timestamp(state.updated_at, rejected_at),
            order_id=order_id,
            security_id=state.security_id,
            sequence_number=0,
            rejection_reason=reason
        )
        
        self.event_store.append(event)
        logger.info(f"Rejected order {order_id}: {reason}")
    
    def get_order(self, order_id: UUID):
        """Get current order state."""
        return self.event_store.get_order_state(order_id)

    def get_order_limit_price(self, order_id: UUID) -> Optional[Decimal]:
        """Recover an order's original limit price from immutable event history.

        OrderState is a derived projection and does not carry the limit price.
        The OrderCreatedEvent is authoritative and remains available after
        rebuilding an OrderManager over the same recovered event store.
        """
        if not isinstance(order_id, UUID):
            raise TypeError("order_id must be a canonical UUID")
        created_events = [
            event
            for event in self.event_store.get_events_for_order(order_id)
            if isinstance(event, OrderCreatedEvent)
        ]
        if len(created_events) != 1:
            return None
        created = created_events[0]
        if created.order_type != OrderType.LIMIT:
            return None
        if (
            not isinstance(created.price, Decimal)
            or not created.price.is_finite()
            or created.price <= 0
        ):
            return None
        return created.price

    def get_active_orders(self, security_id: Optional[UUID] = None):
        """Get all active orders, optionally filtered by security."""
        orders = self.event_store.get_active_orders()
        if security_id:
            orders = [o for o in orders if o.security_id == security_id]
        return orders
    
    def get_pending_buy_quantity(self, security_id: UUID,
                                 exclude_order_id: Optional[UUID] = None) -> Decimal:
        """Get total pending buy quantity for a security.
        
        Critical for risk calculations: pending buys count toward
        exposure at all reachable fill vertices.
        """
        exposure = self.event_store.get_pending_buy_exposure(
            security_id, exclude_order_id=exclude_order_id
        )
        return exposure.get(security_id, Decimal('0'))
