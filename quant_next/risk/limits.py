"""Risk limit definitions and configuration."""

from datetime import datetime
from decimal import Decimal
from typing import Optional, Dict, List, Any
from uuid import UUID, uuid4
from dataclasses import dataclass, field
from enum import Enum
import json
import logging

logger = logging.getLogger(__name__)


class LimitType(Enum):
    """Types of risk limits."""
    POSITION_SIZE = "position_size"           # Max % of NAV per position
    SECTOR_CONCENTRATION = "sector_concentration"  # Max % in one sector
    GROSS_EXPOSURE = "gross_exposure"         # Max total gross exposure
    NET_EXPOSURE = "net_exposure"             # Max net exposure
    DRAWDOWN = "drawdown"                     # Max peak-to-trough drawdown
    LIQUIDITY_DAYS = "liquidity_days"         # Max days to liquidate position
    CORRELATION_CLUSTER = "correlation_cluster"  # Max correlated group exposure
    SINGLE_NAME_TAIL = "single_name_tail"     # Max single-name tail risk
    CASH_RESERVE = "cash_reserve"             # Min cash reserve %
    TURNOVER = "turnover"                     # Max daily turnover %


class LimitSeverity(Enum):
    """Severity levels for limit breaches."""
    WARNING = "warning"       # Log only
    SOFT = "soft"            # Reduce exposure gradually
    HARD = "hard"            # Block new risk immediately
    CRITICAL = "critical"    # Emergency action required


@dataclass(frozen=True)
class RiskLimit:
    """Immutable risk limit definition.
    
    Attributes:
        limit_id: Unique identifier
        limit_type: Type of limit
        threshold: Limit value (interpretation depends on type)
        severity: Action level when breached
        scope: What this limit applies to ('portfolio', 'security', 'sector')
        scope_identifier: Optional specific identifier (e.g., sector name)
        effective_from: When this limit becomes active
        effective_to: When this limit expires (None = indefinite)
        description: Human-readable description
        approved_by: Who approved this limit
        approved_at: When it was approved
        version: Version number for tracking changes
    """
    limit_id: UUID
    limit_type: LimitType
    threshold: Decimal
    severity: LimitSeverity
    scope: str  # 'portfolio', 'security', 'sector'
    scope_identifier: Optional[str] = None
    effective_from: datetime = field(default_factory=datetime.utcnow)
    effective_to: Optional[datetime] = None
    description: str = ""
    approved_by: str = "system"
    approved_at: datetime = field(default_factory=datetime.utcnow)
    version: int = 1
    
    def is_active_at(self, check_time: datetime) -> bool:
        """Check if limit is active at given time."""
        if check_time < self.effective_from:
            return False
        if self.effective_to and check_time > self.effective_to:
            return False
        return True
    
    def to_dict(self) -> Dict[str, Any]:
        """Serialize to dictionary."""
        return {
            'limit_id': str(self.limit_id),
            'limit_type': self.limit_type.value,
            'threshold': str(self.threshold),
            'severity': self.severity.value,
            'scope': self.scope,
            'scope_identifier': self.scope_identifier,
            'effective_from': self.effective_from.isoformat(),
            'effective_to': self.effective_to.isoformat() if self.effective_to else None,
            'description': self.description,
            'approved_by': self.approved_by,
            'approved_at': self.approved_at.isoformat(),
            'version': self.version
        }
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'RiskLimit':
        """Deserialize from dictionary."""
        return cls(
            limit_id=UUID(data['limit_id']),
            limit_type=LimitType(data['limit_type']),
            threshold=Decimal(data['threshold']),
            severity=LimitSeverity(data['severity']),
            scope=data['scope'],
            scope_identifier=data.get('scope_identifier'),
            effective_from=datetime.fromisoformat(data['effective_from']),
            effective_to=datetime.fromisoformat(data['effective_to']) if data.get('effective_to') else None,
            description=data.get('description', ''),
            approved_by=data.get('approved_by', 'system'),
            approved_at=datetime.fromisoformat(data['approved_at']),
            version=data.get('version', 1)
        )


@dataclass(frozen=True)
class DefaultLimits:
    """Default risk limits for Indian equity markets.
    
    These are conservative starting points. All limits should be
    reviewed and approved before live use.
    """
    max_position_pct: Decimal = Decimal('0.05')      # 5% per position
    max_sector_pct: Decimal = Decimal('0.25')        # 25% per sector
    max_gross_exposure: Decimal = Decimal('1.0')     # 100% gross
    max_drawdown_pct: Decimal = Decimal('0.15')      # 15% max drawdown
    min_cash_reserve_pct: Decimal = Decimal('0.05')  # 5% cash reserve
    max_liquidity_days: int = 5                      # 5 days to liquidate
    max_turnover_daily_pct: Decimal = Decimal('0.20') # 20% daily turnover
    
    def to_risk_limits(self, approved_by: str = "default") -> List[RiskLimit]:
        """Convert to list of RiskLimit objects."""
        now = datetime.utcnow()
        limits = []
        
        limits.append(RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.POSITION_SIZE,
            threshold=self.max_position_pct,
            severity=LimitSeverity.HARD,
            scope='security',
            effective_from=now,
            description="Maximum position size as % of NAV",
            approved_by=approved_by,
            approved_at=now
        ))
        
        limits.append(RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.SECTOR_CONCENTRATION,
            threshold=self.max_sector_pct,
            severity=LimitSeverity.HARD,
            scope='sector',
            effective_from=now,
            description="Maximum sector concentration as % of NAV",
            approved_by=approved_by,
            approved_at=now
        ))
        
        limits.append(RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.GROSS_EXPOSURE,
            threshold=self.max_gross_exposure,
            severity=LimitSeverity.HARD,
            scope='portfolio',
            effective_from=now,
            description="Maximum gross exposure as multiple of NAV",
            approved_by=approved_by,
            approved_at=now
        ))
        
        limits.append(RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.DRAWDOWN,
            threshold=self.max_drawdown_pct,
            severity=LimitSeverity.CRITICAL,
            scope='portfolio',
            effective_from=now,
            description="Maximum peak-to-trough drawdown",
            approved_by=approved_by,
            approved_at=now
        ))
        
        limits.append(RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.CASH_RESERVE,
            threshold=self.min_cash_reserve_pct,
            severity=LimitSeverity.HARD,
            scope='portfolio',
            effective_from=now,
            description="Minimum cash reserve as % of NAV",
            approved_by=approved_by,
            approved_at=now
        ))
        
        limits.append(RiskLimit(
            limit_id=uuid4(),
            limit_type=LimitType.LIQUIDITY_DAYS,
            threshold=Decimal(str(self.max_liquidity_days)),
            severity=LimitSeverity.HARD,
            scope='security',
            effective_from=now,
            description="Maximum days to liquidate position at stressed ADV",
            approved_by=approved_by,
            approved_at=now
        ))
        
        return limits
