"""Immutable execution event definitions."""

from datetime import date, datetime
from decimal import Decimal
from typing import Optional, Dict, Any
from uuid import UUID, uuid4
from dataclasses import dataclass, field, fields
from enum import Enum
import hashlib
import json
import math


class EventType(Enum):
    """Execution event types."""
    ORDER_CREATED = "order_created"
    ORDER_SUBMITTED = "order_submitted"
    ORDER_MODIFIED = "order_modified"
    ORDER_CANCELLED = "order_cancelled"
    ORDER_REJECTED = "order_rejected"
    ORDER_EXPIRED = "order_expired"
    FILL_RECEIVED = "fill_received"
    FILL_SETTLED = "fill_settled"


class OrderSide(Enum):
    """Order side."""
    BUY = "buy"
    SELL = "sell"


class OrderType(Enum):
    """Order type."""
    MARKET = "market"
    LIMIT = "limit"
    STOP = "stop"
    STOP_LIMIT = "stop_limit"


class OrderStatus(Enum):
    """Order lifecycle states."""
    CREATED = "created"
    SUBMITTED = "submitted"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELLED = "cancelled"
    REJECTED = "rejected"
    EXPIRED = "expired"


# Valid state transitions
VALID_TRANSITIONS: Dict[OrderStatus, set] = {
    OrderStatus.CREATED: {OrderStatus.SUBMITTED, OrderStatus.CANCELLED},
    OrderStatus.SUBMITTED: {
        OrderStatus.PARTIALLY_FILLED, OrderStatus.FILLED,
        OrderStatus.CANCELLED, OrderStatus.REJECTED, OrderStatus.EXPIRED
    },
    OrderStatus.PARTIALLY_FILLED: {
        OrderStatus.PARTIALLY_FILLED, OrderStatus.FILLED,
        OrderStatus.CANCELLED, OrderStatus.EXPIRED
    },
    OrderStatus.FILLED: set(),      # Terminal
    OrderStatus.CANCELLED: set(),   # Terminal
    OrderStatus.REJECTED: set(),    # Terminal
    OrderStatus.EXPIRED: set(),     # Terminal
}


@dataclass(frozen=True)
class ExecutionEvent:
    """Base class for all execution events.
    
    All events are immutable and carry complete provenance.
    """
    event_id: UUID
    event_type: EventType
    timestamp: datetime
    order_id: UUID
    security_id: UUID
    sequence_number: int  # Monotonic sequence for ordering
    metadata: Dict[str, Any] = field(default_factory=dict)
    
    def compute_hash(self) -> str:
        """Hash every event field using a stable, finite JSON representation.

        Sequence is normalized to zero so an event hashes identically before
        and after EventStore assigns its monotonic journal sequence. Subclass
        fields (fill quantity, price, fees, broker references, etc.) are part
        of the digest; the former base-only digest did not protect them.
        """
        def canonical(value):
            if value is None or isinstance(value, (str, int, bool)):
                return value
            if isinstance(value, float):
                if not math.isfinite(value):
                    raise ValueError("execution event contains a non-finite float")
                return value
            if isinstance(value, UUID):
                return str(value)
            if isinstance(value, datetime):
                return value.isoformat()
            if isinstance(value, date):
                return value.isoformat()
            if isinstance(value, Decimal):
                if not value.is_finite():
                    raise ValueError("execution event contains a non-finite Decimal")
                return str(value)
            if isinstance(value, Enum):
                return value.value
            if isinstance(value, dict):
                if any(not isinstance(key, str) for key in value):
                    raise TypeError("execution event mapping keys must be strings")
                return {key: canonical(item) for key, item in value.items()}
            if isinstance(value, (list, tuple)):
                return [canonical(item) for item in value]
            raise TypeError(
                f"unsupported execution event hash value: {type(value).__name__}"
            )

        data = {
            item.name: canonical(getattr(self, item.name))
            for item in fields(self)
        }
        data["sequence_number"] = 0
        serialized = json.dumps(
            data, sort_keys=True, separators=(",", ":"), allow_nan=False
        )
        return hashlib.sha256(serialized.encode("utf-8")).hexdigest()
    
    def to_dict(self) -> Dict[str, Any]:
        """Serialize to dictionary."""
        return {
            'event_id': str(self.event_id),
            'event_type': self.event_type.value,
            'timestamp': self.timestamp.isoformat(),
            'order_id': str(self.order_id),
            'security_id': str(self.security_id),
            'sequence_number': self.sequence_number,
            'metadata': self.metadata
        }


