"""Formal mechanism specification schema.

Every mechanism MUST be registered with a complete specification
before any backtesting or live evaluation. This prevents ad-hoc
signal development and ensures every mechanism has:
- A falsifiable economic hypothesis
- An identified counterparty
- Explicit data requirements
- Defined failure conditions
- A pre-registered validation plan
"""

from datetime import datetime
from decimal import Decimal
from typing import List, Optional, Dict, Any, Set
from uuid import UUID, uuid4
from dataclasses import dataclass, field
from enum import Enum
import json
import hashlib
import logging

from quant_next.evaluation.evidence_registry import EvidenceGrade

logger = logging.getLogger(__name__)


class MechanismStatus(Enum):
    """Lifecycle status of a mechanism."""
    PROPOSED = "proposed"           # Hypothesis registered, no testing
    BACKTESTING = "backtesting"     # Under historical evaluation
    PAPER_TRADING = "paper_trading" # Live paper evaluation
    VALIDATED = "validated"         # Passed all promotion gates
    SUSPENDED = "suspended"         # Temporarily disabled (decay, data issue)
    RETIRED = "retired"             # Permanently removed from active set
    REJECTED = "rejected"           # Failed validation


class MechanismHorizon(Enum):
    """Expected holding period category."""
    INTRADAY = "intraday"
    SHORT_TERM = "short_term"       # 1-14 days
    MEDIUM_TERM = "medium_term"     # 2 weeks - 6 months
    LONG_TERM = "long_term"         # 6 months - 2 years


@dataclass(frozen=True)
class DataRequirement:
    """Specific data requirement for a mechanism.
    
    Each requirement must be verifiable as available/unavailable
    at any point in time. Missing data disables the mechanism,
    never silently substitutes.
    """
    data_type: str          # e.g., "daily_ohlcv", "reg30_filing", "shareholding"
    frequency: str          # "daily", "quarterly", "event_driven"
    min_history_days: int   # Minimum historical depth required
    pit_required: bool      # Must be point-in-time correct
    latency_tolerance: str  # "realtime", "eod", "weekly"
    source_hint: str = ""   # Suggested data source (not binding)
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'data_type': self.data_type,
            'frequency': self.frequency,
            'min_history_days': self.min_history_days,
            'pit_required': self.pit_required,
            'latency_tolerance': self.latency_tolerance,
            'source_hint': self.source_hint
        }


@dataclass(frozen=True)
class FailureCondition:
    """Explicit condition under which the mechanism fails.
    
    Every mechanism must declare how it can be wrong, not just
    how it can be right. This enables adversarial testing.
    """
    condition_id: str
    description: str
    detection_method: str       # How to detect this failure
    severity: str               # "fatal", "degradation", "warning"
    recovery_possible: bool     # Can mechanism recover from this?
    
    def to_dict(self) -> Dict[str, Any]:
        return {
            'condition_id': self.condition_id,
            'description': self.description,
            'detection_method': self.detection_method,
            'severity': self.severity,
            'recovery_possible': self.recovery_possible
        }


