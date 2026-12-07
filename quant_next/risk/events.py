"""Risk event definitions and logging."""

from datetime import datetime
from decimal import Decimal
from typing import Optional, Dict, Any, List
from uuid import UUID, uuid4
from dataclasses import dataclass, field
from enum import Enum
import json
import logging

from quant_next.risk.limits import RiskLimit, LimitType, LimitSeverity

logger = logging.getLogger(__name__)


class RiskEventType(Enum):
    """Types of risk events."""
    LIMIT_CHECK_PASSED = "limit_check_passed"
    LIMIT_BREACH_WARNING = "limit_breach_warning"
    LIMIT_BREACH_SOFT = "limit_breach_soft"
    LIMIT_BREACH_HARD = "limit_breach_hard"
    LIMIT_BREACH_CRITICAL = "limit_breach_critical"
    ORDER_APPROVED = "order_approved"
    ORDER_REJECTED = "order_rejected"
    ORDER_MODIFIED = "order_modified"
    DRAWDOWN_TRIGGERED = "drawdown_triggered"
    DRAWDOWN_RECOVERY = "drawdown_recovery"
    EMERGENCY_HALT = "emergency_halt"
    CONFIGURATION_CHANGE = "configuration_change"
    RECONCILIATION_BREAK = "reconciliation_break"


class RiskAction(Enum):
    """Actions taken by risk authority."""
    APPROVE = "approve"
    REJECT = "reject"
    MODIFY = "modify"          # Reduce quantity or adjust parameters
    WARN = "warn"              # Approve with warning
    HALT = "halt"              # Stop all new risk
    DERATE = "derate"          # Reduce exposure limits
    ESCALATE = "escalate"      # Require human review


@dataclass(frozen=True)
class RiskEvent:
    """Immutable risk event record.
    
    Every risk decision creates an event for audit trail.
    """
    event_id: UUID
    event_type: RiskEventType
    timestamp: datetime
    action: RiskAction
    order_id: Optional[UUID] = None
    security_id: Optional[UUID] = None
    limit_id: Optional[UUID] = None
    limit_type: Optional[LimitType] = None
    current_value: Optional[Decimal] = None
    threshold_value: Optional[Decimal] = None
    breach_amount: Optional[Decimal] = None
    reason: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)
    
    def to_dict(self) -> Dict[str, Any]:
        """Serialize to dictionary."""
        return {
            'event_id': str(self.event_id),
            'event_type': self.event_type.value,
            'timestamp': self.timestamp.isoformat(),
            'action': self.action.value,
            'order_id': str(self.order_id) if self.order_id else None,
            'security_id': str(self.security_id) if self.security_id else None,
            'limit_id': str(self.limit_id) if self.limit_id else None,
            'limit_type': self.limit_type.value if self.limit_type else None,
            'current_value': str(self.current_value) if self.current_value else None,
            'threshold_value': str(self.threshold_value) if self.threshold_value else None,
            'breach_amount': str(self.breach_amount) if self.breach_amount else None,
            'reason': self.reason,
            'metadata': self.metadata
        }
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'RiskEvent':
        """Deserialize from dictionary."""
        return cls(
            event_id=UUID(data['event_id']),
            event_type=RiskEventType(data['event_type']),
            timestamp=datetime.fromisoformat(data['timestamp']),
            action=RiskAction(data['action']),
            order_id=UUID(data['order_id']) if data.get('order_id') else None,
            security_id=UUID(data['security_id']) if data.get('security_id') else None,
            limit_id=UUID(data['limit_id']) if data.get('limit_id') else None,
            limit_type=LimitType(data['limit_type']) if data.get('limit_type') else None,
            current_value=Decimal(data['current_value']) if data.get('current_value') else None,
            threshold_value=Decimal(data['threshold_value']) if data.get('threshold_value') else None,
            breach_amount=Decimal(data['breach_amount']) if data.get('breach_amount') else None,
            reason=data.get('reason', ''),
            metadata=data.get('metadata', {})
        )


class RiskEventLogger:
    """Log and store risk events with complete audit trail.
    
    All risk decisions are logged immutably. Events cannot be
    modified or deleted after creation.
    """
    
    def __init__(self):
        self._events: List[RiskEvent] = []
        self._event_index: Dict[UUID, int] = {}  # event_id -> index
    
    def log_event(self, event: RiskEvent) -> None:
        """Log a risk event.
        
        Args:
            event: Event to log
        """
        self._events.append(event)
        self._event_index[event.event_id] = len(self._events) - 1
        
        # Also log to Python logger
        log_level = self._get_log_level(event)
        logger.log(
            log_level,
            f"Risk {event.event_type.value}: {event.action.value} - {event.reason}"
        )
    
    def _get_log_level(self, event: RiskEvent) -> int:
        """Determine log level based on event type."""
        if event.event_type in {
            RiskEventType.LIMIT_BREACH_CRITICAL,
            RiskEventType.EMERGENCY_HALT
        }:
            return logging.CRITICAL
        elif event.event_type in {
            RiskEventType.LIMIT_BREACH_HARD,
            RiskEventType.ORDER_REJECTED,
            RiskEventType.RECONCILIATION_BREAK
        }:
            return logging.ERROR
        elif event.event_type in {
            RiskEventType.LIMIT_BREACH_SOFT,
            RiskEventType.LIMIT_BREACH_WARNING,
            RiskEventType.DRAWDOWN_TRIGGERED
        }:
            return logging.WARNING
        else:
            return logging.INFO
    
    def get_events_for_order(self, order_id: UUID) -> List[RiskEvent]:
        """Get all risk events for an order."""
        return [e for e in self._events if e.order_id == order_id]
    
    def get_events_by_type(self, event_type: RiskEventType) -> List[RiskEvent]:
        """Get all events of a specific type."""
        return [e for e in self._events if e.event_type == event_type]
    
    def get_events_in_range(self, start: datetime, end: datetime) -> List[RiskEvent]:
        """Get events within a time range."""
        return [
            e for e in self._events
            if start <= e.timestamp <= end
        ]
    
    def get_breach_summary(self) -> Dict[str, int]:
        """Get summary of limit breaches by type."""
        summary = {}
        for event in self._events:
            if event.event_type in {
                RiskEventType.LIMIT_BREACH_WARNING,
                RiskEventType.LIMIT_BREACH_SOFT,
                RiskEventType.LIMIT_BREACH_HARD,
                RiskEventType.LIMIT_BREACH_CRITICAL
            }:
                key = event.limit_type.value if event.limit_type else 'unknown'
                summary[key] = summary.get(key, 0) + 1
        return summary
    
    def export_events(self, filepath: str) -> None:
        """Export all events to JSON file."""
        data = [e.to_dict() for e in self._events]
        with open(filepath, 'w') as f:
            json.dump(data, f, indent=2)
        logger.info(f"Exported {len(data)} risk events to {filepath}")
    
    def get_statistics(self) -> Dict[str, Any]:
        """Get risk event statistics."""
        total = len(self._events)
        by_action = {}
        by_type = {}
        
        for event in self._events:
            action_key = event.action.value
            by_action[action_key] = by_action.get(action_key, 0) + 1
            
            type_key = event.event_type.value
            by_type[type_key] = by_type.get(type_key, 0) + 1
        
        return {
            'total_events': total,
            'by_action': by_action,
            'by_type': by_type,
            'breach_summary': self.get_breach_summary()
        }