@dataclass(frozen=True)
class OrderCreatedEvent(ExecutionEvent):
    """Event when an order is created."""
    side: OrderSide = OrderSide.BUY
    order_type: OrderType = OrderType.LIMIT
    quantity: Decimal = Decimal('0')
    price: Optional[Decimal] = None
    time_in_force: str = "DAY"
    client_order_id: Optional[str] = None
    
    def __post_init__(self):
        # Set event type via object.__setattr__ since frozen
        object.__setattr__(self, 'event_type', EventType.ORDER_CREATED)


@dataclass(frozen=True)
class OrderSubmittedEvent(ExecutionEvent):
    """Event when an order is submitted to venue."""
    broker_order_id: Optional[str] = None
    
    def __post_init__(self):
        object.__setattr__(self, 'event_type', EventType.ORDER_SUBMITTED)


@dataclass(frozen=True)
class FillReceivedEvent(ExecutionEvent):
    """Event when a fill is received.
    
    Critical: Each fill event must be processed exactly once.
    Duplicate detection uses event_id or broker fill reference.
    """
    fill_id: UUID = field(default_factory=uuid4)
    fill_quantity: Decimal = Decimal('0')
    fill_price: Decimal = Decimal('0')
    fees: Decimal = Decimal('0')
    broker_fill_id: Optional[str] = None
    is_partial: bool = False
    
    def __post_init__(self):
        object.__setattr__(self, 'event_type', EventType.FILL_RECEIVED)
    
    @property
    def notional(self) -> Decimal:
        """Fill notional value."""
        return self.fill_quantity * self.fill_price


@dataclass(frozen=True)
class OrderCancelledEvent(ExecutionEvent):
    """Event when an order is cancelled."""
    cancelled_quantity: Decimal = Decimal('0')
    reason: str = ""
    
    def __post_init__(self):
        object.__setattr__(self, 'event_type', EventType.ORDER_CANCELLED)


@dataclass(frozen=True)
class OrderRejectedEvent(ExecutionEvent):
    """Event when an order is rejected."""
    rejection_reason: str = ""
    
    def __post_init__(self):
        object.__setattr__(self, 'event_type', EventType.ORDER_REJECTED)


@dataclass
class OrderState:
    """Mutable order state tracker.
    
    Maintains current state of an order based on applied events.
    This is derived state, not authoritative - events are authoritative.
    """
    order_id: UUID
    security_id: UUID
    side: OrderSide
    order_type: OrderType
    original_quantity: Decimal
    filled_quantity: Decimal = Decimal('0')
    remaining_quantity: Decimal = Decimal('0')
    average_fill_price: Decimal = Decimal('0')
    total_fees: Decimal = Decimal('0')
    status: OrderStatus = OrderStatus.CREATED
    last_event_sequence: int = 0
    created_at: datetime = field(default_factory=datetime.utcnow)
    updated_at: datetime = field(default_factory=datetime.utcnow)
    client_order_id: Optional[str] = None
    broker_order_id: Optional[str] = None
    
    @property
    def is_active(self) -> bool:
        """Check if order is still active (not terminal)."""
        return self.status not in {
            OrderStatus.FILLED, OrderStatus.CANCELLED,
            OrderStatus.REJECTED, OrderStatus.EXPIRED
        }
    
    @property
    def is_terminal(self) -> bool:
        """Check if order is in terminal state."""
        return not self.is_active
    
    @property
    def fill_ratio(self) -> Decimal:
        """Fraction of order filled."""
        if self.original_quantity == 0:
            return Decimal('0')
        return self.filled_quantity / self.original_quantity
    
    def can_transition_to(self, new_status: OrderStatus) -> bool:
        """Check if transition to new status is valid."""
        return new_status in VALID_TRANSITIONS.get(self.status, set())
    
    def apply_fill(self, quantity: Decimal, price: Decimal, fees: Decimal) -> None:
        """Apply a fill to this order state.
        
        Updates filled quantity, average price, and status.
        """
        if quantity <= 0:
            raise ValueError(f"Fill quantity must be positive, got {quantity}")
        
        if quantity > self.remaining_quantity:
            raise ValueError(
                f"Fill quantity {quantity} exceeds remaining {self.remaining_quantity}"
            )
        
        # Update average fill price
        total_notional = (self.average_fill_price * self.filled_quantity) + (price * quantity)
        new_filled = self.filled_quantity + quantity
        self.average_fill_price = total_notional / new_filled if new_filled > 0 else Decimal('0')
        
        self.filled_quantity = new_filled
        self.remaining_quantity = self.original_quantity - new_filled
        self.total_fees += fees
        self.updated_at = datetime.utcnow()
        
        # Update status
        if self.remaining_quantity == 0:
            self.status = OrderStatus.FILLED
        else:
            self.status = OrderStatus.PARTIALLY_FILLED