@dataclass
class MechanismSpec:
    """Complete specification for a trading mechanism.
    
    This is the atomic unit of research. Every backtest, every
    live evaluation, every promotion decision references a spec.
    Specs are versioned; changes create new versions, never mutate.
    
    Attributes:
        spec_id: Unique identifier (stable across versions)
        version: Version number (increments on any change)
        name: Human-readable name
        family: Research family (e.g., "disclosure_flow", "residual_momentum")
        status: Current lifecycle status
        hypothesis: Falsifiable economic hypothesis
        counterparty: Who loses money and why they keep losing
        horizon: Expected holding period category
        data_requirements: All required data inputs
        failure_conditions: All known failure modes
        entry_logic_description: Narrative description (not code)
        exit_logic_description: Narrative description (not code)
        sizing_approach: How position size is determined
        execution_requirements: Order types, timing constraints
        capacity_estimate: Estimated maximum deployable capital
        expected_decay: How quickly edge decays
        validation_plan: Pre-registered validation approach
        baseline_comparison: What simple baseline it must beat
        evidence_grade: Current evidence level
        created_at: Creation timestamp
        updated_at: Last modification timestamp
        created_by: Author/researcher identifier
        metadata: Additional structured metadata
        content_hash: Deterministic hash for integrity verification
    """
    spec_id: UUID = field(default_factory=uuid4)
    version: int = 1
    name: str = ""
    family: str = ""
    status: MechanismStatus = MechanismStatus.PROPOSED
    hypothesis: str = ""
    counterparty: str = ""
    horizon: MechanismHorizon = MechanismHorizon.SHORT_TERM
    data_requirements: List[DataRequirement] = field(default_factory=list)
    failure_conditions: List[FailureCondition] = field(default_factory=list)
    entry_logic_description: str = ""
    exit_logic_description: str = ""
    sizing_approach: str = ""
    execution_requirements: str = ""
    capacity_estimate: Optional[Decimal] = None
    expected_decay: str = ""
    validation_plan: str = ""
    baseline_comparison: str = ""
    evidence_grade: EvidenceGrade = EvidenceGrade.HYPOTHESIS
    created_at: datetime = field(default_factory=datetime.utcnow)
    updated_at: datetime = field(default_factory=datetime.utcnow)
    created_by: str = "system"
    metadata: Dict[str, Any] = field(default_factory=dict)
    content_hash: str = ""
    
    def compute_hash(self) -> str:
        """Compute deterministic content hash.
        
        Excludes mutable fields (status, evidence_grade, timestamps).
        Hash covers only the intellectual content of the specification.
        """
        content = {
            'spec_id': str(self.spec_id),
            'version': self.version,
            'name': self.name,
            'family': self.family,
            'hypothesis': self.hypothesis,
            'counterparty': self.counterparty,
            'horizon': self.horizon.value,
            'data_requirements': [d.to_dict() for d in self.data_requirements],
            'failure_conditions': [f.to_dict() for f in self.failure_conditions],
            'entry_logic_description': self.entry_logic_description,
            'exit_logic_description': self.exit_logic_description,
            'sizing_approach': self.sizing_approach,
            'execution_requirements': self.execution_requirements,
            'capacity_estimate': str(self.capacity_estimate) if self.capacity_estimate else None,
            'expected_decay': self.expected_decay,
            'validation_plan': self.validation_plan,
            'baseline_comparison': self.baseline_comparison
        }
        serialized = json.dumps(content, sort_keys=True)
        return hashlib.sha256(serialized.encode()).hexdigest()[:16]
    
    def validate_completeness(self) -> List[str]:
        """Check that all required fields are populated.
        
        Returns list of missing/incomplete fields. Empty = valid.
        """
        issues = []
        
        if not self.name:
            issues.append("name is empty")
        if not self.hypothesis:
            issues.append("hypothesis is empty")
        if not self.counterparty:
            issues.append("counterparty is empty — every mechanism needs a loser")
        if not self.data_requirements:
            issues.append("no data requirements specified")
        if not self.failure_conditions:
            issues.append("no failure conditions specified — how can this be wrong?")
        if not self.entry_logic_description:
            issues.append("entry logic description is empty")
        if not self.exit_logic_description:
            issues.append("exit logic description is empty")
        if not self.validation_plan:
            issues.append("validation plan is empty")
        if not self.baseline_comparison:
            issues.append("baseline comparison is empty — what must this beat?")
        
        return issues
    
    def to_dict(self) -> Dict[str, Any]:
        """Serialize to dictionary."""
        return {
            'spec_id': str(self.spec_id),
            'version': self.version,
            'name': self.name,
            'family': self.family,
            'status': self.status.value,
            'hypothesis': self.hypothesis,
            'counterparty': self.counterparty,
            'horizon': self.horizon.value,
            'data_requirements': [d.to_dict() for d in self.data_requirements],
            'failure_conditions': [f.to_dict() for f in self.failure_conditions],
            'entry_logic_description': self.entry_logic_description,
            'exit_logic_description': self.exit_logic_description,
            'sizing_approach': self.sizing_approach,
            'execution_requirements': self.execution_requirements,
            'capacity_estimate': str(self.capacity_estimate) if self.capacity_estimate else None,
            'expected_decay': self.expected_decay,
            'validation_plan': self.validation_plan,
            'baseline_comparison': self.baseline_comparison,
            'evidence_grade': self.evidence_grade.value,
            'created_at': self.created_at.isoformat(),
            'updated_at': self.updated_at.isoformat(),
            'created_by': self.created_by,
            'metadata': self.metadata,
            'content_hash': self.content_hash or self.compute_hash()
        }
    
    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> 'MechanismSpec':
        """Deserialize from dictionary."""
        return cls(
            spec_id=UUID(data['spec_id']),
            version=data['version'],
            name=data['name'],
            family=data['family'],
            status=MechanismStatus(data['status']),
            hypothesis=data['hypothesis'],
            counterparty=data['counterparty'],
            horizon=MechanismHorizon(data['horizon']),
            data_requirements=[DataRequirement(**d) for d in data['data_requirements']],
            failure_conditions=[FailureCondition(**f) for f in data['failure_conditions']],
            entry_logic_description=data['entry_logic_description'],
            exit_logic_description=data['exit_logic_description'],
            sizing_approach=data.get('sizing_approach', ''),
            execution_requirements=data.get('execution_requirements', ''),
            capacity_estimate=Decimal(data['capacity_estimate']) if data.get('capacity_estimate') else None,
            expected_decay=data.get('expected_decay', ''),
            validation_plan=data.get('validation_plan', ''),
            baseline_comparison=data.get('baseline_comparison', ''),
            evidence_grade=EvidenceGrade(data.get('evidence_grade', 'hypothesis')),
            created_at=datetime.fromisoformat(data['created_at']),
            updated_at=datetime.fromisoformat(data['updated_at']),
            created_by=data.get('created_by', 'system'),
            metadata=data.get('metadata', {}),
            content_hash=data.get('content_hash', '')
        )
